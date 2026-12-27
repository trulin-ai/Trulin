# Performance Batch 1 — Systemic Authorization Final Independent Acceptance

**Date:** 2026-12-27

**Repository:** `B:\Trulin`

**Branch / HEAD:** `main` / `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`

**Verdict: HOLD — MATERIAL CORRECTIVE IMPLEMENTATION REQUIRED**

The systemic closure fixes the prior HomeOverview and profile first-render findings, and its retained runtime evidence is internally consistent. Acceptance is blocked by a separate authenticated session issuance path: completing the organization setup wizard rotates `User.active_session_id` and returns a replacement access token, but the App callback ignores that token. The old token is then rejected by the normal authentication dependency. The same route also lacks the under-lock caller-session revalidation added to organization switching and direct invite acceptance, so an in-flight setup can overwrite a logout or newer login session. This is a material C2 correctness/security finding.

## Scope and authorization

This review inspected the systemic closure report, the prior ownership acceptance, development status, ADR-0001 and ADR-0002, application code, the six PostgreSQL concurrency tests, runner scripts, retained browser/backend/benchmark artifacts, screenshots, and source manifests. No application or test files were edited. No Git state mutation, production access, database access, deployment, permission bypass, execution-policy change, Batch 2–4 work, or spending occurred.

The only durable source-control worktree changes from this acceptance are this report and its entry in `docs/DEVELOPMENT_STATUS.md`. The requested production build regenerated ignored `frontend/dist` build output; it did not add tracked or untracked candidate paths.

## Findings

### Class A — Setup wizard rotates the server session and the client drops the replacement token

`backend/app/api/v1/organizations.py:395-553` implements the authenticated setup wizard. At the end it assigns a new UUID to `active_user.active_session_id`, commits that change, and returns an `access_token` minted with that session ID. `backend/app/api/deps.py:84-87` requires every access token’s `session_id` to equal the user row’s current `active_session_id`.

`frontend/src/components/OrganizationSetupWizardModal.jsx:235-261` passes `setupResult.access_token` to `onSetupComplete`. The callback in `frontend/src/App.jsx:5962-5972` accepts the argument as `newAccessToken` but never uses it, never calls the AuthContext success path, and never updates `ctl_token` or `ctl_refresh_token`. The browser therefore retains the token that the route just invalidated; the next authenticated request fails session validation and may log the user out. This is deterministic from the current source, not merely a theoretical concurrency concern.

The backend route also writes the new session after substantial setup work without locking and re-reading the caller `User` row or comparing its current session ID to the request’s expected session. An authenticated setup request that began under session A can reach its final session write after logout or a newer login and overwrite that session with a new ID. This path is not covered by the six new concurrency tests. The existing client’s post-send stale-token abort can discard the response but cannot undo the backend write.

**Required acceptance condition:** make setup completion’s session behavior consistent end-to-end. Either stop rotating the session when setup does not require it, or apply the new session using a locked, `populate_existing` caller revalidation against the expected session and synchronously install the returned token on success. Add real PostgreSQL regressions for logout/new-login racing with setup completion; prove the old token remains rejected, the final authoritative token is known to the winning client, and stale setup completion cannot revive or supersede the wrong session.

### Class B — Fresh database and browser verification unavailable in this environment

The ordinary Docker Engine check failed with named-pipe permission denied (exit 1). PowerShell reports `Restricted`. The request explicitly prohibits bypasses; no elevated retry, script bypass, disposable database, container, or infrastructure operation was attempted. This acceptance therefore did not freshly run Alembic, the six PostgreSQL tests, the full backend suite, or Chrome E2E. Retained results are reported as historical evidence below, not as fresh execution.

### Class D — Two lock-wait test interleavings use a fixed delay

The six PostgreSQL tests are real database-backed tests when run by the canonical verifier, but the switch/logout and invite/logout cases use `asyncio.sleep(0.35)` after scheduling the request rather than a synchronization signal proving the request reached and blocked on the intended row lock. Their source exercises the intended lock sequence, and the historical run passed, but those two tests can theoretically reach the dependency check only after logout and pass without proving the under-lock revalidation branch. A deterministic barrier or PostgreSQL wait-state observation would make those two specific regressions stronger. This is a nonblocking test-quality improvement; it does not replace the material setup-wizard finding.

