# Performance Batch 1 Setup Invitation Independent Acceptance

**Date:** 2026-12-27  
**Repository:** `B:\Trulin`  
**Branch / HEAD:** `main` / `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`

## Verdict

**HOLD — MATERIAL CORRECTIVE IMPLEMENTATION REQUIRED**

The setup-invitation correction fixes the unusable setup-created invitations and its source/test design is sound for normal sequential acceptance. The newly usable public token-acceptance path has a reachable concurrent session-issuance race: for an existing target-org membership, two requests can both observe a pending invite, both return `200` with different session tokens, and the last committed `active_session_id` makes the other returned token immediately invalid. This violates the single-session and successful-response consistency contract. The accepted correction report disclosed the missing invite lock as Class D, but the source-level mechanism and impact make it a Class A correctness defect.

Fresh backend, PostgreSQL, Alembic, and Chrome checks were blocked before infrastructure creation by the Docker credential helper. Local frontend checks passed. Retained backend and browser evidence matches the expected code/test fingerprints and artifact digests, but is historical rather than fresh execution by this reviewer.

## Scope, inventory, and preservation

No application or test file was changed. No Git state operation, deployment, production or development database access, port 5433 access, permission or execution-policy bypass, Batch 2–4 work, orchestrator integration, or paid operation occurred. The frontend build regenerated ignored `frontend/dist` output only. `Get-ExecutionPolicy` remains `Restricted`.

At review start, `git status --short` had **51 collapsed entries**; `git status --short --untracked-files=all` had **59 individual paths** (18 modified tracked files and 41 untracked files); staged count was zero. The report below adds one untracked file, making **52 collapsed entries / 60 expanded paths**, still with zero staged files. `docs/DEVELOPMENT_STATUS.md` was already modified and its update below remains within that authorized documentation path.

The 18 modified tracked files are:

`backend/app/api/v1/documents.py`, `backend/app/api/v1/organizations.py`, `backend/app/api/v1/sources.py`, `backend/app/db/database.py`, `backend/app/db/repositories/claim_repository.py`, `backend/app/main.py`, `backend/app/schemas/organization.py`, `docs/DEVELOPMENT_STATUS.md`, `docs/TESTING_AND_VERIFICATION.md`, `frontend/src/App.jsx`, `frontend/src/components/DocumentWorkspaceExplorer.jsx`, `frontend/src/components/ExecutiveRoiModal.jsx`, `frontend/src/components/HomeOverview.jsx`, `frontend/src/components/OrganizationSetupWizardModal.jsx`, `frontend/src/components/UserProfileStudio.jsx`, `frontend/src/context/AuthContext.jsx`, `frontend/src/utils/apiClient.js`, and `frontend/src/utils/apiClient.test.js`.

The 41 untracked individual files are:

- `backend/app/core/perf_middleware.py`
- `backend/scripts/seed_pb1_multiorg_e2e.py`
- `backend/tests/integration/test_session_concurrency.py`
- `backend/tests/integration/test_setup_invitation_lifecycle.py`
- `backend/tests/unit/test_performance_batch1.py`
- `benchmarks/performance/batch1/README.md`, `benchmark.py`, `compare_responses.py`, `dataset.py`, `memory_profile.py`, `run.ps1`, and `summarize.py`
- `docs/PERFORMANCE_BASELINE.md`, `PERFORMANCE_BATCH_1.md`, `PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_CORRECTION.md`, `PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_INDEPENDENT_ACCEPTANCE.md`, `PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_CORRECTION.md`, `PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_INDEPENDENT_ACCEPTANCE.md`, `PERFORMANCE_BATCH_1_CORRECTIVE_REGISTER.md`, `PERFORMANCE_BATCH_1_F01_INDEPENDENT_ACCEPTANCE.md`, `PERFORMANCE_BATCH_1_F01_TRANSITION_CORRECTION.md`, `PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md`, `PERFORMANCE_BATCH_1_FINAL_EVIDENCE_REMEDIATION.md`, `PERFORMANCE_BATCH_1_FINAL_TARGETED_CORRECTIONS.md`, `PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md`, `PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md`, `PERFORMANCE_BATCH_1_SETUP_AUTH_INDEPENDENT_ACCEPTANCE.md`, `PERFORMANCE_BATCH_1_SETUP_INVITATION_CORRECTION.md`, `PERFORMANCE_BATCH_1_SYSTEMIC_AUTH_CLOSURE.md`, `PERFORMANCE_BATCH_1_SYSTEMIC_AUTH_INDEPENDENT_ACCEPTANCE.md`, `PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md`, and `PERFORMANCE_OPTIMIZATION_PLAN.md`
- `docs/adr/ADR-0001-auth-sensitive-client-caching.md`, `ADR-0002-bounded-security-aware-compression.md`, and `ADR-0003-timing-semantics-and-benchmarking.md`
- `frontend/e2e/pb1_security_and_multiorg.mjs`
- `frontend/src/utils/batchLoader.js`, `batchLoader.test.js`, `folderTree.js`, and `folderTree.test.js`
- `scripts/run_pb1_browser_e2e.ps1`

