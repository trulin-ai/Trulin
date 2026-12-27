# Performance Batch 1 — Public Invitation Concurrency Independent Acceptance

- **Date:** 2026-12-27
- **Repository:** `B:\Trulin`
- **Branch / HEAD:** `main` / `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`
- **Final verdict:** **PASS — READY FOR FOUNDER COMMIT APPROVAL**
- **Scope:** Targeted acceptance of the public invite concurrency correction; no application or test changes made.

## Acceptance Summary

Static review found the correction addresses the demonstrated race. The invite row is locked first and refreshed after lock wait, then pending status and expiry are checked. The active organization and an existing target-org membership are locked in invite → organization → user order. The invite and member session state are committed together; a commit `IntegrityError` triggers rollback and HTTP 400. JWTs are minted only after the commit succeeds. The second concurrent request therefore observes a non-pending invite before it can mutate the membership or rotate its session.

The three regression tests assert the expected single-winner outcomes for an existing member and a new member, verify that the persisted `active_session_id` is the successful response’s session, and verify the winning access and refresh tokens. The lock-wait test observes PostgreSQL `pg_blocking_pids`, commits a winning accepted state, then checks the waiting request returns 400 and the winner access token remains valid. I did not identify a material defect in the reviewed implementation.

## Source and Evidence Review

- `backend/app/api/v1/organizations.py:1227-1324`: invite `FOR UPDATE` plus `populate_existing`, pending and expiry validation, organization state check, membership lock, transaction commit/rollback, then response token issuance.
- `backend/tests/integration/test_public_invite_concurrency.py:21-38,112-262`: deterministic lock barrier and the two concurrent member cases.
- `backend/app/api/deps.py:84-87`: protected requests reject tokens whose session ID no longer matches the stored active session.
- Pre-fix retained log `verify-artifacts/pb1-public-invite-fix-20261227/pre_fix_repro.log`: independently re-hashed to `CB03500D399AA4DB841E4BD6024EA50D73710D0B9A6452C041F4034BE305BAA8`, matching the recorded value. It contains all three failures: lock-wait `DeadlockDetectedError`, existing-member `[200, 200]`, and new-member `IntegrityError` on `uq_users_org_email`.
- Post-fix retained artifacts were re-hashed and match their recorded values: `fingerprint.txt` `1F850A95B56E2F37E7DC4437FC258D63332150F1AA52134EDD40E989D85F28B2`; `pytest_run.log` `901BB5CFA6D538EB1768819747BBC351FA81E1D45D5CFDABF40070A214B122DE`; `migrations.log` `8F55BC06C54205699DD97D2AAE4C503BDCEE3056536465613E7BCC8DE832631B`.
- Independently recomputed current executable-source and test/fixture fingerprints match the retained executed-tree values exactly: `EXEC_SOURCE_SHA256=223C3EFB02E58B5E99D6413543CD53B6F17B005259A2842A631A5F42D877DBC2` (412 files) and `TEST_FIXTURE_SHA256=A473D195A0ED5E941006073AC31566CCF9EE1221CD5680907C9B6679E3161211` (974 files). This supports that the retained post-fix suite ran the current implementation and test files. Authorized documentation updates do not alter these fingerprints.
- The retained full backend result is historical, not independently rerun here: 1,634 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests; 1,644 collected nodes. Historical Alembic reached `i6d2e3f4a5b7` and `alembic check` reported no new operations. The prior fix report records post-fix runs of the three regressions as part of that suite.
- Previous setup-invitation acceptance report hash remains `9AE74FE03E2F79D5B54D635CA02E09D748F4095B961DA88CC2FB729DFCDF207C`. Protected component hashes remain `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8` (`CandidateApprovalsStudio.jsx`) and `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A` (`PatternApprovalBoard.jsx`).

## Checks Executed in This Acceptance

| Check | Result |
|---|---|
| Frontend tests, `npm.cmd test` | **20/20 passed**, exit 0 |
| PB1 helpers, `node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js` | **15/15 passed**, exit 0 |
| Comparator, `python benchmarks/performance/batch1/compare_responses.py --self-test` | **12/12 controls passed**, exit 0, including negative controls and identical responses across all 13 endpoint families |
| Frontend production build, `npm.cmd run build` | **1,908 modules**, exit 0; existing large-chunk warning |
| Python syntax, `python -m py_compile backend/app/api/v1/organizations.py backend/tests/integration/test_public_invite_concurrency.py` | exit 0 |
| `git diff --check` | exit 0 |
| Docker availability | `docker version` initially returned client/server details, but `docker compose -p trulin-verify-pb1inv-finalaudit-20261227 -f docker-compose.test.yml build backend-tests` stopped before build/test execution with Docker credential-store error: `A specified logon session does not exist. It may already have been terminated.` Docker also reported access denied reading the user Docker config. Subsequent read-only resource-list attempts were denied at the Docker API named pipe, so resource cleanup state could not be independently queried. No credential workaround or permission bypass was attempted. |

