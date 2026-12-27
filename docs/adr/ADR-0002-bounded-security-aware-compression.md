# ADR-0002: Bounded and Security-Aware HTTP Compression

- **Status:** Accepted (Batch 1 Corrective Implementation — pending independent re-verification)
- **Date:** 2026-12-26
- **Related Findings:** `PB1-02`, `PB1-03`, `PB1-04`, `PB1-05`, `PB1-06`, `TR-019`

## Context

The initial `SelectiveGZipMiddleware` compressed all non-streaming JSON responses globally, buffered full response bodies without a memory cap, mis-parsed `gzip;q=0.0`, failed to exclude `206`/`Content-Range`/`Range` partial-content responses, and emitted `Vary: Accept-Encoding` only when gzip was applied.

## Decision

### 1. Explicit Allowlist (Side-Channel / BREACH Defense — `PB1-05`)
Switch from global JSON compression to an explicit allowlist of reviewed read-only `GET` JSON routes returning `200 OK`:

- **Eligible:** `/v1/sources/catalog` (only when `search` query parameter is absent/empty), `/v1/sources` (credentials masked via `_mask_source_response()`), `/v1/documents`, `/v1/documents/{uuid}/artifacts`, `/v1/claims` (`ClaimResponse`, no secrets/embeddings), `/v1/folders`, `/v1/conflicts/pending`, `/v1/lineage/graph`.
- **Excluded (never compressed):** `/v1/auth/*` (JWTs, refresh tokens, SSO state, RBAC matrix), `/v1/mcp/*` (agent tokens, permits, SSE), `/v1/webhooks/*` (secrets/signatures), `/v1/audit/*` (`audit_token` + user-supplied prompts/search), `/v1/merkle/*` (`audit_token` proofs), `/v1/chat/*` (SSE + prompt/response reflection), `/v1/users/*`, `/v1/organizations/*`, `/v1/sources/{id}/*` (rotate/test/discover/preview), all non-`GET` methods, all `>= 400` error bodies (which may reflect request input), and all streaming/SSE/file/download/export/extracted-PDF endpoints.

*Residual risk:* Authenticated eligible lists still contain tenant text alongside non-secret identifiers; disabling compression on credential/token/reflection routes eliminates known BREACH/CRIME pairing vectors. New routes default to **uncompressed** until explicitly reviewed and added.

### 2. Strict RFC 9110 §12.5.3 `Accept-Encoding` Negotiation (`PB1-02`)
- Fold multiple `Accept-Encoding` header lines.
- Match codings case-insensitively with whitespace trimming.
- Validate qvalues strictly against `^(?:0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)$`.
- Any explicit `gzip;q=0` (including `q=0.0`, `q=0.00`, `q=0.000`) prohibits gzip and overrides wildcard `*`.
- Malformed `gzip` qvalues fail closed (`gzip_allowed=False`).
- Missing/empty `Accept-Encoding` yields `gzip_allowed=False`.
- **Both `gzip` and `identity` prohibited (explicit compatibility override):** RFC 9110 §12.5.3 notes that a server may disregard client preferences rather than fail with `406 Not Acceptable`. When both `gzip` and `identity` are prohibited (e.g., `gzip;q=0, identity;q=0` or `*;q=0`), this middleware **never emits gzip** and intentionally applies a compatibility override returning the unencoded `200` representation with `Vary: Accept-Encoding`. This is **not** strict honoring of an `identity;q=0` exclusion; strict `406` rejection may be enforced at an API gateway if required.

### 3. Bounded Per-Request Staging Buffer (`PB1-03`, `PB1-R05`)
- `DEFAULT_MAX_BUFFER_BYTES = 262_144` (**256 KiB**).
- **Important distinction:** `256 KiB` bounds bytes accumulated in `body_chunks` (middleware staging) **only** — it is **not** a total peak-memory guarantee. Compressing a staged body temporarily allocates a joined copy (`b"".join(body_chunks)`) and the gzip output buffer alongside any app-owned response objects while chunks are still live before clearing. See `benchmarks/performance/batch1/memory_profile.py` for measured concurrency (`1, 5, 10, 20`) allocations distinguishing app payload, staging cap, `tracemalloc` peak delta, and process RSS delta.
- **Justification:** Covers 100% of benchmarked eligible JSON responses (largest: `/v1/claims?limit=50` at ~129 KiB, `/v1/conflicts/pending` at ~86 KiB, `/v1/sources/catalog` at ~68 KiB) while preventing unbounded chunk accumulation.
- Declared `Content-Length > max_buffer_bytes` (or `< minimum_size`, or malformed) bypasses buffering completely with zero body accumulation.
- Chunked/unknown-length responses exceeding `max_buffer_bytes` immediately spill to zero-buffer pass-through in exact chunk order, clear internal buffers, and never emit duplicate `http.response.start`.
- Exceptions and `asyncio.CancelledError` clear buffers in `finally`.

### 4. Partial Content & `Vary` (`PB1-04`, `PB1-06`)
- Bypass compression and buffering for any request with `Range` or any response with status `206` or `Content-Range` (or `204`, `304`, existing `Content-Encoding`, or non-JSON content type).
- Emit `Vary: Accept-Encoding` on **every** eligible `200` JSON representation regardless of whether gzip is applied (small `<1024 B`, non-beneficial, `identity`, `gzip;q=0`, missing header, or over-cap fallback), preserving existing `Vary` tokens (including `*`) without duplicates and never altering `Cache-Control`.

## Consequences

- Eliminates unbounded memory growth and partial-content corruption.
- Prevents secret-reflection compression pairings by failing closed (allowlist only).
- Keeps all verified Batch 1 wire-size wins on large read-only lists (`-85%` to `-96%`).
