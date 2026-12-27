# Trulin — Performance Batch 1 Final Targeted Corrective Implementation (`PB1-F01`–`PB1-F06`)

**Date:** `2026-12-27`  
**Authoritative Audit:** [PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md) (preserved verbatim; SHA-256 `B5FA39DC30516F457A9EEFC613CE724A0DDBDDB9D5A2157C5A29C101294CAF43`)  
**Prior Audits Preserved Verbatim:**
- [PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md) (`EBC9F8B51C104221A7FA9C7A1DCB4F7CC74EE31E870965B79813BA6CEA69C574`)
- [PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md) (`1EA441A42AB6DC996D9E66306BC8088D014F8B5012A3DE671BA989DBC90B0196`)

**Base:** `main` at `3718295332f9c1b8c192a724ea02f7ac0cca9ca5` (`STAGED_COUNT=0`; Alembic head `i6d2e3f4a5b7`; zero migrations; zero new dependencies; ₹0 spend)  
**Verdict:** **READY FOR TARGETED INDEPENDENT ACCEPTANCE** *(NOT commit-ready; NOT production-ready; `TR-014`, `TR-015`, `TR-018`, `TR-019` remain OPEN; zero Batch 2–4 work).*

---

## 1. Targeted Corrective Matrix (`PB1-F01`–`PB1-F06`)

| ID | Audit Source | Defect Closed | Corrective Change | Verification Result |
|---|---|---|---|---|
| `PB1-F01` | `PB1-01`, `RV-01`, `PB1-R01` (P1) | `authSnapshotRef` updated only in passive React `useEffect`, leaving a transition-to-effect race window | Added pure synchronous `createAuthTransitionGuard()` / `authTransitionGuard` singleton in `frontend/src/utils/batchLoader.js`. Called synchronously inside `AuthContext.jsx` (`handleAuthSuccess`, `logout`, `BroadcastChannel`, `storage`) and `App.jsx` (`handleSwitchWorkspace`, `handleSwitchOrganization`, `onLaunchSetupWizard`, `onOpenOrgSettings`) **before** React schedules state updates. Replaced passive-ref reads in `App.jsx` fetch continuations with `authTransitionGuard.getSnapshot()`. | Pre-fix gap reproduced (`PRE_FIX_PASSIVE_EFFECT_GAP_REPRODUCED=true`). Unit test `batchLoader.test.js` + `folderTree.test.js` **8/8**; `npm.cmd test` **19/19**; `npm.cmd run build` exit `0`. Chrome E2E token replacement (`late 200` & `late 401`) and real UI `Sign Out` (`late 200`) **passed**. |
| `PB1-F02` | `PB1-01`, `PB1-R01` (P1) | Retained browser run failed `catalog_revalidates_after_completion` (`11 -> 11`) without asserting workspace click | Durable `frontend/e2e/pb1_security_and_multiorg.mjs` explicitly asserts workspace switch clicks succeed, `pre.inFlight === 0`, and both `hits` and `completed` strictly increment across two consecutive workspace transitions. | **Passed:** `pre: {hits: 1, inFlight: 0, completed: 1}` → `after_beta: {hits: 2, inFlight: 0, completed: 2}` → `after_alpha: {hits: 3, inFlight: 0, completed: 3}`. |
| `PB1-F03` | `PB1-01`, `RV-01`, `PB1-R01` (P1) | Prior multi-org check reported `passed=true` unconditionally with only 1 org; browser scripts lived under ignored `verify-artifacts/` | Created durable tracked fixture `backend/scripts/seed_pb1_multiorg_e2e.py` (1 email with legitimate active membership in 2 isolated orgs), harness `frontend/e2e/pb1_security_and_multiorg.mjs`, and runner `scripts/run_pb1_browser_e2e.ps1`. Tests real UI Org A → Org B switch, delivers 5 held Org A responses (`cat 200`, `doc 200`, `audit 200`, `audit 401`, `sources 403`) while Org B is active, verifies Org B positive control and zero stale leak, and switches back to Org A with fresh retrieval. | **Passed (`PB1_MULTIORG_EXIT=0`):** `5/5` scenarios passed, `0` page errors, `0` unexpected console errors, `0` HTTP 5xx, `org_b_token_preserved=true`, `org_a_stale_reappeared=false`, `hits_before_return=7 -> hits_after_return=9`. |
| `PB1-F04` | `PB1-08`, `PB1-R02` (P1) | `compare_responses.py` stripped `timestamp`/`ts` globally and did not enforce exact 13 endpoint families | Removed all global field stripping (`ENDPOINT_FIELD_NORMALIZATIONS = {}`), added `EXPECTED_ENDPOINTS` requiring exact 13 families, expanded `--self-test` to 12 controls. | Pre-fix false negative reproduced (`[]`); post-fix mismatch detected (`base_sha=B5580478F4EF opt_sha=1427DC233061`). `--self-test` **12/12 passed** (`SELF_TEST_EXIT=0`). Live pooled snapshots: `B` and `C` each **`13/13`, `0` mismatches**. |
| `PB1-F05` | `PB1-08`, `PB1-R04` (P2) | `run.ps1` archived arbitrary `HEAD` without verifying pinned commit `3718295332f9c1b8c192a724ea02f7ac0cca9ca5` | Pinned `$PinnedBaselineCommit = "3718295332f9c1b8c192a724ea02f7ac0cca9ca5"`, fails closed unless `-AllowAlternativeBaseline` is explicitly supplied, writes BOM-free `baseline_identity.json`, and enforces `total_http_errors == 0` in `summarize.py`. | Default check exited `0` (`BASELINE_IS_ALTERNATIVE=False`); `HEAD~1` refused without override; `HEAD~1` with override exited `0` (`alternative=True`); nonexistent commit refused. `RUN_PS1_ERRORS=0`. |
| `PB1-F06` | `RV-04`, `PB1-R03` (P2) | Pooled benchmark had only `A` and `C` (missing `B_opt_no_gzip`); wording used "wire bytes" and overstated `D` / `tracemalloc` / GIL claims | Updated `run.ps1` with `-PooledOnly` running alternating `ap1 -> bp1 -> cp1 -> ap2 -> bp2 -> cp2` (`QueuePool(10, 20)`, `N=50×2=100`/variant) and updated `summarize.py`, `README.md`, and `ADR-0003` to report **encoded response-body bytes** and remove overstated instrumentation/memory claims. | **Passed (`SUMMARIZE_EXIT=0`):** `0` HTTP errors across `3,900` measured requests; `B` and `C` both `13/13` semantically equivalent to pinned `A`. |

