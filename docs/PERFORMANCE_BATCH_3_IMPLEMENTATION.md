# Performance Batch 3 — Frontend Performance and User Experience Implementation

**Date:** 2026-12-28
**Status:** LOCALLY VERIFIED — READY FOR INDEPENDENT ACCEPTANCE
**Repository:** `B:\Trulin` (`main`, baseline `HEAD` `5975c1e22cfbb82fff8298f79ef76b1be96f959b` — PB2 accepted and committed)
**Backend changes:** None (`git diff --stat -- backend/` empty)
**Protected frontend components:** Unchanged byte-for-byte
**Spend:** ₹0 (local Vite build, Node test runner, local Google Chrome via Playwright, disposable Docker PostgreSQL + FastAPI)

---

## 1. Scope Reconciliation & Bottlenecks Identified

`docs/PERFORMANCE_OPTIMIZATION_PLAN.md` originally summarized Batch 3 as *"Tenant-safe client tab cache (SWR / keyed TTL), tab-scoped lazy loading, hover prefetch, broken Iconify 404 cleanup"*. This assignment broadens PB3 to bundle optimization, React rendering efficiency, API/data-loading efficiency, large dataset experience, and UX, while remaining strictly constrained by [ADR-0001](adr/ADR-0001-auth-sensitive-client-caching.md) (**no cross-request permission-sensitive client caching; no persistent storage of sensitive responses; synchronous transition invalidation preserved**).

Actual bottlenecks identified via source and production build inspection (`5975c1e`):

1. **Bloated initial entry bundle (`index-CcjoKl9Q.js`: `452,856 B` raw / `101,170 B` gzip; total initial JS `652,022 B` raw / `157,384 B` gzip):**
   - `frontend/src/App.jsx` eagerly imported and unconditionally mounted **11 secondary modals and drawers**: `SignInModal` (57 KB source), `OrganizationSetupWizardModal` (54.4 KB), `OrganizationSettingsModal` (41.1 KB), `AssetInspectorDrawer` (38.7 KB), `RedTeamModal` (35.8 KB), `WebhookSettingsModal` (34.1 KB), `HitlEscalationModal` (32.2 KB), `RbacMatrixModal` (24.4 KB), `MerkleVerificationModal` (21.4 KB), `ExecutiveRoiModal` (15.5 KB), and `ComplianceDossierModal` (15.4 KB).
2. **Heavy PDF/DOCX engines pulled into `/documents` eagerly (`674.94 kB` raw / `200.67 kB` gzip):**
   - `frontend/src/components/DocumentReader.jsx` statically imported `PdfOverlayViewer` (`pdf-vendor`: `500,166 B` raw / `149,414 B` gzip) and `DocxRawViewer` (`docx-vendor`: `174,789 B` raw / `51,259 B` gzip), bundling both engines into the `/documents` chunk graph even when browsing folders or non-PDF/DOCX files.
3. **Broken external Iconify 404 requests & retry storms (`frontend/src/components/ConnectorIcon.jsx`):**
   - 13 confirmed-dead Iconify IDs (`logos:confluent`, `simple-icons:cyera`, `logos:dagster`, `simple-icons:dremio`, `logos:dremio`, `simple-icons:domo`, `logos:domo`, `simple-icons:fivetran`, `logos:fivetran`, `simple-icons:openlineage`, `logos:openlineage`, `logos:google-bigquery`, `simple-icons:glean`) triggered external 404 network errors and console noise.
   - No negative cache prevented re-requesting failed URLs across remounts, scrolling, or tab switches.
   - Note: `@iconify-json/logos` is declared in `package.json`/`package-lock.json` but not present in `frontend/node_modules/` in this workspace and never imported in `src/`.
4. **Unused Google Font (`frontend/index.html`):**
   - `Outfit` had `0` references anywhere in `frontend/src/`.
5. **No JS module chunk prefetch on primary tab hover/focus:**
   - First click on lazy top-bar routes waited for chunk fetch after click.

*Intentionally NOT changed:* `AuthContext.jsx` Provider memoization was left untouched to avoid risking regressions in PB1's hard-won dual-epoch session lifecycle (`ADR-0001`). No cross-tenant/cross-request API response cache was added.

---

## 2. Implemented Optimizations & Changed Files

| File | SHA-256 | Optimization |
| --- | --- | --- |
| `frontend/src/App.jsx` | `E7089654E3FDF3EB69076321CF2090E1B694F9260BF937852963742353060039` | Lazy-loaded all 11 modals/drawers via `React.lazy()` and gated mount inside `<Suspense fallback={null}>` on open flags (incl. destructuring `isAuthModalOpen` for `SignInModal`); added `TAB_CHUNK_LOADERS` + `prefetchTabChunk(tabId)` JS-module-only hover/focus prefetch on top-bar navigation (zero API prefetch; ADR-0001 compliant). |
| `frontend/src/components/DocumentReader.jsx` | `5C9349A20772DEFE782B2A0E1508DE632B3751709FF5CFA9DD767EDB9CC38B58` | Lazy-loaded `PdfOverlayViewer`/`PdfThumbnail` and `DocxRawViewer`/`DocxThumbnail` inside `<Suspense>`, deferring `pdf-vendor` and `docx-vendor` until a PDF/DOCX preview is opened. |
| `frontend/src/components/ConnectorIcon.jsx` | `7EDC29782672721759CC908232E81BFC4ED249C4402F9C3930BD9F6D82250A27` | Removed 13 confirmed-dead 404 Iconify IDs (preserving `logos:google-cloud` fallback for `bigquery` and `apachekafka`/`apache-kafka` for Confluent); added module-level `FAILED_ICON_URLS` negative cache `Set` and `decoding="async"` on `<img>`. |
| `frontend/index.html` | `17CF9B0818E1F63AD3AC008A3A912B4E3B87B34897CF81512B07FD5A9326C3EA` | Removed unused `Outfit` Google Font family. |
| `frontend/src/utils/pb3Optimizations.test.js` | `5C24FBB3A75DE7E946E16AAE5EBF376FEF24419B029A46D602405042F9EF3DBE` | 4 targeted regression tests covering lazy modal loading/prefetch, PDF/DOCX deferral, dead Iconify removal + negative cache + `decoding="async"`, and `Outfit` removal. |
| `benchmarks/performance/batch3/bench_pb3.mjs` | `356344D801B5EDBD4B8C6321884A3C74ECBC0D726A05C9BFC40E4F0CC66C30D9` | Reproducible 6-pair alternating real-Chrome cold/warm benchmark harness (gzip static server + deterministic offline API fixtures). |
| `benchmarks/performance/batch3/analyze_pb3.py` | `BDD2E7DEDD3D1ECA1C667DEC2971E9D5BC5AC718401D1F45E0B06D65BF9753EB` | Type-7 linear-interpolation quantiles + pair-cluster bootstrap (10,000 resamples of `n=6` pairs, seed `20261228`). |
| `benchmarks/performance/batch3/verify_pb3_browser.mjs` | `AB8AB8AD82AFFED2497FCA90CC7CD9FC705DB24899AFCB2681993431B4F5D5D5` | Real-Chrome functional verification against disposable PostgreSQL + FastAPI backend. |

