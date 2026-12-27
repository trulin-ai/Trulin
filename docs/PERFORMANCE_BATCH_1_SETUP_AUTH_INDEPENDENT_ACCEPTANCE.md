# Performance Batch 1 Setup Authorization Independent Acceptance

**Date:** 2026-12-27  
**Repository:** `B:\Trulin`  
**Branch / HEAD:** `main` / `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`

## Verdict

**HOLD — MATERIAL CORRECTIVE IMPLEMENTATION REQUIRED**

The setup-wizard session and token-handoff correction is structurally sound in source, and its retained backend and browser evidence is internally consistent. Acceptance found a separate material setup correctness defect: the wizard creates initial-member invitation rows with `status="accepted"`, but the invitation acceptance endpoint only accepts rows with `status="pending"`. Those users cannot accept the invitations produced by the wizard. The setup regression includes an initial member but does not assert the invite state or acceptance flow.

Fresh PostgreSQL/backend and Chrome runs were also blocked before infrastructure creation by Docker’s configured credential helper failing to access its logon session. That is an evidence blocker in addition to the material defect; it does not replace the Class A finding.

## Scope and preservation

This was an acceptance-only review. No application or test file was changed. No Git state operation, deployment, production/database access, permission or execution-policy bypass, Batch 2–4 work, orchestrator integration, or paid operation occurred. The PowerShell execution policy remains `Restricted`. The authorized deliverables are this report and the update to `docs/DEVELOPMENT_STATUS.md`.

The branch and HEAD match the requested baseline. Before this report, the worktree contained 48 candidate paths: 18 modified tracked files and 30 untracked paths, with zero staged paths. The additional report makes 49 paths (18 modified, 31 untracked); the status update stays within the already modified status document. The inventory at review time was:

- **Modified tracked:** `backend/app/api/v1/documents.py`, `backend/app/api/v1/organizations.py`, `backend/app/api/v1/sources.py`, `backend/app/db/database.py`, `backend/app/db/repositories/claim_repository.py`, `backend/app/main.py`, `backend/app/schemas/organization.py`, `docs/DEVELOPMENT_STATUS.md`, `docs/TESTING_AND_VERIFICATION.md`, `frontend/src/App.jsx`, `frontend/src/components/DocumentWorkspaceExplorer.jsx`, `frontend/src/components/ExecutiveRoiModal.jsx`, `frontend/src/components/HomeOverview.jsx`, `frontend/src/components/OrganizationSetupWizardModal.jsx`, `frontend/src/components/UserProfileStudio.jsx`, `frontend/src/context/AuthContext.jsx`, `frontend/src/utils/apiClient.js`, `frontend/src/utils/apiClient.test.js`.
- **Untracked:** `backend/app/core/perf_middleware.py`, `backend/scripts/seed_pb1_multiorg_e2e.py`, `backend/tests/integration/test_session_concurrency.py`, `backend/tests/unit/test_performance_batch1.py`, `benchmarks/`, `docs/PERFORMANCE_BASELINE.md`, `docs/PERFORMANCE_BATCH_1.md`, `docs/PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_CORRECTION.md`, `docs/PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_INDEPENDENT_ACCEPTANCE.md`, `docs/PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_CORRECTION.md`, `docs/PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_INDEPENDENT_ACCEPTANCE.md`, `docs/PERFORMANCE_BATCH_1_CORRECTIVE_REGISTER.md`, `docs/PERFORMANCE_BATCH_1_F01_INDEPENDENT_ACCEPTANCE.md`, `docs/PERFORMANCE_BATCH_1_F01_TRANSITION_CORRECTION.md`, `docs/PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md`, `docs/PERFORMANCE_BATCH_1_FINAL_EVIDENCE_REMEDIATION.md`, `docs/PERFORMANCE_BATCH_1_FINAL_TARGETED_CORRECTIONS.md`, `docs/PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md`, `docs/PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md`, `docs/PERFORMANCE_BATCH_1_SYSTEMIC_AUTH_CLOSURE.md`, `docs/PERFORMANCE_BATCH_1_SYSTEMIC_AUTH_INDEPENDENT_ACCEPTANCE.md`, `docs/PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md`, `docs/PERFORMANCE_OPTIMIZATION_PLAN.md`, `docs/adr/`, `frontend/e2e/pb1_security_and_multiorg.mjs`, `frontend/src/utils/batchLoader.js`, `frontend/src/utils/batchLoader.test.js`, `frontend/src/utils/folderTree.js`, `frontend/src/utils/folderTree.test.js`, `scripts/run_pb1_browser_e2e.ps1`.

All eight prior independent acceptance reports were left untouched. Their current SHA-256 values were checked; the seven reports with recorded prior digests match those digests. The systemic report was also left untouched and currently hashes to `A8164C6A76EDBE3BCE8B4C1DB7AD92544A25A780B56EF08EC9AE32DD803D3BB8`. Protected `CandidateApprovalsStudio.jsx` and `PatternApprovalBoard.jsx` match their expected digests `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8` and `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`.

## Findings

### Class A — Setup-created member invitations are unusable

