"""Bounded, security-reviewed HTTP compression and response-start DB timing utilities.

Design decisions (Batch 1 corrective assignment):
- PB1-02: Strict RFC 9110 §12.5.3 qvalue parsing and preference interpretation
  (qvalues, wildcards, duplicates, malformed values, multi-header folding). Never emits
  gzip when prohibited. When both gzip and identity are prohibited, applies an explicit
  RFC 9110 compatibility override returning the unencoded representation rather than
  synthesizing 406 Not Acceptable (NOT strict honoring of an identity;q=0 exclusion;
  documented in ADR-0002).
- PB1-03: Bounded per-request staging buffer capped at DEFAULT_MAX_BUFFER_BYTES (256 KiB).
  This caps bytes accumulated in `body_chunks` only — NOT total peak process memory,
  because compressing a staged body creates temporary join (`b"".join`) and gzip output
  copies before clearing. Upfront Content-Length bypasses staging; unknown/chunked lengths
  spill to pass-through immediately when staging would exceed the cap.
- PB1-04: Bypasses compression for HTTP 206, Content-Range, Range request headers,
  HEAD/204/304, streaming/SSE, MCP, downloads, exports, and pre-encoded responses.
- PB1-05: Explicit allowlist of reviewed read-only GET JSON routes without secrets
  or reflected search input. Excludes /v1/auth/*, /v1/mcp/*, /v1/audit/* (audit_token
  + user prompts), /v1/webhooks/*, /v1/chat/*, /v1/merkle/*, /v1/users/*,
  /v1/organizations/*, credential/preview source routes, mutations, and >=400 errors.
- PB1-06: Emits Vary: Accept-Encoding consistently on every eligible representation
  (compressed or uncompressed), preserving existing Vary tokens (incl. '*') without duplicates.
- PB1-07: Tracks active DB cursor time up to response start separately from failed SQL
  attempts (db_err_ms/db_errors). Guards against post-response ContextVar mutation by
  marking stats inactive on reset.
"""

from __future__ import annotations

import gzip
import re
import time
from contextvars import ContextVar
from typing import Any
from urllib.parse import parse_qs

from sqlalchemy import event

DEFAULT_MINIMUM_SIZE = 1024
DEFAULT_COMPRESS_LEVEL = 5
DEFAULT_MAX_BUFFER_BYTES = 256 * 1024  # 256 KiB per-request compression buffer cap

# Holds per-request timing dict while inside request handling before response start.
db_metrics_var: ContextVar[dict[str, Any] | None] = ContextVar("trulin_db_metrics", default=None)

_ATTACHED_ENGINES: set[int] = set()

_EXCLUDED_PATH_PREFIXES = (
    "/v1/mcp",
    "/v1/chat/stream",
    "/v1/chat/sessions/",
    "/v1/auth",
    "/v1/webhooks",
    "/v1/merkle",
    "/v1/audit",
)
_EXCLUDED_PATH_SUFFIXES = (
    "/file",
    "/export",
    "/download",
    "/extracted-pdf",
    "/stream",
    "/events",
    "/sse",
)
_COMPRESSIBLE_MEDIA_PREFIXES = (
    "application/json",
    "application/problem+json",
)

# Explicit PB1-05 allowlist: reviewed read-only GET JSON routes with no raw secrets
# and no credential/reflection side-channel pairing.
_ELIGIBLE_GET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^/v1/sources/catalog$"),
    re.compile(r"^/v1/sources$"),
    re.compile(r"^/v1/documents$"),
    re.compile(r"^/v1/documents/[0-9a-fA-F-]{36}/artifacts$"),
    re.compile(r"^/v1/claims$"),
    re.compile(r"^/v1/folders$"),
    re.compile(r"^/v1/conflicts/pending$"),
    re.compile(r"^/v1/lineage/graph$"),
)

# Routes where a non-empty reflection query parameter disables compression.
_REFLECTION_QUERY_EXCLUSIONS: dict[str, tuple[str, ...]] = {
    "/v1/sources/catalog": ("search",),
}

# RFC 9110 §12.4.2 strict qvalue grammar: 0(.ddd)? | 1(.0{0,3})?
_QVALUE_RE = re.compile(r"^(?:0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)$")


