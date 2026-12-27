# Performance Batch 1 — `PB1-F01` Authorization Ownership and Lifecycle Closure

**Date:** 2026-12-27
**Repository:** `B:\Trulin`
**Branch:** `main`
**HEAD:** `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`
**Alembic head:** `i6d2e3f4a5b7` (zero migrations added; zero backend/middleware/benchmark changes)
**Authoritative audit input:** [PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_INDEPENDENT_ACCEPTANCE.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_INDEPENDENT_ACCEPTANCE.md) (verdict: `HOLD — MATERIAL CORRECTIVE IMPLEMENTATION REQUIRED`)
**Founder decisions:** `PB1-FD-01` and `PB1-FD-02` preserved approved and unchanged.
**Additional expenditure:** ₹0.

---

## 1. Verdict

**READY FOR TARGETED INDEPENDENT ACCEPTANCE**

All three corrective areas (**C1** full authorization-context render ownership, **C2** latest-intent organization transition & invitation ordering, and **C3** durable adversarial browser/unit regression coverage) are implemented and verified with fresh unit, build, comparator, 14-scenario Chrome E2E, and canonical Docker backend runs.

This report does **not** grant independent acceptance, commit approval, or production readiness. `TR-014`, `TR-015`, `TR-018`, and `TR-019` remain open. Zero Batch 2–4 work was performed.

---

## 2. Root-Cause Analysis & Additional Bugs Found During Verification

### Authoritative Audit Root Causes
1. **C1 — Organization-only render stamps:** `visibleAuditSummary` and `visiblePersonas` compared only `orgId === activeOrg?.id`; `activePersona` had zero scope stamp; `ExecutiveRoiModal` received raw `auditSummary` (and retained local `roiData` across org switches); `UserProfileStudio` retained `editAvatarUrl` across user changes (`prev => prev || currentAvatar`). On a same-organization token or user replacement, the very first committed React render before passive clearing effects flushed could expose the previous session's data.
2. **C2 — Same-session transition ordering:** `POST /v1/organizations/{org_id}/switch` and `POST /v1/organizations/invites/{invite_id}/accept-direct` operate on per-organization `User` rows (`active_session_id` is per-org row, so switching Org A → Org B does not revoke Token A). Both functions only captured `sessionLifecycle` (`sessionEpoch`), so if an earlier switch (`B`) resolved before a later switch (`C`), `B` called `handleAuthSuccess()` → bumped `sessionEpoch` → rejected the newer `C` response. Additionally, `handleSwitchOrganization()` showed a fake success toast on failure without rolling back to the authoritative `authOrg`.
3. **C3 — Coverage gap:** Scenario 9 did not require `org_b_users_404_resolved` in its `passed` expression and did not seed/assert a persona/member sentinel; there were no browser regressions for same-org token/user first-render isolation, overlapping org switches (both orders), latest-switch failure rollback, or superseded invitation acceptance.

### Five Real Bugs Caught and Fixed During Adversarial Chrome Verification
1. **TDZ ordering in `App.jsx`:** `liveAuthScope` was initially declared above `activeOrg` (`ReferenceError` caught in Scenario 1). Moved alongside `visibleAuditSummary` after `activeOrg` initialization.
2. **Stranded `Effect #3` after same-org token/user replacement (`App.jsx`):** If `Effect #1` returned the same `activeWorkspace.id` after token replacement, `Effect #3` skipped reloading because `wsLoadOwnerRef.hasActive()` caused an early return and `activeWorkspace.id` had not changed. Fixed via monotonic `wsLoadDoneSeq` incremented when `Effect #1` settles, plus adding `authUser?.id` and `wsLoadDoneSeq` to `Effect #3` deps.
3. **Duplicate `storage` + `BroadcastChannel('AUTH_LOGIN')` epoch bump (`AuthContext.jsx`):** When a cross-tab login fired both events for the identical `(token, userId, orgId)`, the second event redundantly re-invalidated `authTransitionGuard`, stranding `Effect #1`'s in-flight `/workspaces` request on `"Create Workspace"`. Fixed with strict `isDuplicateAuthEcho` / `isDuplicateStorageEcho` checks (any change in token, user ID, or org ID still invalidates synchronously).
4. **Self-aborted `bootAbortRef` in `fetchHealthAndConflicts()` (`App.jsx`):** Assigned `bootAbortRef.current = controller` *before* calling `transitionProtectedContext()`, causing it to abort its own newly created `AbortController` on every call (affecting `fetchPersonas` and sibling boot fetches). Moved `bootAbortRef.current = controller` after `transitionProtectedContext()`.
5. **`applicationFetch()` aborting committed `accept-direct` (`apiClient.js`):** Threw `AbortError` when `token !== storage.getItem('ctl_token')` for `POST /v1/organizations/invites/{id}/accept-direct`, silently discarding a committed server-side invitation acceptance when a newer org switch rotated the token. Narrowly exempted only `POST /v1/organizations/{id}/switch` and `POST /v1/organizations/invites/{id}/accept-direct` (explicitly owned by `orgTransitionsRef`). All other endpoints retain strict fail-closed `AbortError` behavior.

