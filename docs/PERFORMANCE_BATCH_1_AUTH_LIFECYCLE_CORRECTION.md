# Performance Batch 1 — `PB1-F01` Consolidated Authorization Lifecycle Correction

**Date:** 2026-12-27
**Repository:** `B:\Trulin`
**Branch:** `main`
**HEAD:** `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`
**Alembic head:** `i6d2e3f4a5b7` (zero migrations added; zero backend/middleware/benchmark changes)
**Authoritative audit input:** [PERFORMANCE_BATCH_1_F01_INDEPENDENT_ACCEPTANCE.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_F01_INDEPENDENT_ACCEPTANCE.md) (verdict: `HOLD — MATERIAL CORRECTIVE IMPLEMENTATION REQUIRED`)
**Founder decisions:** `PB1-FD-01` and `PB1-FD-02` preserved approved and unchanged.
**Additional expenditure:** ₹0.

---

## 1. Verdict

**READY FOR TARGETED INDEPENDENT ACCEPTANCE**

All three material authorization lifecycle defects (**A1**, **A2**, **A3**) and the runtime browser evidence gaps (**B1**, **B2** fingerprint omission) identified in `docs/PERFORMANCE_BATCH_1_F01_INDEPENDENT_ACCEPTANCE.md` have been corrected and verified with fresh unit, build, comparator, 11-scenario Chrome E2E, and canonical Docker backend runs.

This report does **not** grant independent acceptance, commit approval, or production readiness. `TR-014`, `TR-015`, `TR-018`, and `TR-019` remain open. Zero Batch 2–4 work was performed.

---

## 2. Finding Reconciliation (`A1`–`A3`, `B1`, `B2`)

| Finding | Classification | Summary | Resolution Status |
|---|---|---|---|
| **A1** | Material security/correctness | Stale `/v1/auth/me`, `refreshSessionToken()`, and `refreshMyOrganizations()` responses could overwrite a newer session or log out a newer token after replacement/logout/cross-tab auth change. | **Fixed.** Added `createSessionLifecycleTracker()` / `sessionLifecycle` in `batchLoader.js` decoupled from workspace switches; wired `verifyAbortRef`, `orgsAbortRef`, and `abortSessionRequests()` in `AuthContext.jsx` with `sessionLifecycle.capture()` / `isCurrent()` checks after every `fetch()`, `Promise.all()`, and `res.json()`, and before every state/`localStorage` write, refresh, or logout. |
| **A2** | Material tenant-context correctness | `clearProtectedWorkspaceState()` omitted organization-scoped `auditSummary` and `personas`, allowing prior org metrics/member lists to remain rendered during org switch or after a failed/denied response. | **Fixed.** Added `EMPTY_AUDIT_SUMMARY`, `auditSummaryOrgId`, `personasOrgId`, derived `visibleAuditSummary` and `visiblePersonas`, and `clearProtectedOrgState()` invoked synchronously by `transitionProtectedContext()` on any `userId`, `orgId`, or `token` change. Removed `DEFAULT_ENTERPRISE_PERSONAS` fallback from initial state and `UserProfileStudio`. Reset both on non-OK (`401`/`403`/`404`/etc.) and network errors. |
| **A3** | Material functional correctness | Unowned boolean `wsLoadingRef` could remain stranded `true` when cross-tab `WORKSPACE_CHANGED` superseded an in-flight `/workspaces` request, suppressing Effect #3 health/conflict/audit loads. | **Fixed.** Added `createRequestOwner()` in `batchLoader.js` and replaced `wsLoadingRef` with `wsLoadOwnerRef` in `App.jsx`. Both `fetchOrgWorkspaces` and cross-tab `WORKSPACE_CHANGED` acquire an explicit ownership ID, verify `isActive(id)`, and release **only** their own ID on completion, cancellation, supersession, and effect cleanup. |
| **B1** | Material evidence gap | Prior 8-scenario Chrome suite lacked a real second browser page for `BroadcastChannel`, delayed stale `404` writer test, stale `/v1/auth/me` success/denial & `my-organizations` tests, `auditSummary`/`personas` retention checks, and overlapping workspace-load recovery. | **Fixed.** Expanded `frontend/e2e/pb1_security_and_multiorg.mjs` to **11 real-path Chrome scenarios**, including an actual second browser tab (`context.newPage()`), delayed `404` in multi-org UI switch, stale `/v1/auth/me` `200`/`401`/`403`/`404` + `my-organizations` hold + current-session `401` positive control, Org A→B `auditSummary`/`users` `404` retention check, and real second-tab `BroadcastChannel` overlap + recovery. |
| **B2** | Runner fingerprint omission / host policy | `scripts/run_pb1_browser_e2e.ps1` hashed `backend/app` and `frontend/src` but omitted `frontend/e2e`. Host `Restricted` policy caveat applies only where policy blocks `.ps1` execution. | **Fixed (fingerprint).** Updated `scripts/run_pb1_browser_e2e.ps1` line 43 to include `frontend\e2e` (393 files). Note: On hosts with `Restricted` PowerShell execution policy, equivalent direct invocation remains required without altering policy. |