All nine prior independent acceptance reports were hash-checked and remain unchanged:

| Report | SHA-256 |
|---|---|
| `PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md` | `EBC9F8B51C104221A7FA9C7A1DCB4F7CC74EE31E870965B79813BA6CEA69C574` |
| `PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md` | `1EA441A42AB6DC996D9E66306BC8088D014F8B5012A3DE671BA989DBC90B0196` |
| `PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md` | `B5FA39DC30516F457A9EEFC613CE724A0DDBDDB9D5A2157C5A29C101294CAF43` |
| `PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md` | `AB8BB97A49EE56C3C24A8FFB4E78972B09E8D997D89C668B6DF6C82011E5EAD6` |
| `PERFORMANCE_BATCH_1_F01_INDEPENDENT_ACCEPTANCE.md` | `28183C4C86287429EA1ED2779F06A9D7C1CABA4FD527762CCC5FAE4C484095E2` |
| `PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_INDEPENDENT_ACCEPTANCE.md` | `208C19A76A146C6BB40CC880CDC441E93B145F91E3BDD45BB63EECAFAB847AB6` |
| `PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_INDEPENDENT_ACCEPTANCE.md` | `2BEFDA2E0977E81E2C1879CAC91030D1901472185A5A8E34998A70D610369EC0` |
| `PERFORMANCE_BATCH_1_SYSTEMIC_AUTH_INDEPENDENT_ACCEPTANCE.md` | `A8164C6A76EDBE3BCE8B4C1DB7AD92544A25A780B56EF08EC9AE32DD803D3BB8` |
| `PERFORMANCE_BATCH_1_SETUP_AUTH_INDEPENDENT_ACCEPTANCE.md` | `0AAB6A918BFCA3CBA5CE9E8AB358A0106E76A1DBE6A1DADA4A7770DBBDF227EC` |

Protected components are unchanged: `CandidateApprovalsStudio.jsx` SHA-256 `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`; `PatternApprovalBoard.jsx` SHA-256 `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`.

## Findings

### Class A — Public invite acceptance can return a superseded session as success

`backend/app/api/v1/organizations.py:1227–1292` (`accept_invite`) selects the invite by token without `FOR UPDATE`, checks `invite.status == "pending"`, finds or creates the target-org user, assigns a fresh `active_session_id`, marks the invite accepted, and commits. The commit does not conditionally update the invite from pending, and no lock or post-wait status revalidation excludes a concurrent request that already read the pending row. `backend/app/api/deps.py:83–85` later accepts only the one session ID currently stored on that user.

The existing-user branch is reachable: a pending setup invite can be created while no member exists, then an organization administrator can create that user through `POST /v1/users` (`backend/app/api/v1/users.py:60–92`) before the invite is redeemed. Two valid requests carrying the same invite token can then both read `pending`, both update the same existing user with different session IDs, and both commit/return success. PostgreSQL serializes the user-row writes, but it does not make the earlier invite-status read conditional. The later write wins; the other response’s token fails the authoritative session check. This is an API correctness/session-consistency defect, not a demonstrated cross-tenant authorization bypass: both requests need the bearer invite token, and role/org values remain bound to the invitation.

The `(organization_id, email)` unique constraint on `users` (`backend/app/db/models/user.py:27–31`) protects the no-existing-user case from creating two memberships. In that branch a concurrent duplicate insert should make one transaction fail and roll back, but it can surface as an unhandled database error rather than a clean duplicate-invite response. This constraint does not protect the existing-user branch above.

**Minimum acceptance condition:** lock the pending invitation row (using the established invite → organization → user order), refresh state after waiting, and revalidate pending status before changing membership/session or committing. Add disposable PostgreSQL concurrency coverage for two token acceptances against an existing target-org member; assert one success, one explicit already-accepted rejection, and that the sole successful response token matches the authoritative `active_session_id`. Include the new-member/unique-conflict case or otherwise map that collision to the same clean rejection.

### Class B — Fresh backend and browser gates could not run