---

## 2. Controlled Pooled `A / B / C` Results (`QueuePool(10, 20)`, `N = 100`/Variant)

**Artifact:** `verify-artifacts/pb1-final-targeted-20261227/benchmarks/summary.json` (SHA-256 `7D0CAECAF8CF73C59429681D0562A82A2238F8BB0B2BA0A87C07629052A4A519`)  
**Baseline:** `3718295332f9c1b8c192a724ea02f7ac0cca9ca5` (`is_alternative=False`) | **Total HTTP errors:** `0` | **Equivalence:** `B=13/13`, `C=13/13`  
**Block Totals (includes warmups; process-level `getrusage`):** CPU user `A=26.1384s`, `B=23.5739s`, `C=23.9683s` (`B→C` delta `+0.3944s`); CPU sys `A=1.7957s`, `B=1.6015s`, `C=1.6840s`; Peak RSS (high-water) `A=149,388 KB`, `B=149,064 KB`, `C=149,380 KB`.

| Endpoint | p50 A / B / C (ms) | p95 A / B / C (ms) | p99 A / B / C (ms) | Encoded Body A → C (B) |
|---|---:|---:|---:|---:|
| `health` | 2.92 / 3.12 / 3.05 | 5.00 / 4.44 / 4.27 | 5.92 / 4.95 / 5.12 | 81 → 81 |
| `auth_me` | 4.52 / 5.19 / 5.01 | 6.20 / 6.33 / 6.69 | 6.70 / 6.77 / 7.54 | 381 → 381 |
| `documents_50` | 15.70 / 17.78 / 16.39 | 19.42 / 33.59 / 20.30 | 36.33 / 44.31 / 29.87 | 24,643 → **4,034** (-83.6%) |
| `claims_50` | 53.13 / 42.65 / 44.80 | 83.58 / 53.89 / 75.97 | 110.57 / 79.56 / 109.04 | 129,408 → **11,724** (-90.9%) |
| `claims_lifecycle_summary` | 17.14 / 13.38 / 13.73 | 28.24 / 15.60 / 15.93 | 35.45 / 16.23 / 17.64 | 221 → 221 |
| `folders_flat` | 12.18 / 10.96 / 10.94 | 20.57 / 22.45 / 13.93 | 23.64 / 27.27 / 18.83 | 4,435 → **596** (-86.6%) |
| `folders_tree` | 9.81 / 11.02 / 11.24 | 11.34 / 13.85 / 14.26 | 12.10 / 33.08 / 16.01 | 3,192 → **546** (-82.9%) |
| `sources_50` | 8.38 / 10.65 / 10.13 | 10.45 / 12.50 / 11.80 | 10.74 / 13.79 / 12.75 | 5,363 → **670** (-87.5%) |
| `sources_catalog` | 12.42 / 13.40 / 13.82 | 22.86 / 20.01 / 15.21 | 32.38 / 24.39 / 15.45 | 67,711 → **9,998** (-85.2%) |
| `conflicts_pending` | 43.47 / 44.10 / 47.84 | 63.00 / 51.55 / 76.90 | 82.74 / 56.95 / 112.66 | 86,076 → **8,653** (-89.9%) |
| `audit_logs_100` *(excl.)* | 119.52 / 123.90 / 116.70 | 180.76 / 148.17 / 152.12 | 234.32 / 192.14 / 191.93 | 37,711 → 37,711 |
| `audit_summary` | 66.33 / 64.37 / 65.44 | 85.15 / 84.23 / 105.02 | 87.42 / 113.47 / 123.70 | 443 → 443 |
| `document_artifacts` | 39.17 / 29.65 / 31.10 | 72.26 / 38.66 / 45.98 | 84.29 / 41.99 / 67.62 | 12,654 → **1,428** (-88.7%) |