## Fresh Founder-Executed Evidence (2026-12-27)

The founder reports running both exact disposable scripts from the prior report in normal PowerShell with exit code 0. I inspected the retained outputs:

- Backend artifact directory `verify-artifacts/pb1-public-invite-final-20261227`: `pytest_run.log` records **1,634 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests** in 175.38 seconds. `pytest_collect.log` lists all three public-invite regressions. The full-suite zero-failure result therefore covers the lock-wait, existing-member and new-member tests. `migrations.log` records Alembic `i6d2e3f4a5b7 (head)` and `No new upgrade operations detected.`
- Backend run identity in `fingerprint.txt`: invocation `41f0b6a1d3b048e09a0b937badaee84a`, project `trulin-verify-pb1inv-final-20261227`, image `sha256:ec3f55f91585bd3dbb167596738ee3c49cf42486026acc0f5e9711bf5c469dd3`. It records 1,644 collected nodes and the exact executed-source/test fingerprints already independently matched to the current 412/974-file tree. The supplied command selected disposable DB `trulin_test_fresh_2612272395`.
- Browser artifact directory `verify-artifacts/pb1-public-invite-browser-final-20261227`: `pb1-multiorg-report.json` contains 18 named scenarios, all `passed: true`, `all_passed: true`, empty `page_errors`, `console_errors_unexpected` and `http_5xx`. Its source fingerprint is `7834F95E231AC2A11355331E77E906B8D3211B245EE71EA5EA7ED02918656B96`. `migrations.log` identifies project `trulin-e2e-pb1invfinal-20261227`; the supplied command selected disposable DB `trulin_test_fresh_2612272396`.
- Key artifact SHA-256 values recomputed during review: backend `fingerprint.txt` `219B007C3D35D3F0E0A6A76E278D8761E4ABF82E53EFA6B61974DDFE6529F170`; backend `pytest_run.log` `63F8B9E1DDDCFA4CE659E8C6B8E7C52AF12EA3B7DAE5CFDA54C8172651642551`; backend `pytest_collect.log` `7206747729BFB96087E9CC38BD79B4BD4C2EE2C0432811DF038D009D4BACB1B5`; backend `migrations.log` `A8DC57ABDF1A33A2494921163E698D11B49538F1FA24394431630344C3DBC2C8`; browser report `CDCD1245D2FEC9FA7477637A556BB60D236773E9FAAEFBF83FFF26D9FD83769B`; browser `migrations.log` `D16E6939664F1D3D24F6A80CD7CD404A25C685FBCBE39CFA6848A7EE9AFD05E0`.
- Post-cleanup evidence `verify-artifacts/pb1-final-cleanup-evidence.txt` was read and SHA-256 verified as `9B88F859A153C67B3CB7C56064FB761CB5C3C9766C41B5B6587E6E3E805E3B7D`. For both `trulin-verify-pb1inv-final-20261227` and `trulin-e2e-pb1invfinal-20261227`, the container, network and volume listings are empty and each listing command has exit code `0`. The previously missing cleanup confirmation is closed.

The retained browser evidence replaces the prior historical-only 18/18 result. The production build and frontend/helper/comparator results from the previous acceptance remain fresh local passes.

No test rerun was needed for this final cleanup-evidence review. Previously accepted backend and browser artifacts were re-hashed and remain unchanged: backend `pytest_run.log` `63F8B9E1DDDCFA4CE659E8C6B8E7C52AF12EA3B7DAE5CFDA54C8172651642551`, `pytest_collect.log` `7206747729BFB96087E9CC38BD79B4BD4C2EE2C0432811DF038D009D4BACB1B5`, backend `migrations.log` `A8DC57ABDF1A33A2494921163E698D11B49538F1FA24394431630344C3DBC2C8`, browser report `CDCD1245D2FEC9FA7477637A556BB60D236773E9FAAEFBF83FFF26D9FD83769B`, and browser `migrations.log` `D16E6939664F1D3D24F6A80CD7CD404A25C685FBCBE39CFA6848A7EE9AFD05E0`.

## Repository Integrity and Boundaries