---

## 3. Architecture & State-Transition Invariants

### Token-Free Full Authorization-Context Render Scope (`batchLoader.js`)
- `buildAuthorizationScope({ sessionEpoch, userId, orgId, workspaceId })`: excludes raw authentication tokens completely.
- `matchesAuthorizationScope(storedScope, liveScope, { includeWorkspace })`: requires exact match on `sessionEpoch`, `userId`, and `orgId` (plus normalized `workspaceId` when requested). Fails closed when `userId` or `orgId` is missing.
- `createScopedValue(data, scope)` / `readScopedValue(scoped, liveScope, fallback)` / `EMPTY_SCOPED_VALUE`: every render reader (`visibleAuditSummary`, `visiblePersonas`, `visibleActivePersona`) validates full scope synchronously during render — never relying on passive effects as the security boundary.

### Dual-Epoch Session Lifecycle & Transition Coordinator (`batchLoader.js`, `AuthContext.jsx`)
- `sessionEpoch`: increments synchronously on **every** token replacement, user replacement, relogin, logout, cross-tab auth event, **and** same-session org switch (enforces C1 render isolation).
- `accountEpoch`: increments **only** on real account-session boundaries (login, relogin, logout, `SESSION_SUPERSEDED`, cross-tab `AUTH_LOGIN`/`AUTH_LOGOUT`/`storage`). Remains stable across same-session org-switch token rotations (`handleAuthSuccess(..., { preserveAccountSession: true })`).
- `createOrgTransitionCoordinator()`: wraps `createRequestOwner()` + active `AbortController` set:
  - `begin(accountEpoch, baseEmail, kind)` assigns a monotonically increasing `opId`.
  - `isLatest(op, currentAccountEpoch)` checks `!aborted`, matching `accountEpoch`, and `owner.isActive(op.opId)`.
  - `isAccountActive(op, currentAccountEpoch)` checks `!aborted` and matching `accountEpoch` (used to honor committed server-side invitation mutations even if superseded as active org).
  - `settle(op)` releases **only** `op.opId` (obsolete operations cannot release newer ownership).
  - `abortAll()` clears ownership and aborts all pending org/invite controllers on real auth-session boundaries.

### Organization Switch & Invitation Semantics (Verified Against Backend Contracts)
Inspected `backend/app/api/v1/organizations.py` (`switch_organization` L584, `accept_invite_direct` L1221) and `backend/app/api/deps.py` (L82–87):
- **`switch_organization`:** Creates a new per-org `User.active_session_id` JWT; does not invalidate prior org tokens. Frontend `orgTransitionsRef` + `orgUiOwnerRef` guarantee latest-intent wins in both completion orders; latest `403`/`404`/`500` rolls `activeOrg` and `localStorage.context_layer_active_org_id` back to authoritative `authOrg` with an error toast; latest `401` fails closed via `logout(false)` (plus `SESSION_SUPERSEDED` notice/broadcast when present); obsolete completions/errors return `{ appliedAsActive: false, superseded: true }` silently.
- **`accept_invite_direct`:** Irreversibly sets `invite.status = "accepted"` and creates/activates membership. If superseded by a newer same-session org switch, `acceptInvitation()` does **not** hijack the active org/token, **does** remove the accepted `inviteId` from `myInvitations`/`ctl_my_invitations`, refreshes orgs with the **live current token**, and returns `{ ...data, accepted: true, appliedAsActive: false, superseded: true }` so the UI displays an honest `"Added to your organizations"` toast. If the account session itself changed (`accountEpoch` mismatch or abort), it returns `null` without mutating the new account's state.