At `backend/app/api/v1/organizations.py:495–521`, `complete_organization_setup_wizard` loops over `data.initial_members`, creates an `OrganizationInvite`, and stores it with `status="accepted"` (line 520). The nearby comment says these are pending invitations. The token-based acceptance route at lines 1212–1226 rejects any invite whose status is not `pending`; the direct acceptance route also queries only pending rows. The setup-created rows therefore cannot be accepted through either supported acceptance path. The new setup success regression calls `_setup_payload`, which includes an `initial_members` entry, but only asserts the organization, document, agent, activity, and session results. It does not assert that the invitation is pending, appears in the pending-invitations response, or can be accepted.

This is a material correctness defect in the candidate. Corrective implementation should either create genuinely pending invitations with valid pending-invite semantics or remove this invitation creation path and route setup invitations through the existing supported flow. Add a disposable PostgreSQL regression that completes setup, verifies the invite is pending and discoverable, then accepts it and verifies the resulting membership/session. No correction was made under this acceptance authorization.

This `status="accepted"` behavior is also present at the expected HEAD; it predates this setup-session correction. It is still relevant to the candidate because setup exposes and exercises this flow.

### Class B — Fresh database and browser execution blocked

Fresh frontend and local deterministic checks completed, but fresh backend/Alembic/PostgreSQL and Chrome E2E execution did not. A normal `docker version` call succeeded. A normal `docker compose ... build backend-tests` attempt for the unique project `trulin-verify-pb1accept-20261227` exited 1 before containers or a database were created. Docker reported access denied reading `C:\Users\PRASANNA_KUMAR\.docker\config.json` and the configured credential helper failed with “A specified logon session does not exist.” No alternate Docker configuration, elevation, or policy bypass was attempted. The restricted PowerShell policy was not changed or bypassed.

### Class D — Public invite-token acceptance lacks a row lock

The separate unauthenticated `POST /v1/organizations/invites/accept` path reads a pending invite without `FOR UPDATE`, then creates or updates the membership, marks the invite accepted, and rotates `active_session_id`. The token is a bearer credential for the invited user, and the unique `(organization_id, email)` constraint prevents duplicate membership rows. Concurrent duplicate acceptance can still race and return a token that loses the final session write for an existing membership. No cross-tenant authorization bypass was demonstrated by this source review, and the path is distinct from authenticated setup completion, organization switching, and direct invite acceptance, which lock and revalidate their rows. Treat the missing invite lock as a nonblocking future hardening item, not as a reason to reopen the approved founder trade-offs. It was not dynamically exercised in this environment.

No Class C finding applies. Founder decisions `PB1-FD-01` and `PB1-FD-02` remain approved and unchanged.

## Independent source review

### Backend session transition

`complete_organization_setup_wizard` captures the authenticated caller’s expected session ID, locks the organization first and caller user second, and uses `populate_existing=True` on both locking reads. Before mutation it rechecks the organization is active, the caller is active, the locked caller’s session still equals the expected session, the caller remains bound to the locked organization, and the caller retains the administrator role and `ORG_SETTINGS_MANAGE` permission. Setup mutations and the new `active_session_id` are committed together. Access and refresh tokens are created with that same new session ID after commit. The dependency rejects prior session IDs.

The six existing and three new PostgreSQL test sources were inspected. The three setup cases cover successful access/refresh rotation, logout while blocked, and a newer login while blocked. `_wait_until_blocked_by` polls `pg_stat_activity` and `pg_blocking_pids` against the held transaction’s backend PID before logout/login proceeds; this proves a PostgreSQL request is blocked by the held lock, rather than relying on a fixed sleep. The rollback assertions cover organization state, documents, agents, invites, activity rows, and the authoritative session. These source-level test assertions are substantive. Their execution in the retained full suite is historical evidence, not a fresh execution by this reviewer.

Other authenticated session paths inspected include signup/login/persona login/SSO establishment, refresh revalidation and reuse, logout revocation, user role/status revocation, organization switching, and direct invite acceptance. Setup and organization-switch lock order is organization then user; direct acceptance locks its invite and target organization before caller/member rows. No new deadlock or partial-commit issue was found in the setup correction. The unauthenticated invite-token path is addressed separately as Class D above.

### Frontend handoff and ownership

`AuthContext.completeOrganizationSetup` is serialized through the same FIFO organization-transition chain. It checks account/session ownership before sending, after fetch, after reading the response, and before applying the result. A committed setup response places the replacement access token in `latestCommittedTokenRef` while a newer same-tab transition is queued; the next operation uses that token. The latest setup operation calls `handleAuthSuccess` with access and refresh tokens before returning to the wizard, so Step 5 receives an installed authenticated session. A stale operation returns as superseded and cannot install its token. Current `401 SESSION_SUPERSEDED` handling closes the session rather than reporting setup success.

`OrganizationSetupWizardModal` moves to Step 5 only when the returned result is not superseded and checks session ownership before Launch. `App.jsx` gates the modal on authentication and its defensive callback checks the captured current session before applying an access/refresh token. `apiClient.js` keeps the organization transition exemption restricted to the intended POST paths; the negative method/path test is part of the fresh frontend suite. No false-success or stale protected-state issue was found in these paths during source review.