**Honest Interpretation for Founder Review:**
- The prior `documents_50` `+22.9%` `A → C` p95 spike did **not** reproduce under pooled `A/B/C` (`19.42 → 20.30 ms`, `+0.88 ms` / `+4.5%`, smaller than `B` variance `33.59 ms`).
- `sources_catalog` p95 and p99 both **improved** (`22.86 → 15.21 ms` and `32.38 → 15.45 ms`); `B → C` p50 delta is `+0.42 ms` for `-85.2%` encoded response-body bytes.
- On the two largest compressed payloads (`claims_50` `129 KB`, `conflicts_pending` `86 KB`), `B → C` reflects real synchronous gzip CPU cost at the tail (`claims_50` p95 `53.89 → 75.97 ms`, `conflicts_pending` p95 `51.55 → 76.90 ms`, p99 `56.95 → 112.66 ms`) in exchange for `-90.9%` and `-89.9%` encoded response-body byte reductions. Founder decides whether this local CPU tail vs payload-size trade-off is acceptable.
- These are local `ASGITransport` encoded response-body byte counts, **not** WAN wire bytes, and **not** measured WAN latencies. No unapproved performance threshold is declared.

---

## 3. Verification Caveats & Note on `run.ps1` UTF-8 BOM Fix

- During the durable Chrome E2E runs, `apiLogin()` with two org rows sharing the same email returned a token scoped to `Org B` on the second call due to PostgreSQL MVCC tuple order, causing `GET /v1/organizations/{ORG_A_ID}/workspaces` to return `403` (correct tenant isolation). `frontend/e2e/pb1_security_and_multiorg.mjs` now calls `POST /v1/organizations/{targetOrgId}/switch` whenever `apiLogin()` lands in the other org, and passed `5/5` (`PB1_MULTIORG_EXIT=0`).
- During the pooled `A/B/C` benchmark, all 6 raw blocks completed with `0` errors, then PowerShell 5.1's `Set-Content -Encoding UTF8` wrote a UTF-8 BOM into `baseline_identity.json`. Fixed both `summarize.py` (`utf-8-sig`) and `run.ps1` (BOM-free `UTF8Encoding($false)`, syntax checked `RUN_PS1_ERRORS=0`, `PIN_CHECK_EXIT=0`), then ran `summarize.py` directly on the retained raw blocks (`SUMMARIZE_EXIT=0`).

---

## 4. Canonical Backend Suite & Cleanup

