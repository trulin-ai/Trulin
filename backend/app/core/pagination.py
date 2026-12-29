"""Opaque keyset cursor helpers for scalable, deterministic pagination.

Cursors encode only the sort key tuple (created_at ISO-8601 UTC, UUID). They
carry zero tenant, user, workspace, or authorization claims — callers MUST
always combine cursor predicates with authenticated scope filters.
"""

from __future__ import annotations

import base64
import binascii
import json
import uuid
from datetime import datetime, timezone

MAX_CURSOR_LENGTH = 256


def encode_keyset_cursor(created_at: datetime, row_id: uuid.UUID) -> str:
    """Encode a (created_at, id) keyset position into a URL-safe opaque string."""
    ts = created_at
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    else:
        ts = ts.astimezone(timezone.utc)
    payload = json.dumps(
        {"t": ts.isoformat(), "i": str(row_id)},
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_keyset_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """Decode and strictly validate a keyset cursor. Raises ValueError on bad input."""
    if not cursor or not isinstance(cursor, str) or len(cursor) > MAX_CURSOR_LENGTH:
        raise ValueError("Invalid pagination cursor.")
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise ValueError("Invalid pagination cursor.") from exc
    if not isinstance(data, dict) or set(data.keys()) != {"t", "i"}:
        raise ValueError("Invalid pagination cursor.")
    ts_raw = data.get("t")
    id_raw = data.get("i")
    if not isinstance(ts_raw, str) or not isinstance(id_raw, str):
        raise ValueError("Invalid pagination cursor.")
    try:
        ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            raise ValueError("Cursor timestamp must include timezone.")
        row_id = uuid.UUID(id_raw)
    except ValueError as exc:
        raise ValueError("Invalid pagination cursor.") from exc
    return ts.astimezone(timezone.utc), row_id