### Browser regression quality

The retained report contains all 18 scenarios and every scenario’s `passed` field is true. Scenario 18’s successful path uses a real backend registration and setup request, verifies access and refresh rotation, new `/auth/me` success, old-token `401 SESSION_SUPERSEDED`, new refresh success, and authenticated Launch. Its newer-login and logout stale-response cases intentionally use held synthetic setup responses to test frontend ownership; they do not simulate the backend lock race. The backend PostgreSQL tests cover that backend race. The report’s aggregate includes every scenario plus zero page errors, unexpected console errors, and HTTP 5xx. Existing authorization/catalog, multi-organization, profile, dashboard, invitation, and organization-switch scenarios remain substantive from their request-delivery and positive/negative assertions.

## Verification and evidence

### Freshly executed in this acceptance

| Check | Result |
|---|---|
| `frontend: npm.cmd test` | 20/20 passed; exit 0 |
| `frontend: node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js` | 15/15 passed; exit 0 |
| `frontend: npm.cmd run build` | Exit 0; 1,908 modules; main JS 451.61 kB / 101.09 kB gzip; existing 500.16 kB PDF vendor chunk warning |
| `python benchmarks/performance/batch1/compare_responses.py --self-test` | 12/12 controls passed; exit 0 |
| `git diff --check` before documentation | Exit 0 |
| Fresh disposable backend setup/build | Blocked before container/database creation by Docker credential-helper access error; no backend result claimed |
| Fresh 18-scenario Chrome E2E | Not run; isolated backend stack could not be built |

The frontend build regenerated ignored `frontend/dist` output only. It did not change the candidate inventory.

### Retained historical evidence, independently inspected

- Backend verifier artifact `verify-artifacts/pb1-setup-auth-20261227/backend-verify/pytest_run.log` records **1,628 passed, 10 skipped, 5 warnings, 5 subtests passed in 153.48s**, exit 0. Its migration log records Alembic `i6d2e3f4a5b7 (head)` and a clean `alembic check`. Its collected inventory contains all nine session tests, including the three setup tests. This is the prior implementation run, not a fresh run here.
- The current backend executable-source fingerprint is `82A276A7B11BD1A5A317B314D847A2C86E9EA0406C0D219FB41EB5F1A9E68559` across 412 files; test/fixture fingerprint `D4715B8A4F34E038D869CA0DAA61C21C8334857F234BE710A558355584C8A234` across 972 files; dependency fingerprint `7F94451FA384C96BF553397813279D36FCCC941904B5059077AF1BCAECC32241` across 13 files. All match the retained run. The collected test inventory is 1,638 nodes with matching digest `3583551F0BD2A558CA06E03A807DA6B71FDE1685EB6F974653A53D9EB0A050DB`.
- At the source reconciliation point before this report and its status entry were added, the combined 1,449-file backend verifier source digest was `59B204E3421A9611E34461129A95C7DFB3404EC50756F0E6858FCEDFABD79449`, versus retained `DD6194E2CE89F9935681B26A247721D9AC94A2CBFC6F4FB3CCD4F0F9A612161D`. The only differing test-document file was `docs/DEVELOPMENT_STATUS.md`, which had authorized documentation updates after the retained run; all other 51 docs and the executable/test/dependency categories matched. The acceptance report and added status entry are separately authorized documentation and necessarily change the combined docs-inclusive digest again. This is documented inventory drift, not unexplained implementation drift.
- The retained browser report SHA-256 is `6EED9BC682C4F028D59698E5AA493A40CBEA019E9DE7D7ECE68BD13EAE61D561`; its report says `all_passed=true`, 18/18 scenarios true, no page errors, no unexpected console errors, and no HTTP 5xx. Its source fingerprint `357A901DAAFA19EF23458165C21DD47203B132D1436B0E38EF866A253D411DE1` was independently recomputed over 393 current files and matches exactly. The E2E result remains historical. The retained setup screenshot SHA-256 is `B7C3A355B1E9CC27EDB37648071B0D30628E3A1D5248643B3943A667FD8A9A4F`; visual review shows the completed organization dashboard and authenticated state.
- No benchmark was rerun. Existing pinned benchmark evidence remains unchanged. This setup correction does not change the compression implementation. PB1-FD-01 gzip trade-offs and PB1-FD-02 non-strict both-prohibited identity behavior remain approved; no strict 406 behavior was introduced.

## Required next action

Correct the initial-member invitation status/acceptance behavior and add a real disposable PostgreSQL regression proving the setup-created invitation can be discovered and accepted. Then repeat the nine session regressions, Alembic upgrade/current/check, full backend suite, and all 18 Chrome scenarios in an environment where ordinary Docker access succeeds. Preserve the current host’s PowerShell execution policy and Docker configuration; do not use production or port 5433. `TR-014`, `TR-015`, `TR-018`, and `TR-019` remain open. No commit approval or production readiness is granted.