Normal diagnostics showed `docker version` could print client information but could not connect to the Engine named pipe; `docker info --format '{{.ServerVersion}}|{{.Driver}}|{{.DockerRootDir}}'` exited 1 with `permission denied while trying to connect to the docker API at npipe:////./pipe/docker_engine`. A normal build attempt with a valid unique disposable identity, `TRULIN_DISPOSABLE_DB=trulin_test_fresh_2612272393 docker compose -p trulin-verify-pb1invaccept-20261227 -f docker-compose.test.yml build backend-tests`, exited 1 with `error listing credentials ... A specified logon session does not exist. It may already have been terminated.` No project container, database, or test run was created. Docker config was not read or changed; no alternate identity, elevation, execution-policy bypass, or security-control change was attempted.

Because of that environment failure, the nine session regressions, three setup-invitation regressions, Alembic upgrade/current/check, full backend suite, and Chrome E2E were not executed freshly by this reviewer. `git diff --check` is independently run after this documentation update below.

### Class D — Setup deduplication scope and historical failure artifact

The setup handler now normalizes submitted emails, deduplicates repeated request entries, checks existing organization users case-insensitively, and skips an already-pending invite for the same organization/email. The setup handler and ordinary `create_invite` both lock the organization row, so concurrent setup/ordinary invite transactions serialize. The ordinary invite endpoint does not itself deduplicate a pending invite, and the schema has no unique `(organization_id, email, status)` constraint; an ordinary invite explicitly created after setup can therefore add a second pending invitation. This is existing endpoint behavior, not a demonstrated authorization defect or a requirement to impose a global one-invite policy. The new tests cover duplicate entries in a setup request and existing members, but do not explicitly seed a pre-existing pending invite before setup; the implementation query is source-verified.

The correction report describes a pre-fix PostgreSQL reproduction with three assertion failures. The original code at HEAD confirms the accepted status and lack of request deduplication; the reported failures map directly to those behaviors. However, there is no separate pre-fix pytest output/log in `verify-artifacts` to independently verify the invocation and exit status. Treat the failure summary as implementation-report evidence, not an independently verified retained runtime artifact.

No Class C finding applies. Founder decisions PB1-FD-01 and PB1-FD-02 remain approved and unchanged.

## Setup invitation correction review

`complete_organization_setup_wizard` continues to lock the organization and caller user in that order, uses `populate_existing=True`, rechecks active status, organization binding, expected active session, administrator role, and `ORG_SETTINGS_MANAGE` before mutation, and commits setup data plus session rotation once. It now stores eligible initial-member invites as pending. It lowercases/strips emails, skips in-request duplicates, matches existing users and pending invites case-insensitively within the same organization, and retains the ADMIN-to-VIEWER cap. The setup path creates no active member row or permissions before invite acceptance.

Both acceptance paths were inspected. `accept_invite_direct` locks the invite, organization, and relevant user rows and verifies the authenticated recipient email. The public token endpoint binds user and role to the invite and preserves invalid, revoked, expired, and sequential duplicate rejection. Its missing concurrency lock is the Class A finding above; validation was not weakened by this correction.

The three new integration tests use the real FastAPI app via `httpx.ASGITransport`, `AsyncSessionLocal`, and `require_disposable_db`, and assert persisted invite/user/session state. They cover case-insensitive duplicate entries, an existing member, role capping, pre-accept denial, pending-list and inspect visibility, direct acceptance, public token acceptance, one membership and correct role, and wrong-recipient/invalid/revoked/expired/sequential duplicate negative controls. These are substantial source-level regressions; they were not run freshly here.

Scenario 18 Part A in `pb1_security_and_multiorg.mjs` drives the real setup UI, adds a reviewer in the wizard, and calls the real backend to verify pending status, role, inspectability, and absence of premature membership. The retained report contains all 18 scenario keys, all `passed=true`, `invite_pending_and_inspectable=true`, empty page errors, empty unexpected console errors, empty HTTP 5xx, and `all_passed=true`. Part B/C stale setup response controls remain synthetic frontend responses, while backend PostgreSQL regressions cover real logout/new-login races. The saved screenshot was visually inspected and shows the authenticated post-Launch dashboard.

## Verification and evidence

### Freshly executed in this acceptance

| Check | Result |
|---|---|
| `frontend: npm.cmd test` | 20/20 passed; exit 0 |
| `frontend: node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js` | 15/15 passed; exit 0 |
| `frontend: npm.cmd run build` | Exit 0; 1,908 modules; main bundle 451.61 kB / 101.09 kB gzip; existing 500.16 kB PDF vendor chunk warning |
| Comparator `--self-test` | 12/12 passed; exit 0 |
| `node --check frontend/e2e/pb1_security_and_multiorg.mjs` | Exit 0 |
| `python -m py_compile` on changed organization source and both invitation/session integration test files | Exit 0 |
| Disposable PostgreSQL/backend/Alembic and Chrome | Blocked before resource creation by Class B Docker failure |