- **Canonical `scripts/verify_backend.ps1` (`trulin-verify-pb1tgt-20261227`, `trulin_test_fresh_2612271020`):**
  - `MIGRATIONS_EXIT=0` (`i6d2e3f4a5b7 (head)`, `No new upgrade operations detected.`).
  - `COLLECT_EXIT=0` (`1,629` nodes; `TEST_INVENTORY_SHA256=F66D1F5116DE4FF71FCEE6B3B8648675D5F81D0E0A1F548EE9000312B59FB705`).
  - `PYTEST_EXIT=0`: **`1,619 passed, 10 skipped, 5 warnings, 5 subtests passed in 155.51s`**.
  - `EXEC_SOURCE_SHA256=BFAF41CFD4A6DC1C7915C235D4B13052ACEBA972E8BD1B03B9360F3E3F722E8F` (`412` files).
  - `TEST_FIXTURE_SHA256=A6497E59596A96715B274715994FDFAF854D72059AA97235B815B51E204DD050` (`971` files).
  - `TEST_DOCS_SHA256=530812D29CEBCB0DD9B3A62588D3D8FA9E9B653FCD8431F71BCCFD7DF5B2B8EA` (`42` files).
  - `DEPENDENCY_SHA256=7F94451FA384C96BF553397813279D36FCCC941904B5059077AF1BCAECC32241` (`13` files).
  - `SOURCE_CONTENT_SHA256=9918239B2D9B57BE2F12352F83F9CEDCC42B58F34A9D88B5F85E1A5106F927` (`1,438` files).
- **Cleanup:** Zero lingering containers, volumes, networks, or images created by this invocation (`trulin-e2e-pb1mo-20261227*`, `trulin-verify-pb1pool-20261227*`, `trulin-verify-pb1tgt-20261227*`). Pre-existing unrelated audit volume/image `trulin-verify-pb1audit-20261227*` left untouched. Zero `.token` files remain under `verify-artifacts/pb1-final-targeted-20261227/`.

---

## 5. Retained Evidence SHA-256 Digests

- `verify-artifacts/pb1-final-targeted-20261227/browser/pb1-multiorg-report.json`: `F9C5A63BEDEF1F499CF1B4442DBAB9E4EC4EA391DA589550CE3AB98DED745759`
- `verify-artifacts/pb1-final-targeted-20261227/benchmarks/summary.json`: `7D0CAECAF8CF73C59429681D0562A82A2238F8BB0B2BA0A87C07629052A4A519`
- `verify-artifacts/pb1-final-targeted-20261227/benchmarks/equivalence_negative_control.json`: `364FFDD0398DBFA2320D9B4169C514ECF30D209127D6577EDFAFCCEFA6A1D902`
- `verify-artifacts/pb1-final-targeted-20261227/benchmarks/baseline_identity.json`: `E5455DF095A807402CEF07881ABC525C5D66EDDBBFD23D95E552C8D8D5D017DA`
- `verify-artifacts/pb1-final-targeted-20261227/backend-verify/fingerprint.txt`: `4CBA6BCCFA6199F8DE6B0384B5C7620126E479E405E510D0715E8A3EF8A0FFA3`
- `verify-artifacts/pb1-final-targeted-20261227/backend-verify/pytest_run.log`: `07E6D78ECAC00A002773E06CF869C00BCD6BC04885A9D1B048335173B3B6E2BB`
- `verify-artifacts/pb1-final-targeted-20261227/backend-verify/migrations.log`: `459A9959E6341F7490DC5466C2AA15D608448EF02CB4F29ACF80D0104CEBC405`

---

## 6. Open Limitations & Non-Closures

- `TR-014`, `TR-015`, `TR-018`, `TR-019` remain **OPEN**.
- `PB1-02` (`both_prohibited` identity compatibility override) remains a documented override, not strict HTTP `406`.
- `PB1-03` caps `body_chunks` staging at `256 KiB` only; `tracemalloc` excludes native zlib allocations, `ru_maxrss` is process high-water, and multi-worker processes can overlap compression allocations independently.
- `PB1-05` allowlist lowers side-channel exposure but does not prove every permitted response is free of secret/reflection pairings; no exploit-oracle test was run.
- `PB1-07` `D_opt_no_timing` is **not** claimed as a clean no-instrumentation control.
- Production readiness: **NOT READY**. Commit approval: **NOT GRANTED**.