The E2E report’s `all_passed` aggregation also omits `console_errors_unexpected.length`. The retained artifact records zero unexpected console errors, so this does not change its current result; including that count in the aggregate would make future reports fail closed. This is nonblocking.

## C1 — Authorization ownership reassessment

**Accepted from source inspection plus historical runtime evidence.** `buildAuthorizationScope` descriptors are token-free. App’s scoped values/readers and scope-keyed `HomeOverview`, `UserProfileStudio`, and `ExecutiveRoiModal` consumers cover the protected render surfaces inspected. Home statistics include session, user, org, and workspace scope; profile drafts and saved state include session, user, and org scope. The first render reads scoped values synchronously, so correctness does not depend on `MutationObserver` sampling or a passive effect.

Profile/avatar mutations capture session ownership, await server results, then check current session and request ownership before updating AuthContext user state or showing success. Failure-body and catch paths also check ownership. Same-user token replacement, same-org user replacement, org change, workspace change, and logout change the render scope or invalidate the session tracker. Current-context positive controls remain present.

The retained browser report records Scenario 15 with Org A drift observed, no stale value while Org B is pending or after resolution, and the Org B positive sentinel rendered. Scenario 16 records the User A form sentinel, no User A value in User B’s form, delivery of the stale PATCH with no success toast or storage overwrite, and preservation of User B after a failed 500. Both screenshots were opened and visually inspected. MutationObserver results are corroboration only, not proof of every React commit.

## C2 — Session consistency reassessment

**Organization switch and direct invite acceptance:** the frontend FIFO promise chain serializes operations within one tab and takes the latest committed token for the next queued request. `sessionEpoch` changes across token/user/org lifecycle changes; `accountEpoch` remains stable for same-account org transitions and changes at account boundaries. Invitation acceptance is allowed to persist when superseded as the active org: the invite is removed from pending state, the live token refreshes org membership, and the invite result does not hijack the newer active-org intent.

`applicationFetch` now checks both method and path: only `POST /v1/organizations/{id}/switch` and `POST /v1/organizations/invites/{id}/accept-direct` get the token-rotation exemption. Fresh `npm.cmd test` includes the negative GET/path controls and passed.

The switch route locks the target organization, then locks caller and target user rows sorted by UUID; the locked query uses `populate_existing=True` and rechecks caller active status and expected `active_session_id` before writing. Direct invite acceptance locks the pending invite, then target org, then sorted caller/member user rows, refreshes ORM state, rechecks caller status/session, and only then accepts and rotates the target session. Failures before commit unwind through the request-scoped `AsyncSession` context, which closes/rolls back the transaction. `get_current_user` rejects missing, inactive, or superseded sessions. The six added tests cover concurrent same-membership switches, sequential second-switch winner, caller logout while switch waits, concurrent double invite acceptance, accept-then-switch ordering, and caller logout while invite acceptance waits.

The concurrency model is FIFO only within one tab. Different tabs do not share an in-memory queue; the database enforces one authoritative session row and stale tokens get `401 SESSION_SUPERSEDED`, while cross-tab intent order is not guaranteed. This limitation is documented and is not treated as a defect.

**Other session issuance/invalidation paths:** ordinary login, SSO, signup, and invite-registration flows intentionally establish sessions. Refresh revalidates the stored session ID and reuses it. Logout and administrative deactivation revoke the session. The authenticated organization setup wizard is different: it rotates an existing caller’s session after work without the new lock/revalidation contract and its client discards the returned token. This is the Class A finding above.

### Are the six PostgreSQL tests genuine?

They call `require_disposable_db()` before seeding, use `AsyncSessionLocal`, and issue HTTP requests through `httpx.ASGITransport` to the real FastAPI app. The guard requires `APP_ENV=test`, `LLM_PROVIDER=mock`, a specifically named disposable `trulin_test_*` database, matching `POSTGRES_DB`, `trulin_test` user, and the expected local/Compose host and port; it independently checks `current_database()` and `current_user`. The historical canonical backend run used Compose project `trulin-verify-pb1sys2-20261227` and DB `trulin_test_fresh_2612271710`.

