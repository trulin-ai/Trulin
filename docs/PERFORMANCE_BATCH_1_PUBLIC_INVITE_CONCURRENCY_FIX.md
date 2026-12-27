# Performance Batch 1 — Public Invitation Acceptance Concurrency Fix

- **Date:** 2026-12-27
- **Repository:** `B:\Trulin`
- **Branch / HEAD:** `main` / `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`
- **Staged files:** `0`
- **Alembic head:** `i6d2e3f4a5b7` (unchanged; zero schema migrations, zero historical data repair)
- **Prior independent verdict:** `HOLD — MATERIAL CORRECTIVE IMPLEMENTATION REQUIRED` ([PERFORMANCE_BATCH_1_SETUP_INVITATION_INDEPENDENT_ACCEPTANCE.md](PERFORMANCE_BATCH_1_SETUP_INVITATION_INDEPENDENT_ACCEPTANCE.md))
- **Status:** **READY FOR TARGETED INDEPENDENT ACCEPTANCE** (NOT commit-ready, NOT production-ready; ₹0 spend)

## 1. Root Cause

In `POST /v1/organizations/invites/accept` (`backend/app/api/v1/organizations.py:1227-1315`), the handler selected `OrganizationInvite` without `FOR UPDATE`, checked `status == "pending"`, mutated/inserted `User` and rotated `User.active_session_id` before updating `invite.status = "accepted"`, and committed without any conditional pending check or `IntegrityError` handling. Concurrent redemptions of the same invite token therefore could:
- Deadlock against a holder of the invite row lock (update `users` before `organization_invites`).
- Both observe `pending`, both return HTTP `200` with different `session_id` JWTs against an existing target-org member, leaving one returned token immediately invalid (`SESSION_SUPERSEDED`).
- Raise an unhandled `IntegrityError` (`uq_users_org_email`) on concurrent new-member creation.

## 2. Exact Changes

