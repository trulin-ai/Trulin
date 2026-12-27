# Performance Batch 1 — Systemic Authorization Ownership and Backend Session Consistency Closure

- **Date:** 2026-12-27
- **Repository:** `B:\Trulin`
- **Branch / HEAD:** `main` / `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`
- **Staged files:** `0`
- **Alembic head:** `i6d2e3f4a5b7` (unchanged; zero schema migrations)
- **Prior independent verdict:** `HOLD — MATERIAL CORRECTIVE IMPLEMENTATION REQUIRED` ([PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_INDEPENDENT_ACCEPTANCE.md](PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_INDEPENDENT_ACCEPTANCE.md))
- **Status / Final verdict:** **READY FOR TARGETED INDEPENDENT ACCEPTANCE** (NOT commit-ready, NOT production-ready; zero Batch 2–4 work; additional spend: ₹0)

## 1. Finding-by-Finding Reconciliation

All material findings from [PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_INDEPENDENT_ACCEPTANCE.md](PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_INDEPENDENT_ACCEPTANCE.md) are addressed below without reopening approved founder decisions `PB1-FD-01` or `PB1-FD-02` or modifying any of the 13 PB1 `GET` benchmark endpoints.

| Finding | Severity | Original Defect | Corrective Action | Verification |
|---|---|---|---|---|
| **C1 — `HomeOverview` unscoped dashboard state** | Material | `stats` (incl. `decayed_claims` from `/v1/steward/drift`) lived in unscoped component state and persisted during Org B/session replacement fetches while `App.jsx` kept `HomeOverview` mounted. | Added `EMPTY_HOME_STATS`, `LOADING_HOME_STATS`, `sessionEpoch` prop, token-free full-scope `statsState` (`buildAuthorizationScope({ sessionEpoch, userId, orgId, workspaceId })` + `readScopedValue(..., { includeWorkspace: true })`), `AbortController`, scope-aware `authTransitionGuard.subscribe()` (only aborts when `token`/`userId`/`orgId`/`workspaceId` actually changes), post-`res.json()` and post-`Promise.all` freshness checks, and `401` fail-closed empty reset in [HomeOverview.jsx](file:///b:/Trulin/frontend/src/components/HomeOverview.jsx). Added full authorization-scope `key` and `sessionEpoch` at `<HomeOverview>` in [App.jsx](file:///b:/Trulin/frontend/src/App.jsx). | Chrome E2E Scenario 15 (`home_overview_scope_isolation`): **passed** with delayed JSON parse on `/v1/steward/drift`, `403` on claims, zero leak while pending/resolved, positive control `PB1_HOME_B_DRIFT_SENTINEL` rendered (`11_home_overview_org_b_isolated.png`). |
| **C1 — `UserProfileStudio` unscoped form/avatar state & optimistic writes** | Material | Editable draft/avatar fields lived in local state reset only by passive `useEffect`; `<UserProfileStudio>` had no authorization-scope `key`; hardcoded fallback name `'PRASANNA KUMAR SIMHADRI'`; avatar/profile saves updated state before confirming server `PATCH` success. | Added `sessionEpoch` prop, scoped `draftState` and `profileSavedState` (`createScopedValue`/`readScopedValue`/`matchesAuthorizationScope` on `{ sessionEpoch, userId, orgId }`), removed hardcoded fallback name, added `profileMutationOwnerRef` and `registerOwnerRef`, hardened `applyAndPersistAvatar()` and `handleSaveProfileSubmit()` to `await PATCH /v1/users/{id}` first and verify `sessionLifecycle.isCurrent()` + `isActive(mutId)` before updating user state or showing success toasts, and hardened `handleRegisterCompanySubmit()` with `sessionLifecycle.isAccountCurrent()` in [UserProfileStudio.jsx](file:///b:/Trulin/frontend/src/components/UserProfileStudio.jsx). Added authorization-scope `key` and `sessionEpoch` at `<UserProfileStudio>` in [App.jsx](file:///b:/Trulin/frontend/src/App.jsx). | Chrome E2E Scenario 16 (`user_profile_studio_scope_and_mutation_isolation`): **passed** (isolated `BrowserContext` + blank same-origin sender tab; zero User A leak in User B form, stale `PATCH` ignored with zero fake success toast, User B `500` shows honest error and preserves `ctl_user.name === 'PB1_PROF_USER_B'`; `12_profile_studio_isolated.png`). |
| **C2 — Backend `active_session_id` commit ordering & lock safety** | Material | Frontend latest-intent coordinator did not serialize already-dispatched same-membership HTTP calls on the wire or recheck caller session validity after acquiring row locks, risking `active_session_id` divergence (`SESSION_SUPERSEDED`) or post-logout commit. | **Combined frontend + backend design (Option 4, zero migration, zero breaking API change):** (1) Backend [organizations.py](file:///b:/Trulin/backend/app/api/v1/organizations.py): `switch_organization` locks `Organization` (`with_for_update()` + `populate_existing=True`), checks active status, locks `sorted({caller_id, target_user_id})` ascending (deadlock-free), re-verifies `caller_row.status == ACTIVE` and `caller_row.active_session_id == expected_caller_session_id` (`401 SESSION_SUPERSEDED` if superseded/logged out while blocked), re-verifies target active, then updates `target_user.active_session_id`. `accept_invite_direct` locks `OrganizationInvite` (`with_for_update(of=OrganizationInvite)` + `status == "pending"` + `populate_existing=True`), checks email & expiry, locks `Organization`, locks `sorted({caller_id} | {member_user_id})` ascending, re-verifies caller active & `active_session_id == expected_caller_session_id` (`401 SESSION_SUPERSEDED`, leaving invite `"pending"`), then updates membership, marks invite `"accepted"`, and commits. (2) Frontend [AuthContext.jsx](file:///b:/Trulin/frontend/src/context/AuthContext.jsx): added FIFO promise queue `orgTransitionChainRef` + in-memory `latestCommittedTokenRef`/`latestCommittedUserIdRef` (cleared on real auth boundaries in `abortSessionRequests()`), serializing `switchOrganization()` and `acceptInvitation()` via `enqueueOrgTransition()` so single-tab server commit order strictly matches frontend intent order. | Real PostgreSQL integration suite [test_session_concurrency.py](file:///b:/Trulin/backend/tests/integration/test_session_concurrency.py) (**6/6 passed** inside full 1,625/0/10 backend verifier). Chrome E2E Scenarios 13 (FIFO queue + both orders + `403` recovery), 14 (FIFO invite-before-switch + honest toast + preserved invite removal), and 17 (real-backend same-membership `switch(B) -> switch(B)` yielding `200` on winner and `401 SESSION_SUPERSEDED` on superseded token): **all passed**. |
| **Precision gap — `apiClient.js` transition exemption HTTP method** | Low | `isOrgTransition` exempted `/switch` and `/accept-direct` by URL pathname alone without checking HTTP method. | Pinned `isOrgTransition` strictly to `method === 'POST'` (`String(init.method ?? request?.method ?? 'GET').toUpperCase()`) in [apiClient.js](file:///b:/Trulin/frontend/src/utils/apiClient.js). | New unit test in [apiClient.test.js](file:///b:/Trulin/frontend/src/utils/apiClient.test.js) (`npm.cmd test`: **20/20 passed**) proving `POST` survives token rotation while `GET` on the same paths and `POST` on `/settings` throw `AbortError`. |

## 2. Authorization Ownership Inventory

| Surface / File | Owned Protected State | Scope Tuple | Invalidated / Guarded By |
|---|---|---|---|
| [AuthContext.jsx](file:///b:/Trulin/frontend/src/context/AuthContext.jsx) | `token`, `user`, `organization`, `myOrganizations`, `myInvitations`, `latestCommittedTokenRef`, `orgTransitionChainRef` | `sessionEpoch` (every auth/org/token change) + `accountEpoch` (real account boundaries) | Synchronous `authTransitionGuard` + `sessionLifecycle` + `abortSessionRequests()` + FIFO `enqueueOrgTransition()` |
| [App.jsx](file:///b:/Trulin/frontend/src/App.jsx) | `auditSummary`, `personas`, `activePersona`, workspaces, docs, claims, sources, conflicts, audit logs, child keys | `liveAuthScope` (`sessionEpoch`, `userId`, `orgId`, `workspaceId`) | `readScopedValue(...)`, `transitionProtectedContext()`, `wsLoadOwnerRef`, `orgUiOwnerRef`, scoped React `key` on `<HomeOverview>`, `<UserProfileStudio>`, and `<ExecutiveRoiModal>` |
| [HomeOverview.jsx](file:///b:/Trulin/frontend/src/components/HomeOverview.jsx) | Claims, conflicts, escalations, telemetry, audit summary, `/v1/steward/drift` (`decayed_claims`), quality metrics | `{ sessionEpoch, userId, orgId, workspaceId }` | `readScopedValue(..., { includeWorkspace: true })`, `AbortController`, scope-aware `authTransitionGuard.subscribe()`, post-`res.json()` and post-`Promise.all` checks, `401` empty reset |
| [UserProfileStudio.jsx](file:///b:/Trulin/frontend/src/components/UserProfileStudio.jsx) | Editable profile draft (`name`, `title`, `department`, `timezone`, `phone`, `bio`, `avatarUrl`), `profileSavedState`, register form state | `{ sessionEpoch, userId, orgId }` | `readScopedValue(...)`, React scope `key`, `profileMutationOwnerRef`, `registerOwnerRef`, await `PATCH` before `updateUser()`, `sessionLifecycle.isCurrent()` / `isAccountCurrent()` |
| [apiClient.js](file:///b:/Trulin/frontend/src/utils/apiClient.js) | Post-send token-rotation abort policy | Active token + request method/pathname | `POST`-only exemption for `/v1/organizations/{id}/switch` and `/v1/organizations/invites/{id}/accept-direct`; all other in-flight requests abort on token rotation |
| [organizations.py](file:///b:/Trulin/backend/app/api/v1/organizations.py) | `User.active_session_id`, `OrganizationInvite.status`, org membership | Locked `Organization`, `OrganizationInvite`, and sorted `User` rows | Deadlock-free ascending `FOR UPDATE` locking + `populate_existing=True` + post-lock `caller_row.status` & `active_session_id` check |

## 3. Backend Session Concurrency Model and Rejected Alternatives

- **Selected model (Option 4 — zero migration, zero breaking contract):**
  1. Single-tab frontend FIFO promise serialization (`orgTransitionChainRef`) plus in-memory `latestCommittedTokenRef` ensures requests issued from one browser tab commit in the exact order intended by the user and never send an already-rotated token.
  2. Backend ascending row-level `SELECT ... FOR UPDATE` with `populate_existing=True` across `Organization`, `OrganizationInvite` (`status == "pending"`), and `sorted({caller_id, target_user_id})` prevents deadlocks, double-accepts, and post-logout commits by re-verifying `caller_row.status == ACTIVE` and `caller_row.active_session_id == expected_caller_session_id` under lock.
- **Rejected alternatives:**
  1. *Row locking alone without frontend FIFO serialization:* serializes writes but does not guarantee out-of-order HTTP requests commit in user intent order.
  2. *Weakening or removing `active_session_id` single-session check:* violates session-superseding security invariants.
  3. *Adding `session_intent_seq BIGINT` column:* requires an Alembic schema migration and founder contract approval beyond this zero-migration batch.
- **Cross-tab boundary note:** Between two independent browser tabs, each tab maintains its own FIFO queue; backend locking guarantees a single authoritative `active_session_id` and rejects stale tokens with `401 SESSION_SUPERSEDED` (never leaving mixed or double-accepted state).

## 4. Pre-Fix vs. Post-Fix Evidence

- **Pre-fix structural verification (captured before edits):** `PRE_FIX_CONFIRMED=13/13` checks confirmed every gap (`HomeOverview_unscoped_stats_state`, `HomeOverview_no_abort_controller`, `HomeOverview_no_session_epoch_guard`, `App_HomeOverview_no_scope_key`, `UserProfileStudio_unscoped_form_state`, `UserProfileStudio_hardcoded_fallback_name`, `UserProfileStudio_save_ignores_non_ok_and_updates_user`, `UserProfileStudio_avatar_updates_before_patch`, `App_UserProfileStudio_no_scope_key`, `apiClient_transition_exemption_missing_POST_check`, `AuthContext_no_sequential_org_transition_queue`, `backend_switch_org_no_caller_session_recheck_under_lock`, `backend_accept_invite_no_invite_row_lock`).
- **Post-fix verification:**
  - **Frontend unit tests (`npm.cmd test`):** **`20/20 passed`** (`FE_TEST=0`, `170.94ms`, includes new `POST`-only `apiClient.test.js` test).
  - **PB1 helper tests (`node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js`):** **`15/15 passed`** (`HELPER_TEST=0`).
  - **Frontend production build (`npm.cmd run build`):** exit `0` (`1,908` modules, `4.43s`; pre-existing `pdf-vendor` `500.16 kB` warning unchanged).
  - **Benchmark comparator self-test (`python benchmarks/performance/batch1/compare_responses.py --self-test`):** **`12/12 passed`** (`COMP=0`).
  - **Canonical Docker backend verifier (`trulin-verify-pb1sys2-20261227`, DB `trulin_test_fresh_2612271710`):**
    - `MIGRATIONS_EXIT=0` (`i6d2e3f4a5b7 (head)`, `alembic check`: `No new upgrade operations detected.`).
    - `COLLECT_EXIT=0` (`1,635` collected nodes, up from `1,629` by all `6` tests in `test_session_concurrency.py`; `TEST_INVENTORY_SHA256=19B9166D4FF8013B2AFEAC483036AECC089E6209EFA182C72815D44F6FED0579`).
    - `PYTEST_EXIT=0`: **`1,625 passed, 10 skipped, 5 warnings, 5 subtests passed in 166.52s`**.
    - All 6 tests in [test_session_concurrency.py](file:///b:/Trulin/backend/tests/integration/test_session_concurrency.py) cover: concurrent `switch`+`switch` (single authoritative session), sequential FIFO `switch`+`switch` (second wins), caller logout while `switch` blocked on PG `FOR UPDATE` (`401 SESSION_SUPERSEDED`, target untouched), concurrent double `accept-direct` (exactly `[200, 404]`), `accept-direct` then `switch` (invite stays `"accepted"`, final token wins), and caller logout while `accept-direct` blocked on PG `FOR UPDATE` (`401`, invite stays `"pending"`).
    - Skips remain the same 10 documented external-corpus / pre-seeded DB / optional BrowserStack cases.
  - **17-scenario durable Chrome E2E (`trulin-e2e-pb1sys9-20261227`, DB `trulin_test_fresh_2612271745`):**
    - **`PB1_MULTIORG_EXIT=0`**, **`all_passed: true` (`17/17`)**, `page_errors: 0`, `unexpected_console_errors: 0`, `http_5xx: 0`.
    - Key new/updated scenarios verified:
      - `c2_overlapping_org_switches_and_recovery`: `order1_c_queued_behind_b: true`, `order1_early_b_rejected: true`, `order1_winner_org_id: "00000000-0000-0000-0000-00000000c203"`, `order2_obsolete_b_403_ignored: true`, `latest_403_error_toast: true`.
      - `c2_invite_accept_superseded_preserves_mutation`: `b_queued_behind_invite: true`, `invite_response_delivered: true`, `active_token_preserved: true`, `pending_invite_removed: true`, `honest_added_toast: true`.
      - `home_overview_scope_isolation`: `saw_org_a_drift_sentinel: true`, `leaked_while_org_b_pending: false`, `leaked_after_org_b_resolved: false`, `positive_control_org_b_drift: true`.
      - `user_profile_studio_scope_and_mutation_isolation`: `saw_user_a_input: true`, `leaked_user_a_in_user_b_form: false`, `stale_patch_delivered: true`, `stale_success_toast_shown: false`, `user_b_preserved_after_stale_patch: true`, `user_b_preserved_after_failed_500: true`.
      - `c2_same_membership_serialized_real_backend`: `winner_auth_me_status: 200`, `superseded_auth_me_status: 401`, `superseded_reason_match: true`.
    - Visual inspection of [11_home_overview_org_b_isolated.png](file:///b:/Trulin/verify-artifacts/pb1-systemic-auth-20261227/browser/11_home_overview_org_b_isolated.png) and [12_profile_studio_isolated.png](file:///b:/Trulin/verify-artifacts/pb1-systemic-auth-20261227/browser/12_profile_studio_isolated.png) confirmed zero stale Org A / User A sentinels and clean error toast display.
  - **Sequence note:** Only test-harness file `frontend/e2e/pb1_security_and_multiorg.mjs` was adjusted after `task-7182` (Scenarios 14, 16, and 17 isolation/selector/toast timing). No backend or frontend application source changed after `task-7182`, so the canonical backend verifier was not redundantly re-run.

## 5. Performance Evidence Impact Assessment

Zero changes were made to any of the 13 PB1 `GET` benchmark endpoints, `perf_middleware.py`, gzip compression, content negotiation, `Server-Timing`, `deps.py`, `documents.py`, `sources.py`, `claim_repository.py`, or `benchmarks/performance/batch1/`. The retained pooled `A/B/C` benchmark (3,900 requests, 0 HTTP errors, 13/13 semantic equivalence for both `B` and `C` vs pinned `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`) remains directly comparable.

## 6. Source, Artifact, Protected File, and Prior Audit Hashes

- **Backend-verify fingerprint (`verify-artifacts/pb1-systemic-auth-20261227/backend-verify/fingerprint.txt`):**
  - `SOURCE_CONTENT_SHA256`: `192DCC6ACFA1BBD18BC571F820F24AC72B579A698CAC213E01B9654040F0F1C2` (`1,447` files)
  - `EXEC_SOURCE_SHA256`: `0170F35707D72E820019BF89474E7AE06E4957580ABFA1E291825CCF10739615` (`412` files)
  - `TEST_FIXTURE_SHA256`: `C902FD79F681728BAB70282D4A4D609DCBAC4EFAFE4E79A67749DE999B463417` (`972` files)
  - `TEST_DOCS_SHA256`: `D488DBA5A5735266D87C0F2150072C540B911DE91CCEE910322BF3161558D126` (`50` files)
  - `DEPENDENCY_SHA256`: `7F94451FA384C96BF553397813279D36FCCC941904B5059077AF1BCAECC32241` (`13` files)
  - `GIT_STATUS_SHA256`: `95038511DCF0CFA554DADE6D65607DFB75816871DA9FE6AEC25C2062D259EA18`
  - `TEST_INVENTORY_SHA256`: `19B9166D4FF8013B2AFEAC483036AECC089E6209EFA182C72815D44F6FED0579` (`1,635` nodes)
- **393-file browser runner fingerprint (`backend/app`, `frontend/src`, `frontend/e2e`, matching `scripts/run_pb1_browser_e2e.ps1`):**
  - `EXACT_RUNNER_FINGERPRINT`: `655483604BB75AF6934D2D20FF8E3121877EC8520B7D1DBAF030DB8D492E955F` (`393` files; matches `pb1-multiorg-report.json` exactly)
- **New verification artifacts:**
  - `verify-artifacts/pb1-systemic-auth-20261227/backend-verify/migrations.log` (`3,485` bytes): `6D2E3755D818C0B003480C358392C899205C1DC7555B81595B21A23A00D77CDF`
  - `verify-artifacts/pb1-systemic-auth-20261227/backend-verify/pytest_run.log` (`6,456` bytes): `F477442878D32E750AFC3B928A993A9183215A00D21D283A69831990F7075830`
  - `verify-artifacts/pb1-systemic-auth-20261227/backend-verify/pytest_collect.log` (`170,688` bytes): `B6FF98FE8EA72CD9CBDE6A30A1F54ABF4779686ECE2E730AD6135F4FE0403579`
  - `verify-artifacts/pb1-systemic-auth-20261227/backend-verify/source_manifest.sha256` (`173,541` bytes): `5E9771C4C34E8F50B59BF4F554DBCE525E9AD8ECAA25ABA5E3F1ECD18465BD68`
  - `verify-artifacts/pb1-systemic-auth-20261227/browser/pb1-multiorg-report.json` (`6,613` bytes): `25CCA7D6B135C82B0C37DD167113611AC3D30D15671BD380342952544BA2433B`
  - `verify-artifacts/pb1-systemic-auth-20261227/browser/11_home_overview_org_b_isolated.png` (`105,800` bytes): `9F30D9F9CADDF65570AEDDEDF7E0D85EB1AD5A7FCF7D2CC7B412835B9CDF9735`
  - `verify-artifacts/pb1-systemic-auth-20261227/browser/12_profile_studio_isolated.png` (`85,762` bytes): `5227F2E5E5002FFD79FD88FE5F06408BE379F25A6174C01E3ECCDE6674487EB7`
  - `verify-artifacts/pb1-systemic-auth-20261227/browser/migrations.log` (`2,714` bytes): `2C252F90FD13302B14FCDB9395CA2D50A348FA2B47820C7C7D18E6716DC8B00A`
- **Protected components (byte-for-byte unchanged):**
  - `frontend/src/components/CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`
  - `frontend/src/components/PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`
- **All 7 prior independent audit reports (byte-for-byte unchanged):**
  - `PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md`: `EBC9F8B51C104221A7FA9C7A1DCB4F7CC74EE31E870965B79813BA6CEA69C574`
  - `PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md`: `1EA441A42AB6DC996D9E66306BC8088D014F8B5012A3DE671BA989DBC90B0196`
  - `PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md`: `B5FA39DC30516F457A9EEFC613CE724A0DDBDDB9D5A2157C5A29C101294CAF43`
  - `PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md`: `AB8BB97A49EE56C3C24A8FFB4E78972B09E8D997D89C668B6DF6C82011E5EAD6`
  - `PERFORMANCE_BATCH_1_F01_INDEPENDENT_ACCEPTANCE.md`: `28183C4C86287429EA1ED2779F06A9D7C1CABA4FD527762CCC5FAE4C484095E2`
  - `PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_INDEPENDENT_ACCEPTANCE.md`: `208C19A76A146C6BB40CC880CDC441E93B145F91E3BDD45BB63EECAFAB847AB6`
  - `PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_INDEPENDENT_ACCEPTANCE.md`: `2BEFDA2E0977E81E2C1879CAC91030D1901472185A5A8E34998A70D610369EC0`

## 7. Explicit Limitations & Open Items

- **Instrumentation caveat (`MutationObserver`):** Browser `MutationObserver` callbacks run asynchronously in the microtask queue after DOM commit rather than as synchronous React commit hooks. Actual synchronous first-render isolation is enforced structurally by `readScopedValue(...)` and authorization-scope React `key` remounting (never passive effects).
- **Cross-tab concurrency:** FIFO serialization guarantees intent order within a single browser tab; cross-tab concurrent org switches serialize safely at PostgreSQL row locks with single-authoritative `active_session_id` semantics (`401 SESSION_SUPERSEDED` on losers).
- **Open items preserved:** `TR-014`, `TR-015`, `TR-018`, and `TR-019` remain **OPEN** under their own criteria. Production readiness: **NOT READY**. Commit readiness: **PENDING targeted independent acceptance and explicit founder approval**.

## 8. Repository Preservation & Cleanup

- Zero lingering `pb1sys*` Docker containers, volumes, networks, or images.
- `TOKEN_FILES_COUNT=0` under `verify-artifacts/pb1-systemic-auth-20261227`.
- `BRANCH=main`, `HEAD=3718295332f9c1b8c192a724ea02f7ac0cca9ca5`, `STAGED_COUNT=0`, `DIFF_CHECK_EXIT=0`.
- Exact commands for targeted independent acceptance:
  1. `cd frontend && npm.cmd test && node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js && npm.cmd run build`
  2. `python benchmarks/performance/batch1/compare_responses.py --self-test`
  3. `.\scripts\verify_backend.ps1` (against an isolated disposable database; expects `1,625 passed, 10 skipped`, `i6d2e3f4a5b7 (head)`, `alembic check` clean)
  4. `.\scripts\run_pb1_browser_e2e.ps1 -ProjectName "<unique>" -DisposableDb "<unique_test_db>" -OutputDir "<dir>"` (expects `17/17 passed`, `page_errors: 0`, `unexpected_console_errors: 0`, `http_5xx: 0`)

## Verdict

**READY FOR TARGETED INDEPENDENT ACCEPTANCE**
