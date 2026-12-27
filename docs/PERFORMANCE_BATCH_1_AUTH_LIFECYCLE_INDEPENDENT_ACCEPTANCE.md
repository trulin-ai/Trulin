# Trulin PB1 Authorization Lifecycle Final Independent Acceptance

**Date:** 2026-12-27  
**Repository:** `B:\Trulin`  
**Branch / HEAD:** `main` / `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`  
**Scope:** Independent acceptance of PB1-F01 lifecycle corrections, A1/A2/A3, B1/B2, fresh verification, retained PB1-F02 through PB1-F06 evidence, and repository preservation. No application or test source was changed.

## Final verdict

**HOLD — MATERIAL CORRECTIVE IMPLEMENTATION REQUIRED**

The prior cross-session stale `/auth/me` guard and workspace request ownership work pass the new runtime checks. Acceptance is still blocked by two source-level lifecycle defects and one coverage gap:

1. Organization-only render stamps leave audit and persona state visible for an intermediate render after a same-organization user or token transition.
2. Organization switch and invitation acceptance requests have session-generation freshness but no same-session operation ordering. If an earlier user action resolves first, it invalidates a later action that was already in flight; the earlier organization result wins.
3. Scenario 9 reports that the users `404` was delivered, but that condition is not part of its `passed` expression and the harness never inserts or asserts a stale persona/member sentinel. The “personas cleared” claim is therefore not established dynamically.

These are PB1-F01 acceptance issues. They do not reopen either approved founder trade-off. `TR-014`, `TR-015`, `TR-018`, and `TR-019` remain open. This report does not establish production readiness.

## A1 — Session lifecycle

### Passed controls