HEAD remains `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`; no Git state operation was performed. No application or test file was changed by this acceptance. Founder decisions remain approved and unchanged; TR-014, TR-015, TR-018 and TR-019 remain open. No production access, deployment or spending occurred.

## Exact Current Worktree Inventory for the Proposed Commit

This is the exact 63-path worktree inventory observed during final review. It is an inventory only; nothing was staged.

```text
backend/app/api/v1/documents.py
backend/app/api/v1/organizations.py
backend/app/api/v1/sources.py
backend/app/db/database.py
backend/app/db/repositories/claim_repository.py
backend/app/main.py
backend/app/schemas/organization.py
backend/app/core/perf_middleware.py
backend/scripts/seed_pb1_multiorg_e2e.py
backend/tests/integration/test_public_invite_concurrency.py
backend/tests/integration/test_session_concurrency.py
backend/tests/integration/test_setup_invitation_lifecycle.py
backend/tests/unit/test_performance_batch1.py
benchmarks/performance/batch1/README.md
benchmarks/performance/batch1/benchmark.py
benchmarks/performance/batch1/compare_responses.py
benchmarks/performance/batch1/dataset.py
benchmarks/performance/batch1/memory_profile.py
benchmarks/performance/batch1/run.ps1
benchmarks/performance/batch1/summarize.py
docs/DEVELOPMENT_STATUS.md
docs/PERFORMANCE_BASELINE.md
docs/PERFORMANCE_BATCH_1.md
docs/PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_CORRECTION.md
docs/PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_INDEPENDENT_ACCEPTANCE.md
docs/PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_CORRECTION.md
docs/PERFORMANCE_BATCH_1_AUTH_OWNERSHIP_INDEPENDENT_ACCEPTANCE.md
docs/PERFORMANCE_BATCH_1_CORRECTIVE_REGISTER.md
docs/PERFORMANCE_BATCH_1_F01_INDEPENDENT_ACCEPTANCE.md
docs/PERFORMANCE_BATCH_1_F01_TRANSITION_CORRECTION.md
docs/PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md
docs/PERFORMANCE_BATCH_1_FINAL_EVIDENCE_REMEDIATION.md
docs/PERFORMANCE_BATCH_1_FINAL_TARGETED_CORRECTIONS.md
docs/PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md
docs/PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md
docs/PERFORMANCE_BATCH_1_PUBLIC_INVITE_CONCURRENCY_FIX.md
docs/PERFORMANCE_BATCH_1_PUBLIC_INVITE_INDEPENDENT_ACCEPTANCE.md
docs/PERFORMANCE_BATCH_1_SETUP_AUTH_INDEPENDENT_ACCEPTANCE.md
docs/PERFORMANCE_BATCH_1_SETUP_INVITATION_CORRECTION.md
docs/PERFORMANCE_BATCH_1_SETUP_INVITATION_INDEPENDENT_ACCEPTANCE.md
docs/PERFORMANCE_BATCH_1_SYSTEMIC_AUTH_CLOSURE.md
docs/PERFORMANCE_BATCH_1_SYSTEMIC_AUTH_INDEPENDENT_ACCEPTANCE.md
docs/PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md
docs/PERFORMANCE_OPTIMIZATION_PLAN.md
docs/TESTING_AND_VERIFICATION.md
docs/adr/ADR-0001-auth-sensitive-client-caching.md
docs/adr/ADR-0002-bounded-security-aware-compression.md
docs/adr/ADR-0003-timing-semantics-and-benchmarking.md
frontend/e2e/pb1_security_and_multiorg.mjs
frontend/src/App.jsx
frontend/src/components/DocumentWorkspaceExplorer.jsx
frontend/src/components/ExecutiveRoiModal.jsx
frontend/src/components/HomeOverview.jsx
frontend/src/components/OrganizationSetupWizardModal.jsx
frontend/src/components/UserProfileStudio.jsx
frontend/src/context/AuthContext.jsx
frontend/src/utils/apiClient.js
frontend/src/utils/apiClient.test.js
frontend/src/utils/batchLoader.js
frontend/src/utils/batchLoader.test.js
frontend/src/utils/folderTree.js
frontend/src/utils/folderTree.test.js
scripts/run_pb1_browser_e2e.ps1
```

## Final Verdict

**HOLD — ENVIRONMENTAL OR EVIDENCE BLOCKER**

The fresh backend, concurrency regression, Alembic, and Chrome results satisfy the functional acceptance criteria. All six post-cleanup Docker resource listings are empty with exit code `0`; the prior evidence blocker is closed. **PASS — READY FOR FOUNDER COMMIT APPROVAL**.