---

## 4. Protected-State Ownership Inventory

| State / Consumer | File | Storage / Guard | Fallback on Mismatch |
|---|---|---|---|
| `auditSummaryState` / `visibleAuditSummary` | `App.jsx` | `createScopedValue` (`{ sessionEpoch, userId, orgId }`) | `EMPTY_AUDIT_SUMMARY` |
| `personasState` / `visiblePersonas` | `App.jsx` | `createScopedValue` (`{ sessionEpoch, userId, orgId }`) | `[]` |
| `activePersonaState` / `visibleActivePersona` | `App.jsx` | `createScopedValue` (`{ sessionEpoch, userId, orgId }`) | `null` |
| Header avatar / tooltip / profile menu | `App.jsx` | Reads `authUser` / `visibleActivePersona` only | `'User'` / `'PK'` |
| `handleStartNewChatFromSidebar` | `App.jsx` | Reads `visibleActivePersona` only | `null` / `'Sarah Chen'` / `'admin'` |
| `AgentChatPlayground`, `LiveIngestionStudio`, `UserProfileStudio` | `App.jsx` | Receive `visibleActivePersona` & `visiblePersonas` | `null` / `[]` |
| `ExecutiveRoiModal` | `App.jsx`, `ExecutiveRoiModal.jsx` | Receives `visibleAuditSummary`, keyed by `${sessionEpoch}:${userId}:${orgId}`, clears `roiData` on org/open change | `0` |
| `UserProfileStudio` edit avatar | `UserProfileStudio.jsx` | `setEditAvatarUrl(currentAvatar)` (no `prev \|\|` retention) | `''` |
| Zero remaining raw refs in `App.jsx` | `App.jsx` | Verified by `Select-String` (only comment at L1757) | N/A |

---

## 5. Finding-by-Finding Reconciliation

| Area | Prior Audit Blocker | Resolution | Status |
|---|---|---|---|
| **C1 (A2)** | Org-only stamps leaked `auditSummary`, `personas`, `activePersona` on same-org token/user transitions; raw `auditSummary` passed to `ExecutiveRoiModal`; `editAvatarUrl` retained. | Replaced with token-free full-scope `readScopedValue` (`sessionEpoch`, `userId`, `orgId`) across all readers/consumers + keyed `ExecutiveRoiModal` + fixed `editAvatarUrl`. Verified dynamically at first DOM commit via `MutationObserver` in Scenario 12. | **Closed** |
| **C2 (A1)** | `switchOrganization()` and `acceptInvitation()` lacked same-session operation ordering; earlier completion invalidated later intent; fake success toast on failure; `apiClient.js` aborted `accept-direct`. | Dual `sessionEpoch`/`accountEpoch` + `createOrgTransitionCoordinator()` + `orgUiOwnerRef` + honest error rollback + `accept-direct` mutation preservation + narrow `apiClient.js` exemption. Verified in Scenarios 13 & 14 + unit tests. | **Closed** |
| **C3 (B1)** | Scenario 9 omitted `bUsersResolved` and persona sentinel; missing same-org, first-render, overlapping switch, recovery, and invite-accept regressions. | Upgraded Scenario 9 (`bSumResolved && bUsersResolved` mandatory + persona sentinel); added Scenarios 12, 13, 14 (**14/14** Chrome E2E); added C1/C2 unit + negative controls (**15/15** helper tests). | **Closed** |
| **B2** | Source fingerprint includes `frontend/e2e`. | Recomputed 393-file manifest matches `pb1-multiorg-report.json` (`150A9794...B69E`). | **Closed** |

---

## 6. Pre-Fix Failure Evidence vs Post-Fix Passing Evidence

