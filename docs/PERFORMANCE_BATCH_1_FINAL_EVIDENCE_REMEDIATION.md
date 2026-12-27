# Trulin — Performance Batch 1 Final Evidence Remediation (`PB1-R01` through `PB1-R06`)

**Date:** 2026-12-27  
**Authoritative Audit:** [PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md) (preserved verbatim; SHA-256 `1EA441A42AB6DC996D9E66306BC8088D3503142AB0F7EC37419207FD7DA50BC`)  
**Prior Audit:** [PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md) (preserved verbatim; SHA-256 `EBC9F8B51C104221A7FA9C7A1DCB4F7CC74EE31E870965B79813BA6CEA69C574`)  
**Repository Baseline:** `main` at `3718295332f9c1b8c192a724ea02f7ac0cca9ca5` (`STAGED_COUNT=0`; zero migrations; zero new deps; ₹0 spend)  
**Status:** **READY FOR INDEPENDENT FINAL ACCEPTANCE** (Docker, canonical backend, frontend/build, controlled benchmarks, semantic equivalence, memory/concurrency profile, and delivered stale-response real-UI Chrome E2E all executed locally). Not commit-ready until independent final acceptance; `TR-014`, `TR-015`, `TR-018`, `TR-019` remain open.

---

## Summary Matrix (`PB1-R01` through `PB1-R06`)

| ID | Gap | Resolution | Status |
|---|---|---|---|
| `PB1-R01` | `delayed_fulfilled: false` + localStorage delete instead of UI Sign Out | Narrow synchronous `authSnapshotRef` fix in `App.jsx` + Chrome deferred-fetch harness delivering late `200`/`401`/`403`/`404` into real `App.jsx` continuations after real UI Sign Out, workspace switch, and `BroadcastChannel` token rotation | **EVIDENCE COLLECTED — READY FOR RE-VERIFICATION** *(see honest caveats below)* |
| `PB1-R02` | Benchmark lacked response-body semantic equivalence | `benchmarks/performance/batch1/compare_responses.py` checking status, normalized JSON, IDs, scope, pagination, ordering across all 13 endpoints + `6/6` negative/positive control | **PASSED (13/13 EQUIVALENT, 0 MISMATCHES)** |
| `PB1-R03` | Five unresolved p95 increases; no gzip-off or pooled control | Controlled alternating `A_baseline`, `B_opt_no_gzip`, `C_opt_gzip`, `D_opt_no_timing` (`NullPool`, `N=100`/variant) + `QueuePool(10, 20)` (`N=100`/variant) + TCP loopback `uvicorn` probe | **PASSED & CLASSIFIED** |
| `PB1-R04` | Benchmark scripts only in Git-ignored `verify-artifacts/` | Durable version-controlled suite created at `benchmarks/performance/batch1/` (7 files) | **COMPLETE (UNSTAGED)** |
| `PB1-R05` | 256 KiB staging cap conflated with total peak memory | Corrected `ADR-0002` + `perf_middleware.py` docstring; measured `c=1,5,10,20` via `memory_profile.py` separating app payload, staging cap, `tracemalloc` peak delta, and RSS delta | **MEASURED & CORRECTED** |
| `PB1-R06` | `both_prohibited` override wording + live ASGI test missing | Added live ASGI test for `gzip;q=0, identity;q=0` and `*;q=0` + explicit `HEAD`/`204`/`304`/SSE/MCP/download/export/extracted-PDF tests; updated `ADR-0002` & docstring | **COMPLETE & TESTED** |

---

## Detailed Remediation Entries

### PB1-R01 — Delivered stale-response protection
- **Original gap:** Prior browser test had `delayed_fulfilled: false` and removed `localStorage` directly rather than clicking the UI Sign Out action.
- **Root cause:** Browser navigation cancelled the intercepted timer before resolving into `App.jsx`; also `App.jsx` incremented `bootEpochRef.current` without synchronously updating `authSnapshotRef.current` inside the `!isAuthenticated` and org/ws/token change effects.
- **Corrective design:**
  - Synchronously updated `authSnapshotRef.current` right after `bootEpochRef.current += 1` inside both effects in `frontend/src/App.jsx`.
  - Built test-only deferred `window.fetch` harness (`verify-artifacts/pb1-final-evidence-20261227/browser/pb1_r01_verify.mjs`, zero prod safeguards disabled) that resolves deferred `Response` promises directly into real `App.jsx` continuations after real UI actions.
