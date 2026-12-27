# Trulin — Performance Batch 1 `PB1-F01` Authorization Freshness Correction

**Date:** `2026-12-27`  
**Authoritative Addendum:** [PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md) (preserved verbatim; SHA-256 `AB8BB97A49EE56C3C24A8FFB4E78972B09E8D997D89C668B6DF6C82011E5EAD6`)  
**Founder Decisions Preserved (Not Reopened):**
- `PB1-FD-01` (APPROVED): Retain existing gzip implementation and accept documented CPU/tail-latency trade-offs.
- `PB1-FD-02` (APPROVED): Retain documented identity compatibility override when both `gzip` and `identity` are prohibited (no HTTP `406`).

**Base:** `main` at `3718295332f9c1b8c192a724ea02f7ac0cca9ca5` (`STAGED_COUNT=0`; Alembic head `i6d2e3f4a5b7`; zero backend/middleware/migration/dependency changes; ₹0 spend)  
**Status:** **READY FOR TARGETED INDEPENDENT ACCEPTANCE** *(NOT commit-ready; NOT production-ready; `TR-014`, `TR-015`, `TR-018`, `TR-019` remain OPEN; zero Batch 2–4 work).*

---

## 1. Complete Protected-Context Transition & Async Writer Inventory

| Trigger / Flow | Exact Source Location (`frontend/src/`) | Prior Context → Next Context | Guard Invalidation Timing (Post-Fix) | Pending Request / State Behavior | Recovery / Failure Behavior | Regression Coverage |
|---|---|---|---|---|---|---|
| Primary workspace dropdown | `App.jsx` (`handleSwitchWorkspace`) | `(u, o, wsA, t)` → `(u, o, wsB, t)` | Synchronous via `transitionProtectedContext({ workspaceId })` before `setActiveWorkspace` | Aborts `boot`/`audit`/`sources`, clears `catalogDeduperRef` & protected UI state | Keeps new valid workspace | Chrome Scenarios 2, 3, 5, 6, 7 |
| Cross-tab `WORKSPACE_CHANGED` | `App.jsx` (`BroadcastChannel` listener) | `(u, o, wsA, t)` → `(u, o, null, t)` → `(u, o, wsNext, t)` | Synchronous immediately on event (before `/workspaces` fetch) AND synchronously before `setActiveWorkspace(nextWs)` | Filters same-tab self-echo via `CLIENT_TAB_ID`; aborts & clears stale state; re-checks freshness after `fetch` and `.json()` | Fails closed on non-OK/error; ignored if superseded | Chrome Scenario 5 (`doc 200`, `cat 200`, `audit 403`) |
| Browser history `popstate` (Back / Forward) | `App.jsx` (`handlePopState`) | `(u, o, wsB, t)` → `(u, o, wsA, t)` | Synchronous via `transitionProtectedContext({ workspaceId })` before `setActiveWorkspace` when workspace ID changes | Monotonic epoch rejects stale `A` and `B` replies across `A → B → A` | Same-workspace tab changes preserve valid data | Chrome Scenario 6 (`Back` + `Forward`, `doc 200`, `cat 200`) + unit `A → B → A` |
| Workspace creation & auto-selection | `App.jsx` (`handleCreateWorkspace`) | `(u, o, wsA, t)` → `(u, o, wsNew, t)` | Captures context before `POST`; re-checks freshness after `fetch` & `.json()`; synchronous `transitionProtectedContext` before `setActiveWorkspace(persistedWs)` | Drops stale pre-create `response.json()` and cancels pending controllers | Failed `POST` preserves existing valid workspace | Chrome Scenario 7 (deferred `response.json()` + real modal create) |
| Automatic workspace load / fallback | `App.jsx` (`fetchOrgWorkspaces` Effect #1) | `(u, o, prev, t)` → `(u, o, null, t)` → `(u, o, first/kept, t)` | Synchronous `transitionProtectedContext` before clearing and before selecting `nextWs`; guarded by `wsLoadingRef` | Aborts on cleanup; clones snapshot before attaching `.signal`; re-checks freshness after `fetch` & `.json()` | Keeps empty fail-closed state on non-OK/error | Chrome Scenarios 1, 3, 4 |
| Organization switch dropdown | `App.jsx` (`handleSwitchOrganization`) | `(uA, oA, wsA, t1)` → `(uB, oB, null, t2)` | Synchronous `transitionProtectedContext({ orgId, workspaceId: null })` + `setWorkspaces([])` + `setActiveWorkspace(null)` before `setActiveOrg` | Prevents passive effect re-pushing old org's workspace; avoids racing `fetchHealthAndConflicts` | Error leaves fail-closed state without leaking old org | Chrome Scenario 3 (`cat 200`, `doc 200`, `audit 200`, `audit 401`, `sources 403`) |
| Org creation / setup wizard / org settings / org list sync | `App.jsx` (`handleOrgCreated`, `handleCreateOrganization`, `fetchOrganizations`, `isAuthenticated` effect, `onLaunchSetupWizard`, `onOpenOrgSettings`) | `(u, oOld, wsOld, t)` → `(u, oNew, null, t)` | Synchronous `transitionProtectedContext({ orgId, workspaceId: null })` + `setWorkspaces([])` + `setActiveWorkspace(null)` | Post-`fetch` and post-`.json()` freshness checks on `handleCreateOrganization` and `fetchOrganizations` | Failed create preserves valid org/workspace | Unit + static inventory |
| Sign-in / token replacement / logout / `storage` / `BroadcastChannel` auth | `AuthContext.jsx` (`handleAuthSuccess`, `logout`, `channel.onmessage`, `handleStorage`) | Any prior auth tuple → new tuple or `null` | Synchronous `authTransitionGuard.invalidate(...)`; tags broadcasts with `CLIENT_TAB_ID` so same tab ignores self-echo | Subscriber synchronously syncs `window.trulinWorkspaceId`, aborts controllers, clears deduper | Stale `401`/`200` cannot log out or restore newer session | Chrome Scenarios 4 & 8 |
| Manual `bootEpochRef` effects (unified) | `App.jsx` (Effect #2 & Effect #3) | Sync only when not `wsLoadingRef.current` | Replaced manual `bootEpochRef.current += 1` with unified `transitionProtectedContext` | Eliminates split-brain epoch counters and stale-workspace re-push while `/workspaces` loads | Cleanly fires `fetchHealthAndConflicts` + `fetchAuditLogs` once workspace resolves | Chrome Scenarios 1–8 |
| Protected async writers (post-`.json()` & live workspace check) | `App.jsx` (`fetchCatalogRevalidated`, `fetchLiveDatabaseRecords`, `fetchSources`, `fetchPersonas`, `fetchHealthAndConflicts`, `fetchAuditLogs`, `handleInspectLineage`, `handleResetDemoData`, `handleUpdateSchedule`, `handleDisconnectSource`, `fetchChatSessions`) | Captured `{ epoch, userId, orgId, workspaceId, token, signal }` | `isProtectedResponseFresh(captured, authTransitionGuard, window.trulinWorkspaceId)` after `fetch`, after `response.json()`, and before every state write (including `401`/`403`/`404` clear paths) | Prevents stale `200` restore AND stale `401`/`403`/`404` clear; `fetchHealthAndConflicts` never leaks old org's closure `activeWorkspace` | Current-context responses update state normally | Unit + Chrome Scenarios 1–8 |

---

## 2. Root Causes Discovered & Additional Real Bugs Caught During Verification

1. **Missing synchronous invalidation on non-dropdown workspace transitions (`PB1-F01`):** Cross-tab `WORKSPACE_CHANGED`, browser-history `popstate`, workspace creation/auto-selection, automatic workspace load/fallback, and org-creation/fetch paths previously mutated React state without calling `authTransitionGuard.invalidate(...)` first.
2. **Post-JSON live workspace divergence & stale denial handling:** Response continuations checked `isResponseFresh(captured, guard.getSnapshot())` without verifying `window.trulinWorkspaceId` after `response.json()`; `fetchCatalogRevalidated` lacked post-`.json()` checks; non-OK `401`/`403` clear branches in `fetchLiveDatabaseRecords` / `fetchSources` did not re-verify freshness before calling `clearProtectedWorkspaceState()`.
3. **Divergent manual `bootEpochRef` increments & closure leak:** Two `useEffect` hooks incremented `bootEpochRef.current` directly instead of delegating to `authTransitionGuard`; `fetchHealthAndConflicts` read closure `activeWorkspace?.id` across org switches.
4. **Real `BroadcastChannel` self-echo bug caught by live Chrome E2E:** `broadcastSyncEvent()` created a fresh `BroadcastChannel('ctl_sync_channel')` per post, causing separate listener instances in the **same** tab to receive self-echoed `AUTH_LOGIN` and `WORKSPACE_CHANGED` messages. That echo bumped `authTransitionGuard.epoch` mid-flight and caused legitimate `200` `/workspaces` responses to be dropped. Fixed via per-tab `CLIENT_TAB_ID` in `batchLoader.js` filtered in both `AuthContext.jsx` and `App.jsx`.
5. **Real org-switch / `AUTH_LOGIN` passive-effect race caught by live Chrome E2E:** Switching orgs or receiving `AUTH_LOGIN` invalidated `workspaceId: null` before React flushed `activeWorkspace` to `null`. Passive Effect #2 and Effect #3 saw the stale `activeWorkspace` and re-pushed it into `authTransitionGuard`, bumping `epoch` (e.g., `31 → 34`) and dropping `/workspaces`. Fixed by clearing `workspaces`/`activeWorkspace` synchronously on org switches and guarding Effect #2 and Effect #3 with `wsLoadingRef.current`.
6. **Guard state mutation hygiene:** `wsReqSnap` and `bcSnap` previously mutated `authTransitionGuard`'s returned internal state object when attaching `.signal`; now shallow-cloned before adding `.signal`.

---

## 3. Architectural Correction

- [batchLoader.js](file:///b:/Trulin/frontend/src/utils/batchLoader.js): Added `CLIENT_TAB_ID`, `normalizeWorkspaceId()`, `captureAuthContext()`, and `isProtectedResponseFresh()`; extended `isResponseFresh(captured, current, liveWorkspaceId)` to fail closed on live-workspace mismatch and normalize `'all'` to `null`.
- [App.jsx](file:///b:/Trulin/frontend/src/App.jsx): Centralized transitions into `transitionProtectedContext(nextScope, { clearState })` backed strictly by `authTransitionGuard.invalidate(...)` (updating `window.trulinWorkspaceId`, `bootEpochRef`, `authSnapshotRef`, aborting `boot`/`audit`/`sources`, clearing `catalogDeduperRef`, and clearing rendered protected state on real transitions). Synced `window.trulinWorkspaceId` inside the `authTransitionGuard` subscriber. Guarded all affected async writers after both `fetch()` and `response.json()`.
- [AuthContext.jsx](file:///b:/Trulin/frontend/src/context/AuthContext.jsx): Tagged `broadcastSyncEvent` payloads with `CLIENT_TAB_ID` and ignored same-tab echoes in `channel.onmessage`.

No new state-management framework was introduced; no unrelated backend, gzip, negotiation, `Server-Timing`, benchmark, comparator, connector, migration, or protected component files were modified.

---

## 4. Before / After Regression Proof

- **Pre-fix checks (executed before editing):** Confirmed 12/13 structural/behavioral checks directly on pre-fix `App.jsx` & `batchLoader.js` (line `1622` held the manual `bootEpochRef.current += 1` just above the inspected slice), including dynamic proof `runtime_guard_only_misses_live_ws_divergence: true` (`isResponseFresh(captured, guard.getSnapshot()) === true` even when `liveWindowWorkspaceId === 'w2' !== 'w1'`).
- **Post-fix unit/helper tests:**
  - `npm.cmd test`: **`19/19 passed`** (`FE_TEST_EXIT=0`, `545.93ms`).
  - `node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js`: **`11/11 passed`** (`HELPER_TEST_EXIT=0`, `432.58ms`), including rapid `A → B → A` generation rejection, post-JSON `liveWorkspaceId` divergence rejection, `'all'` normalization, and stale `200`/`401`/`403`/`404` non-mutation.
- **Production build:** `npm.cmd run build` exited `0` (`1,908` modules, `index-cfVP1n55.js` `436.99 kB` / `97.45 kB` gzip; existing `pdf-vendor` `500.16 kB` chunk advisory unchanged).

---

## 5. Fresh Durable Chrome E2E Evidence (`8/8 PASSED`)

- **Command:** `.\scripts\run_pb1_browser_e2e.ps1 -ProjectName "trulin-e2e-pb1f01-20261227k" -DisposableDb "trulin_test_fresh_2612271211" -OutputDir "verify-artifacts\pb1-f01-transition-20261227\browser"`
- **Result:** **`PB1_MULTIORG_EXIT=0`**, `all_passed: true`, `page_errors: 0`, `unexpected_console_errors: 0`, `http_5xx: 0`.
- **Report:** `verify-artifacts/pb1-f01-transition-20261227/browser/pb1-multiorg-report.json` (SHA-256 `DF2B5E9AAD8365D4DDDA041FB634F793023ECEF9588D126CB23237E5510C65D5`).
- **All 8 Scenarios Verified:**
  1. `org_a_initial_load`: `true` (`PB1_ORG_A_DOC_SENTINEL` visible, no Org B leak).
  2. `pb1_f02_catalog_revalidation_after_completion`: `true` (`hits: 1 → 2 → 3`, `completed: 1 → 2 → 3`).
  3. `pb1_f03_real_multiorg_ui_isolation`: `true` (all 5 held Org A replies delivered while Org B active: `cat 200`, `doc 200`, `audit 200`, `audit 401`, `sources 403`; Org B token preserved, zero stale leak, return `6 → 7`).
  4. `pb1_f01_token_replacement_late_200_and_401`: `true` (delivered `200` & `401`, new token preserved).
  5. `pb1_f01_crosstab_workspace_changed`: `true` (all 3 held `Beta` replies delivered including `403`, switched cleanly to `Alpha Policy`, `PB1_ORG_A_DOC_SENTINEL` positive control passed).
  6. `pb1_f01_popstate_back_forward`: `true` (pathname-crossing `Documents` ↔ `Dashboard` history entries, real `window.history.back()` / `forward()`, both stale `Beta` `200`s delivered and rejected, `PB1_ORG_A_DOC_SENTINEL` visible on Back, `Beta Engineering` active on Forward).
  7. `pb1_f01_workspace_create_and_deferred_json`: `true` (real modal created `PB1 Created WS 8517` and auto-selected it; deferred pre-create `response.json()` resolved afterward and was rejected with `0` stale bleed).
  8. `pb1_f01_real_ui_sign_out_late_200`: `true` (real UI Sign Out clicked, late `200` delivered, token cleared, Sign In rendered).

---

## 6. Comparator & Full Disposable Backend Verification

- **Comparator self-test:** `python benchmarks/performance/batch1/compare_responses.py --self-test` → **`12/12 passed`** (`COMPARATOR_EXIT=0`).
- **Canonical backend verifier:** `.\scripts\verify_backend.ps1 -ProjectName "trulin-verify-pb1f01-20261227" -DisposableDb "trulin_test_fresh_2612271220" -OutputDir "verify-artifacts\pb1-f01-transition-20261227\backend-verify"`
  - `MIGRATIONS_EXIT=0` (`i6d2e3f4a5b7 (head)`, `No new upgrade operations detected.`).
  - `COLLECT_EXIT=0` (`1,629` nodes; `TEST_INVENTORY_SHA256=F66D1F5116DE4FF71FCEE6B3B8648675D5F81D0E0A1F548EE9000312B59FB705`).
  - **`PYTEST_EXIT=0`: `1,619 passed, 10 skipped, 5 warnings, 5 subtests passed in 145.09s`**.
  - `fingerprint.txt`: `4B75C4F6F21EEF9D7804A38CAE128CD3250EB9FB3ED017598615F6972D0524E9`
  - `pytest_run.log`: `9A67C8A88ACF1836E72B8135AE8953F07CAAB8866EE05A07D7C4072804075CEF`
  - `migrations.log`: `3AFE83A8D7995F829884DEA7F11B3B49B088369E591890A78ACFDF0647279E8C`
- **Retained benchmark evidence (not re-executed — no backend/gzip/timing/comparator files changed):** Pooled `A / B / C` evidence from `verify-artifacts/pb1-final-targeted-20261227/benchmarks/summary.json` (`3,900` requests, `0` errors, `13/13` equivalence) remains unchanged and accepted under `PB1-FD-01`.

---

## 7. Repository Integrity, Protected Hashes & Cleanup

- **Branch / HEAD:** `main` / `3718295332f9c1b8c192a724ea02f7ac0cca9ca5` | **Staged:** `0` | **`git diff --check`:** exit `0`.
- **Source fingerprint (`frontend/src`, `frontend/e2e`, `backend/app`, 393 files):**
  - Before: `D3240667BD1824E938EA87DA4642ECA2E7D61F9F912384E297888537093735EF`
  - After: `B6A6EFBB13A879E81D5403C76F2C0B775EE9EE32DC5C00D0A2CE07DB3D5D4A5C`
- **Protected components (unchanged):**
  - `CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`
  - `PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`
- **All 4 prior independent audit reports (unchanged verbatim):**
  - `PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md`: `EBC9F8B51C104221A7FA9C7A1DCB4F7CC74EE31E870965B79813BA6CEA69C574`
  - `PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md`: `1EA441A42AB6DC996D9E66306BC8088D014F8B5012A3DE671BA989DBC90B0196`
  - `PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md`: `B5FA39DC30516F457A9EEFC613CE724A0DDBDDB9D5A2157C5A29C101294CAF43`
  - `PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md`: `AB8BB97A49EE56C3C24A8FFB4E78972B09E8D997D89C668B6DF6C82011E5EAD6`
- **Cleanup:** `0` lingering containers, volumes, networks, or images matching `trulin-verify-pb1f01*` or `trulin-e2e-pb1f01*`; `0` `.token` files under `verify-artifacts/pb1-f01-transition-20261227/`.
- **New path introduced:** `docs/PERFORMANCE_BATCH_1_F01_TRANSITION_CORRECTION.md` (`39 → 40` worktree paths total).

---

## 8. Residual Risks, Open Items & Independent Acceptance Instructions

- **Residual risks:** Same-pathname workspace switches in `App.jsx` continue using `history.replaceState`, so browser Back/Forward across workspaces occurs on cross-pathname history entries (exercised in Scenario 6). No push-based instantaneous revocation on idle screens without a request/sync event.
- **Open items (not closed):** `TR-014`, `TR-015`, `TR-018`, `TR-019` remain open; production readiness is **NOT READY**; commit approval is **NOT GRANTED**.
- **Exact independent acceptance commands:**
  1. `Push-Location frontend; npm.cmd test; node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js; npm.cmd run build; Pop-Location`
  2. `python benchmarks/performance/batch1/compare_responses.py --self-test`
  3. `.\scripts\run_pb1_browser_e2e.ps1` *(or equivalent Node/Docker invocation if PowerShell execution policy restricts `.ps1`)*
  4. `.\scripts\verify_backend.ps1` *(or equivalent `docker-compose.test.yml` build + `alembic upgrade head && alembic current && alembic check` + `pytest tests --ignore=tests/e2e`)*