### Pre-Fix Evidence (Captured Before Editing)
- **Structural source assertions (`12/13` matched; `handleSwitchOrg` regex differed only on whitespace — confirmed manually at `App.jsx:2203–2205`):** confirmed org-only `visibleAuditSummary`/`visiblePersonas`, unscoped `activePersona`, raw `ExecutiveRoiModal` `auditSummary`, retained `roiData`, retained `editAvatarUrl`, missing `orgTransitionOwner` in `switchOrganization`/`acceptInvitation`, Scenario 9 omitting `bUsersResolved`, and absent Scenarios 12–14.
- **Executable dynamic reproduction against unmodified `batchLoader.js`:**
  - `C2_dynamic_earlier_B_accepted: true`
  - `C2_dynamic_later_C_rejected_BUG: true`
  - `C2_dynamic_winner_was_stale_B: true`
  - `C1_dynamic_same_org_new_token_leaked_77777_BUG: true`

### Post-Fix Verification Matrix

| Check | Result | Evidence |
|---|---|---|
| Frontend unit suite (`npm.cmd test`) | **`19/19 passed`**, exit `0` | `182.77 ms` (includes `apiClient.test.js`) |
| PB1 helper + C1/C2 + negative controls | **`15/15 passed`**, exit `0` | `node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js` (`449.94 ms`) |
| Production build (`npm.cmd run build`) | Exit `0` | `1,908` modules, `6.25 s`, `index-CjW4asO9.js` `445.52 kB` / `99.67 kB` gzip; pre-existing `pdf-vendor` `500.16 kB` warning unchanged |
| Comparator self-test | **`12/12 passed`**, exit `0` | `COMPARATOR_EXIT=0` |
| **14-scenario Chrome E2E** | **`14/14 passed`**, exit `0` | `all_passed: true`, `page_errors: []`, `console_errors_unexpected: []`, `http_5xx: []` (`verify-artifacts\pb1-auth-ownership-20261227\browser\pb1-multiorg-report.json`) |
| **Canonical Docker backend verifier** | **`1,619 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests passed`**, exit `0` | `trulin-verify-pb1own-20261227` / `trulin_test_fresh_2612271520` (`145.20 s`), `alembic upgrade head`, `current` (`i6d2e3f4a5b7`), `check` (`No new upgrade operations detected.`) |
| `git diff --check` | Exit `0` | `STAGED_COUNT=0` |
| Pooled `A/B/C` benchmark | Retained (unchanged backend/middleware/benchmark) | Historical `3,900` reqs, `0` HTTP errors, `13/13` equivalence vs pinned `3718295332f9c1b8c192a724ea02f7ac0cca9ca5` |

### Key New Browser Assertions (`pb1-multiorg-report.json`)
- **Scenario 9 (`a2_org_audit_summary_and_personas_cleared`):** `saw_org_a_summary_77777: true`, `org_a_persona_seeded_and_checked: true`, `org_b_summary_404_resolved: true`, `org_b_users_404_resolved: true` (mandatory), `leaked_while_org_b_pending: false`, `leaked_after_org_b_404: false`.
- **Scenario 12 (`c1_same_org_token_and_user_first_render_isolation`):**
  - `first_commit_after_tok_replace`: `epoch: "2"`, `has77777: false`, `hasSessionAPersona: false`, `hasUserAName: false`; `leaked_pending_tok_b: false`, `tok_b_sum_500_delivered: true`, `tok_b_users_empty_delivered: true`, `leaked_after_fail_tok_b: false`.
  - `first_commit_after_user_replace`: `epoch: "7"`, `uid: "00000000-0000-0000-0000-00000000c102"`, `has77777: false`, `hasSessionAPersona: false`, `hasUserAName: false`; `user_b_header_title: "Signed in as PB1_USER_B_NAME_C1 (ADMIN)"`; `positive_control_42424_rendered: true` (visually verified in `09_c1_same_org_first_render_isolated.png`).
- **Scenario 13 (`c2_overlapping_org_switches_and_recovery`):** `order1_early_b_rejected: true`, `order1_winner_org_id: "00000000-0000-0000-0000-00000000c203"`, `order2_late_b_rejected: true`, `latest_403_error_toast: true`, `restored_org_after_403: "00000000-0000-0000-0000-00000000c203"` (visually verified in `10_c2_overlapping_switch_and_recovery.png`).
- **Scenario 14 (`c2_invite_accept_superseded_preserves_mutation`):** `invite_response_delivered: true`, `active_token_preserved: true`, `pending_invite_removed: true`, `honest_added_toast: true`.

