# Performance Batch 1 — Setup Invitation Lifecycle Correction

- **Date:** 2026-12-27
- **Repository:** `B:\Trulin`
- **Branch / HEAD:** `main` / `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`
- **Staged files:** `0`
- **Alembic head:** `i6d2e3f4a5b7` (unchanged; zero schema migrations, zero data repair, zero public API change)
- **Prior independent verdict:** `HOLD — MATERIAL CORRECTIVE IMPLEMENTATION REQUIRED` ([PERFORMANCE_BATCH_1_SETUP_AUTH_INDEPENDENT_ACCEPTANCE.md](PERFORMANCE_BATCH_1_SETUP_AUTH_INDEPENDENT_ACCEPTANCE.md))
- **Final verdict:** **READY FOR TARGETED INDEPENDENT ACCEPTANCE** (NOT commit-ready, NOT production-ready; zero Batch 2–4 work; additional spend: ₹0)

## 1. Root Cause & Baseline Reconciliation

- **Starting inventory reconciliation:** Default `git status --short` reports `49` entries (`18` modified tracked + `31` collapsed untracked entries, `0` staged). With `--untracked-files=all`, those expand identically to `57` individual files (`18` modified tracked + `39` untracked). No unexplained file drift existed.
- **Root cause (`backend/app/api/v1/organizations.py:520`):** In `complete_organization_setup_wizard`, the `data.initial_members` loop created `OrganizationInvite` records with hardcoded `status="accepted"` (also present at `HEAD` `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`) despite the adjacent comment stating `"Provision pending invites ONLY"`. Every other consumer in the repository enforces `pending`:
  - `organization_invite.py:67`: column default is `"pending"`.
  - `organizations.py:1089` (`POST /{org_id}/invites`): creates with `status="pending"`.
  - `organizations.py:252` (`GET /my-invitations`), `organizations.py:1126` (`GET /{org_id}/invites`), `sso_service.py:464`: list only `status == "pending"`.
  - `organizations.py:1184` (`GET /invites/inspect`), `organizations.py:1218` (`POST /invites/accept`), `organizations.py:1322` (`POST /invites/{invite_id}/accept-direct`): reject any invite whose status is not `"pending"`.
- **Secondary duplicate/case edge case found in the same loop:** Existing-member check compared `User.email == clean_email` case-sensitively instead of `func.lower(User.email) == clean_email`, and duplicate emails inside `data.initial_members` (or already-pending invites for `(org.id, clean_email)`) were not deduplicated.

## 2. Invitation Lifecycle Contract (Before vs. After)

| Behavior | Before | After |
|---|---|---|
| Setup-created `OrganizationInvite.status` | `"accepted"` (unusable; invisible in pending lists and rejected by accept/inspect) | `"pending"` (transitions to `"accepted"` only after valid acceptance) |
| Existing org member check | `User.email == clean_email` (case-sensitive) | `func.lower(User.email) == clean_email` (no bogus invite created for existing members) |
| Duplicate email in `initial_members` or existing pending invite | Created duplicate invite rows (`3` rows reproduced for 2 unique eligible emails) | Deduplicated in-request via `seen_invite_emails` and skipped when a `pending` invite already exists for `(org.id, clean_email)` |
| Role escalation protection | Capped `ADMIN` → `VIEWER` | Unchanged (`ADMIN` → `VIEWER`; unknown role → `VIEWER`) |
| Premature access / permissions | None created | None created (`User` row exists only after valid acceptance) |
| Acceptance / inspect / revoke validation | Strict `status == "pending"` | Unchanged (not weakened) |
| Atomic commit & session rotation | `Organization -> User` row locks, under-lock session revalidation, single `db.commit()`, access + refresh rotation | Unchanged |
| Schema migration / public API change | None | None |

## 3. Exact Changed Files (This Correction)

