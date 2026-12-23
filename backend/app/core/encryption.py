"""Envelope encryption with versioned MultiFernet keyring, fail-closed decryption, and secret redaction."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import settings

_DEV_FALLBACK_SECRET = "context-trust-master-encryption-secret-key-32b"
MASKED_SECRET_VALUE = "••••••••"
ENVELOPE_PREFIX = "trulin:v2:"

SENSITIVE_FIELD_NAMES = {
    "password",
    "token",
    "access_token",
    "api_token",
    "bot_token",
    "api_key",
    "secret",
    "client_secret",
    "security_token",
    "private_key",
    "sasl_password",
    "webhook_secret",
    "refresh_token",
    "bearer",
    "authorization",
}

URI_FIELD_NAMES = frozenset({
    "connection_string",
    "uri",
    "mongouri",
    "mongo_uri",
    "database_url",
    "dsn",
})


class CredentialEncryptionError(RuntimeError):
    """Raised when credential encryption configuration is missing/invalid."""


class CredentialDecryptionError(RuntimeError):
    """Raised when encrypted connector credentials cannot be decrypted (fail-closed)."""


def is_masked_secret(value: Any) -> bool:
    """Return True if value is a UI/API redaction placeholder rather than a real credential."""
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    if not stripped:
        return False
    return stripped == MASKED_SECRET_VALUE or set(stripped) <= {"•", "*"} and len(stripped) >= 3


def _derive_fernet_key(raw_secret: str, kid: str = "legacy") -> bytes:
    label = f"trulin:cred-enc:{kid}".encode("utf-8")
    digest = hashlib.sha256(label + b":" + raw_secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _derive_legacy_fernet_key(raw_secret: str) -> bytes:
    """Matches historical SHA-256(raw_secret) derivation so existing DB tokens remain readable."""
    digest = hashlib.sha256(raw_secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _parse_keyring() -> tuple[str, dict[str, str]]:
    """Return (active_kid, {kid: secret}) from settings, failing closed outside dev."""
    raw_keys = (getattr(settings, "credential_encryption_keys", None) or "").strip()
    active_kid = (getattr(settings, "credential_encryption_active_kid", None) or "v1").strip()
    single_key = (getattr(settings, "credential_encryption_key", None) or "").strip()
    secret_key = (getattr(settings, "secret_key", None) or "").strip()

    keyring: dict[str, str] = {}
    if raw_keys:
        if raw_keys.startswith("{"):
            try:
                parsed = json.loads(raw_keys)
            except json.JSONDecodeError as exc:
                raise CredentialEncryptionError("CREDENTIAL_ENCRYPTION_KEYS must be valid JSON.") from exc
            if not isinstance(parsed, dict) or not parsed:
                raise CredentialEncryptionError("CREDENTIAL_ENCRYPTION_KEYS JSON must be a non-empty object.")
            keyring = {str(k).strip(): str(v).strip() for k, v in parsed.items() if str(k).strip() and str(v).strip()}
        else:
            for item in raw_keys.split(","):
                if ":" not in item:
                    raise CredentialEncryptionError("Each CREDENTIAL_ENCRYPTION_KEYS entry must use kid:secret format.")
                kid, sec = item.split(":", 1)
                if kid.strip() and sec.strip():
                    keyring[kid.strip()] = sec.strip()
        if not keyring:
            raise CredentialEncryptionError("CREDENTIAL_ENCRYPTION_KEYS produced an empty keyring.")
        if active_kid not in keyring:
            raise CredentialEncryptionError(
                f"Configured active credential encryption key '{active_kid}' is not present in CREDENTIAL_ENCRYPTION_KEYS."
            )
    elif single_key:
        keyring[active_kid] = single_key
    elif settings.is_dev_env():
        keyring[active_kid] = secret_key or _DEV_FALLBACK_SECRET
    else:
        raise CredentialEncryptionError(
            "Explicit CREDENTIAL_ENCRYPTION_KEY or CREDENTIAL_ENCRYPTION_KEYS is required outside dev environments."
        )

    if not settings.is_dev_env():
        for kid, sec in keyring.items():
            if len(sec) < 32 or sec == _DEV_FALLBACK_SECRET:
                raise CredentialEncryptionError(
                    f"Credential encryption key '{kid}' must be a unique secret of at least 32 characters."
                )
    return active_kid, keyring


def _build_ciphers() -> tuple[str, dict[str, Fernet], MultiFernet]:
    active_kid, keyring = _parse_keyring()
    fernets: dict[str, Fernet] = {}
    ordered: list[Fernet] = []
    # Active key first so MultiFernet encrypts under it.
    active_fernet = Fernet(_derive_fernet_key(keyring[active_kid], active_kid))
    fernets[active_kid] = active_fernet
    ordered.append(active_fernet)
    for kid, sec in keyring.items():
        if kid == active_kid:
            continue
        f = Fernet(_derive_fernet_key(sec, kid))
        fernets[kid] = f
        ordered.append(f)
    # Include historical legacy keys strictly for decryption compatibility.
    for sec in keyring.values():
        ordered.append(Fernet(_derive_legacy_fernet_key(sec)))
    if settings.is_dev_env():
        legacy_secret = (getattr(settings, "secret_key", None) or _DEV_FALLBACK_SECRET).strip()
        ordered.append(Fernet(_derive_legacy_fernet_key(legacy_secret)))
    return active_kid, fernets, MultiFernet(ordered)


class EncryptionService:
    """Provides versioned MultiFernet envelope encryption, rotation, and secret redaction."""

    @classmethod
    def get_active_key_id(cls) -> str:
        active_kid, _ = _parse_keyring()
        return active_kid

    @classmethod
    def get_cipher(cls) -> MultiFernet:
        _, _, multi = _build_ciphers()
        return multi

    @classmethod
    def encrypt_payload(cls, data: dict[str, Any]) -> str:
        """Encrypt payload under the active key using versioned envelope format."""
        if not data:
            return ""
        active_kid, fernets, _ = _build_ciphers()
        raw_json = json.dumps(data, sort_keys=True).encode("utf-8")
        token = fernets[active_kid].encrypt(raw_json).decode("utf-8")
        return f"{ENVELOPE_PREFIX}{active_kid}:{token}"

    @classmethod
    def decrypt_payload(cls, token: str) -> dict[str, Any]:
        """Decrypt versioned or legacy encrypted payload. Fails closed on error."""
        if not token:
            return {}
        _, fernets, multi = _build_ciphers()
        try:
            if token.startswith(ENVELOPE_PREFIX):
                rest = token[len(ENVELOPE_PREFIX):]
                kid, raw_token = rest.split(":", 1)
                if kid in fernets:
                    decrypted = fernets[kid].decrypt(raw_token.encode("utf-8"))
                else:
                    decrypted = multi.decrypt(raw_token.encode("utf-8"))
            else:
                decrypted = multi.decrypt(token.encode("utf-8"))
            parsed = json.loads(decrypted.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise CredentialDecryptionError("Decrypted credential envelope is not a JSON object.")
            return parsed
        except (InvalidToken, ValueError, TypeError, UnicodeDecodeError) as exc:
            raise CredentialDecryptionError("Stored connector credentials could not be decrypted.") from exc

    @classmethod
    def rotate_payload(cls, token: str) -> tuple[str, str, bool]:
        """Re-encrypt payload under the current active key. Returns (new_token, active_kid, changed)."""
        if not token:
            active_kid, _ = _parse_keyring()
            return "", active_kid, False
        active_kid, _ = _parse_keyring()
        prefix = f"{ENVELOPE_PREFIX}{active_kid}:"
        data = cls.decrypt_payload(token)
        if token.startswith(prefix):
            return token, active_kid, False
        return cls.encrypt_payload(data), active_kid, True

    @classmethod
    def extract_key_id(cls, token: str | None) -> str | None:
        if not token:
            return None
        if token.startswith(ENVELOPE_PREFIX):
            rest = token[len(ENVELOPE_PREFIX):]
            if ":" in rest:
                return rest.split(":", 1)[0]
        return "legacy"

    @classmethod
    def mask_uri(cls, uri: str) -> str:
        """Masks credentials and sensitive query parameters embedded in connection URIs."""
        if not uri:
            return ""
        try:
            masked = re.sub(r"(://)([^:@\s]+):([^@\s]+)@", rf"\1\2:{MASKED_SECRET_VALUE}@", uri)
            masked = re.sub(
                r"([?&](?:token|access_token|api_key|api_token|password|secret|client_secret|sig|signature|key)=)([^&#\s]+)",
                rf"\1{MASKED_SECRET_VALUE}",
                masked,
                flags=re.IGNORECASE,
            )
            return masked
        except Exception:
            return f"uri://{MASKED_SECRET_VALUE}@***"

    @classmethod
    def _redact_value(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return cls.redact_credentials(value)
        if isinstance(value, list):
            return [cls._redact_value(item) for item in value]
        if isinstance(value, tuple):
            return [cls._redact_value(item) for item in value]
        if isinstance(value, str):
            sanitized = value
            if "://" in sanitized:
                sanitized = cls.mask_uri(sanitized)
            # Redact obvious inline token patterns in arbitrary strings/lists.
            sanitized = re.sub(
                r"\b(ghp_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|xox[baprs]-[A-Za-z0-9-]{8,}|ATATT[A-Za-z0-9_\-=]{10,}|sk-[A-Za-z0-9]{10,})\b",
                MASKED_SECRET_VALUE,
                sanitized,
            )
            return sanitized
        return value

    @classmethod
    def redact_credentials(cls, config: dict[str, Any] | None) -> dict[str, Any]:
        """Creates a safe copy of configuration with all credentials recursively redacted."""
        if not config:
            return {}
        safe_copy: dict[str, Any] = {}
        for key, value in config.items():
            k_lower = key.lower()
            if k_lower in ("encrypted_credentials", "_encrypted_credentials"):
                continue  # Never expose encrypted payload directly
            if any(sensitive in k_lower for sensitive in SENSITIVE_FIELD_NAMES):
                safe_copy[key] = MASKED_SECRET_VALUE if value else ""
            elif k_lower in URI_FIELD_NAMES:
                safe_copy[key] = cls.mask_uri(str(value)) if value else ""
            else:
                safe_copy[key] = cls._redact_value(value)
        return safe_copy

    @classmethod
    def validate_external_url(cls, url: str, *, resolve_dns: bool = True) -> str:
        """Delegate external URL validation to centralized outbound security policy."""
        from app.core.outbound_security import validate_outbound_url

        return validate_outbound_url(url, resolve_dns=resolve_dns)


# Convenience functional aliases
encrypt_credentials = EncryptionService.encrypt_payload
decrypt_credentials = EncryptionService.decrypt_payload
redact_sensitive_config = EncryptionService.redact_credentials
validate_external_url = EncryptionService.validate_external_url


def mask_secret(secret: str | None) -> str:
    """Masks secret with bullet dots."""
    return MASKED_SECRET_VALUE if secret else ""
