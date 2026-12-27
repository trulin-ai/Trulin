# Trulin — Batch 1 Performance Optimizations & Corrective Verification

**Updated:** `2026-12-27`  
**Prior Independent Reviews:** [PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md), [PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md), & [PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md) (all preserved verbatim)  
**Latest Status:** **READY FOR TARGETED INDEPENDENT ACCEPTANCE** ([PERFORMANCE_BATCH_1_FINAL_TARGETED_CORRECTIONS.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_FINAL_TARGETED_CORRECTIONS.md); `PB1-F01`–`PB1-F06` closed locally; durable Chrome E2E `5/5`, pooled `A/B/C` `0` errors / `13/13` strict equivalence, canonical backend `1,619/0/10`).  
**Base Commit:** `main` at `3718295332f9c1b8c192a724ea02f7ac0cca9ca5` (`STAGED_COUNT=0`; zero migrations; zero new deps; ₹0 spend)

---

## 1. Corrective Summary (`PB1-01` through `PB1-09`)

Full evidence and root causes live in [PERFORMANCE_BATCH_1_CORRECTIVE_REGISTER.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_CORRECTIVE_REGISTER.md) and ADRs ([ADR-0001](file:///b:/Trulin/docs/adr/ADR-0001-auth-sensitive-client-caching.md), [ADR-0002](file:///b:/Trulin/docs/adr/ADR-0002-bounded-security-aware-compression.md), [ADR-0003](file:///b:/Trulin/docs/adr/ADR-0003-timing-semantics-and-benchmarking.md)).

- **`PB1-01` (P1):** Removed cross-request catalog caching; replaced with in-flight-only `createInFlightDeduper()` bound to `(epoch, userId, orgId, workspaceId, token)`. Preserved `Cache-Control: private, no-store`. Added state clearing on logout, org switch, workspace switch, token replacement, `401`, and catalog `403`/`404`; guarded `fetchSources()` and `fetchAuditLogs()`.
- **`PB1-02` (P1):** Implemented strict RFC 9110 §12.5.3 `parse_accept_encoding()` (zero/fractional/wildcard/duplicate/malformed/multi-header). Never emits gzip when prohibited.
- **`PB1-03` (P1):** Enforced `256 KiB` bounded compression buffer with upfront `Content-Length` bypass, streaming spill to pass-through on overflow, and `CancelledError` cleanup.
- **`PB1-04` (P1):** Bypassed compression/buffering for `Range` requests, `206`, `Content-Range`, and existing streaming/MCP/download/export exclusions.
- **`PB1-05` (P2):** Replaced global JSON compression with an explicit reviewed `GET`-only `200 OK` allowlist (excludes `/v1/auth/*`, `/v1/mcp/*`, `/v1/audit/*`, `/v1/webhooks/*`, `/v1/merkle/*`, `/v1/chat/*`, `/v1/users/*`, `/v1/organizations/*`, reflected `?search=` on catalog, mutations, and `>= 400` errors).
- **`PB1-06` (P2):** Emitted `Vary: Accept-Encoding` on every eligible `200` JSON response (compressed or uncompressed), preserving existing `Vary` tokens (including `*`) without duplicates.
- **`PB1-07` (P2):** Renamed header to `Server-Timing: db_hdr;dur=XX.XX, resp_start;dur=YY.YY`, separated `db_errors`/`db_err_ms` from completed queries (internal access log only), and guarded `ContextVar` against copied-context mutation via `active=False`.
- **`PB1-08` (P2):** Executed alternating `baseline_1 → optimized_1 → baseline_2 → optimized_2` benchmark (`N=100`/endpoint/variant) against isolated `git archive HEAD` baseline and populated conflict/audit records; all raw artifacts preserved under `verify-artifacts/pb1-corrective-20261226/benchmarks/`.
- **`PB1-09` (P2):** Removed the 2 unused `defer` imports in `backend/app/api/v1/sources.py` while keeping `defer` in `get_source_artifacts()`.

---

## 2. Alternating Reproducible Benchmark (`N = 100`/Variant, Populated Dataset)

**Artifact:** `verify-artifacts/pb1-corrective-20261226/benchmarks/summary.json`  
**Variants:** `baseline` (`A7AB52807B89`, `HEAD` archive) vs `optimized` (`AD8DF5AE3452`, corrective working tree)  
**Environment:** Python `3.11.18`, `NullPool`, disposable PG `trulin_test_fresh_2612262220`, seed `20261226` (`200` claims, `1,011,600 B` JSONB embeddings, `15` `HUMAN_REVIEW_REQUIRED` conflicts, `60` `DecisionEvaluation` rows).  
**Totals (`1,300` reqs/variant):** CPU user `40.876s → 39.217s` (**-4.1%**), CPU sys `5.018s → 4.717s` (**-6.0%**), peak RSS `147,676 KB → 146,924 KB` (**-752 KB**), HTTP errors: `0`.

| Endpoint | p50 Base → Opt (ms) | p95 Base → Opt (ms) | p99 Base → Opt (ms) | Raw (B) | Wire Base → Opt (B) | Δ Wire | Enc / Vary |
|---|---:|---:|---:|---:|---:|---:|---|
| `/v1/health` | 14.42 → 14.60 | 18.92 → 20.33 | 27.19 → 27.76 | 81 | 81 → 81 | 0.0% | `none` / `Origin` |
| `/v1/auth/me` | 31.91 → 31.24 | 43.08 → **34.99** | 51.01 → **35.90** | 374 | 374 → 374 | 0.0% | `none` / `Origin` |
| `/v1/documents?limit=50` | 50.77 → 53.34 | 62.92 → 69.22 | 76.39 → 87.40 | 24,643 | 24,643 → **4,043** | **-83.6%** | `gzip` / `Accept-Encoding, Origin` |
| `/v1/claims?limit=50` | 101.79 → **88.10** | 144.26 → **114.34** | 209.28 → 201.19 | 129,412 | 129,412 → **11,603** | **-91.0%** | `gzip` / `Accept-Encoding, Origin` |
| `/v1/claims/lifecycle-summary` | 57.47 → 51.71 | 66.03 → 55.88 | 72.15 → 67.83 | 221 | 221 → 221 | 0.0% | `none` / `Origin` |
| `/v1/folders?tree=false` | 48.59 → 46.17 | 60.71 → 63.66 | 69.24 → 75.33 | 4,435 | 4,435 → **598** | **-86.5%** | `gzip` / `Accept-Encoding, Origin` |
| `/v1/folders?tree=true` *(dropped from UI)* | 48.37 → 47.08 | 56.63 → 58.57 | 60.62 → 76.54 | 3,192 | 3,192 → **546** | **-82.9%** | `gzip` / `Accept-Encoding, Origin` |
| `/v1/sources?limit=50` | 46.97 → 44.36 | 68.42 → 67.67 | 82.09 → 82.49 | 5,363 | 5,363 → **667** | **-87.6%** | `gzip` / `Accept-Encoding, Origin` |
| `/v1/sources/catalog` | 42.92 → 46.25 | 46.46 → 64.06 | 49.13 → 69.85 | 67,711 | 67,711 → **9,998** | **-85.2%** | `gzip` / `Accept-Encoding, Origin` |
| `/v1/conflicts/pending` *(15 rows)* | 94.45 → 94.51 | 137.71 → 129.57 | 213.66 → 221.77 | 86,076 | 86,076 → **8,632** | **-90.0%** | `gzip` / `Accept-Encoding, Origin` |
| `/v1/audit/logs?limit=100` *(60 rows, excl.)* | 173.44 → 171.95 | 210.27 → 232.23 | 261.83 → 289.24 | 37,711 | 37,711 → 37,711 | 0.0% | `none` / `Origin` |
| `/v1/audit/summary` | 109.72 → 105.68 | 127.20 → 140.71 | 234.37 → 189.68 | 443 | 443 → 443 | 0.0% | `none` / `Origin` |
| `/v1/documents/{id}/artifacts` | 95.05 → 94.08 | 127.82 → 123.37 | 164.92 → 148.78 | 12,654 | 12,654 → **1,434** | **-88.7%** | `gzip` / `Accept-Encoding, Origin` |

---

## 3. Verification Evidence

- **Canonical Backend Suite (`verify-artifacts/pb1-corrective-20261226/backend-verify2`, `trulin_test_fresh_2612262212`):**
  - `MIGRATIONS_EXIT=0` (`i6d2e3f4a5b7 (head)`, `No new upgrade operations detected.`).
  - `EXEC_SOURCE_SHA256=B6478CBF65D33D400E61650FF42BF9B882822ED9C64944CCB488DF3CD0C4E56C` (`412` files).
  - `SOURCE_CONTENT_SHA256=3219252E44C9EB51D38517388D30827061D8254475D327F90EDEB919735153D5` (`1,432` files).
  - `TEST_INVENTORY_SHA256=F66D1F5116DE4FF71FCEE6B3B8648675D5F81D0E0A1F548EE9000312B59FB705` (`1,629` nodes).
  - **`1,619 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests passed in 161.80s`** (`PYTEST_EXIT=0`, `VERIFY_BACKEND_EXIT=0`).
  - *(Prior run `backend-verify` finished `1,618/1/10`, catching workspace revocation returning `404 Workspace not found.` instead of `403`, which updated both the test and `App.jsx` 404 catalog-clearing.)*
- **Frontend:** `npm.cmd test` **`19/19 passed`**, `node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js` **`7/7 passed`**, `npm.cmd run build` **`1,908 modules, built in 19.00s`** (`index-1S9Iotb6.js` `429.65 kB` / `95.91 kB` gzip; `pdf-vendor` `500.16 kB` / `149.80 kB` gzip).
- **Authenticated Local Chrome E2E (`verify-artifacts/pb1-corrective-20261226/browser/browser-report.json`):** **`12/12` scenario groups passed** (`PB1_BROWSER_EXIT=0`, `page_errors=0`, `http_5xx=0`, `folders_requests_on_open=1`, `workspace_switch_revalidation: 1 → 2`, `mcp_requests=4` with `0` gzipped, `cross_tenant_isolation_browser=404`, `same_user_session_replacement: 401 SESSION_SUPERSEDED / 200`, `viewer_permission_boundary: 200/403`, `audit/logs` & `catalog?search=` uncompressed). All 5 console errors strictly match the intentional negative probes (`1×404`, `1×403`, `3×401`).
- **Cleanup:** Zero lingering containers, volumes, networks, or images matching `trulin-verify-pb1*` or `trulin-e2e-pb1*`; `dataset_meta.token` deleted (`False`).
- **Open Security Items:** `TR-014`, `TR-015`, `TR-018`, `TR-019` remain open under their own criteria. Production readiness: **NOT READY**.