Two tests use `asyncio.gather` to create concurrent requests that contend on PostgreSQL rows. Two tests deliberately hold a PostgreSQL row lock while dispatching a request and issuing logout, subject to the timing caveat above. The remaining two are sequential checks. Their assertions inspect authoritative `active_session_id`, validate the winning token using `/v1/auth/me`, reject superseded tokens, and preserve invite status. Thus the suite genuinely uses PostgreSQL and exercises real transaction/lock behavior, but not all six cases are concurrent and the two sleep-based wait cases do not deterministically prove the request had reached the lock before logout.

Scenario 17 is a real backend check but is deliberately sequential: the UI switches to Org B, records token 1, switches to Org B again, records token 2, then verifies token 2 returns `/v1/auth/me` 200 and token 1 returns 401 `SESSION_SUPERSEDED`. It proves the selected frontend token remains valid against the actual backend for the tested FIFO sequence; it does not itself prove overlapping HTTP transaction order. The PostgreSQL tests cover overlapping backend transactions. None of these cover the setup-wizard rotation path, hence the required new regression.

## Retained evidence and fresh verification

### Fresh execution in this acceptance

| Check | Result |
|---|---:|
| `npm.cmd test` | 20/20 passed, exit 0 |
| PB1 helpers (`node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js`) | 15/15 passed, exit 0 |
| `npm.cmd run build` | Exit 0; 1,908 modules; main bundle 448.27 kB / 100.36 kB gzip; existing PDF vendor chunk warning at 500.16 kB |
| Comparator `--self-test` | 12/12 controls passed, exit 0 |
| 393-file browser fingerprint | `655483604BB75AF6934D2D20FF8E3121877EC8520B7D1DBAF030DB8D492E955F`, exact expected match |
| `git diff --check` | Exit 0; report whitespace scan clean |

### Retained browser evidence, independently inspected and hash-checked

`verify-artifacts/pb1-systemic-auth-20261227/browser/pb1-multiorg-report.json` SHA-256 is `25CCA7D6B135C82B0C37DD167113611AC3D30D15671BD380342952544BA2433B`, matching the expected digest. It contains 17/17 scenarios marked passed, zero page errors, zero unexpected console errors, and zero HTTP 5xx. Its embedded 393-file fingerprint matches the fresh recomputation above.

The dashboard screenshot `11_home_overview_org_b_isolated.png` SHA-256 is `9F30D9F9CADDF65570AEDDEDF7E0D85EB1AD5A7FCF7D2CC7B412835B9CDF9735`; it shows the Org B drift sentinel and no Org A sentinel. The profile screenshot `12_profile_studio_isolated.png` SHA-256 is `5227F2E5E5002FFD79FD88FE5F06408BE379F25A6174C01E3ECCDE6674487EB7`; it shows the User B form with the simulated save failure, no User A values, and no false success state. This is retained evidence, not a fresh Chrome run.

### Retained backend evidence and changes after it

The retained backend run records Alembic at `i6d2e3f4a5b7`, clean schema check, 1,635 collected nodes, and **1,625 passed, 10 skipped, 5 warnings, 5 subtests passed**, exit 0. All six concurrency tests were included. The recorded database was disposable and used the test/mock configuration. The retained logs and fingerprint are present under `verify-artifacts/pb1-systemic-auth-20261227/backend-verify/`.

Independent recomputation shows the backend/application executable-source fingerprint still exactly matches that run (`0170F35707D72E820019BF89474E7AE06E4957580ABFA1E291825CCF10739615`, 412 files); the dependency fingerprint also matches exactly. The test-fixture manifest differs only at `frontend/e2e/pb1_security_and_multiorg.mjs`; the backend test files, including `test_session_concurrency.py`, match the retained manifest. Current documentation differences are `ADR-0001-auth-sensitive-client-caching.md`, `DEVELOPMENT_STATUS.md`, plus the subsequently added systemic closure report. The closure report says the E2E-only changes were Scenario 14, 16, and 17 isolation/selector/toast-timing adjustments. Current pass conditions for Scenarios 15–17 are explicit and substantive; no weakened assertion was identified by source inspection. There is no archived pre-adjustment E2E source copy for bytewise diff, so this conclusion is from current assertion review and recorded manifest delta rather than a source-to-source comparison.