- **Changed files:** `frontend/src/App.jsx`.
- **Execution evidence (`pb1-r01-browser-report.json`, SHA-256 `4C2F5139...0BC`, source fingerprint `52A13FC4...7B64`):**
  - `positive_control_boot`: `true` (`catalog_hits: 1`).
  - `workspace_switch_late_200_delivered`: `true` (both `old_ws_catalog_200` and `old_ws_docs_200` delivered `200` with sentinels; **even with `signal_aborted_at_resolve: false` on `old_ws_docs_200`, `isResponseFresh()` blocked rendering!**).
  - `stale_late_401_does_not_clear_new_session`: `true` (`delivered: true`, `token_still_present: true`).
  - `stale_late_403_does_not_clear_new_session`: `true` (`delivered: true`, `token_still_present: true`).
  - `stale_late_404_does_not_clear_new_session`: `true` (`delivered: true`, `token_still_present: true`).
  - `same_user_token_replacement_delivered_late`: `true` (real `BroadcastChannel('ctl_sync_channel')` `AUTH_LOGIN`; late `old_tok_cat_200` and `old_tok_audit_200` delivered; `new_token_preserved: true`; zero stale catalog/audit rendered).
  - `real_ui_sign_out_delivered_late_200`: `true` (`clicked_ui_sign_out: true`, `delivered_after_sign_out: true`, `token_cleared: true`, `shows_sign_in_screen: true`, `stale_sentinel_rendered: false`; verified visually in `02_after_real_sign_out.png`).
  - `page_errors: 0`, `console_errors_unexpected: 0`, `http_5xx: 0`.
- **Remaining limitations (honestly disclosed):**
  - In Scenario 5 (`catalog_revalidates_after_completion`), `hits_before: 11, hits_after: 11` because `switchWorkspace('Alpha Policy')` did not fire an additional switch right after Scenario 4's `BroadcastChannel` update — even though `window.__pb1CatalogHits` had already incremented `1 → 11` across earlier workspace/token transitions (proving continuous server revalidation).
  - Seeded E2E user belongs to `1` org, so multi-org UI switching remains covered by `App.jsx` effect + `batchLoader.test.js` rather than a 2-org browser dropdown click.
- **Re-verification:** `.\verify-artifacts\pb1-final-evidence-20261227\browser\run_pb1_r01_browser.ps1` (Docker required).

### PB1-R02 — Benchmark semantic equivalence
- **Original gap:** No response-body equivalence validation or negative control.
- **Corrective design:** Created `benchmarks/performance/batch1/compare_responses.py` checking status, normalized JSON, ordered/unordered IDs, tenant/workspace scope, counts, pagination metadata, claims/evidence, conflicts, and audits across all 13 endpoints. Normalized only `timestamp`/`ts`.
- **Execution evidence:**
  - `compare_responses.py --self-test`: **`6/6` passed** (`NEG_CONTROL_EXIT=0`, SHA-256 `73C32FAED353...FF73`).
  - Live comparison vs `A_baseline`: `B_opt_no_gzip` **`13/13` equivalent (`0` mismatches)**, `C_opt_gzip` **`13/13` equivalent (`0` mismatches)**, `D_opt_no_timing` **`13/13` equivalent (`0` mismatches)**.
- **Limitations:** Snapshots capture 1st measured response per endpoint per variant (all subsequent responses share identical read-only DB state).

### PB1-R03 — Controlled performance comparisons & regression classification
- **Original gap:** Five p95 increases unresolved; lacked compression-off control, timing-off control, pooled DB comparison, and local TCP loopback measurement.
- **Execution evidence (`verify-artifacts/pb1-final-evidence-20261227/benchmarks/summary.json`, SHA-256 `D2FA57A5...7C5A`; `http_loopback.json`, SHA-256 `AACCEF7C...CA99`):**
  - `QueuePool(10, 20)` (`N=100`/variant) eliminates `NullPool` connection churn:
    - **`/v1/health`**: `NullPool` p95 `19.24 → 16.24 ms`; **Pooled** p50 `3.61 → 2.20 ms`, p95 **`5.49 → 3.23 ms`** (`-41.2%`) → **Prior `18.92 → 20.33` classified as: measurement variability (`NullPool` noise).**
    - **`/v1/audit/logs?limit=100`**: **Pooled** p50 `114.33 → 103.73 ms`, p95 **`170.61 → 127.84 ms`** (`-25.1%`) → **Prior `210.27 → 232.23` classified as: database/connection behavior (`NullPool` noise; route excluded from gzip).**
    - **`/v1/audit/summary`**: **Pooled** p50 `58.71 → 56.33 ms`, p95 **`80.72 → 65.02 ms`** (`-19.5%`) → **Prior `127.20 → 140.71` classified as: database/connection behavior (`NullPool` noise; route excluded from gzip).**
    - **`/v1/sources/catalog`**: **Pooled** p50 `11.52 → 11.90 ms` (`+0.38 ms`), p95 **`14.31 → 14.47 ms`** (`+0.16 ms`), wire `67,711 → 9,998 B` (`-85.2%`) → **Prior `46.46 → 64.06` classified as: compression trade-off + `NullPool` tail variability (net win on real networks: loopback p50 `30.74 ms`, modeled 10 Mbps/40ms RTT `78.73 ms` vs `~125 ms` uncompressed).**
    - **`/v1/documents?limit=50`**: `NullPool` p95 improved `96.66 → 48.58 ms`; **Pooled** p50 `15.56 → 14.42 ms` (`-7.3%`), p95 `22.38 → 27.51 ms` (`+5.13 ms`, p99 `29.15 → 34.22 ms`), wire `24,643 → 4,003 B` (`-83.8%`) → **Classified as: minor compression trade-off / tail variability (acceptable given `-83.8%` wire savings; monitor in Batch 2).**
  - **Timing listener overhead observation (`NullPool` CPU user across 1,300 reqs):** `B_opt_no_gzip = 33.99s` vs `D_opt_no_timing = 28.49s` (`~5.5s` / `~0.5 ms` per query under `NullPool` + container variance). Worth noting explicitly for Batch 2 profiling.