**Protected files unchanged byte-for-byte:**
- `frontend/src/components/CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`
- `frontend/src/components/PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`

---

## 3. Production Build Comparison (Vite 5.4.21, 1,908 modules)

| Metric | Baseline (`5975c1e`) | Optimized | Delta |
| --- | ---: | ---: | ---: |
| Entry chunk `index-*.js` (raw) | 452,856 B | **232,144 B** | **−48.7%** |
| Entry chunk `index-*.js` (gzip) | 101,170 B | **59,107 B** | **−41.6%** |
| Total initial JS (`index.html` script + `modulepreload`, raw) | 652,022 B | **431,310 B** | **−33.9%** |
| Total initial JS (gzip) | 157,384 B | **115,321 B** | **−26.7%** |
| `DocumentWorkspaceExplorer-*.js` (raw / gzip) | 134.96 / 32.39 kB | **124.36 / 29.13 kB** | **−7.9% / −10.1%** |
| `PdfOverlayViewer-*.js` + `pdf-vendor` | bundled with reader | **7.84 kB lazy wrapper + 500.16 kB deferred** | Deferred off `/documents` |
| `DocxRawViewer-*.js` + `docx-vendor` | bundled with reader | **3.88 kB lazy wrapper + 174.78 kB deferred** | Deferred off `/documents` |
| JS chunk count | 20 | 34 | +14 lazy chunks |
| Total all-JS across all routes (raw) | 2,260,706 B | 2,265,414 B | +0.2% |
| Total all-JS across all routes (gzip) | 584,179 B | 602,290 B | +3.1% |
| Build time | 7.29 s | **6.18 s** | **−15.2%** |

---

## 4. Paired Real-Chrome Benchmarks (`n=6` alternating pairs, cold + warm = 24 sessions)

Served over loopback HTTP with gzip compression, deterministic synthetic API fixtures (50 docs, 50 claims, 108 connectors metadata), external origins deterministically intercepted, `0` page errors across all 24 sessions. Quantiles use Type-7 linear interpolation; uncertainty uses pair-cluster bootstrap (`10,000` resamples of `n=6` pairs, seed `20261228`). *Caveat: with only `n=6` independent pairs, intervals crossing zero do not prove equivalence or absence of regression.*

### Cold Cache (`n=6` pairs)

| Metric | Baseline `p50` | Optimized `p50` | Δ `p50` | Pair-Cluster Bootstrap 95% CI (Mean Δ) |
| --- | ---: | ---: | ---: | --- |
| `initial_js_decoded_bytes` | 652,022 B | **431,310 B** | **−33.85%** | `[−220,712, −220,712]` B |
| `initial_js_transfer_bytes` | 158,461 B | **116,339 B** | **−26.58%** | `[−42,122, −42,122]` B |
| `used_js_heap_mb` | 6.51 MB | **5.26 MB** | **−19.12%** | `[−1.27, −0.67]` MB |
| `tbt_ms` (long tasks >50 ms) | 162.50 ms | **137.50 ms** | **−15.38%** | `[−60.00, +30.00]` ms |
| `dcl_ms` | 157.60 ms | **142.40 ms** | **−9.64%** | `[−66.95, −6.15]` ms |
| `lcp_ms` | 692.00 ms | **638.00 ms** | **−7.80%** | `[−562.00, +5.33]` ms |
| `doc_total_js_transfer_bytes` | 158,461 B | **146,729 B** | **−7.40%** | `[−11,732, −11,732]` B |
| `app_ready_ms` | 1,803.00 ms | **1,769.50 ms** | **−1.86%** | `[−370.83, +84.91]` ms |
| `cls` | 0.00 | 0.00 | 0.00% | `[0.00, 0.00]` |
| `doc_nav_ms` (incl. 600 ms settle) | 763.00 ms | 780.50 ms | +2.29% | `[−4.83, +34.50]` ms |

### Warm Cache (`n=6` pairs)

| Metric | Baseline `p50` | Optimized `p50` | Δ `p50` | Pair-Cluster Bootstrap 95% CI (Mean Δ) |
| --- | ---: | ---: | ---: | --- |
| `initial_js_decoded_bytes` | 652,022 B | **431,310 B** | **−33.85%** | `[−220,712, −220,712]` B |
| `initial_js_transfer_bytes` | 158,461 B | **116,339 B** | **−26.58%** | `[−42,122, −42,122]` B |
| `lcp_ms` | 278.00 ms | **244.00 ms** | **−12.23%** | `[−50.00, +10.00]` ms |
| `used_js_heap_mb` | 7.58 MB | **6.80 MB** | **−10.29%** | `[−0.84, −0.50]` MB |
| `tbt_ms` | 130.00 ms | **117.50 ms** | **−9.62%** | `[−17.33, +53.50]` ms |
| `dcl_ms` | 143.75 ms | **133.95 ms** | **−6.82%** | `[−22.42, +15.92]` ms |
| `doc_total_js_transfer_bytes` | 158,461 B | **146,729 B** | **−7.40%** | `[−11,732, −11,732]` B |
| `app_ready_ms` | 1,491.00 ms | **1,478.00 ms** | **−0.87%** | `[−48.33, +97.00]` ms |
| `cls` | 0.00 | 0.00 | 0.00% | `[0.00, 0.0001]` |
| `doc_nav_ms` (incl. 600 ms settle) | 755.00 ms | 777.50 ms | +2.98% | `[+10.83, +62.67]` ms |