1. [organizations.py](file:///b:/Trulin/backend/app/api/v1/organizations.py) — Updated `accept_invite` (lines `1227-1325`) to:
   - Lock `OrganizationInvite` first (`with_for_update(of=OrganizationInvite)` + `populate_existing=True`) and revalidate `invite.status == "pending"` after acquiring the lock (returning `400` if already accepted/revoked/expired).
   - Lock target `Organization` (`with_for_update()` + `populate_existing=True`) and verify `org` exists (`404`) and is `ACTIVE` (`403`).
   - Lock any existing target-org `User` row (`with_for_update()` + `populate_existing=True`), preserving the established global lock order `OrganizationInvite -> Organization -> User`.
   - Snapshot `org.id` and `org.name` before commit, and wrap `await db.commit()` in `except IntegrityError` rollback → HTTP `400` (`"Invalid or already accepted invitation."`) so simultaneous admin `POST /v1/users` creation also fails closed cleanly.
   - Preserve existing expiry, role binding, membership, and token/refresh minting behavior.
2. [test_public_invite_concurrency.py](file:///b:/Trulin/backend/tests/integration/test_public_invite_concurrency.py) *(new)* — 3 deterministic/concurrent real-PostgreSQL regressions:
   - `test_public_accept_invite_waits_on_invite_lock_and_rejects_after_winner_commits` (`pg_blocking_pids` barrier, zero sleeps).
   - `test_public_accept_invite_concurrent_existing_member_single_winner` (`asyncio.gather` → `[200, 400]`, winner access & refresh tokens both valid, `db.active_session_id == win_sid`, single member with `REVIEWER` role).
   - `test_public_accept_invite_concurrent_new_member_single_winner` (`asyncio.gather` → `[200, 400]`, single member created, winner access & refresh tokens both valid).
3. [DEVELOPMENT_STATUS.md](file:///b:/Trulin/docs/DEVELOPMENT_STATUS.md) — Prepended closure entry.

## 3. Pre-Fix Reproduction (Retained Artifact)

- `trulin-repro-pubinv-20261227` (DB `trulin_test_fresh_2612272000`, `PRE_FIX_REPRO_EXIT=1`)
- Retained log (synthetic test JWTs redacted): `verify-artifacts/pb1-public-invite-fix-20261227/pre_fix_repro.log` (`33,948` bytes, SHA-256 `CB03500D399AA4DB841E4BD6024EA50D73710D0B9A6452C041F4034BE305BAA8`):
  - `test_public_accept_invite_waits_on_invite_lock_and_rejects_after_winner_commits`: failed with `DeadlockDetectedError` updating `organization_invites`.
  - `test_public_accept_invite_concurrent_existing_member_single_winner`: failed with `AssertionError: Unexpected statuses: [200, 200]`.
  - `test_public_accept_invite_concurrent_new_member_single_winner`: failed with unhandled `IntegrityError` (`UniqueViolationError` on `uq_users_org_email`).

## 4. Post-Fix Verification (Zero Edits After Verification)

| Check | Result |
|---|---|
| `py_compile` (`organizations.py`, `test_public_invite_concurrency.py`) | Exit `0` |
| `scripts/verify_backend.ps1` (`trulin-verify-pubinv-20261227`, DB `trulin_test_fresh_2612272001`, `APP_ENV=test`, `LLM_PROVIDER=mock`) | **`MIGRATIONS_EXIT=0`** (`i6d2e3f4a5b7 (head)`, `alembic check` clean), **`COLLECT_EXIT=0`** (`1,644` nodes), **`PYTEST_EXIT=0`**: **`1,634 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests passed in 161.07s`** (incl. 9 session tests + 3 setup-invite tests + 3 new public-invite concurrency tests) |
| Frontend unit tests (`npm.cmd test`) | **20/20 passed**, exit `0` |
| PB1 helper tests (`folderTree.test.js`, `batchLoader.test.js`) | **15/15 passed**, exit `0` |
| Comparator `--self-test` | **12/12 passed**, exit `0` |
| Chrome E2E (`18` scenarios) & production build | Not rerun for this backend-only fix (zero frontend/E2E files modified; prior `18/18` E2E and `1,908`-module build remain historical for unchanged frontend) |
| `git diff --check` | Exit `0` |

## 5. Fingerprints, Artifact Hashes & Integrity

- `backend-verify/fingerprint.txt` (`911` B, SHA-256 `1F850A95B56E2F37E7DC4437FC258D63332150F1AA52134EDD40E989D85F28B2`):
  - `SOURCE_CONTENT_SHA256`: `B7A71E91EE61A8FA98FC8404DB14292E78F0205CEDE0D43A105B835701E2CE91` (`1,454` files)
  - `EXEC_SOURCE_SHA256`: `223C3EFB02E58B5E99D6413543CD53B6F17B005259A2842A631A5F42D877DBC2` (`412` files)
  - `TEST_FIXTURE_SHA256`: `A473D195A0ED5E941006073AC31566CCF9EE1221CD5680907C9B6679E3161211` (`974` files)
  - `TEST_DOCS_SHA256`: `3E4855F18973EA836AF42BDB248EA0FBCCDC63DC2690EA992EE7FA2FD79BDA71` (`55` files)
  - `DEPENDENCY_SHA256`: `7F94451FA384C96BF553397813279D36FCCC941904B5059077AF1BCAECC32241` (`13` files)
  - `TEST_INVENTORY_SHA256`: `8409B33EE7F08D288BC70E46753EF01084406FD7E16AECF434E26B873C060CC7` (`1,644` nodes)
- `backend-verify/migrations.log` (`3,480` B): `8F55BC06C54205699DD97D2AAE4C503BDCEE3056536465613E7BCC8DE832631B`
- `backend-verify/pytest_run.log` (`6,451` B): `901BB5CFA6D538EB1768819747BBC351FA81E1D45D5CFDABF40070A214B122DE`
- `backend-verify/pytest_collect.log` (`171,774` B): `63AA7FFEA2473CCBD5FB15C7C842413D43CD26F99378DD58E12BE06EE17ED6CE`
- 393-file browser runner fingerprint (`backend/app`, `frontend/src`, `frontend/e2e`): `7834F95E231AC2A11355331E77E906B8D3211B245EE71EA5EA7ED02918656B96`
- Protected components (`CandidateApprovalsStudio.jsx`, `PatternApprovalBoard.jsx`) and all **10** prior independent acceptance reports verified byte-for-byte unchanged.
- Zero lingering `pubinv*` Docker resources; `TOKEN_FILES_COUNT=0`; `STAGED=0`.

## 6. Remaining Blockers / Open Items

- No historical data repair executed; `PB1-FD-01` and `PB1-FD-02` preserved; `TR-014`, `TR-015`, `TR-018`, and `TR-019` remain **OPEN**; Chrome E2E (`18` scenarios) was not rerun for this backend-only fix; production readiness: **NOT READY**.

**READY FOR TARGETED INDEPENDENT ACCEPTANCE**