---

## 7. Changed-Path Inventory (This Correction Only)

- `frontend/src/utils/batchLoader.js`
- `frontend/src/utils/batchLoader.test.js`
- `frontend/src/utils/apiClient.js`
- `frontend/src/context/AuthContext.jsx`
- `frontend/src/App.jsx`
- `frontend/src/components/ExecutiveRoiModal.jsx`
- `frontend/src/components/UserProfileStudio.jsx`
- `frontend/e2e/pb1_security_and_multiorg.mjs`
- `docs/PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_CORRECTION.md` (new)
- `docs/DEVELOPMENT_STATUS.md` (prepended section; prior entries preserved verbatim)
- `docs/adr/ADR-0001-auth-sensitive-client-caching.md` (updated invariants section)

Zero backend, migration, middleware, comparator, benchmark, or protected component files were modified.

---

## 8. Fingerprints, Protected Files, and Cleanup

- **393-file source fingerprint** (`backend/app`, `frontend/src`, `frontend/e2e`, sorted by relative path):
  - Before: `72CA35F57573D68A8618CBAF42A8588D3582BECECB748C05BDC4592FB85AF754`
  - After: `150A97948ABBD9C27020EAA0CC61C3700B3687D0A9E060DD570DCA2EF9D6B69E` (matches `pb1-multiorg-report.json`)
- **Backend verifier fingerprints:**
  - `GIT_STATUS_SHA256`: `D4F469D1E97B64A54DD1F444231FEEF0A9B17F842423D9FBBE63ADD89AE6F204`
  - `EXEC_SOURCE_SHA256`: `0EE5D16ADAAE9704CA361EA44B95934A3D07E8D3374BF4CCCA33BE04CC49BE63` (`412` files)
  - `TEST_FIXTURE_SHA256`: `4973356B6392FEA55199FA5F20294B7101A8106D8A2F73CE76B0C9CA3BADBBC5` (`971` files)
  - `TEST_DOCS_SHA256`: `C5E034BE4E0F8C541A6DCFCCBB75C3B12B8A9B9429FC629C6BD0B800C74CD949` (`48` files)
  - `DEPENDENCY_SHA256`: `7F94451FA384C96BF553397813279D36FCCC941904B5059077AF1BCAECC32241` (`13` files)
  - `SOURCE_CONTENT_SHA256`: `0121F33483A77F0EB9D4644ED931F5BB7A9D1759BFE42D07C165A9DE853E5C97` (`1,444` files)
  - `TEST_INVENTORY_SHA256`: `F66D1F5116DE4FF71FCEE6B3B8648675D5F81D0E0A1F548EE9000312B59FB705` (`1,629` nodes)
- **Protected components & all 6 prior independent audit reports (unchanged byte-for-byte):**
  - `CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`
  - `PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`
  - `PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md`: `EBC9F8B51C104221A7FA9C7A1DCB4F7CC74EE31E870965B79813BA6CEA69C574`
  - `PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md`: `1EA441A42AB6DC996D9E66306BC8088D014F8B5012A3DE671BA989DBC90B0196`
  - `PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md`: `B5FA39DC30516F457A9EEFC613CE724A0DDBDDB9D5A2157C5A29C101294CAF43`
  - `PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md`: `AB8BB97A49EE56C3C24A8FFB4E78972B09E8D997D89C668B6DF6C82011E5EAD6`
  - `PERFORMANCE_BATCH_1_F01_INDEPENDENT_ACCEPTANCE.md`: `28183C4C86287429EA1ED2779F06A9D7C1CABA4FD527762CCC5FAE4C484095E2`
  - `PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_INDEPENDENT_ACCEPTANCE.md`: `208C19A76A146C6BB40CC880CDC441E93B145F91E3BDD45BB63EECAFAB847AB6`