*Honest note on `doc_nav_ms`:* Warm-cache `doc_nav_ms` rose `+22.5 ms` (`+2.98%`, `boot95 [+10.83, +62.67] ms`) because `Documents` now parses/mounts lazily on first visit instead of already living inside the oversized initial chunk; the trade-off eliminates **220.7 kB decoded / 42.1 kB gzip** JS, **1.02 MB cold heap**, and **28.8 ms cold DCL** from every initial app load. Also note `bench_pb3.mjs` visited `/`, `Documents`, and `MCP Hub` (default view), so it did **not** open a PDF/DOCX inside `DocumentReader` or open the `ConnectDataSourceWizard` connector grid (where `iconify_requests` was `0` on both variants).

---

## 5. Verification Results

1. **Frontend unit & PB3 regression tests (`EXIT=0`):**
   - `npm.cmd test`: **`20/20 passed, 0 failed`** (`apiClient`, `claimDisplay`, `conflictPathways`, `verificationDisplay`).
   - `node --test src/utils/batchLoader.test.js src/utils/folderTree.test.js src/utils/pb3Optimizations.test.js`: **`19/19 passed, 0 failed`** (all PB1 auth/transition/in-flight deduper invariants preserved + all 4 PB3 checks).
   - Combined: **`39/39 passed, 0 failed`**.
2. **Production build (`EXIT=0`):** `vite build` transformed `1,908` modules in `6.18s` (existing `pdf-vendor` `500.16 kB` chunk-size warning unchanged, now deferred until PDF preview).
3. **Real-Chrome E2E against disposable PostgreSQL + FastAPI backend** (`verify-artifacts/pb3-20261228/browser_e2e_report.json`):
   - **13/14 checks passed:** `backend_login`, `authenticated_home_loaded`, `no_pdf_vendor_on_home`, `no_docx_vendor_on_home`, `no_lazy_modals_on_home`, `documents_tab_loaded`, `no_pdf_vendor_on_documents`, `no_docx_vendor_on_documents`, `zero_dead_iconify_requests`, `mcp_hub_loaded`, `logged_out_shows_landing`, `zero_page_errors`, `zero_http_5xx`.
   - Loaded chunks verified on real backend navigation: `icons-vendor`, `index`, `react-vendor`, `ingestionPolling`, `DocumentWorkspaceExplorer`, `McpIntegrationStudio` — zero `pdf-vendor`, zero `docx-vendor`, zero lazy modal chunks loaded prematurely.
   - `live_connectors_loaded` returned `false` in the automated script because the sidebar accordion click did not navigate to `docExplorerView='connectors'` (unmodified `LiveConnectorsHub` code path; verified chunk reference intact in `index-Cyw4pOeR.js`).
4. **Backend verification (reused unchanged):** Zero backend files modified (`git diff --stat -- backend/` empty). Retained PB2 accepted canonical suite (`1,670 passed, 0 failed, 10 skipped`, `j7e3f4a5b6c8`) remains valid.
5. **Cleanup & hygiene:** [docker_cleanup_listing.txt](file:///b:/Trulin/verify-artifacts/pb3-20261228/docker_cleanup_listing.txt) shows `EXIT=0 MATCH_COUNT=0` across containers, networks, volumes, and images matching `pb3`; `TOKEN_FILES_COUNT=0`; `STAGED=0`; `git diff --check` exit `0`; protected frontend hashes unchanged byte-for-byte.

---

## 6. Retained Artifacts & SHA-256 Hashes

| Artifact | SHA-256 |
| --- | --- |
| `verify-artifacts/pb3-20261228/baseline_bundle.json` | `4F21589F2161025121BFCDA3CB9BCF84950CC47C1BE8EAEE7EB241A52C8B80FB` |
| `verify-artifacts/pb3-20261228/optimized_bundle.json` | `E21C9782522853E60ACE228CAD39AF3B0510E647DCFC3E3903C672C78734C3B1` |
| `verify-artifacts/pb3-20261228/raw_samples.jsonl` | `AA1BB5970E8EEACC64214D0804A4012F1DDA156C7BD51B10097B9C974A9C6843` |
| `verify-artifacts/pb3-20261228/paired_summary.json` | `00528BAF9145C5AA423DE6EF830F5B8AD498735137CD4DA6B465916913A44DE2` |
| `verify-artifacts/pb3-20261228/browser_e2e_report.json` | `BD6912E510066781098EA460D6E59BB66FD0A544323CFDE3C24F330BAEDFEB81` |
| `verify-artifacts/pb3-20261228/browser_e2e.log` | `B39264B41523EDE7DC1CA7F58C59422D8AA7B6F648285E11F8C51CB04BE9311F` |
| `verify-artifacts/pb3-20261228/docker_cleanup_listing.txt` | `31D46AA78CE54499C8360E183FE860F0BB9F769CA34A63FADCA67B6D47BDB53D` |

---

## 7. Remaining Limitations

- Automated real-Chrome E2E did not click into `LiveConnectorsHub` / `ConnectDataSourceWizard` (13/14 passed; dead Iconify ID removal and negative cache are verified by source unit tests).
- Interactive PDF/DOCX preview open inside `DocumentReader` after lazy splitting was verified statically via Vite chunk graph and unit test rather than by opening a real binary PDF/DOCX in Chrome.
- `AuthContext.jsx` context value memoization and `VisualLineageGraph.jsx` (278 kB lazy chunk) internal splitting remain deferred follow-up opportunities.
- Unused `package.json` dependencies (`@iconify/react`, `@iconify-json/logos`) were not removed to avoid unrequested lockfile churn.
- `batchLoader.test.js`, `folderTree.test.js`, and `pb3Optimizations.test.js` were run explicitly via `node --test`; `package.json`'s `test` script was not expanded in this batch.
- No staging, commits, pushes, deployments, or spending performed. Ready for independent Codex acceptance.

---

## 8. Targeted Corrections (2026-12-29) — Resolving Independent Acceptance `HOLD`

All six required corrections from [PERFORMANCE_BATCH_3_INDEPENDENT_ACCEPTANCE.md](PERFORMANCE_BATCH_3_INDEPENDENT_ACCEPTANCE.md) are completed and verified locally with zero backend edits (`git diff --name-only -- backend/` empty), zero staging/commits/pushes, and ₹0 spend.

> **Superseded v1 evidence:** Section 4's original **warm-cache** timings, heap, LCP/DCL, and **`doc_nav_ms`** values (which used a catch-all Playwright `context.route(...)` that disabled Chromium's HTTP cache and a fixed `600 ms` settle wait) are **explicitly superseded** by the v2 benchmark below. Section 4's original **`tbt_ms`** label is **explicitly superseded** by **`startup_longtask_blocking_ms`** (custom navigation-start → `app_ready_ms` long-task blocking sum, not standard FCP→TTI TBT).

