# Trulin — Performance Batch 1 Corrective Register (`PB1-01` through `PB1-09`)

**Date:** 2026-12-26  
**Authoritative Audit:** [PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md) (preserved verbatim as historical evidence)  
**Baseline:** `main` at `3718295332f9c1b8c192a724ea02f7ac0cca9ca5` (`STAGED_COUNT=0`; zero migrations; zero new deps; ₹0 spend)  
**Status:** Final targeted corrections (`PB1-F01`–`PB1-F06`) completed (`2026-12-27`) in [PERFORMANCE_BATCH_1_FINAL_TARGETED_CORRECTIONS.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_FINAL_TARGETED_CORRECTIONS.md) — **ready for targeted independent acceptance** (not commit-ready, not production-ready; `TR-014`, `TR-015`, `TR-018`, `TR-019` remain open).

---

## Summary Matrix

| ID | Priority | Finding | Status |
|---|---|---|---|
| `PB1-01` | P1 | Permission-dependent catalog cache lacked auth freshness boundary | **LOCALLY REMEDIATED — PENDING RE-VERIFICATION** |
| `PB1-02` | P1 | `Accept-Encoding` negotiation accepted `gzip;q=0.0` / lacked RFC rules | **LOCALLY REMEDIATED — PENDING RE-VERIFICATION** |
| `PB1-03` | P1 | Unbounded JSON response buffering in gzip middleware | **LOCALLY REMEDIATED — PENDING RE-VERIFICATION** |
| `PB1-04` | P1 | Partial-content (`206` / `Content-Range` / `Range`) eligible for compression | **LOCALLY REMEDIATED — PENDING RE-VERIFICATION** |
| `PB1-05` | P2 | Authenticated compression side-channel review incomplete | **LOCALLY REMEDIATED — PENDING RE-VERIFICATION** |
| `PB1-06` | P2 | `Vary: Accept-Encoding` emitted only when gzip actually applied | **LOCALLY REMEDIATED — PENDING RE-VERIFICATION** |
| `PB1-07` | P2 | `Server-Timing` `total` ambiguously labeled; failed SQL counted as query | **LOCALLY REMEDIATED — PENDING RE-VERIFICATION** |
| `PB1-08` | P2 | Non-reproducible scratch benchmarks (`N=20`, empty audit/conflict rows) | **LOCALLY REMEDIATED — PENDING RE-VERIFICATION** |
| `PB1-09` | P2 | Two unused `defer` imports in `sources.py` | **LOCALLY REMEDIATED — PENDING RE-VERIFICATION** |

---

## Detailed Corrective Entries