### Retained evidence, independently inspected/recomputed

- **Backend artifact:** `verify-artifacts/pb1-setup-invite-20261227/backend-verify/fingerprint.txt` SHA-256 `797114481F475ABBF9BECB531C934A810EB58CB2D929476FE0F75102A9946C25`. It records historical Alembic head `i6d2e3f4a5b7`, clean check, and full suite **1,631 passed, 10 skipped, 5 warnings, 5 subtests** in 143.94s. The historical collected inventory has 1,641 nodes and digest `35CF41204A043EDFFAF2E4A84AD968E03248CF443EEBC85D483879731A35C115`; I recomputed that digest from the retained collection log. The recorded full-suite log SHA-256 is `A1A5527F09F0DB5AA4F0D333854ED5728A7303BE83C123545F02DB70806C972E`. These results include the nine session tests and three new setup-invitation tests, but are not fresh runs here.
- **Current fingerprints before adding this acceptance report:** executable source `B184129F426C6C8DEF647D1A721F1F5BC5C8D4C468721D3578CD5D87F0B6BB11` / 412 files; tests and fixtures `F918E4D73D080B69828A23800A4880742B1735799226425940CFB305D3FCD889` / 973 files; dependencies `7F94451FA384C96BF553397813279D36FCCC941904B5059077AF1BCAECC32241` / 13 files. These match the retained run. The test inventory matches as above.
- The expected combined source fingerprint is `C99638A8A15380791E1C81766A7124635443E36E3E814914DDDB937CF0F9989A` / 1,451 files. Before this acceptance report, current combined fingerprint was `46C38AFDB0E1B0C0C5BA1E80C5B559B26EF86BD1D2A3AE1C7F9F2F243E7065C8` / 1,452 files. Current test-doc category is `AA46D532ECC03ACCEEAE2EB14A20308BF6C2CA48FEB2375FF7E1ACB2758DC1B3` / 54 files versus retained `A2A7BF7306387A995BED62DB41EAE3430B3DB2209A0ABF8E978BAFD20CCB3A00` / 53 files. The only document path added after verifier capture is `docs/PERFORMANCE_BATCH_1_SETUP_INVITATION_CORRECTION.md`; `docs/DEVELOPMENT_STATUS.md` has authorized later entries. Executable, test/fixture, and dependency categories match; no unexplained application/test drift was found. This report and its status entry change the docs-inclusive total again by authorized documentation.
- **Browser artifact:** `verify-artifacts/pb1-setup-invite-20261227/browser/pb1-multiorg-report.json` SHA-256 `9C0C0AD4BCF447D61060E6BD108B4AD2A796F7EDA35B1CCB7A164392689CDBF3`, matching the requested full digest. Its 393-file source fingerprint `3B01C21DFE15B9B8CE96681505F49BAC601F1F236F246EE90E5DEEC0C3573694` was independently recomputed using sorted SHA-256 lines for files under `backend/app`, `frontend/src`, and `frontend/e2e` (excluding `__pycache__`) and matches the artifact. The E2E result remains historical.
- The correction did not change middleware/compression, benchmark implementation/data, or comparator files. No pooled benchmark was rerun. Prior benchmark, response-equivalence, compression-bounds, and authorization-sensitive caching evidence is not materially invalidated by the invitation-only source change. PB1-FD-01 gzip and PB1-FD-02 identity compatibility override remain unchanged. Keep `TR-014`, `TR-015`, `TR-018`, and `TR-019` open.
- Historical invitation rows potentially created with `status="accepted"` were not queried because databases are outside this authorization. No evidence establishes that such rows currently exist. No data repair was performed or is requested by this acceptance; if a future authorized read-only audit finds affected records, the founder must approve any repair plan before mutation.

## Minimum next actions

1. Add an invite-row lock and under-lock pending-status revalidation to public invite acceptance while preserving the established lock ordering and token/email/org/role binding; add PostgreSQL concurrency tests proving exactly one success for duplicate concurrent token acceptance and correct authoritative-session behavior.
2. In a normally permitted interactive environment, without changing Docker config or execution policy, run the canonical disposable backend and Chrome commands with unique identities, `APP_ENV=test`, and `LLM_PROVIDER=mock`: `scripts/verify_backend.ps1` (including Alembic and all 12 relevant session/invitation tests plus full backend suite), then `scripts/run_pb1_browser_e2e.ps1` (18 scenarios). Fresh frontend checks already passed in this acceptance.

No commit approval or production readiness is granted.