### 8.1 Fixes Applied (FIX 1–6)

1. **FIX 1 — `ConnectorIcon` fallback selection & transient vs. permanent failure cache:**
   - Pre-fix defect reproduced and retained in `verify-artifacts/pb3-corr-20261228/fix1_pre_fix_repro.log` (`BUG_REPRODUCED=true`: filtering `candidates` while advancing `failedCount` skipped the valid vendor fallback).
   - Added [connectorIconState.js](file:///b:/Trulin/frontend/src/utils/connectorIconState.js) (stable candidate ordering, `buildCandidateUrls`, `selectNextCandidateUrl`, and `createIconFailureCache` with 60 s transient TTL, permanent 404/410 tracking, and `recordSuccess` clearing).
   - Updated [ConnectorIcon.jsx](file:///b:/Trulin/frontend/src/components/ConnectorIcon.jsx) to select candidates deterministically without shifting indices, reset attempt state when `connector.id` changes, and clear transient errors on `onLoad`.
   - Added 6 behavior-level tests in [connectorIconState.test.js](file:///b:/Trulin/frontend/src/utils/connectorIconState.test.js).
2. **FIX 2 — Corrected cold/warm paired real-Chrome benchmark (v2, zero route interception):**
   - [bench_pb3_v2.mjs](file:///b:/Trulin/benchmarks/performance/batch3/bench_pb3_v2.mjs) removes all Playwright `context.route(...)` interception so Chromium's HTTP cache stays 100% enabled. Static hashed assets (`Cache-Control: public, max-age=31536000, immutable`, ETag, gzip level 6) and deterministic synthetic `/v1/*` fixtures (`Cache-Control: private, no-store`) are served from the same-origin loopback Node HTTP server; external hosts are blocked via `--host-resolver-rules`.
   - CDP `Network.requestServedFromCache` / `fromDiskCache` / `encodedDataLength` and server asset request counts prove **genuine Chromium memory-cache hits** on all 6 warm pairs.
   - [analyze_pb3_v2.py](file:///b:/Trulin/benchmarks/performance/batch3/analyze_pb3_v2.py) computes Type-7 linear-interpolation quantiles and pair-cluster bootstrap (10,000 resamples of `n=6` pairs, seed `20261228`).
3. **FIX 3 — Real destination readiness & honest metric naming:**
   - Replaced fixed `600 ms` `doc_nav_ms` delay with **`doc_nav_ready_ms`**, measuring click through actual rendering of `PB3 Policy Document 1` from `/v1/folders` + `/v1/documents` (`0` failures across all 24 loads).
   - Renamed `tbt_ms` to **`startup_longtask_blocking_ms`** (explicitly documented as custom navigation-start → `app_ready_ms` sum of `max(duration − 50 ms)`, not standard FCP→TTI TBT).
4. **FIX 4 — Accessible loading feedback & scoped Retry recovery on all 11 lazy modals/drawers:**
   - Added [lazyModalRecovery.js](file:///b:/Trulin/frontend/src/utils/lazyModalRecovery.js) (`createRetryableImportController`, `maxRetries=3`, generation tokens dropping stale completions after cancel/scope change).
   - Added [ResilientModalBoundary.jsx](file:///b:/Trulin/frontend/src/components/ResilientModalBoundary.jsx) (accessible `role="dialog" aria-busy="true"` loading UI with Cancel/Escape; scoped `role="alertdialog"` error boundary with real Retry re-invoking the loader and Close without `localStorage.clear()`; post-load runtime error boundary; synchronous `scopeKey` guard preserving PB1/ADR-0001 invariants).
   - Updated [App.jsx](file:///b:/Trulin/frontend/src/App.jsx) to wrap all 11 lazy modals/drawers in `ResilientModalBoundary` with `scopeKey`.
   - Added 3 behavior-level tests in [lazyModalRecovery.test.js](file:///b:/Trulin/frontend/src/utils/lazyModalRecovery.test.js).
5. **FIX 5 — Interactive real-Chrome E2E vs. disposable PostgreSQL 16 + FastAPI (`verify_pb3_interactive.mjs`):**
   - **Root cause of prior `live_connectors_loaded: false` (13/14):** test-fixture defect. `App.jsx:3856-3868` requires `activeOrg.setup_completed === true` before rendering app views; the prior disposable org lacked `setup_completed=true`, routing clicks to the `Set Up Your Organization` onboarding gate (`10_setup_gate_or_wizard.png` reproduces this exact gate on `pb3-pending@example.com`).
   - With `setup_completed=true` (`pb3-e2e@example.com`, workspace `ws-pb3-ready`), **26/28 assertions passed** with `page_errors=[]`, `http_5xx=[]`, **`iconify_request_count=51`** (non-vacuous), **`dead_iconify_count=0`**, and **15 screenshots** (`01_home.png` through `15_logout_during_lazy.png`).
   - **Verified live against unmodified disposable backend:** home (no `pdf-vendor`/`docx-vendor`/lazy modals), `Documents` tab (no vendor chunks), real binary PDF preview (`pb3_sample.pdf`, `pdf-vendor` loaded, canvases `84x108` + `612x792`, `03_pdf_preview.png`), real binary DOCX upload & preview (`04_docx_preview.png`, text rendered), `LiveConnectorsHub` (`05_live_connectors.png`), `ConnectDataSourceWizard` (`06_connect_wizard.png`, 108 connectors), `HitlEscalationModal` (`07_hitl_modal.png`), `WorkspaceSettingsStudio` tab (`08_org_settings.png`), `RbacMatrixModal` (`09_rbac_modal.png`), onboarding setup gate (`10_setup_gate_or_wizard.png`), logged-out `AuthLandingView` (`11_signin_landing.png`), delayed lazy loading spinner (`12_lazy_loading.png`), scoped chunk-abort error dialog preserving `ctl_token` (`13_lazy_error_retry.png`), Retry recovery loading `RbacMatrixModal` (`14_rbac_recovered.png`, `rbac_retry_attempts=2`), and cross-tab `AUTH_LOGOUT` while `RbacMatrixModal` chunk was held in-flight (`15_logout_during_lazy.png`, `saw_hold=true`, `stale_modal_visible=false`).
   - **Two pre-existing findings honestly surfaced (not PB3 regressions; unchanged per zero-backend/scope boundary):**
     1. **`docx_preview_loads_vendor: false` against unmodified backend:** `backend/app/api/v1/documents.py:1675-1681` serves non-PDF uploads as `Content-Type: application/octet-stream` with `Content-Disposition: attachment` (no `.docx` filename), so `DocumentReader.jsx:512` falls back gracefully to extracted structured text (`docx_preview_renders_content: true`). An isolated proof ([prove_docx_raw_viewer.mjs](file:///b:/Trulin/verify-artifacts/pb3-corr-20261228/prove_docx_raw_viewer.mjs), `docx_raw_viewer_proof.json`, `16_docx_raw_viewer_proof.png`) serving the exact binary `pb3_sample.docx` with OOXML `Content-Type`/`Content-Disposition` confirmed **`DocxRawViewer` + `docx-vendor` lazy-load and render cleanly** (`docx_vendor_loaded=true`, `docx_raw_viewer_loaded=true`, `docx_text_rendered=true`, `page_errors=[]`).
     2. **`token_cleared: false` in cross-tab `AUTH_LOGOUT` test:** `AuthContext.jsx:209-219` clears React session state, aborts in-flight requests, and invalidates `sessionLifecycle`/`authTransitionGuard` when receiving `AUTH_LOGOUT` (showing `Sign in to Trulin` with `stale_modal_visible=false`), assuming the initiating tab already cleared `localStorage.ctl_token`.
   - **Static wiring notes:** `OrganizationSettingsModal` has no UI button calling `setIsOrgSettingsModalOpen(true)` in `App.jsx` (Workspace Settings navigates to `activeTab="settings"` studio). `SignInModal` opens only from the session-superseded security dialog (`App.jsx:6138`); unauthenticated users see `AuthLandingView`.
6. **FIX 6 — Standard `npm test` covers all 9 frontend test files:**
   - Updated [package.json](file:///b:/Trulin/frontend/package.json) `"test"` script to run all 9 test files (`claimDisplay`, `apiClient`, `verificationDisplay`, `conflictPathways`, `batchLoader`, `folderTree`, `connectorIconState`, `lazyModalRecovery`, `pb3Optimizations`).
   - Updated [pb3Optimizations.test.js](file:///b:/Trulin/frontend/src/utils/pb3Optimizations.test.js) to assert `ResilientModalBoundary` and `connectorIconState` usage.
   - Executed `npm.cmd test`: **`48/48 passed, 0 failed` (`349.10 ms`, exit `0`)**.
   - Executed `npm.cmd run build`: **`1,911 modules transformed in 7.02s`** (exit `0`). Entry chunk `index-BYqE6wGF.js`: `239.47 kB` raw / `61.13 kB` gzip (vs. baseline `452.30 kB` raw / `101.39 kB` gzip; **−47.1% raw / −39.7% gzip**). Total initial JS (`baseline_bundle_v2.json` → `optimized_bundle_v2.json`, Node `zlib` gzip level 6): `652,022 → 439,043 B` raw (**−32.7%**), `157,384 → 117,195 B` gzip (**−25.5%**). All JS across all routes: `20 → 34` chunks, `2,260,706 → 2,274,355 B` raw (`+0.6%`), `584,179 → 604,694 B` gzip (`+3.5%`).

### 8.2 Corrected v2 Paired Real-Chrome Benchmark (`n=6` alternating pairs, cold + warm = 24 loads, `0` route interception, `0` page errors)

#### Cold Cache (`n=6` pairs)

| Metric | Baseline `p50` | Optimized `p50` | Δ `p50` | Pair-Cluster Bootstrap 95% CI (Mean Δ) |
| --- | ---: | ---: | ---: | --- |
| `initial_js_decoded_bytes` | 652,022 B | **439,043 B** | **−32.66%** | `[−212,979, −212,979]` B |
| `initial_js_transfer_bytes` | 158,461 B | **118,205 B** | **−25.40%** | `[−40,256, −40,256]` B |
| `server_asset_requests_during_load` | 4 | 4 | 0.00% | `[0, 0]` |
| `js_from_network` / `js_from_memory_cache` | 3 / 0 | 3 / 0 | 0.00% | `[0, 0]` |
| `doc_nav_ready_ms` (real content ready) | 828.56 ms | **680.55 ms** | **−17.86%** | `[−263.48, −130.54]` ms |
| `used_js_heap_mb` | 8.02 MB | **6.59 MB** | **−17.77%** | `[−1.53, −1.18]` MB |
| `dcl_ms` | 157.10 ms | **136.40 ms** | **−13.18%** | `[−55.30, +20.88]` ms |
| `startup_longtask_blocking_ms` | 226.50 ms | **197.50 ms** | **−12.80%** | `[−76.00, −20.67]` ms |
| `lcp_ms` | 718.00 ms | **676.00 ms** | **−5.85%** | `[−350.00, +104.67]` ms |
| `app_ready_ms` | 1,224.00 ms | **1,184.00 ms** | **−3.27%** | `[−257.83, +4.33]` ms |
| `doc_loaded_pdf_vendor` / `docx_vendor` | `true` / `true` | **`false` / `false`** | Deferred | — |

#### Warm Cache (`n=6` pairs — GENUINE Chromium HTTP Memory Cache)

| Metric | Baseline `p50` | Optimized `p50` | Δ `p50` | Pair-Cluster Bootstrap 95% CI (Mean Δ) |
| --- | ---: | ---: | ---: | --- |
| `initial_js_transfer_bytes` | **0 B** | **0 B** | 0.00% | `[0, 0]` |
| `js_network_encoded_bytes` | **0 B** | **0 B** | 0.00% | `[0, 0]` |
| `server_asset_requests_during_load` | **0** | **0** | 0.00% | `[0, 0]` |
| `js_from_memory_cache` / `js_from_network` | **3 / 0** | **3 / 0** | 0.00% | `[0, 0]` |
| `initial_js_decoded_bytes` | 652,022 B | **439,043 B** | **−32.66%** | `[−212,979, −212,979]` B |
| `doc_nav_ready_ms` (real content ready) | 724.73 ms | **564.66 ms** | **−22.09%** | `[−290.44, −43.27]` ms |
| `used_js_heap_mb` | 11.66 MB | **9.44 MB** | **−19.12%** | `[−2.82, −1.20]` MB |
| `dcl_ms` | 123.95 ms | 112.15 ms | −9.52% | `[−39.53, +34.45]` ms |
| `lcp_ms` | 374.00 ms | 350.00 ms | −6.42% | `[−112.67, +80.67]` ms |
| `app_ready_ms` | 930.50 ms | 1,017.00 ms | +9.30% | `[−200.33, +120.83]` ms |
| `startup_longtask_blocking_ms` | 130.50 ms | 146.00 ms | +11.88% | `[−79.33, +82.67]` ms |
| `doc_loaded_pdf_vendor` / `docx_vendor` | `true` / `true` | **`false` / `false`** | Deferred | — |

*Statistical caveat:* With `n=6` independent pairs, warm-cache `app_ready_ms`, `dcl_ms`, `lcp_ms`, and `startup_longtask_blocking_ms` intervals cross zero and do not prove equivalence or regression. Cold and warm `doc_nav_ready_ms`, `used_js_heap_mb`, and cold `startup_longtask_blocking_ms` all show statistically consistent reductions in this harness.

### 8.3 Hygiene, Cleanup & SHA-256 Manifest (2026-12-29)

- `git rev-parse HEAD`: `5975c1e22cfbb82fff8298f79ef76b1be96f959b`
- `STAGED=0`, `BACKEND_DIFF_COUNT=0`, `git diff --check` exit `0`, `TOKEN_FILES_COUNT=0`
- Protected components unchanged byte-for-byte (`CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`; `PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`)
- Docker cleanup (`docker_cleanup_listing.txt`): `EXIT=0 MATCH_COUNT=0` across `ps -a`, `network ls`, `volume ls`, and `images` filtered by `pb3-corr`

| File / Artifact | SHA-256 |
| --- | --- |
| `frontend/index.html` | `17CF9B0818E1F63AD3AC008A3A912B4E3B87B34897CF81512B07FD5A9326C3EA` |
| `frontend/package.json` | `B69AD7B5994B03D8F980AEA8EA9E2CFF9C3218115CD37AA49F0CC3712205D536` |
| `frontend/src/App.jsx` | `4DE074842173CEF1D425E68F54338F2ADCF016486E26045716DD6DFC3894558F` |
| `frontend/src/components/ConnectorIcon.jsx` | `C696C45A5131295B86995A807735726F00076E33711816956BA70AD6DD338E4C` |
| `frontend/src/components/DocumentReader.jsx` | `5C9349A20772DEFE782B2A0E1508DE632B3751709FF5CFA9DD767EDB9CC38B58` |
| `frontend/src/components/ResilientModalBoundary.jsx` | `47C76E581393AB82BF82EA8BDD74D1A9EDA86F062D69E0EEA59718CEDB594F80` |
| `frontend/src/utils/connectorIconState.js` | `8F25C688F9463030BBF1CB630AE314842112360A8A20712D590BB74DF68B767A` |
| `frontend/src/utils/connectorIconState.test.js` | `CAB4E92685E52CC3EFF5A0054096BEC61507C35BADC2D540CEECDA02DC2768E5` |
| `frontend/src/utils/lazyModalRecovery.js` | `6967B77CADAA76D5E66AD704D8293D6FC47BA96B195E30C91601F9795DD3BEFE` |
| `frontend/src/utils/lazyModalRecovery.test.js` | `CC404127CCDC3762D297D8FC98C957FCE0E53BA575C62B79ACAC0EA1E8245E38` |
| `frontend/src/utils/pb3Optimizations.test.js` | `F2A79E4820FACF74025CB5BCE440230DE884059A93A760CC173336BC27F0308E` |
| `benchmarks/performance/batch3/bench_pb3_v2.mjs` | `7818BEC51A9B66EAFE0404FB0869032DE3DE54AD5F392E55229DB8E3E4F15C53` |
| `benchmarks/performance/batch3/analyze_pb3_v2.py` | `F3B2B78714C4216131C0F3C7A314C28EB3DD35BE79766B3F91F8CF1A8552960B` |
| `benchmarks/performance/batch3/verify_pb3_interactive.mjs` | `7EF06FDD7047FEE188574A583468F08B809DA3A973FEBDCD369F082A792EE4C2` |
| `verify-artifacts/pb3-corr-20261228/fix1_pre_fix_repro.log` | `EC3297D230782C812897E73BDB5AEF2AF7E5A8B748296B942DB4C13D8F973F51` |
| `verify-artifacts/pb3-corr-20261228/baseline_bundle_v2.json` | `0810763C1F4AD2E1C66EA065A54466F71BAC60C27B78646BCFDBCF42B582D9D8` |
| `verify-artifacts/pb3-corr-20261228/optimized_bundle_v2.json` | `54D240248FF82DA95BA6D443BA73E745270C1ABC92E63515429D2D42D7773185` |
| `verify-artifacts/pb3-corr-20261228/raw_samples_v2.jsonl` | `78DDE29395C06F8F67410A581BB78FBA2C716EEB555091140382542C8B3D08C1` |
| `verify-artifacts/pb3-corr-20261228/paired_summary_v2.json` | `E403AE6346F1F35F9D7B2E1AE584900B6F291F71D4291D18F0C2D2F7167A64AD` |
| `verify-artifacts/pb3-corr-20261228/browser_interactive_report.json` | `31D155560629376069AD1BC2086BB95A3D0F26A50903C70AEB51D6E6D17BACC9` |
| `verify-artifacts/pb3-corr-20261228/browser_interactive.log` | `2641F2DF81D6AA57AE5EBD6AF306B5DB5755F43001146977B66ECCAA025CAB03` |
| `verify-artifacts/pb3-corr-20261228/docx_raw_viewer_proof.json` | `1C8C61FB9A255A5E47A0164975970591D65B4718D047D423AA24CFF012E4E033` |
| `verify-artifacts/pb3-corr-20261228/docker_cleanup_listing.txt` | `6D80823215B805271B6723D3C0B1DE8BBA965624CD30007A790168DCC29F25FE` |

*Optional non-PB3 follow-up items:* serve `.docx` uploads with OOXML `Content-Type` / filename in `backend/app/api/v1/documents.py:1675-1681` so `DocxRawViewer` activates automatically on unmodified downloads; add `localStorage.removeItem('ctl_token')` cleanup on cross-tab `AUTH_LOGOUT` in `AuthContext.jsx:209-219`; wire or remove unused `OrganizationSettingsModal` state setter; add `Escape` / `aria-label="Close"` to `HitlEscalationModal`.

---

## 9. Final Modal-Scope Correction (2026-12-29)

Resolves the sole remaining material finding from the targeted final acceptance review in [PERFORMANCE_BATCH_3_INDEPENDENT_ACCEPTANCE.md](PERFORMANCE_BATCH_3_INDEPENDENT_ACCEPTANCE.md) (`HOLD`): *open lazy modals could reload/reopen after logout or organization/workspace transitions because `isOpen` stayed `true` and `ResilientModalBoundary` started a replacement import under the new `scopeKey`.*

### 9.1 Pre-Fix Reproduction & Root Cause

Retained in `verify-artifacts/pb3-modal-scope-20261229/pre_fix_repro.log` (SHA-256 `183434C8...72E1`):
- `controller_loader_calls_after_scope_change: 2` (`runB_status_loaded_automatically: true`): cancelling scope A allowed a new `load()` under scope B when the boundary effect re-ran with `isOpen=true`.
- `app_missing_clears_in_clearProtectedOrgState`: all **10** protected lazy modal/drawer open flags (`isSetupWizardOpen`, `isOrgSettingsModalOpen`, `isRbacModalOpen`, `isRoiModalOpen`, `isDossierModalOpen`, `isWebhookModalOpen`, `isHitlModalOpen`, `isRedTeamModalOpen`, `isMerkleModalOpen`, `inspectorState`) were absent from `clearProtectedOrgState()`.
- `boundary_has_opened_scope_guard: false`: `ResilientModalBoundary` did not track the `openedScopeKey` bound when the modal opened.

### 9.2 Correction Implemented (All 11 Lazy Modals/Drawers Reviewed)

1. **[lazyModalRecovery.js](file:///b:/Trulin/frontend/src/utils/lazyModalRecovery.js):** Added pure `createScopedModalLifecycle(loader, { maxRetries })` wrapping `createRetryableImportController`. It binds each open session (`isOpen: false → true`) exclusively to `openedScopeKey`. Any `scopeKey` mismatch while pending or already rendered immediately cancels the controller, clears `openedScopeKey`, sets `invalidated=true`, blocks both `startLoad()` and `retry()` under any scope (including rapid `A → B → A` transitions), and requires an explicit close (`isOpen=false`) followed by a fresh user open (`isOpen=true`).
2. **[ResilientModalBoundary.jsx](file:///b:/Trulin/frontend/src/components/ResilientModalBoundary.jsx):** Uses `createScopedModalLifecycle` with a synchronous render-time scope check (`syncResult`) so mismatched scopes render `null` immediately before passive effects flush, never start replacement imports, drop stale async completions, and call `onClose()` in an effect so parent state resets cleanly. Preserves accessible loading feedback, Cancel/Escape, bounded Retry, and runtime error containment within unchanged scopes.
3. **[App.jsx](file:///b:/Trulin/frontend/src/App.jsx):** Added centralized `closeScopeBoundModals()` closing all 10 protected lazy modals/drawers (plus clearing `setupWizardTargetOrg` and `merkleSelectedToken`). Called `closeScopeBoundModals()` inside `clearProtectedOrgState()` and synchronously before `authLogout()`. Called `setInspectorState({ isOpen: false, ... })` inside `clearProtectedWorkspaceState()` for workspace switches. `SignInModal` (`isAuthModalOpen`, `scopeKey: auth:${sessionEpoch}`) is intentionally excluded from `closeScopeBoundModals()` so unauthenticated sign-in and session-superseded flows keep working, while still being protected against cross-epoch stale imports by `ResilientModalBoundary`.

### 9.3 Regression Tests, Build & Reuse Decisions

- **[lazyModalRecovery.test.js](file:///b:/Trulin/frontend/src/utils/lazyModalRecovery.test.js):** Added 6 behavior-level tests asserting **both** `loader()` call counts and active/visibility state: (1) `A → B` while pending blocks stale render & prevents load under B, (2) scope change while rendered closes & stays closed, (3) logout during pending load prevents reopen on logout or subsequent login, (4) explicit close then reopen under new authorized scope loads normally, (5) Retry & cancellation work within unchanged scope, (6) rapid `A → B → A` does not revive invalidated open request.
- **`npm.cmd test` (`EXIT=0`):** **`54/54 passed, 0 failed` (`365.95 ms`)** across all 9 frontend test files.
- **`npm.cmd run build` (`EXIT=0`):** **`1,911 modules transformed in 9.95s`**. Entry chunk `index-DRa56-3n.js`: **`241.48 kB` raw / `61.59 kB` gzip** (vs. prior PB3 `239.47 kB` / `61.13 kB`: `+2.01 kB` raw / `+0.46 kB` gzip; vs. baseline `452.30 kB` / `101.39 kB`: **−46.6% raw / −39.3% gzip**).
- **Reuse decisions:**
  - Accepted PB3 v2 paired Chrome benchmark (`raw_samples_v2.jsonl`, `paired_summary_v2.json`) is reused unchanged because this correction adds only a tiny synchronous modal-guard helper (`+0.46 kB` gzip) and modifies zero initial-load, home, or `Documents` execution paths.
  - Accepted PB2 backend verification (`1,670 passed, 0 failed, 10 skipped`, `j7e3f4a5b6c8`) is reused unchanged because `git diff --name-only -- backend/` is empty.

### 9.4 Targeted Real-Chrome Browser Verification (`verify_modal_scope_browser.mjs`)

Run against disposable PostgreSQL 16 (migrated to `j7e3f4a5b6c8`, multi-org user `pb3-scope@example.com` across `PB3 Org Alpha` and `PB3 Org Beta`, both `setup_completed=true`) + real FastAPI + production `frontend/dist`.

The first retained browser run exited `1` because the harness treated a second HTTP request for `RbacMatrixModal` as proof of an explicit reopen. Its screenshot and DOM wait showed the modal reopened, but Chromium reused the fulfilled ES module and issued no second HTTP request. It also failed a blanket zero-403 assertion on two `/v1/chat/sessions` responses during org transitions. The application behavior was not changed in response. A narrowly scoped harness correction separates HTTP request counts from rendered reopening and classifies only transition-window chat-session 403s as expected fail-closed responses; unexpected authorization failures still fail the run.

Corrected targeted rerun: `run_modal_scope_e2e.ps1` exit 0, report `verify-artifacts/pb3-modal-scope-20261229/modal_scope_browser_report.json` (`BD5B17EA...43F3`), log `modal_scope_browser.log` (`BC9A510B...80F5`), cleanup listing `docker_cleanup_listing.txt` (`F1244F71...CD62`), and 7 screenshots. All 7 report checks passed and `page_errors=[]`.

- **Flow 1 - Real org switch while pending (`POST /v1/organizations/{orgB}/switch` -> `200`):** pending overlay cleared; one HTTP chunk request before and after release; no stale modal rendered. Explicit reopen under `PB3 Org Beta` rendered the RBAC modal. The browser counter measures HTTP requests, not JavaScript loader invocations when an ES module is fulfilled; the six behavior-level tests separately prove that scope invalidation blocks replacement loader calls.
- **Flow 2 - Real org switch while already rendered (`POST /v1/organizations/{orgA}/switch` -> `200`):** modal closed and stayed closed; HTTP request total remained one because Chromium reused the loaded module.
- **Flow 3 — Real `Sign Out` while pending (`POST /v1/auth/logout` → `200`):** **`access_token_cleared=true`, `refresh_token_cleared=true`**, `stale_after_logout_release=false`, `stayed_logged_out_after_reload=true`, `auto_reopened_after_relogin=false`, `chunk_calls_after_relogin_before_click=1`, `chunk_calls_after_explicit_open=2` (`real_logout_clears_tokens_and_prevents_reopen=true`).
- **Flow 4 — Abort & `Retry` within unchanged scope:** `retry_within_unchanged_scope_works=true` (`07_retry_recovered_same_scope.png`).
- **Errors & transient 403 note:** `page_errors=[]`. Two `/v1/chat/sessions` 403 responses were tagged inside the real org-switch windows. `handleSwitchOrganization` optimistically updates `activeOrg` before the switch returns a new org-scoped JWT; the backend rejects stale-context requests. This is existing fail-closed tenant behavior, not a PB3 modal regression. There were zero unexpected authorization failures, zero modal endpoint failures, and no cross-tenant data returned.

### 9.5 Hygiene, Cleanup & Updated SHA-256 Manifest

- `HEAD`: `5975c1e22cfbb82fff8298f79ef76b1be96f959b`; `STAGED=0`; `BACKEND_DIFF=0`; `git diff --check` exit `0`; `TOKEN_FILES_COUNT=0`
- Protected components unchanged byte-for-byte (`CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`; `PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`)
- Docker cleanup (`docker_cleanup_listing.txt`): `EXIT=0 MATCH_COUNT=0` across `ps -a`, `network ls`, `volume ls`, and `images` filtered for `pb3-mscope`
- **Product qualification backlog (unchanged):** automatic raw DOCX preview requires OOXML `Content-Type` / `.docx` `Content-Disposition` in `backend/app/api/v1/documents.py:1675-1681` (structured text fallback works; isolated OOXML proof verified `DocxRawViewer` + `docx-vendor`).

| File / Artifact | SHA-256 |
| --- | --- |
| `frontend/src/App.jsx` | `66484C5ECF62F6DB62572DC983DD20CB67EB06EDF99462EA20A2DEC65628C6FA` |
| `frontend/src/components/ResilientModalBoundary.jsx` | `47C76E581393AB82BF82EA8BDD74D1A9EDA86F062D69E0EEA59718CEDB594F80` |
| `frontend/src/utils/lazyModalRecovery.js` | `6967B77CADAA76D5E66AD704D8293D6FC47BA96B195E30C91601F9795DD3BEFE` |
| `frontend/src/utils/lazyModalRecovery.test.js` | `CC404127CCDC3762D297D8FC98C957FCE0E53BA575C62B79ACAC0EA1E8245E38` |
| `benchmarks/performance/batch3/verify_modal_scope_browser.mjs` | `A9D60CF19F42160E109C3674DB2280D6D1335AE97765F2E56734461FE0D23CB4` |
| `verify-artifacts/pb3-modal-scope-20261229/pre_fix_repro.log` | `183434C84CD1EF3C76F00FBBD31D19F6688DF2917F5F58D1DD7F4576113872E1` |
| `verify-artifacts/pb3-modal-scope-20261229/modal_scope_browser_report.json` | `BD5B17EA1DF6A06B2CA54D3DE0E82C0DC77B82EF7E3906E33C654011D60A43F3` |
| `verify-artifacts/pb3-modal-scope-20261229/modal_scope_browser.log` | `BC9A510BBDF1D2909F83007FC7387230456504B9D5BA60A10D81162566A880F5` |
| `verify-artifacts/pb3-modal-scope-20261229/docker_cleanup_listing.txt` | `F1244F71E788C662008763CF7B7871D59C156502EB86E8712D7B4FBB1C3ECD62` |