### PB1-01 — Permission-dependent catalog cache (P1)
- **Original Evidence:** `frontend/src/utils/batchLoader.js:28-30`, `frontend/src/App.jsx:1599-1627`, `1578`, `2325`. `buildCatalogScopeKey()` omitted token/session version and expiration, allowing cross-request reuse after same-user token replacement or revocation.
- **Root Cause:** Client reused an in-memory catalog response across distinct requests instead of revalidating with `/v1/sources/catalog`.
- **Reproduction:** Authenticate user → load catalog → rotate session token or revoke workspace/org membership → previous cached catalog remained reusable without hitting server.
- **Corrective Design:** See [ADR-0001](file:///b:/Trulin/docs/adr/ADR-0001-auth-sensitive-client-caching.md). Replaced `createScopedCatalogCache()` with `createInFlightDeduper()` (in-flight deduplication only, strictly bound in memory to `(epoch, userId, orgId, workspaceId, token)`, cleared in `.finally()`). Preserved `Cache-Control: private, no-store` server-side and `cache: 'no-store'` client-side. Added `clearProtectedWorkspaceState()` invoked on logout, org change, workspace change, **token change**, and HTTP `401` (plus clearing catalog/sources on catalog `403`/`404`). Guarded independent callers `fetchSources()` and `fetchAuditLogs()` with `AbortController` + `isResponseFresh()`.
- **Changed Files:** `frontend/src/utils/batchLoader.js`, `frontend/src/App.jsx`.
- **Regression Tests:**
  - Frontend: `frontend/src/utils/batchLoader.test.js` (in-flight dedup, zero post-settle caching, same-user token replacement, org/ws switch, rejected request cleanup, `isAuthDeniedStatus`, `isResponseFresh`).
  - Backend (real disposable DB): `test_pb1_01_catalog_revalidates_session_replacement_and_revocations` (positive control `200`, session replacement `401 SESSION_SUPERSEDED`, new session `200`, workspace revocation `404 Workspace not found.`, org deactivation `401`/`403`).
  - Browser: `pb1_browser_verify.mjs` (`workspace_switch_revalidation`, `http_403_catalog_denial`, `same_user_session_replacement`, `logout_during_delayed_request`, `viewer_permission_boundary`).
- **Actual Results:** All unit, backend (`1,619/0/10`), and browser (`12/12`) tests passed.
- **Remaining Limitations:** No push-based instantaneous revocation on an idle already-rendered screen prior to the next request/session-sync event. UI Sign Out button click + mid-flight workspace-switch DOM sentinel tests can be expanded in a dedicated mutation E2E pass. Note: `TR-014`, `TR-015`, and `TR-018` remain open under their own criteria.

### PB1-02 — HTTP compression negotiation (P1)
- **Original Evidence:** `backend/app/core/perf_middleware.py:75-84` exempted any token containing `;q=0.`, accepting `gzip;q=0.0` and ignoring wildcards.
- **Root Cause:** Ad-hoc substring check instead of RFC 9110 §12.5.3 quality parsing.
- **Reproduction:** Send `Accept-Encoding: gzip;q=0.0` to a compressible endpoint → received `Content-Encoding: gzip`.
- **Corrective Design:** See [ADR-0002](file:///b:/Trulin/docs/adr/ADR-0002-bounded-security-aware-compression.md). Implemented `parse_accept_encoding()` folding multiple headers, strict qvalue regex `^(?:0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)$`, case/whitespace normalization, duplicate coding handling (any `q=0` prohibits), explicit `gzip` precedence over `*`, fail-closed malformed qvalues, and documented pass-through (never emits gzip) when both `gzip` and `identity` are prohibited.
- **Changed Files:** `backend/app/core/perf_middleware.py`.
- **Regression Tests:** `test_pb1_02_accept_encoding_negotiation` (28 parametrized cases covering zero, fractional, wildcard, precedence, identity, both-prohibited, duplicates, malformed/out-of-range, multi-header, empty/missing).
- **Actual Results:** 28/28 passed.
- **Remaining Limitations:** Strict HTTP `406 Not Acceptable` on `both_prohibited` is intentionally not synthesized to avoid breaking API clients; edge proxy may enforce strict 406 if desired.

### PB1-03 — Bounded response buffering (P1)
- **Original Evidence:** `backend/app/core/perf_middleware.py:115-177` accumulated all chunks into `body_chunks` unconditionally until `more_body=False`.
- **Root Cause:** Missing maximum buffer cap and upfront `Content-Length` check.
- **Reproduction:** Stream a 2 MiB JSON response with `Accept-Encoding: gzip` → full 2 MiB buffered in memory.
- **Corrective Design:** See [ADR-0002](file:///b:/Trulin/docs/adr/ADR-0002-bounded-security-aware-compression.md). Set `DEFAULT_MAX_BUFFER_BYTES = 262_144` (256 KiB). Bypass buffering upfront on declared `Content-Length > max_buffer_bytes` (or `< minimum_size`, or malformed). For unknown/chunked lengths, spill to zero-buffer pass-through immediately on overflow, flushing prior chunks in order and clearing buffers; clear buffers on `CancelledError`/exception in `finally`.
- **Changed Files:** `backend/app/core/perf_middleware.py`.
- **Regression Tests:** `test_pb1_03_04_06_bounded_buffer_range_vary_and_cancellation` (`declared_over_cap`, `chunked_over_cap`, direct ASGI 2 MiB stream with `64 KiB` cap verifying `tracemalloc` peak `< 512 KiB`, exact byte count, `start_count == 1`, and mid-stream `CancelledError` cleanup).
- **Actual Results:** Passed.
- **Remaining Limitations:** 256 KiB cap favors bounded RAM over compressing unusually large unpaginated responses (which pass through uncompressed).

### PB1-04 — Range and partial-content handling (P1)
- **Original Evidence:** `backend/app/core/perf_middleware.py:143-151` did not exclude `206`, `Content-Range`, or `Range` requests.
- **Root Cause:** Missing partial-content checks in response eligibility gate.
- **Reproduction:** Request/return `206 Partial Content` JSON with `Content-Range` → recompressed with rewritten `Content-Length`.
- **Corrective Design:** Bypass compression and buffering for any request containing `Range`, any status != `200`, or any response containing `Content-Range`, alongside existing exclusions (`HEAD`, `204`, `304`, MCP, SSE, streaming, file/export/download/extracted-PDF, pre-encoded).
- **Changed Files:** `backend/app/core/perf_middleware.py`.
- **Regression Tests:** `test_pb1_03_04_06_bounded_buffer_range_vary_and_cancellation` (`Range` header bypass, `206` + `Content-Range` byte-exact check, pre-encoded gzip, error JSON).
- **Actual Results:** Passed.
- **Remaining Limitations:** None identified within Batch 1 scope.

### PB1-05 — Authenticated compression security (P2)
- **Original Evidence:** Middleware compressed all JSON globally without side-channel / BREACH assessment.
- **Root Cause:** Denylist approach instead of reviewed allowlist.
- **Reproduction:** Global middleware compressed `/v1/auth/*`, `/v1/audit/logs` (containing `audit_token` + user prompt), and reflected error bodies.
- **Corrective Design:** See [ADR-0002](file:///b:/Trulin/docs/adr/ADR-0002-bounded-security-aware-compression.md). Converted to explicit `GET`-only `200 OK` allowlist (`_ELIGIBLE_GET_PATTERNS`): `/v1/sources/catalog` (only when `search` is absent/empty), `/v1/sources` (masked credentials), `/v1/documents`, `/v1/documents/{uuid}/artifacts`, `/v1/claims`, `/v1/folders`, `/v1/conflicts/pending`, `/v1/lineage/graph`. Explicitly excludes `/v1/auth/*`, `/v1/mcp/*`, `/v1/audit/*`, `/v1/webhooks/*`, `/v1/merkle/*`, `/v1/chat/*`, `/v1/users/*`, `/v1/organizations/*`, mutations, and `>= 400` errors.
- **Changed Files:** `backend/app/core/perf_middleware.py`.
- **Regression Tests:** `test_pb1_05_route_allowlist_policy`, live catalog `?search=github` test, browser `proxy_headers_and_side_channel_exclusions` (verified `/v1/audit/logs` and `/v1/sources/catalog?search=github` return `content-encoding: none`).
- **Actual Results:** Passed.
- **Remaining Limitations:** New routes remain uncompressed until reviewed; tenant text remains present in eligible read-only lists (no paired secrets/CSRF tokens/reflected query input).

### PB1-06 — `Vary` header correctness (P2)
- **Original Evidence:** `Vary: Accept-Encoding` was added only when gzip was emitted.
- **Root Cause:** Header mutation lived inside the compressed branch only.
- **Reproduction:** Fetch `< 1024 B` eligible JSON or send `Accept-Encoding: gzip;q=0.0` → missing `Vary: Accept-Encoding`.
- **Corrective Design:** Call `_ensure_vary_accept_encoding()` on every eligible `200` JSON response (compressed or uncompressed), preserving existing `Vary` values (including `*`) without duplicates and leaving `Cache-Control` untouched.
- **Changed Files:** `backend/app/core/perf_middleware.py`.
- **Regression Tests:** `test_pb1_03_04_06_bounded_buffer_range_vary_and_cancellation` (`small`, `q=0.0`, `vary_existing`, `vary_dup`, `vary_star`, `declared_over_cap`, `chunked_over_cap`), plus live browser & benchmark verification showing `Vary: Accept-Encoding, Origin` on all 8 eligible endpoints.
- **Actual Results:** Passed.
- **Remaining Limitations:** None identified.

### PB1-07 — Timing instrumentation correctness (P2)
- **Original Evidence:** `backend/app/main.py:129-130`, `backend/app/core/perf_middleware.py:37-68`. `total` ambiguously suggested full stream time; `handle_error` incremented `queries` and `db_ms`.
- **Root Cause:** Metric naming did not reflect response-start boundary; error handler conflated failed SQL with completed queries; no inactive guard against copied `ContextVar` mutation.
- **Corrective Design:** See [ADR-0003](file:///b:/Trulin/docs/adr/ADR-0003-timing-semantics-and-benchmarking.md). Renamed header to `Server-Timing: db_hdr;dur=XX.XX, resp_start;dur=YY.YY` (constant shape, privacy-safe). Separated `db_errors`/`db_err_ms` into internal access logs only. Added `active: bool` guard set `False` before `db_metrics_var.reset()` in `finally`. Access log records explicit `timing_boundary: "response_start"`, `resp_start_ms`, `db_hdr_ms`, `db_queries_hdr`, and `db_errors_hdr`.
- **Changed Files:** `backend/app/core/perf_middleware.py`, `backend/app/main.py`.
- **Regression Tests:** `test_pb1_07_timing_isolation_errors_background_and_streaming` (idempotency, concurrent `asyncio.gather` isolation, failed SQL separation, copied `ContextVar` inactive guard, streaming `resp_start < 200ms` vs full stream `>= 240ms`).
- **Actual Results:** Passed.
- **Remaining Limitations:** Full post-header streaming body completion duration is not emitted in `Server-Timing` (headers precede body).

### PB1-08 — Reproducible performance verification (P2)
- **Original Evidence:** Initial `N=20` scratch artifacts were absent from `verify-artifacts/`; conflict/audit endpoints returned empty payloads; p95 spikes appeared on `/v1/auth/me`, `/v1/health`, `/v1/audit/logs`, `/v1/documents`, and `/v1/sources/catalog`.
- **Root Cause:** Small sample size (`N=20`), unpopulated filter conditions, non-alternating runs, and scratch-only artifact location.
- **Corrective Design:** See [ADR-0003](file:///b:/Trulin/docs/adr/ADR-0003-timing-semantics-and-benchmarking.md). Built isolated `git archive HEAD` baseline snapshot, ran alternating `baseline_1 → optimized_1 → baseline_2 → optimized_2` subprocess blocks (`N = 100` measured requests/endpoint/variant, warmup `5`/block) inside disposable Docker PG with `60` `DecisionEvaluation` rows and `15` `HUMAN_REVIEW_REQUIRED` conflicts. Preserved script, metadata, `pip_freeze.txt`, raw `samples_ms` JSONs, and `summary.json` under `verify-artifacts/pb1-corrective-20261226/benchmarks/` (raw token deleted immediately).
- **Actual Results:** `PB1_BENCHMARK_EXIT=0`, `0` errors across `2,600` requests. CPU user `-4.1%` (`40.876s → 39.217s`), sys `-6.0%`, peak RSS `-752 KB`. Prior `/v1/auth/me` p95 spike reversed (`43.08 → 34.99 ms`); `/v1/health` differed by `+1.41 ms` (`18.92 → 20.33 ms`).
- **Remaining Limitations:** Harness runs in `APP_ENV=test` (`NullPool`) via `ASGITransport`, so absolute latencies include per-request connection setup; `/v1/sources/catalog` (`+3.33 ms` p50) and `/v1/documents` (`+2.57 ms` p50) reflect real gzip CPU cost offset by `-83.6%` to `-85.2%` wire savings.

### PB1-09 — Code hygiene (P2)
- **Original Evidence:** Two unused `defer` imports in `get_source_blast_radius` and `delete_or_decommission_source` in `backend/app/api/v1/sources.py`.
- **Root Cause:** Over-broad import edits in initial Batch 1.
- **Corrective Design:** Removed both unused `defer` imports while preserving `defer` in `get_source_artifacts` (verified via `git diff` + live HTTP test hitting `GET /v1/sources/{id}/artifacts`).
- **Changed Files:** `backend/app/api/v1/sources.py`.
- **Actual Results:** Verified (`200 OK` in `test_deferred_embedding_equivalence_and_mixed_provenance_isolation` and `py_compile` exit `0`).