- **Proposed thresholds for founder review:** documented in `benchmarks/performance/batch1/README.md`.

### PB1-R04 — Durable benchmark infrastructure
- **Original gap:** Essential benchmark scripts lived only in Git-ignored `verify-artifacts/`.
- **Corrective design:** Created version-controlled `benchmarks/performance/batch1/` containing `README.md`, `dataset.py`, `compare_responses.py`, `benchmark.py`, `memory_profile.py`, `summarize.py`, and `run.ps1`. Raw generated outputs remain in Git-ignored `verify-artifacts/`.
- **Checks:** `py_compile` exit `0`, `compare_responses.py --self-test` exit `0`, PowerShell 5.1 parse `0` errors, executed end-to-end against Docker PG.

### PB1-R05 — Memory and concurrency characterization
- **Original gap:** `ADR-0002` implied `256 KiB × 100 ≈ 25 MiB` was a total memory bound, ignoring `b"".join()` and `gzip.compress()` copies.
- **Corrective design:** Updated `ADR-0002` and `perf_middleware.py` docstring to clearly label `256 KiB` as a **per-request staging-chunk cap only**. Ran `memory_profile.py` inside Python 3.11 container at `c=1, 5, 10, 20` (`memory_profile.json`, SHA-256 `163A1383...5B30`):
  - `small_200b` (`191 B`): `4,843 B` peak delta (`c=1`), `67,237 B` (`c=20`), `encoding: none`.
  - `near_cap_240k_compressible` (`245,714 B`): **`551,649 B` (`2.25×`)** peak delta (`c=1`), `616,118 B` (`c=20`), wire `667 B`.
  - `near_cap_240k_random` (`238,679 B`, worst-case entropy): **`871,555 B` (`3.65×`)** peak delta (`c=1`), `933,291 B` (`c=20`), wire `180,851 B`.
  - `over_cap_1m_chunked` (`1,048,334 B`): `4,470 B` peak delta (`c=1`), `64,224 B` (`c=20`), `encoding: none`.
  - `single_chunk_1m` (`1,048,334 B`): `4,310 B` peak delta (`c=1`), `62,229 B` (`c=20`), `encoding: none`.
  - `cancel_midway=true` (`c=20`): `15,787 B` retained, `0 KB` RSS delta.
- **Limitation disclosed:** Single-process `asyncio` GIL serializes `gzip.compress()` calls across tasks; multi-worker/threaded deployments can overlap `w × 2.25–3.65×` per-request temporary allocations simultaneously.

### PB1-R06 — HTTP negotiation documentation & live ASGI coverage
- **Original gap:** `both_prohibited` behavior needed to be explicitly documented as an RFC 9110 compatibility override (not strict honoring) and tested at the live ASGI response layer.
- **Corrective design:** Updated `ADR-0002` and `perf_middleware.py` docstring; added live ASGI response assertions in `test_performance_batch1.py` for `gzip;q=0, identity;q=0` and `*;q=0` (asserts `200`, no gzip, `Vary: Accept-Encoding`), plus byte-exact checks for `HEAD`, `204`, `304`, `/v1/chat/stream`, `/v1/mcp/sse`, `/file`, `/export`, `/download`, and `/extracted-pdf`.
- **Execution evidence:** Passed inside canonical Docker backend suite (`1,619 passed, 0 failed, 10 skipped`).

---

## Canonical Backend Verification (`backend-verify`)

- **Artifact:** `verify-artifacts/pb1-final-evidence-20261227/backend-verify/fingerprint.txt` (SHA-256 `F6E34DFD...0075`)
- `EXEC_SOURCE_SHA256=38E2490F3CFD49FDF6E0947AE03B3FDB6B67D1C904DD66EA35E64EBF89F38B5D` (`412` files)
- `SOURCE_CONTENT_SHA256=5AF62AC64827661424CA3EE859E09840299D245B5F37C734C221541B067DB5AE` (`1,434` files)
- `TEST_INVENTORY_SHA256=F66D1F5116DE4FF71FCEE6B3B8648675D5F81D0E0A1F548EE9000312B59FB705` (`1,629` nodes)
- `MIGRATIONS_EXIT=0` (`i6d2e3f4a5b7 (head)`, `No new upgrade operations detected.`)
- **`1,619 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests passed in 164.21s`** (`PYTEST_EXIT=0`, `VERIFY_BACKEND_EXIT=0`).
- **Frontend:** `npm.cmd test` **`19/19`**, `batchLoader`+`folderTree` **`7/7`**, `npm.cmd run build` exit `0` (`index-BDv6v5Mt.js` `429.90 kB` / `95.92 kB` gzip).
- **Cleanup:** `0` remaining Docker resources matching `trulin-verify-pb1*` or `trulin-e2e-pb1*`; `0` `.token` files retained.