### PB1-F02–F06 and founder decisions

No Batch 1 benchmark endpoint, `perf_middleware.py`, compression code, comparator, or benchmark implementation changed in this closure. The retained pooled A/B/C run remains pinned to `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`, with 3,900 requests, zero HTTP errors, and 13/13 equivalence for B and C; this review did not rerun the benchmark. The comparator self-test passed fresh. PB1-F02–F06 remain supported by their retained evidence.

PB1-FD-01 (retain gzip) and PB1-FD-02 (retain the both-prohibited identity compatibility override) remain approved. No new gzip or negotiation defect was identified; strict 406 remains intentionally absent. ADR-0002’s compatibility language and existing live ASGI regression remain unchanged. `TR-014`, `TR-015`, `TR-018`, and `TR-019` remain open.

## Repository integrity

- Before this report: **53 paths** (16 modified tracked, 37 untracked, 0 staged), on the expected `main` branch and HEAD. The closure documentation, integration test, source changes, and benchmark/evidence files account for the authorized prior candidate; no unexplained path drift was found. This report adds one untracked documentation path; `DEVELOPMENT_STATUS.md` was already modified.
- Browser fingerprint recomputed over exactly `backend/app`, `frontend/src`, and `frontend/e2e` using the runner’s sorted `SHA256  path` UTF-8/LF manifest algorithm: 393 files and expected digest `655483604BB75AF6934D2D20FF8E3121877EC8520B7D1DBAF030DB8D492E955F`.
- Protected `CandidateApprovalsStudio.jsx` and `PatternApprovalBoard.jsx` hashes match their recorded values: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8` and `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`.
- All seven prior independent reports match their recorded SHA-256 values, including [PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_INDEPENDENT_ACCEPTANCE.md](PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_INDEPENDENT_ACCEPTANCE.md) (`2BEFDA2E0977E81E2C1879CAC91030D1901472185A5A8E34998A70D610369EC0`).
- No `.token` files were present in the retained systemic verification directory. No Docker resource or database was created by this acceptance. Git staging remains zero.

## Minimum remaining acceptance conditions

1. Correct the setup-wizard session contract: do not leave the client on an invalid old token, and do not allow stale setup work to overwrite a logout or newer login. Add a deterministic disposable-PostgreSQL concurrency regression covering both outcomes.
2. In a normally permitted environment, freshly run Alembic upgrade/current/check, the six PostgreSQL concurrency tests, the full backend suite, and all 17 Chrome E2E scenarios. Use unique project/database names, `APP_ENV=test`, `LLM_PROVIDER=mock`, and verify database identity before migration/test execution. Do not bypass Docker or execution policy.
3. Preserve the approved gzip and identity-compatibility decisions and keep TR-014, TR-015, TR-018, and TR-019 open.

Safe commands for an environment where the host already permits the normal PowerShell runner and Docker access:

```powershell
cd B:\Trulin
cd frontend
npm.cmd test
node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js
npm.cmd run build
cd ..
python benchmarks/performance/batch1/compare_responses.py --self-test
.\scripts\verify_backend.ps1 -ProjectName "trulin-verify-pb1sys-final-20261227" -DisposableDb "trulin_test_fresh_2612272351" -OutputDir "verify-artifacts\pb1-systemic-auth-final-20261227\backend-verify"
.\scripts\run_pb1_browser_e2e.ps1 -ProjectName "trulin-e2e-pb1sys-final-20261227" -DisposableDb "trulin_test_fresh_2612272352" -OutputDir "verify-artifacts\pb1-systemic-auth-final-20261227\browser"
```

Do not run either PowerShell script where execution policy blocks it; do not change or bypass the policy. The backend verifier and browser runner must perform their own unique-resource collision checks and disposable database identity checks.

## Verdict

**HOLD — MATERIAL CORRECTIVE IMPLEMENTATION REQUIRED**