def attach_db_timing_listeners(sync_engine: Any) -> None:
    """Attach idempotent SQL execution timing listeners to a SQLAlchemy sync engine."""
    eid = id(sync_engine)
    if eid in _ATTACHED_ENGINES:
        return
    _ATTACHED_ENGINES.add(eid)

    @event.listens_for(sync_engine, "before_cursor_execute")
    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        metrics = db_metrics_var.get()
        if metrics is not None and metrics.get("active", False):
            metrics.setdefault("_t_stack", []).append(time.perf_counter())

    @event.listens_for(sync_engine, "after_cursor_execute")
    def _after_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        metrics = db_metrics_var.get()
        if metrics is not None and metrics.get("active", False):
            stack = metrics.get("_t_stack")
            if stack:
                started = stack.pop()
                metrics["db_ms"] = metrics.get("db_ms", 0.0) + (time.perf_counter() - started) * 1000.0
                metrics["queries"] = metrics.get("queries", 0) + 1

    @event.listens_for(sync_engine, "handle_error")
    def _handle_error(exception_context):
        metrics = db_metrics_var.get()
        if metrics is not None and metrics.get("active", False):
            stack = metrics.get("_t_stack")
            if stack:
                started = stack.pop()
                # Track failed SQL separately; never count failed attempts as completed queries.
                metrics["db_err_ms"] = metrics.get("db_err_ms", 0.0) + (time.perf_counter() - started) * 1000.0
                metrics["db_errors"] = metrics.get("db_errors", 0) + 1


def _is_path_excluded(path: str) -> bool:
    p = (path or "").lower()
    if any(p.startswith(prefix) for prefix in _EXCLUDED_PATH_PREFIXES):
        return True
    if any(p.endswith(suffix) for suffix in _EXCLUDED_PATH_SUFFIXES):
        return True
    return False


def is_route_compression_eligible(method: str, path: str, query_string: bytes = b"") -> bool:
    """Return True only if (method, path, query) is in the reviewed PB1-05 allowlist."""
    if (method or "").upper() != "GET":
        return False
    norm_path = path or ""
    if _is_path_excluded(norm_path):
        return False
    if not any(pat.match(norm_path) for pat in _ELIGIBLE_GET_PATTERNS):
        return False
    excluded_params = _REFLECTION_QUERY_EXCLUSIONS.get(norm_path.lower())
    if excluded_params and query_string:
        try:
            parsed = parse_qs(query_string.decode("latin-1"), keep_blank_values=False)
        except Exception:
            return False
        for key in excluded_params:
            if any(v.strip() for v in parsed.get(key, ())):
                return False
    return True


def parse_accept_encoding(headers: list[tuple[bytes, bytes]]) -> dict[str, Any]:
    """Parse one or more Accept-Encoding headers per RFC 9110 §12.5.3.

    Conservative handling:
    - Any explicit `gzip;q=0` (incl. `q=0.0`, `q=0.00`, `q=0.000`) prohibits gzip.
    - Explicit `gzip` takes precedence over wildcard `*`.
    - Malformed qvalue on `gzip` fails closed (gzip disallowed).
    - Missing/empty Accept-Encoding yields gzip_allowed=False.
    - Duplicate positive `gzip` entries keep the highest valid positive qvalue.
    """
    raw_values = [v.decode("latin-1") for k, v in headers if k.lower() == b"accept-encoding"]
    if not raw_values:
        return {"gzip_allowed": False, "gzip_q": None, "wildcard_q": None, "identity_q": None, "both_prohibited": False}

    combined = ",".join(raw_values)
    gzip_qs: list[float] = []
    gzip_malformed = False
    wildcard_qs: list[float] = []
    identity_qs: list[float] = []

    for item in combined.split(","):
        entry = item.strip()
        if not entry:
            continue
        parts = [p.strip() for p in entry.split(";")]
        coding = parts[0].lower()
        if not coding:
            continue

        q_val: float | None = 1.0
        has_q_param = False
        param_malformed = False
        for param in parts[1:]:
            if not param:
                continue
            if "=" not in param:
                param_malformed = True
                continue
            pkey, pval = param.split("=", 1)
            if pkey.strip().lower() == "q":
                if has_q_param:
                    # Duplicate q parameter is malformed.
                    param_malformed = True
                    continue
                has_q_param = True
                q_str = pval.strip()
                if not _QVALUE_RE.match(q_str):
                    param_malformed = True
                    q_val = None
                else:
                    q_val = float(q_str)
            # Ignore unknown extension parameters cleanly (not q).

        if coding == "gzip":
            if param_malformed or q_val is None:
                gzip_malformed = True
            else:
                gzip_qs.append(q_val)
        elif coding == "*":
            if not param_malformed and q_val is not None:
                wildcard_qs.append(q_val)
        elif coding == "identity":
            if not param_malformed and q_val is not None:
                identity_qs.append(q_val)

    def _effective_q(values: list[float]) -> float | None:
        if not values:
            return None
        if any(v == 0.0 for v in values):
            return 0.0
        return max(values)

    gzip_q = 0.0 if gzip_malformed else _effective_q(gzip_qs)
    wildcard_q = _effective_q(wildcard_qs)
    identity_q = _effective_q(identity_qs)

    if gzip_q is not None:
        gzip_allowed = gzip_q > 0.0
    elif wildcard_q is not None:
        gzip_allowed = wildcard_q > 0.0
    else:
        gzip_allowed = False

    if identity_q is not None:
        identity_allowed = identity_q > 0.0
    elif wildcard_q is not None:
        identity_allowed = wildcard_q > 0.0
    else:
        identity_allowed = True

    return {
        "gzip_allowed": gzip_allowed,
        "gzip_q": gzip_q,
        "wildcard_q": wildcard_q,
        "identity_q": identity_q,
        "both_prohibited": (not gzip_allowed) and (not identity_allowed),
    }