---

## 3. Root Causes and Lifecycle Invariants

1. **Session ownership (`sessionLifecycle`):**
   - `sessionEpoch` increments synchronously on token replacement, relogin, logout, `SESSION_SUPERSEDED`, `AUTH_LOGIN`, `AUTH_LOGOUT`, and cross-tab `storage` token mutations.
   - Intentionally **decoupled** from `authTransitionGuard` workspace switches so legitimate same-session `/v1/auth/me` and `refreshMyOrganizations()` responses survive workspace changes while dying immediately when the session changes.
2. **Context ownership (`authTransitionGuard` + `transitionProtectedContext`):**
   - Workspace transitions clear workspace-scoped state; organization/user/token transitions additionally invoke `clearProtectedOrgState()` synchronously before React commits.
   - Derived `visibleAuditSummary` and `visiblePersonas` compare `auditSummaryOrgId === activeOrg?.id` and `personasOrgId === activeOrg?.id`, guaranteeing zero stale-org render even across intermediate React frames.
   - Note: The `"100% SHA-256"` / `"Tamper-Evident Chain"` text on the Audit Crypto Signatures card (`App.jsx:4766–4772`) is pre-existing static UI copy, not organization data from `auditSummary`.
3. **Request ownership (`createRequestOwner`):**
   - `begin()` supersedes prior owners by issuing a monotonically increasing numeric ID; `release(id)` is a no-op if a newer owner has taken over; `hasActive()` gates passive Effects #2 and #3; `clear()` resets ownership when `!activeOrg?.id`.
4. **Pre-fix vs post-fix verification note:**
   - Before editing, a Node source-inspection script verified `12/12` structural/event-order defect conditions (`A1_verify_session_no_abort_or_guard`, `A1_verify_session_writes_without_freshness`, `A1_verify_session_denial_logs_out_without_freshness`, `A1_refresh_session_token_no_ownership`, `A1_refresh_my_orgs_no_ownership`, `A2_clear_workspace_omits_audit_summary`, `A2_clear_workspace_omits_personas`, `A2_audit_summary_has_no_org_binding`, `A2_personas_has_no_org_binding`, `A3_ws_loading_is_unowned_boolean`, `A3_bc_workspace_changed_never_releases_ws_loading`, `A3_stale_early_return_strands_ws_loading`). These pre-fix checks were **static/structural event-order checks**, not live server reproductions prior to editing. Post-fix behavior **was** dynamically verified against the live disposable stack in real Chrome across all 11 scenarios.

---

## 4. Complete Ownership & Transition Inventory