`createSessionLifecycleTracker()` uses an epoch plus active token/user identity; `isCurrent()` also rejects aborted signals and a mismatched live storage token ([batchLoader.js](../frontend/src/utils/batchLoader.js#L156)). `AuthContext.jsx` captures session state and checks it after fetch and JSON parsing for `/v1/auth/me`, refresh, and organization/invitation refreshes. It synchronously aborts owned verification and organization-refresh controllers on login, logout, token storage events, and cross-tab authentication changes. The guarded current-session `401` positive control remains fail-closed.

The fresh 11-scenario Chrome run dynamically delivered stale `/auth/me` success, stale `401`/`403`/`404`, stale organization-refresh success, and a current-session `401`. It recorded non-mutation for stale results and logout for the current denial. It also passed token replacement and UI sign-out late-response scenarios.

### A1 finding — same-session operation ordering is not owned

**Classification: A — material correctness blocker.**

At [AuthContext.jsx](../frontend/src/context/AuthContext.jsx#L660), `switchOrganization()` captures only the current `sessionLifecycle` generation. `acceptInvitation()` follows the same pattern at lines 725 onward. Neither operation has a distinct request owner or monotonically ordered operation generation. On a successful response, both call `handleAuthSuccess()`, which invalidates the session tracker for the newly returned token.

This creates a deterministic race: issue switch-to-Org-B, then switch-to-Org-C while both use token A. If the earlier Org-B response completes first, it passes the session check and advances the session epoch. The later Org-C response then fails `isCurrent()` and returns `null`, even though Org C was the newer user action. The final UI/session can select Org B. This is precise source-level reasoning; the fresh suite does not dynamically overlap two organization-switch operations within one session.

**Invariant affected:** a stale completion must not supersede a newer user-authorized organization transition, and legitimate same-session operations must not invalidate each other solely by response order.

**Required action:** give organization transitions and invitation acceptance explicit per-operation ownership/ordering (or serialize them at the UI/action boundary), ensure an older completion cannot commit after a newer action begins, and add a deferred-response regression that resolves the two operations in both orders. Keep token-generation freshness and the current-session denial control.

This does not invalidate the demonstrated cross-session stale-response fix; it narrows the claim that all A1 lifecycle cases are closed.

## A2 — Organization-protected state

### A2 finding — organization-only stamps do not bind a session or user

**Classification: A — material authorization-context correctness blocker.**

`visibleAuditSummary` and `visiblePersonas` compare only their stored organization ID with `activeOrg.id` ([App.jsx](../frontend/src/App.jsx#L1752)). The transition clear path at lines 1150–1159 clears organization-protected state only when `transitionProtectedContext()` is called. In contrast, `AuthContext.jsx` directly calls `authTransitionGuard.invalidate()` for cross-tab login/logout and storage token changes ([AuthContext.jsx](../frontend/src/context/AuthContext.jsx#L169)); the App guard subscriber at [App.jsx](../frontend/src/App.jsx#L1758) aborts requests and synchronizes refs but does not clear these protected values. The App effect that detects changed `authUser`, organization, or token and calls `transitionProtectedContext()` is a passive effect ([App.jsx](../frontend/src/App.jsx#L1781)).

If a new user or token remains bound to the same organization, the first render after the auth state update can still satisfy `auditSummaryOrgId === activeOrg.id` and `personasOrgId === activeOrg.id`. Existing `activePersona` is also stored separately and can be read by the header/profile before the passive clear. A lower-privilege or different user in the same organization can therefore see state loaded under the previous session during this transition window. This is source-level reasoning; no same-organization token/user transition is exercised in the current browser harness.

**Invariant affected:** protected state must be unavailable as soon as user/session ownership changes, including when the organization ID is unchanged.

**Required action:** bind rendered audit, persona/member, and active-persona state to the full user/session scope (or synchronously invalidate those values for all auth transitions before React renders). Add browser checks for same-org token replacement and same-org user replacement, and assert old sentinels are absent in the first transition render and while new-context requests are pending, denied, empty, or failed.

## A3 — Workspace request ownership

**Classification: no new material defect found in inspected ownership paths.** `createRequestOwner()` issues distinct numeric IDs; `release(id)` cannot release a newer active owner ([batchLoader.js](../frontend/src/utils/batchLoader.js#L118)). The automatic `/workspaces` loader releases its own ID on success, `finally`, and cleanup. The BroadcastChannel path acquires a new owner, aborts its previous local request, checks owner and context freshness after fetch/JSON, and releases only its ID on completion and cleanup ([App.jsx](../frontend/src/App.jsx#L1187)).

The fresh Chrome scenario used two separate pages in one browser context, delivered a held initial workspace list after the second page emitted `WORKSPACE_CHANGED`, verified the stale list did not revert the active workspace, then positively switched and loaded Org A documents. Scenario result: pass. This establishes the tested overlap/recovery path; it is not a proof of every unmount/error interleaving.

## B1 — Browser regression quality

**Classification: B — material evidence gap for persona retention and same-session ordering.**

The harness contains 11 scenarios and uses real separate pages for its second-tab scenario. Deferred fetches are delivered into application continuations. The final fingerprint-bound browser report passed all 11 scenarios with zero page errors, unexpected console errors, or HTTP 5xx.

However, scenario 9 at [pb1_security_and_multiorg.mjs](../frontend/e2e/pb1_security_and_multiorg.mjs#L875) only seeds and checks an audit summary sentinel. It installs a `/v1/users?...` hold and records `org_b_users_404_resolved`, but the scenario’s `passed` expression at lines 928–934 does not require `bUsersResolved`. It does not add an Org A persona/member sentinel and does not assert that it disappears. Consequently, a passing scenario does not prove the persona/member clearing claimed in the correction report. It also does not cover same-org token/user replacement or two overlapping switch actions.

**Required action:** make the users/persona response delivery part of the pass condition, seed a distinct protected member/persona sentinel, and assert it is unavailable across organization and same-organization session transitions. Add both-order deferred organization-switch overlap coverage. Keep the existing positive controls.

## B2 — Source and artifact binding

**Classification: resolved for the final independent browser run.**

The checked-in runner now includes `backend/app`, `frontend/src`, and `frontend/e2e`. I independently recomputed the runner’s sorted `SHA256  relative/path` manifest: **393 files**, fingerprint `72CA35F57573D68A8618CBAF42A8588D3582BECECB748C05BDC4592FB85AF754`. The final fresh browser report records this exact fingerprint. Its SHA-256 is `943DC4CB80566A633395DC335B57FEE49A4BDF8C4584D19A6BC6AE67D1E599DE`.

One earlier direct browser attempt in this continuation produced `source_fingerprint: unknown` because the equivalent invocation omitted `PB1_SOURCE_FINGERPRINT`. That report was preserved. I reran the suite on a new disposable identity with the independently computed fingerprint supplied; the final bound report passed all scenarios. The first artifact is not used for acceptance.

## Fresh independent verification

| Check | Independently executed result |
|---|---|
| Frontend | `npm.cmd test`: **19/19**, exit 0. |
| Batch 1 helpers | `node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js`: **13/13**, exit 0. |
| Production build | `npm.cmd run build`: exit 0; 1,908 modules; main bundle 439.87 kB / 98.12 kB gzip; existing 500.16 kB PDF vendor chunk warning. |
| Comparator | `python benchmarks/performance/batch1/compare_responses.py --self-test`: **12/12**, exit 0, including timestamp, tenant, identity, pagination, ordering, status, omitted-family, and all-13 positive controls. |
| Browser | Direct Node/Docker equivalent of the checked-in runner; **11/11**, exit 0; zero page errors, unexpected console errors, HTTP 5xx. Final report path: `verify-artifacts/pb1-auth-lifecycle-acceptance-20261227/browser-bound/pb1-multiorg-report.json`; SHA-256 above; source fingerprint matches 393-file manifest. |
| Backend | Direct Docker Compose equivalent; fresh DB `trulin_test_fresh_2612271415`, project `trulin-verify-pb1alc4-20261227`; `APP_ENV=test`, `LLM_PROVIDER=mock`; `current_database()` was checked before migration and matched the unique DB name. `alembic upgrade head`, `alembic current` (`i6d2e3f4a5b7`), `alembic check`: all exit 0, no drift. Collection: 1,629 nodes, exit 0, inventory hash `F66D1F5116DE4FF71FCEE6B3B8648675D5F81D0E0A1F548EE9000312B59FB705`. Full pytest: **1,619 passed, 10 skipped, 5 warnings, 5 subtests passed in 180.04s**, exit 0. |
| Whitespace/staging | `git diff --check`: exit 0; staged count 0. |

The host execution policy is `Restricted`; neither `.ps1` runner was invoked or bypassed. The successful direct Docker/Node equivalents used newly named projects and databases. Two preliminary backend attempts stopped on wrapper/output handling errors and cleaned only their own resources; the successful backend retry completed. One browser attempt failed its readiness probe and cleaned only its own resources; the later runner-equivalent setup completed. No production DB or port 5433 was accessed. No paid service or additional expenditure was used.

### Backend fingerprint reconciliation

The expected historical backend full-source hash `F103AC70EA92FDB19B62C9F369E0252DE78911F50EA3A739C1D7D84DE63F7531` (1,442 files) is present in the retained verification record. Comparing its retained manifest with the current documentation inventory showed one path absent from that historical manifest: `docs/PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_CORRECTION.md`, an independently authorized documentation addition. The executable-source fingerprint still independently recomputes to `49F41CB4714E05159563EEB938D26DA61A21D4E998FCB1468479360533FF7A8B` (412 files); test/fixture fingerprint remains `34CE1CB11CB7E156546894975E676954DD4F214F56077B7BCBCFEE3F35D0508B` (971 files); dependency fingerprint remains `7F94451FA384C96BF553397813279D36FCCC941904B5059077AF1BCAECC32241` (13 files). With that authorized correction document present, the pre-this-report full fingerprint recomputes to `082DF47622D6062254E15893319DE3D894C6C050F40227496B4F210AEAAAA9F6` (1,443 files), and the documentation category is 47 files with hash `C09DAA910BF805590F03EFCDB0E96DC92934DDBC23D64FED0FCE7CA37E0C0AE2`. This is documentation inventory drift, not unexplained implementation-source drift. The new acceptance report is a further authorized documentation path and is not folded into the stated pre-report fingerprint.

## PB1-F02 through PB1-F06 and founder decisions

The pooled benchmark was not rerun. I copied its retained input artifacts to a temporary directory, ran `summarize.py` there, and removed that temporary directory. The recomputed summary SHA-256 matched the retained `summary.json` exactly: `7D0CAECAF8CF73C59429681D0562A82A2238F8BB0B2BA0A87C07629052A4A519`. Baseline is pinned and resolved to `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`, `is_alternative=false`; total recorded HTTP errors are zero; B and C each compare equivalent across 13/13 families. This is retained-artifact recomputation, not a fresh 3,900-request benchmark.

PB1-FD-01 remains approved: retain gzip and the documented CPU/tail-latency trade-off, subject to security and correctness. PB1-FD-02 remains approved: retain the documented both-prohibited identity compatibility override; do not introduce strict HTTP 406. No new founder trade-off decision is needed.

## Candidate identity and preservation

Before this report, `git status` contained the expected **42 worktree paths: 10 modified tracked, 32 untracked, 0 staged**. The original 38-path candidate is represented alongside its separately authorized documentation additions; no unexplained application/test implementation paths were found. Adding this report makes **43 worktree paths**. `docs/DEVELOPMENT_STATUS.md` is an already modified candidate path and is the only other file updated for this acceptance. Verification artifacts are under the ignored `verify-artifacts/` tree.

The exact 42-path pre-report inventory was:

**Modified tracked (10):**

- `backend/app/api/v1/documents.py`
- `backend/app/api/v1/sources.py`
- `backend/app/db/database.py`
- `backend/app/db/repositories/claim_repository.py`
- `backend/app/main.py`
- `docs/DEVELOPMENT_STATUS.md`
- `docs/TESTING_AND_VERIFICATION.md`
- `frontend/src/App.jsx`
- `frontend/src/components/DocumentWorkspaceExplorer.jsx`
- `frontend/src/context/AuthContext.jsx`

**Untracked (32):**

- `backend/app/core/perf_middleware.py`
- `backend/scripts/seed_pb1_multiorg_e2e.py`
- `backend/tests/unit/test_performance_batch1.py`
- `benchmarks/performance/batch1/README.md`
- `benchmarks/performance/batch1/benchmark.py`
- `benchmarks/performance/batch1/compare_responses.py`
- `benchmarks/performance/batch1/dataset.py`
- `benchmarks/performance/batch1/memory_profile.py`
- `benchmarks/performance/batch1/run.ps1`
- `benchmarks/performance/batch1/summarize.py`
- `docs/PERFORMANCE_BASELINE.md`
- `docs/PERFORMANCE_BATCH_1.md`
- `docs/PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_CORRECTION.md`
- `docs/PERFORMANCE_BATCH_1_CORRECTIVE_REGISTER.md`
- `docs/PERFORMANCE_BATCH_1_F01_INDEPENDENT_ACCEPTANCE.md`
- `docs/PERFORMANCE_BATCH_1_F01_TRANSITION_CORRECTION.md`
- `docs/PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md`
- `docs/PERFORMANCE_BATCH_1_FINAL_EVIDENCE_REMEDIATION.md`
- `docs/PERFORMANCE_BATCH_1_FINAL_TARGETED_CORRECTIONS.md`
- `docs/PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md`
- `docs/PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md`
- `docs/PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md`
- `docs/PERFORMANCE_OPTIMIZATION_PLAN.md`
- `docs/adr/ADR-0001-auth-sensitive-client-caching.md`
- `docs/adr/ADR-0002-bounded-security-aware-compression.md`
- `docs/adr/ADR-0003-timing-semantics-and-benchmarking.md`
- `frontend/e2e/pb1_security_and_multiorg.mjs`
- `frontend/src/utils/batchLoader.js`
- `frontend/src/utils/batchLoader.test.js`
- `frontend/src/utils/folderTree.js`
- `frontend/src/utils/folderTree.test.js`
- `scripts/run_pb1_browser_e2e.ps1`

Protected components remain unchanged:

- `frontend/src/components/CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`
- `frontend/src/components/PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`

All five previous independent reports remain byte-for-byte unchanged:

- `docs/PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md`: `EBC9F8B51C104221A7FA9C7A1DCB4F7CC74EE31E870965B79813BA6CEA69C574`
- `docs/PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md`: `1EA441A42AB6DC996D9E66306BC8088D014F8B5012A3DE671BA989DBC90B0196`
- `docs/PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md`: `B5FA39DC30516F457A9EEFC613CE724A0DDBDDB9D5A2157C5A29C101294CAF43`
- `docs/PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md`: `AB8BB97A49EE56C3C24A8FFB4E78972B09E8D997D89C668B6DF6C82011E5EAD6`
- `docs/PERFORMANCE_BATCH_1_F01_INDEPENDENT_ACCEPTANCE.md`: `28183C4C86287429EA1ED2779F06A9D7C1CABA4FD527762CCC5FAE4C484095E2`

## Disposable cleanup and exact next action

Fresh backend project `trulin-verify-pb1alc4-20261227` and fresh browser project `trulin-e2e-pb1alc3-20261227` were cleaned; final inventory showed no containers, networks, volumes, or images matching the acceptance prefixes. Temporary benchmark copy was removed. No `.token` artifacts remain in the new acceptance directories. No Git staging/commit/push/reset/stash/branch operation, production deployment, Batch 2–4 work, orchestrator integration, or spending occurred.

**Next action:** correct the same-org user/session render binding and establish latest-action ordering for organization transition requests; expand browser assertions for persona/member sentinel disappearance and both completion orders of overlapping organization switches; then repeat targeted acceptance with fresh uniquely named disposable identities. Do not approve a founder commit before those checks pass.