1. [organizations.py](file:///b:/Trulin/backend/app/api/v1/organizations.py) — Set `status="pending"`, case-insensitive existing-member check, and duplicate-email / existing-pending-invite skip inside `complete_organization_setup_wizard`.
2. [test_setup_invitation_lifecycle.py](file:///b:/Trulin/backend/tests/integration/test_setup_invitation_lifecycle.py) *(new)* — 3 real-PostgreSQL integration tests covering the complete setup invitation lifecycle and negative controls.
3. [pb1_security_and_multiorg.mjs](file:///b:/Trulin/frontend/e2e/pb1_security_and_multiorg.mjs) — Extended Scenario 18 Part A to add a `reviewer` invite in Step 2 (`Team & SoD Roles`) and assert via real backend APIs that it persists as `status === "pending"`, `role === "reviewer"`, inspects with `is_expired === false`, and creates zero premature membership. All 18 existing scenarios and assertions are preserved.
4. [PERFORMANCE_BATCH_1_SETUP_INVITATION_CORRECTION.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_SETUP_INVITATION_CORRECTION.md) *(this report)*.
5. [DEVELOPMENT_STATUS.md](file:///b:/Trulin/docs/DEVELOPMENT_STATUS.md) — Prepended closure entry (all prior entries preserved verbatim).

## 4. Regression-First Reproduction & Coverage

- **Pre-fix reproduction on real disposable PostgreSQL (`trulin-repro-inv-20261227`, DB `trulin_test_fresh_2612271900`, `REPRO_PYTEST_EXIT=1`):**
  - `test_setup_wizard_invitation_pending_discoverable_and_accept_direct_lifecycle`: failed at `assert len(invites) == 2` (`assert 3 == 2` due to duplicate email row).
  - `test_setup_wizard_invitation_accept_by_token_for_new_user`: failed at `assert inv.status == "pending"` (`'accepted' == 'pending'`).
  - `test_setup_wizard_invitation_negative_controls_wrong_user_invalid_revoked_expired`: failed at `assert rec_inv.status == "pending"` (`'accepted' == 'pending'`).
- **Post-fix PostgreSQL coverage (`test_setup_invitation_lifecycle.py`, all 3 passed inside full backend suite):**
  1. `test_setup_wizard_invitation_pending_discoverable_and_accept_direct_lifecycle`: case-insensitive duplicate skip, existing-member skip, `admin`→`viewer` cap, premature `switch` denied (`403`), discoverability in `my-invitations`, `/{org_id}/invites`, and `/invites/inspect`, valid `accept-direct` (`200`), transition to `accepted`, single `User` row with `REVIEWER` role, valid `/v1/auth/me`, removal from pending lists, and duplicate-accept rejection (`404` direct / `400` token) with unchanged role/count.
  2. `test_setup_wizard_invitation_accept_by_token_for_new_user`: brand-new external recipient accepts setup-created invite via `POST /v1/organizations/invites/accept` (`200`), receives `data_owner` role, valid `/v1/auth/me`, duplicate acceptance returns `400`, single `User` row.
  3. `test_setup_wizard_invitation_negative_controls_wrong_user_invalid_revoked_expired`: wrong authenticated recipient (`403`), invalid token (`404` inspect / `400` accept), revoked invite (`204` delete → `404` direct / `400` token), expired invite (`is_expired=True` → `400` accept → `status="expired"`), zero unauthorized memberships created.

## 5. Docker Environmental Diagnosis

Read-only inspection of `C:\Users\PRASANNA_KUMAR\.docker\config.json` shows `"credsStore": "desktop"` (`docker-credential-desktop.exe`). The prior independent acceptance reviewer's environment failed during `docker compose build` with access denied reading `config.json` and `"A specified logon session does not exist"` from the desktop credential helper — consistent with a restricted/non-interactive Windows session lacking access to the interactive credential vault, even when the Docker Engine pipe responds to `docker version`. No global Docker config, credential store, or PowerShell execution policy was modified. In this interactive session, `docker version` (`29.7.2 / 29.7.2`) and all `docker compose build` / disposable PostgreSQL runs succeeded normally.

## 6. Fresh Verification Results (Zero Edits After Verification)

| Check | Command / Scope | Result | Evidence Class |
|---|---|---:|---|
| Python & JS syntax | `py_compile` + `node --check pb1_security_and_multiorg.mjs` | Exit `0` | Fresh execution |
| Frontend unit tests | `npm.cmd test` | **20/20 passed**, exit `0` | Fresh execution |
| PB1 helper tests | `node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js` | **15/15 passed**, exit `0` | Fresh execution |
| Production build | `npm.cmd run build` | Exit `0`; `1,908` modules; main JS `451.61 kB` / `101.09 kB` gzip; existing `pdf-vendor` `500.16 kB` warning | Fresh execution |
| Comparator self-test | `python benchmarks/performance/batch1/compare_responses.py --self-test` | **12/12 passed**, exit `0` | Fresh execution |
| Full backend verifier | `scripts/verify_backend.ps1` (`trulin-verify-pb1inv-20261227`, DB `trulin_test_fresh_2612271901`, `APP_ENV=test`, `LLM_PROVIDER=mock`) | **`MIGRATIONS_EXIT=0`** (`i6d2e3f4a5b7 (head)`, `alembic check` clean), **`COLLECT_EXIT=0`** (`1,641` nodes), **`PYTEST_EXIT=0`**: **`1,631 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests passed in 143.94s`** (incl. all 9 session regressions + all 3 new setup-invite tests) | Fresh execution |
| Expanded Chrome E2E | `scripts/run_pb1_browser_e2e.ps1` (`trulin-e2e-pb1inv-20261227`, DB `trulin_test_fresh_2612271902`) | **`18/18 passed`** (`PB1_MULTIORG_EXIT=0`, `page_errors: 0`, `unexpected_console_errors: 0`, `http_5xx: 0`, `invite_pending_and_inspectable: true`) | Fresh execution |
| `git diff --check` | Repository whitespace check | Exit `0` | Fresh execution |
| Pooled `A/B/C` benchmark | Retained pinned baseline `3718295332f9c1b8c192a724ea02f7ac0cca9ca5` | **Not rerun** (no benchmark endpoint, middleware, compression, or comparator file changed) | Historical retained evidence |

## 7. Fingerprints, Artifact Hashes & Integrity

- **Backend-verify fingerprint (`verify-artifacts/pb1-setup-invite-20261227/backend-verify/fingerprint.txt`, SHA-256 `797114481F475ABBF9BECB531C934A810EB58CB2D929476FE0F75102A9946C25`):**
  - `SOURCE_CONTENT_SHA256`: `C99638A8A15380791E1C81766A7124635443E36E3E814914DDDB937CF0F9989A` (`1,451` files)
  - `EXEC_SOURCE_SHA256`: `B184129F426C6C8DEF647D1A721F1F5BC5C8D4C468721D3578CD5D87F0B6BB11` (`412` files)
  - `TEST_FIXTURE_SHA256`: `F918E4D73D080B69828A23800A4880742B1735799226425940CFB305D3FCD889` (`973` files)
  - `TEST_DOCS_SHA256`: `A2A7BF7306387A995BED62DB41EAE3430B3DB2209A0ABF8E978BAFD20CCB3A00` (`53` files)
  - `DEPENDENCY_SHA256`: `7F94451FA384C96BF553397813279D36FCCC941904B5059077AF1BCAECC32241` (`13` files)
  - `TEST_INVENTORY_SHA256`: `35CF41204A043EDFFAF2E4A84AD968E03248CF443EEBC85D483879731A35C115` (`1,641` nodes)
- **393-file browser runner fingerprint (`backend/app`, `frontend/src`, `frontend/e2e`):**
  - `3B01C21DFE15B9B8CE96681505F49BAC601F1F236F246EE90E5DEEC0C3573694` (exact match with `pb1-multiorg-report.json`)
- **Key artifact hashes:**
  - `backend-verify/migrations.log` (`3,480` B): `15FF2C5E802F200B3665477334FBBAE0786937713A4D8C2D8F490B45213D3FCE`
  - `backend-verify/pytest_run.log` (`6,451` B): `A1A5527F09F0DB5AA4F0D333854ED5728A7303BE83C123545F02DB70806C972E`
  - `backend-verify/pytest_collect.log` (`171,406` B): `8019CEAF0D3A6B9F783059E70A9492470715A0E1977CE97A4ED25C8892C1B663`
  - `browser/pb1-multiorg-report.json` (`7,187` B): `9C0C0AD4BCF447D61060E6BD108B4AD2A796F7EDA35B1CCB7A164392689CDBF3`
  - `browser/13_setup_wizard_completed_authenticated.png` (`119,866` B): `B7C3A355B1E9CC27EDB37648071B0D30628E3A1D5248643B3943A667FD8A9A4F`
- **Protected components & all 9 prior independent acceptance reports:** verified byte-for-byte unchanged (`CandidateApprovalsStudio.jsx`: `C2011121...10B8`; `PatternApprovalBoard.jsx`: `15BCE9BC...A760A`; `PERFORMANCE_BATCH_1_SETUP_AUTH_INDEPENDENT_ACCEPTANCE.md`: `0AAB6A91...227EC`).
- **Cleanup:** zero lingering `pb1inv*` or `repro-inv*` Docker containers, volumes, networks, or images; `TOKEN_FILES_COUNT=0`; `STAGED=0`.

## 8. Remaining Limitations & Open Items

- Cross-tab org switches serialize safely at PostgreSQL row locks (`401 SESSION_SUPERSEDED`) without a cross-tab intent queue.
- Nonblocking Class D item preserved from prior acceptance: unauthenticated token-based `POST /v1/organizations/invites/accept` lacks `FOR UPDATE` on `OrganizationInvite` (no demonstrated cross-tenant bypass; left out of scope).
- No historical data repair was executed for any pre-existing database rows created under the old `status="accepted"` bug; any such production/dev repair requires explicit founder authorization.
- `PB1-FD-01` and `PB1-FD-02` preserved unchanged. `TR-014`, `TR-015`, `TR-018`, and `TR-019` remain **OPEN**. Production readiness: **NOT READY**.

## 9. Safe Founder / Independent Acceptance Commands

```powershell
cd B:\Trulin
cd frontend
npm.cmd test
node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js
npm.cmd run build
cd ..
python benchmarks/performance/batch1/compare_responses.py --self-test
.\scripts\verify_backend.ps1 -ProjectName "trulin-verify-pb1inv-accept-20261227" -DisposableDb "trulin_test_fresh_2612272391" -OutputDir "verify-artifacts\pb1-setup-invite-accept-20261227\backend-verify"
.\scripts\run_pb1_browser_e2e.ps1 -ProjectName "trulin-e2e-pb1inv-accept-20261227" -DisposableDb "trulin_test_fresh_2612272392" -OutputDir "verify-artifacts\pb1-setup-invite-accept-20261227\browser"
```

Do not modify global Docker configuration or bypass PowerShell execution policy in restricted environments.

## Final Verdict

**READY FOR TARGETED INDEPENDENT ACCEPTANCE**