| Mechanism / Handler | File & Key Lines | Scope / Owner | Invalidates / Aborts | Clears Protected State | Post-Await Freshness Guard |
|---|---|---|---|---|---|
| `createRequestOwner()` | `batchLoader.js:118` | Explicit workspace-load owner | `begin()` supersedes prior ID; `release(id)` owner-scoped; `clear()` resets | N/A (helper) | `isActive(id)` / `hasActive()` |
| `createSessionLifecycleTracker()` / `sessionLifecycle` | `batchLoader.js:156, 204` | Session (`token`, `userId`, `sessionEpoch`) | `invalidate()` bumps epoch; decoupled from workspace switch | N/A (helper) | `isCurrent(captured, liveToken)` |
| `abortSessionRequests()` | `AuthContext.jsx:135` | `verifyAbortRef` & `orgsAbortRef` | Aborts active `/v1/auth/me` and org-refresh requests | Paired with `sessionLifecycle.invalidate()` | N/A |
| `BroadcastChannel` (`AUTH_LOGIN`, `AUTH_LOGOUT`, `SESSION_SUPERSEDED`) | `AuthContext.jsx:168–205` | Session (ignores same `CLIENT_TAB_ID`) | Calls `abortSessionRequests()` + `sessionLifecycle.invalidate()` | Clears auth/session/invitations/simulatedRole | N/A |
| `handleStorage` (`ctl_token` cleared/changed) | `AuthContext.jsx:214–236` | Session | Calls `abortSessionRequests()` + `sessionLifecycle.invalidate()` | Clears auth state on removal | N/A |
| `handleAuthSuccess` | `AuthContext.jsx:505–508` | Session | Calls `abortSessionRequests()` + `sessionLifecycle.invalidate(nextToken, nextUserId)` | Transitions auth identity | N/A |
| `logout` | `AuthContext.jsx:844–870` | Session | Calls `abortSessionRequests()` + `sessionLifecycle.invalidate(null, null)` | Clears token/user/org/invitations/simulatedRole | N/A |
| `verifySession` (`/v1/auth/me`) | `AuthContext.jsx:379–441` | `verifyAbortRef` + `sessionLifecycle.capture()` | Cancelled on cleanup/session change | Delegates to `logout(false)` only if still current | After `fetch()`, after `res.json()` (200 & 401/403/404), before writes/notice/refresh/logout |
| `refreshSessionToken(expectedSession)` | `AuthContext.jsx:344–362` | `expectedSession` or captured snapshot | Superseded by session change | N/A | After `fetch()` & `res.json()` before `handleAuthSuccess` |
| `refreshMyOrganizations(opts)` | `AuthContext.jsx:768–781+` | `orgsAbortRef` + `sessionLifecycle.capture()` | Superseded by session change | Clears on `401`/`403`/`404` when current | After `Promise.all` & every `res.json()` |
| `switchOrganization` / `acceptInvitation` | `AuthContext.jsx:660–694, 725–764` | `sessionLifecycle.capture()` | Superseded by session change | Rebinds via `handleAuthSuccess` | After `fetch()` & `res.json()` before `handleAuthSuccess` |
| `transitionProtectedContext` | `App.jsx:1125–1156` | `authTransitionGuard` | Synchronous guard bump | Workspace switch → `clearProtectedWorkspaceState()`; org/user/token change → `clearProtectedOrgState()` | Returns fresh snapshot |
| `wsLoadOwnerRef` (Effect #1 & `WORKSPACE_CHANGED`) | `App.jsx:1117, 1180–1211+` | `createRequestOwner()` | `begin()` supersedes prior load; `clear()` when `!activeOrg?.id` | Releases only its own `loadId` before `setActiveWorkspace` & in `finally`/cleanup | `isActive(loadId)` + `isProtectedResponseFresh(..., window.trulinWorkspaceId)` |
| Effect #2 / Effect #3 | `App.jsx:2687` | Guarded by `wsLoadOwnerRef.current.hasActive()` | Skips auto-push while owned workspace load is active | Clears on missing workspace | `isProtectedResponseFresh` |
| `clearProtectedOrgState()` | `App.jsx:1731–1750` | Org/user/token boundary | Calls `clearProtectedWorkspaceState()` | Resets `auditSummary`, `auditSummaryOrgId`, `personas`, `personasOrgId`, `activePersona`, `chatSessions`, `activeChatSessionId`, `playgroundResult`, `mcpInvocationResult`, `ingestedDoc`, `extractedClaims`, `isLineageModalOpen`, `merkleSelectedToken`, `testConnectionResult`, `discoveryError` | Derived `visibleAuditSummary` / `visiblePersonas` enforce `=== activeOrg?.id` |
| `fetchPersonas` / `fetchAuditSummary` | `App.jsx:1976–2007, 3010–3021` | `orgId` + `captured` | Resets state & org-ID stamps on non-OK/network error | Clears org state on auth denial when current | Stamps `personasOrgId` / `auditSummaryOrgId` only when fresh |

---

## 5. Changed-File Inventory (This Correction Only)

Only frontend authorization lifecycle code, unit tests, E2E harness, browser runner fingerprint, and docs were modified. Zero backend, migration, middleware, comparator, benchmark, or protected component files were touched.

- `frontend/src/utils/batchLoader.js`
- `frontend/src/utils/batchLoader.test.js`
- `frontend/src/context/AuthContext.jsx`
- `frontend/src/App.jsx`
- `frontend/e2e/pb1_security_and_multiorg.mjs`
- `scripts/run_pb1_browser_e2e.ps1`
- `docs/PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_CORRECTION.md` (new)
- `docs/DEVELOPMENT_STATUS.md` (prepended section; prior entries preserved verbatim)

Working-tree inventory: **`42` paths** (`10` modified tracked + `32` untracked; **`0` staged**).

---

## 6. Fresh Verification Results

| Check | Command / Evidence | Result |
|---|---|---|
| E2E syntax | `node --check frontend/e2e/pb1_security_and_multiorg.mjs` | Exit `0` |
| Frontend test suite | `npm.cmd test` (`frontend/`) | **`19/19 passed`**, exit `0` (`154.76 ms`) |
| Batch 1 helper unit tests | `node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js` | **`13/13 passed`**, exit `0` (`93.81 ms`; includes A1 `sessionLifecycle` and A3 `createRequestOwner` tests) |
| Frontend production build | `npm.cmd run build` (`frontend/`) | Exit `0` (`1,908` modules, `4.39 s`, `index-BfnJrptn.js` `439.87 kB` / `98.12 kB` gzip; pre-existing `pdf-vendor` `500.16 kB` warning unchanged) |
| Comparator controls | `python benchmarks/performance/batch1/compare_responses.py --self-test` | **`12/12 passed`**, exit `0` |
| **Durable 11-scenario Chrome E2E** | `verify-artifacts\pb1-auth-lifecycle-20261227\browser\pb1-multiorg-report.json` (`trulin-e2e-pb1lc-20261227` / `trulin_test_fresh_2612271320`) | **`11/11 passed`** (`all_passed: true`, `PB1_MULTIORG_EXIT=0`, `0` page errors, `0` unexpected console errors, `0` HTTP 5xx) |
| **Canonical Docker backend verifier** | `.\scripts\verify_backend.ps1 -ProjectName "trulin-verify-pb1lc-20261227" -DisposableDb "trulin_test_fresh_2612271330" -OutputDir "verify-artifacts\pb1-auth-lifecycle-20261227\backend-verify"` | **`1,619 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests passed in 114.96s`** (`MIGRATIONS_EXIT=0`, `COLLECT_EXIT=0`, `PYTEST_EXIT=0`; `i6d2e3f4a5b7 (head)`, `alembic check`: `No new upgrade operations detected.`) |
| Whitespace check | `git diff --check` | Exit `0` |
| Pooled `A/B/C` benchmark | Retained (zero backend/middleware/migration/benchmark changes) | Historical `3,900` reqs, `0` HTTP errors, `13/13` equivalence for `B` & `C` vs pinned `3718295332f9c1b8c192a724ea02f7ac0cca9ca5` |

### Exact 11-Scenario Browser Assertions (`pb1-multiorg-report.json`)

1. `org_a_initial_load`: `passed: true`, `shows_org_a_sentinel: true`, `leaked_org_b_sentinel: false`.
2. `pb1_f02_catalog_revalidation_after_completion`: `passed: true`, hits `1 → 2 → 3` (`inFlight: 0`, `completed: 1/2/3`).
3. `pb1_f03_real_multiorg_ui_isolation`: `passed: true`, held 6 Org A replies including **`org_a_late_cat_404`**; all 6 delivered after switching to Org B (`delivered_late_cat_404: true`); `org_b_token_preserved: true`, `org_a_stale_reappeared: false`, returned to Org A (`hits 6 → 7`).
4. `pb1_f01_token_replacement_late_200_and_401`: `passed: true`, `delivered_200: true`, `delivered_401: true`, `new_token_preserved: true`.
5. `pb1_f01_crosstab_workspace_changed`: `passed: true`, `delivered_late_doc_200/cat_200/audit_403: true`, `token_preserved: true`, `positive_control_org_a_doc: true`.
6. `pb1_f01_popstate_back_forward`: `passed: true`, `delivered_late_doc_200/cat_200: true`, `back_positive_control: true`, `forward_workspace_title: "Active Workspace: Beta Engineering"`.
7. `pb1_f01_workspace_create_and_deferred_json`: `passed: true`, `deferred_json_delivered: true`, `stale_json_sentinel_rendered: false`.
8. **`a1_stale_auth_me_and_org_refresh`**: `passed: true`, `stale_me_200_delivered: true`, `stale_me_200_overwrote_user: false`, `stale_orgs_200_delivered: true`, `stale_orgs_200_overwrote_orgs: false`, stale denials `401`/`403`/`404` all `delivered: true`, `new_token_preserved: true`, `logged_out: false`; **`current_session_401_logged_out: true`** (positive fail-closed control).
9. **`a2_org_audit_summary_and_personas_cleared`**: `passed: true`, `saw_org_a_summary_77777: true`, `leaked_while_org_b_pending: false`, `org_b_summary_404_resolved: true`, `org_b_users_404_resolved: true`, `leaked_after_org_b_404: false` (visually confirmed in `07_a2_org_b_audit_cleared.png`: Org B KPI cards show `0`, `0%`, `0`, `$0`, `0 ms` with `PB1_ORG_B_AUDIT_SENTINEL` in the table).
10. **`a3_real_second_tab_overlap_and_recovery`**: `passed: true`, real second browser page (`context.newPage()`) triggered genuine `BroadcastChannel` `WORKSPACE_CHANGED` while Tab 1's initial `/workspaces` was held (`superseded_init_hold_delivered: true`, `tab1_title_after_stale_init: "Active Workspace: Beta Engineering"`, `recovered_and_loaded_org_a_doc: true`, visually confirmed in `08_a3_real_second_tab_recovery.png`).
11. `pb1_f01_real_ui_sign_out_late_200`: `passed: true`, `clicked_ui_sign_out: true`, `delivered_after_sign_out: true`, `token_cleared: true`, `shows_sign_in: true`, `stale_sentinel_rendered: false`.

---

## 7. Fingerprints, Protected Files, and Artifact SHA-256 Hashes

### Source & Collection Fingerprints
- **3-directory source fingerprint** (`backend/app`, `frontend/src`, `frontend/e2e`, `393` files, sorted by relative path — matches `scripts/run_pb1_browser_e2e.ps1` and `pb1-multiorg-report.json`):
  - Before: `B6A6EFBB13A879E81D5403C76F2C0B775EE9EE32DC5C00D0A2CE07DB3D5D4A5C`
  - After: `72CA35F57573D68A8618CBAF42A8588D3582BECECB748C05BDC4592FB85AF754`
- **Canonical backend verifier fingerprints** (`verify-artifacts\pb1-auth-lifecycle-20261227\backend-verify`):
  - `GIT_STATUS_SHA256`: `1786246E3749A86DA49A4D451BC62EF848F12E594877F03D3CAE28916BB19338`
  - `EXEC_SOURCE_SHA256`: `49F41CB4714E05159563EEB938D26DA61A21D4E998FCB1468479360533FF7A8B` (`412` files)
  - `TEST_FIXTURE_SHA256`: `34CE1CB11CB7E156546894975E676954DD4F214F56077B7BCBCFEE3F35D0508B` (`971` files)
  - `TEST_DOCS_SHA256`: `867B192FCE911408C2932281141CA2B3A90CEDCF420D2832A8DEB530072C4B31` (`46` files)
  - `DEPENDENCY_SHA256`: `7F94451FA384C96BF553397813279D36FCCC941904B5059077AF1BCAECC32241` (`13` files)
  - `SOURCE_CONTENT_SHA256`: `F103AC70EA92FDB19B62C9F369E0252DE78911F50EA3A739C1D7D84DE63F7531` (`1,442` files)
  - `TEST_INVENTORY_SHA256`: `F66D1F5116DE4FF71FCEE6B3B8648675D5F81D0E0A1F548EE9000312B59FB705` (`1,629` nodes)

### Protected Components & All 5 Prior Independent Audit Reports (Unchanged Byte-for-Byte)
- `frontend/src/components/CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`
- `frontend/src/components/PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`
- `docs/PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md`: `EBC9F8B51C104221A7FA9C7A1DCB4F7CC74EE31E870965B79813BA6CEA69C574`
- `docs/PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md`: `1EA441A42AB6DC996D9E66306BC8088D014F8B5012A3DE671BA989DBC90B0196`
- `docs/PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md`: `B5FA39DC30516F457A9EEFC613CE724A0DDBDDB9D5A2157C5A29C101294CAF43`
- `docs/PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md`: `AB8BB97A49EE56C3C24A8FFB4E78972B09E8D997D89C668B6DF6C82011E5EAD6`
- `docs/PERFORMANCE_BATCH_1_F01_INDEPENDENT_ACCEPTANCE.md`: `28183C4C86287429EA1ED2779F06A9D7C1CABA4FD527762CCC5FAE4C484095E2`

### New Evidence Artifacts (`verify-artifacts\pb1-auth-lifecycle-20261227\`)
- `browser/pb1-multiorg-report.json`: `FE367C3EC033778302A1A84DE7455004B09096B7CC278D9BA0654D6BCE27B189`
- `browser/migrations.log`: `C771A1994EAEE364F425D730CF744AA2D920C28C9B14A0F06427926F52E3C050`
- `browser/07_a2_org_b_audit_cleared.png`: `22F0B769CD0926E5CA84B5EDEFD0AD3E7687F27D3F3C9FCF486355D27D0E7205`
- `browser/08_a3_real_second_tab_recovery.png`: `3AF9CBAD17AF21751D0C591503DC907A1FFB96601061E62C7C8F5E5AB0FAB7F9`
- `backend-verify/fingerprint.txt`: `EE651748BD41BF505E20F8A390B23F59B872D37D678D5500CD3BC28932A8103B`
- `backend-verify/migrations.log`: `2FEBA62F78B18C5DA56E823517EF905C613151D1FBCC457CF6B9E1FD9328159D`
- `backend-verify/pytest_collect.log`: `3D5DF2D082FE690D891B231DECD785DB0DF6932D20385266526D70CBCB6D1961`
- `backend-verify/pytest_run.log`: `30E4773E38E431E68E6C08A75D43FF6EE6CDBADF799C034AFBB95C9331615F79`
- `backend-verify/source_manifest.sha256`: `AEB944401642633F7A0AC4BCC907BD59F5A0800F966CC4DDF86CB3D3989FF4A5`

---

## 8. Cleanup

- `docker volume rm trulin-verify-pb1lc-20261227_test_tmp`: `VOL_RM_EXIT=0`.
- `docker rmi trulin-verify-pb1lc-20261227-backend-tests:latest`: `IMG_RM_EXIT=0`.
- Remaining `pb1lc` Docker resources: `0` containers, `0` networks, `0` volumes, `0` images.
- Remaining `.token` files under `verify-artifacts\pb1-auth-lifecycle-20261227`: `0`.
- Unrelated prior-audit Docker resources (e.g., `trulin-verify-pb1audit-20261227*`) were left untouched.

---

## 9. Limitations & Open Items

- Pre-fix `A1`–`A3` evidence was established structurally/event-order via Node assertions rather than dynamic live-server reproduction prior to editing.
- The 10 backend skips remain unchanged (`2` DOC-057 seeded-DB, `7` absent-corpus, `1` optional `browserstack.local` import).
- Static copy `"100% SHA-256"` / `"Tamper-Evident Chain"` on the Audit Crypto Signatures card (`App.jsx:4766–4772`) is pre-existing UI text, not live org-scoped state.
- On hosts with `Restricted` PowerShell execution policy, independent verification must run equivalent direct commands without altering execution policy.
- Pooled `A/B/C` benchmark evidence was intentionally retained (zero backend/middleware/migration/benchmark changes).
- `TR-014`, `TR-015`, `TR-018`, and `TR-019` remain open; production readiness: **NOT READY**.

---

## 10. Exact Independent Acceptance Commands

Use fresh unique project/database names (never touching port `5433` or existing DBs):

```powershell
cd B:\Trulin\frontend
npm.cmd test
node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js
npm.cmd run build

cd B:\Trulin
python benchmarks/performance/batch1/compare_responses.py --self-test
.\scripts\run_pb1_browser_e2e.ps1 -ProjectName "trulin-e2e-pb1lc-acc-20261227" -DisposableDb "trulin_test_fresh_2612271410" -OutputDir "verify-artifacts\pb1-auth-lifecycle-acc-20261227\browser"
.\scripts\verify_backend.ps1 -ProjectName "trulin-verify-pb1lc-acc-20261227" -DisposableDb "trulin_test_fresh_2612271411" -OutputDir "verify-artifacts\pb1-auth-lifecycle-acc-20261227\backend-verify"
```

After `verify_backend.ps1` completes, remove its `*_test_tmp` volume and `*-backend-tests:latest` image. On a `Restricted` PowerShell host, run the equivalent direct Docker Compose and Node commands without altering policy.