def _accepts_gzip(headers: list[tuple[bytes, bytes]]) -> bool:
    return bool(parse_accept_encoding(headers)["gzip_allowed"])


def _get_header(headers: list[tuple[bytes, bytes]], name: bytes) -> str:
    nl = name.lower()
    for k, v in headers:
        if k.lower() == nl:
            return v.decode("latin-1")
    return ""


def _has_header(headers: list[tuple[bytes, bytes]], name: bytes) -> bool:
    nl = name.lower()
    return any(k.lower() == nl for k, _ in headers)


def _set_header(headers: list[tuple[bytes, bytes]], name: bytes, value: bytes) -> list[tuple[bytes, bytes]]:
    nl = name.lower()
    out = [(k, v) for k, v in headers if k.lower() != nl]
    out.append((name, value))
    return out


def _ensure_vary_accept_encoding(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """Append Accept-Encoding to Vary while preserving existing tokens (incl. '*') and avoiding duplicates."""
    existing_values = [v.decode("latin-1") for k, v in headers if k.lower() == b"vary"]
    if not existing_values:
        return _set_header(headers, b"vary", b"Accept-Encoding")

    tokens: list[str] = []
    seen_lower: set[str] = set()
    for raw in existing_values:
        for tok in raw.split(","):
            clean = tok.strip()
            if not clean:
                continue
            low = clean.lower()
            if low not in seen_lower:
                tokens.append(clean)
                seen_lower.add(low)

    if "*" in seen_lower or "accept-encoding" in seen_lower:
        return _set_header(headers, b"vary", ", ".join(tokens).encode("latin-1"))

    tokens.append("Accept-Encoding")
    return _set_header(headers, b"vary", ", ".join(tokens).encode("latin-1"))


def _parse_content_length(headers: list[tuple[bytes, bytes]]) -> int | None:
    raw = _get_header(headers, b"content-length").strip()
    if not raw:
        return None
    if not raw.isdigit():
        return -1  # Signal malformed Content-Length so we bypass buffering safely
    return int(raw)


class SelectiveGZipMiddleware:
    """Pure ASGI, bounded-buffer, allowlist-gated GZip middleware.

    Compresses only reviewed read-only GET JSON responses between `minimum_size`
    and `max_buffer_bytes` when negotiated via strict RFC 9110 Accept-Encoding.
    """

    def __init__(
        self,
        app: Any,
        minimum_size: int = DEFAULT_MINIMUM_SIZE,
        compresslevel: int = DEFAULT_COMPRESS_LEVEL,
        max_buffer_bytes: int = DEFAULT_MAX_BUFFER_BYTES,
    ) -> None:
        self.app = app
        self.minimum_size = max(0, int(minimum_size))
        self.compresslevel = int(compresslevel)
        self.max_buffer_bytes = max(0, int(max_buffer_bytes))

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = (scope.get("method") or "GET").upper()
        path = scope.get("path") or ""
        query_string = scope.get("query_string") or b""
        req_headers = scope.get("headers") or []

        if not is_route_compression_eligible(method, path, query_string):
            await self.app(scope, receive, send)
            return

        # PB1-04: Range requests are byte-range sensitive — never compress or buffer them.
        if _has_header(req_headers, b"range"):
            await self.app(scope, receive, send)
            return

        gzip_allowed = parse_accept_encoding(req_headers)["gzip_allowed"]

        initial_message: dict[str, Any] | None = None
        state = "init"  # "init" | "buffering" | "passthrough"
        body_chunks: list[bytes] = []
        buffered_len = 0

        async def _send_wrapper(message: dict[str, Any]) -> None:
            nonlocal initial_message, state, buffered_len

            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                status = int(message.get("status", 200))
                content_type = _get_header(headers, b"content-type").lower()
                existing_enc = _get_header(headers, b"content-encoding").strip()
                has_content_range = _has_header(headers, b"content-range")
                is_json = any(content_type.startswith(p) for p in _COMPRESSIBLE_MEDIA_PREFIXES)

                # Never compress errors, partial content (206), Content-Range, 204/304,
                # non-JSON, or already-encoded responses.
                eligible_response = (
                    status == 200
                    and is_json
                    and not existing_enc
                    and not has_content_range
                )
                if not eligible_response:
                    state = "passthrough"
                    await send(message)
                    return

                # PB1-06: Every eligible representation depends on Accept-Encoding negotiation,
                # even when ultimately sent uncompressed (small, identity, gzip;q=0, over cap).
                headers = _ensure_vary_accept_encoding(headers)
                updated_start = {**message, "headers": headers}

                content_length = _parse_content_length(headers)
                # Bypass buffering completely if client prohibits gzip, Content-Length is malformed,
                # or declared length exceeds max_buffer_bytes (or is strictly below minimum_size).
                if (
                    not gzip_allowed
                    or content_length == -1
                    or (content_length is not None and content_length > self.max_buffer_bytes)
                    or (content_length is not None and content_length < self.minimum_size)
                ):
                    state = "passthrough"
                    await send(updated_start)
                    return

                initial_message = updated_start
                state = "buffering"
                return

            if message["type"] == "http.response.body":
                if state != "buffering" or initial_message is None:
                    await send(message)
                    return

                chunk = message.get("body", b"") or b""
                more_body = bool(message.get("more_body", False))

                # PB1-03: Enforce strict buffer cap; spill immediately to pass-through on overflow.
                if buffered_len + len(chunk) > self.max_buffer_bytes:
                    start_msg = initial_message
                    initial_message = None
                    pending = body_chunks[:]
                    body_chunks.clear()
                    buffered_len = 0
                    state = "passthrough"

                    await send(start_msg)
                    for prev_chunk in pending:
                        if prev_chunk:
                            await send({"type": "http.response.body", "body": prev_chunk, "more_body": True})
                    await send({"type": "http.response.body", "body": chunk, "more_body": more_body})
                    return

                body_chunks.append(chunk)
                buffered_len += len(chunk)

                if more_body:
                    return

                full_body = b"".join(body_chunks)
                body_chunks.clear()
                buffered_len = 0
                start_msg = initial_message
                initial_message = None
                state = "passthrough"

                headers = list(start_msg.get("headers") or [])
                if len(full_body) >= self.minimum_size:
                    compressed = gzip.compress(full_body, compresslevel=self.compresslevel)
                    if len(compressed) < len(full_body):
                        headers = _set_header(headers, b"content-encoding", b"gzip")
                        headers = _set_header(headers, b"content-length", str(len(compressed)).encode("ascii"))
                        await send({**start_msg, "headers": headers})
                        await send({"type": "http.response.body", "body": compressed, "more_body": False})
                        return

                await send(start_msg)
                await send({"type": "http.response.body", "body": full_body, "more_body": False})
                return

            await send(message)

        try:
            await self.app(scope, receive, _send_wrapper)
        finally:
            body_chunks.clear()
            initial_message = None
