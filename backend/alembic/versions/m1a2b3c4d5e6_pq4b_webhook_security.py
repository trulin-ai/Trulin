"""PQ4-B webhook secret encryption & delivery reliability columns.

Revision ID: m1a2b3c4d5e6
Revises: l9a5b6c7d8e0
Create Date: 2026-12-30

Operational notes:
- Expands webhook_subscriptions.secret_token from VARCHAR(255) to TEXT so
  MultiFernet envelopes (trulin:v2:<kid>:...) fit without truncation.
- Safely classifies every non-empty existing secret_token value:
  * NULL / whitespace-only -> preserved as NULL.
  * Prefixed current envelope (trulin:v2:...) -> validated via authenticated
    decryption; left untouched if valid, aborts migration if corrupt/wrong key.
  * Unprefixed legacy Fernet ciphertext (base64url token starting with version
    byte 0x80, length >= 73 decoded bytes) -> authenticated decryption via
    EncryptionService keyring; re-encrypted once into trulin:v2: preserving the
    original underlying secret. Aborts migration if corrupt or wrong key (NEVER
    reclassified as plaintext / double-encrypted).
  * Plaintext historical secret -> encrypted exactly once into trulin:v2:.
- Adds event_id (nullable VARCHAR(64) + index), attempt_number (INT default 1),
  and delivery_status (VARCHAR(32) default 'delivered') to webhook_dispatch_logs.
- Downgrade removes only D08 columns and refuses to decrypt secrets back to
  plaintext or truncate ciphertext > 255 characters.
- No secrets or raw ciphertext are ever logged or included in error messages.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Sequence, Tuple, Union

import sqlalchemy as sa
from alembic import op
from cryptography.fernet import InvalidToken

from app.core.encryption import (
    ENVELOPE_PREFIX,
    CredentialDecryptionError,
    CredentialEncryptionError,
    EncryptionService,
    _build_ciphers,
)

revision: str = "m1a2b3c4d5e6"
down_revision: Union[str, Sequence[str], None] = "l9a5b6c7d8e0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_BASE64URL_CHARS_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_FERNET_HEADER_BYTES = 57  # 1B version + 8B timestamp + 16B IV + 32B HMAC-SHA256
_FERNET_MIN_DECODED_BYTES = 73  # _FERNET_HEADER_BYTES + 16B minimum AES-CBC block


def _decode_fernet_candidate_bytes(value: str) -> bytes | None:
    """
    Bounded structural decode for URL-safe base64 representations (padded,
    unpadded, or partially padded with up to two trailing '=' characters).
    Missing padding is restored ONLY for structural classification; stored
    values are never modified or repaired.

    Returns decoded bytes when the string is a recognizable URL-safe base64
    representation with valid payload length (len(unpadded) % 4 != 1), else None.
    """
    stripped_pad = value.rstrip("=")
    pad_len = len(value) - len(stripped_pad)
    if pad_len > 2 or not stripped_pad or "=" in stripped_pad:
        return None
    if not _BASE64URL_CHARS_RE.fullmatch(stripped_pad):
        return None
    rem = len(stripped_pad) % 4
    if rem == 1:
        return None
    if pad_len > 0 and len(value) % 4 not in (0, 3):
        # Allow standard padded (mod 4 == 0) and single-missing-'=' (mod 4 == 3)
        # strictly so partially unpadded Fernet-shaped tokens cannot bypass detection.
        return None
    padded = stripped_pad + ("=" * ((4 - rem) % 4))
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception:
        return None


def _classify_fernet_candidate(value: str) -> str | None:
    """
    Conservative fail-closed classifier for historical webhook secret_token values.
    Uses NO timestamp heuristics and does NOT treat missing/partial base64url
    padding as safe plaintext.

      - 'fernet_versioned': starts with 'gAAAAA' (incl. truncated tokens) OR
        decodes (padded/unpadded URL-safe base64) to Fernet envelope geometry
        (len >= 73 and (len - 57) % 16 == 0) with version byte 0x80.
      - 'fernet_ambiguous': decodes (padded/unpadded URL-safe base64) to Fernet
        envelope geometry (len >= 73 and (len - 57) % 16 == 0) with ANY non-0x80
        version byte, regardless of timestamp bytes or padding presence.
      - None: unambiguous non-Fernet value eligible for plaintext encryption.

    Boundary/limitation: Legitimate plaintext secrets whose URL-safe base64
    representation collides with Fernet envelope geometry (len >= 73 and
    (len - 57) % 16 == 0) are intentionally treated as ambiguous and fail closed
    for operator resolution rather than silently encrypting potentially damaged
    ciphertext as literal plaintext.
    """
    if value.startswith("gAAAAA"):
        return "fernet_versioned"
    if len(value) < 98:
        # Minimum Fernet envelope (73 decoded bytes) is 98 unpadded base64url chars.
        return None
    raw = _decode_fernet_candidate_bytes(value)
    if raw is None:
        return None
    if len(raw) < _FERNET_MIN_DECODED_BYTES or (len(raw) - _FERNET_HEADER_BYTES) % 16 != 0:
        return None
    if raw[0] == 0x80:
        return "fernet_versioned"
    return "fernet_ambiguous"


def _looks_like_fernet_token(value: str) -> bool:
    """Return True if value is recognizable or ambiguous Fernet-shaped ciphertext."""
    return _classify_fernet_candidate(value) is not None


def classify_and_convert_webhook_secret(raw_secret: str | None) -> Tuple[str, str | None]:
    """
    Classify and convert one stored webhook secret_token value safely.
    Returns (classification, new_value_or_none_to_keep).
    Raises RuntimeError (aborting the migration transaction) on corrupt or
    wrong-key ciphertext — never logs or echoes raw secret/ciphertext values.
    """
    if raw_secret is None:
        return ("null", None)
    if not isinstance(raw_secret, str):
        raise RuntimeError("Aborting webhook secret migration: unexpected non-string secret_token value.")
    stripped = raw_secret.strip()
    if not stripped:
        return ("empty", None)

    # Case D: Current prefixed envelope (trulin:v2:<kid>:<fernet>)
    if stripped.startswith(ENVELOPE_PREFIX):
        try:
            payload = EncryptionService.decrypt_payload(stripped)
        except (CredentialDecryptionError, CredentialEncryptionError) as exc:
            raise RuntimeError(
                "Aborting webhook secret migration: existing trulin:v2 envelope could not be "
                "decrypted with the configured keyring. Verify CREDENTIAL_ENCRYPTION_KEYS."
            ) from exc
        if not isinstance(payload.get("secret_token"), str):
            raise RuntimeError(
                "Aborting webhook secret migration: existing trulin:v2 envelope payload is malformed."
            )
        return ("current_prefixed_valid", None)

    # Case C / E / F: Unprefixed legacy Fernet ciphertext OR ambiguous damaged Fernet-shaped value
    fernet_kind = _classify_fernet_candidate(stripped)
    if fernet_kind == "fernet_ambiguous":
        raise RuntimeError(
            "Aborting webhook secret migration: ambiguous Fernet-shaped value "
            "detected (envelope geometry matches legacy Fernet regardless of version "
            "byte, timestamp, or padding); refusing to classify as plaintext or repair "
            "ciphertext automatically. Resolve from a verified backup or via authorized "
            "secret replacement (see docs/PQ4_WEBHOOK_ENCRYPTION_MIGRATION_RECOVERY.md)."
        )
    if fernet_kind == "fernet_versioned":
        try:
            _, _, multi = _build_ciphers()
            decrypted_bytes = multi.decrypt(stripped.encode("utf-8"))
        except CredentialEncryptionError as exc:
            raise RuntimeError(
                "Aborting webhook secret migration: encryption keyring is unavailable or invalid."
            ) from exc
        except (InvalidToken, ValueError, TypeError, UnicodeDecodeError) as exc:
            raise RuntimeError(
                "Aborting webhook secret migration: recognizable legacy Fernet ciphertext could "
                "not be decrypted with the configured keyring; refusing to double-encrypt as plaintext."
            ) from exc
        try:
            decoded_text = decrypted_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RuntimeError(
                "Aborting webhook secret migration: legacy Fernet ciphertext decrypted to non-UTF-8 bytes."
            ) from exc
        try:
            parsed = json.loads(decoded_text)
        except json.JSONDecodeError:
            original_secret = decoded_text
        else:
            if isinstance(parsed, dict) and isinstance(parsed.get("secret_token"), str):
                original_secret = parsed["secret_token"]
            else:
                raise RuntimeError(
                    "Aborting webhook secret migration: legacy Fernet JSON payload is malformed."
                )
        converted = EncryptionService.encrypt_payload({"secret_token": original_secret})
        return ("legacy_fernet_converted", converted)

    # Case B: Historical plaintext secret — encrypt exactly once
    try:
        encrypted = EncryptionService.encrypt_payload({"secret_token": stripped})
    except CredentialEncryptionError as exc:
        raise RuntimeError(
            "Aborting webhook secret migration: encryption keyring is unavailable or invalid "
            "while encrypting plaintext webhook signing secrets."
        ) from exc
    return ("plaintext_encrypted", encrypted)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # 1. Expand secret_token column to TEXT for MultiFernet envelope storage.
    #    (Historical migration f7a1b5c4d326 invokes Base.metadata.create_all on fresh DBs,
    #    so check current column type before altering while keeping populated DB upgrades strict.)
    wh_cols = {c["name"]: c for c in inspector.get_columns("webhook_subscriptions")}
    if "secret_token" in wh_cols and not isinstance(wh_cols["secret_token"]["type"], sa.Text):
        op.alter_column(
            "webhook_subscriptions",
            "secret_token",
            existing_type=sa.String(length=255),
            type_=sa.Text(),
            existing_nullable=True,
        )

    # 2. Classify and safely migrate all non-empty webhook secrets inside this transaction.
    #    Validate every row BEFORE writing updates; any failure aborts transaction atomically.
    rows = bind.execute(
        sa.text(
            "SELECT id, secret_token FROM webhook_subscriptions "
            "WHERE secret_token IS NOT NULL AND btrim(secret_token) <> ''"
        )
    ).fetchall()
    planned_updates: list[tuple[object, str]] = []
    for row_id, raw_secret in rows:
        kind, replacement = classify_and_convert_webhook_secret(raw_secret)
        if replacement is not None:
            planned_updates.append((row_id, replacement))
    for row_id, enc_value in planned_updates:
        bind.execute(
            sa.text(
                "UPDATE webhook_subscriptions SET secret_token = :enc WHERE id = :id"
            ),
            {"enc": enc_value, "id": row_id},
        )

    # 3. Add delivery identity & attempt metadata columns to webhook_dispatch_logs.
    log_cols = {c["name"] for c in inspector.get_columns("webhook_dispatch_logs")}
    if "event_id" not in log_cols:
        op.add_column(
            "webhook_dispatch_logs",
            sa.Column("event_id", sa.String(length=64), nullable=True),
        )
    if "attempt_number" not in log_cols:
        op.add_column(
            "webhook_dispatch_logs",
            sa.Column(
                "attempt_number",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("1"),
            ),
        )
    if "delivery_status" not in log_cols:
        op.add_column(
            "webhook_dispatch_logs",
            sa.Column(
                "delivery_status",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'delivered'"),
            ),
        )
    log_indexes = {idx["name"] for idx in inspector.get_indexes("webhook_dispatch_logs")}
    if "idx_dispatch_event_id" not in log_indexes:
        op.create_index(
            "idx_dispatch_event_id",
            "webhook_dispatch_logs",
            ["event_id"],
            unique=False,
        )


def downgrade() -> None:
    # Safe downgrade: remove only D08 telemetry columns. Never silently decrypt
    # encrypted webhook secrets back to plaintext or truncate ciphertext.
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    log_indexes = {idx["name"] for idx in inspector.get_indexes("webhook_dispatch_logs")}
    if "idx_dispatch_event_id" in log_indexes:
        op.drop_index("idx_dispatch_event_id", table_name="webhook_dispatch_logs")
    log_cols = {c["name"] for c in inspector.get_columns("webhook_dispatch_logs")}
    if "delivery_status" in log_cols:
        op.drop_column("webhook_dispatch_logs", "delivery_status")
    if "attempt_number" in log_cols:
        op.drop_column("webhook_dispatch_logs", "attempt_number")
    if "event_id" in log_cols:
        op.drop_column("webhook_dispatch_logs", "event_id")

    enc_count = bind.execute(
        sa.text(
            "SELECT count(*) FROM webhook_subscriptions "
            "WHERE secret_token IS NOT NULL AND (secret_token LIKE :prefix OR length(secret_token) > 255)"
        ),
        {"prefix": f"{ENVELOPE_PREFIX}%"},
    ).scalar_one()
    if enc_count:
        raise RuntimeError(
            "Refusing destructive downgrade: encrypted webhook_subscriptions.secret_token "
            "values (trulin:v2 envelopes or values > 255 chars) are present. "
            "Restore from the verified pre-migration backup or apply a forward-repair migration "
            "(see docs/PQ4_WEBHOOK_ENCRYPTION_MIGRATION_RECOVERY.md)."
        )
    wh_cols = {c["name"]: c for c in inspector.get_columns("webhook_subscriptions")}
    if "secret_token" in wh_cols and isinstance(wh_cols["secret_token"]["type"], sa.Text):
        op.alter_column(
            "webhook_subscriptions",
            "secret_token",
            existing_type=sa.Text(),
            type_=sa.String(length=255),
            existing_nullable=True,
        )