- **New evidence artifacts (`verify-artifacts\pb1-auth-ownership-20261227\`):**
  - `browser/pb1-multiorg-report.json`: `B358767F77538FD60C62A6B07DC51471270BC831486EEC5C7E8443BEF301F72C`
  - `browser/09_c1_same_org_first_render_isolated.png`: `6B6FCCD31036543F31DC790A8EE916A4780AF2737907F709EB98BD4A6CB86F1B`
  - `browser/10_c2_overlapping_switch_and_recovery.png`: `17E854C62BA6147F1BBD28E024E209E2C73DF03E44A21F2121C0EA3287DFE6D5`
  - `browser/migrations.log`: `03EB8F65203CD0F94A3FE9102236AC7C7E2ADA3415DE74B9C57736E8282B77DE`
  - `backend-verify/fingerprint.txt`: `40D9E64E3DE13C0B60648D1FF0DD9089CF23A01583477FC1EB80BB6D2737EEE1`
  - `backend-verify/migrations.log`: `A4175CA27A227AB808D5B0D8A2AA9DAA5C66FBC607604A794041C367EE07EB5A`
  - `backend-verify/pytest_collect.log`: `469C1C4FB870E277C554A06181654C96C1D870654A0515851AA320F9F28E7E6C`
  - `backend-verify/pytest_run.log`: `4E5A3BE75CEB4C564FEE3C59287B1257FEC96E42B4744135F00AD6C86CE77178`
  - `backend-verify/source_manifest.sha256`: `7791A4920B3720802E4C429A650C3EE1CD331C697766919AFCD2D2FB42938B08`
- **Cleanup:** `VOL_RM_EXIT=0`, `IMG_RM_EXIT=0`, `0` lingering `pb1own` Docker containers/networks/volumes/images, `0` `.token` files.

---

## 9. Remaining Limitations & Open Risks

1. **Out-of-scope observation in `HomeOverview.jsx`:** Visual inspection of `10_c2_overlapping_switch_and_recovery.png` surfaced that `HomeOverview.jsx` (`:127–155`) stores dashboard `stats` (including `/v1/steward/drift` claim snippet) in component-local state without clearing or scope-keying on `activeOrg?.id` / `sessionEpoch` change. Because `HomeOverview.jsx` was outside this PB1 Batch 1 authorization scope, it was not modified here and is recorded honestly as a follow-up item.
2. **Pre-existing static copy:** `"100% SHA-256"` / `"Tamper-Evident Chain"` on the Audit Crypto Signatures card (`App.jsx:4766–4772`) is static UI copy, not live org-scoped state.
3. **Synthetic multi-org testing:** Scenario 13 uses a synthetic third org ID (`00000000-...c203`) and Scenario 14 uses a synthetic invitation ID (`00000000-...c209`) with scoped `pb1-synthetic-*` fetch stubs for `/v1/auth/me` and `/my-organizations` so overlapping browser races execute deterministically without modifying the backend fixture schema.
4. **Retained benchmark evidence:** The pooled `A/B/C` benchmark was not rerun because zero backend, middleware, migration, dependency, or benchmark files changed.
5. **Open security/readiness items:** `TR-014`, `TR-015`, `TR-018`, and `TR-019` remain open; backend skips remain `10` (`2` seeded-DB, `7` absent-corpus, `1` optional `browserstack.local`); production readiness remains **NOT READY**.

---

## 10. Exact Independent Acceptance Instructions

Run against fresh unique disposable names (never touching port `5433` or existing DBs; on `Restricted` PowerShell hosts run the equivalent direct Docker/Node commands without changing execution policy):

```powershell
cd B:\Trulin\frontend
npm.cmd test
node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js
npm.cmd run build

cd B:\Trulin
python benchmarks/performance/batch1/compare_responses.py --self-test
.\scripts\run_pb1_browser_e2e.ps1 -ProjectName "trulin-e2e-pb1own-acc-20261227" -DisposableDb "trulin_test_fresh_2612271600" -OutputDir "verify-artifacts\pb1-auth-ownership-acc-20261227\browser"
.\scripts\verify_backend.ps1 -ProjectName "trulin-verify-pb1own-acc-20261227" -DisposableDb "trulin_test_fresh_2612271601" -OutputDir "verify-artifacts\pb1-auth-ownership-acc-20261227\backend-verify"
```

After `verify_backend.ps1` finishes, remove its `*_test_tmp` volume and `*-backend-tests:latest` image.
