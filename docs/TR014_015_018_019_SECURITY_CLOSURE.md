# TR-014, TR-015, TR-018, and TR-019 — Consolidated Security Closure Report

**Date:** 2026-12-27
**Baseline:** Branch `main`, HEAD `a701a986a96bb1e15dd63a919d05e6e7fbd9efa3` (Performance Batch 1 committed, clean worktree at batch start)
**Status:** **LOCALLY VERIFIED** across disposable PostgreSQL and unit/integration suites (no production access, no live providers, ₹0 spend, no commits/pushes/deployments)

---

## 1. Executive Summary

This consolidated batch audited and closed the remaining gaps for **TR-014**, **TR-015**, **TR-018**, and **TR-019** using the smallest surgical code edits and reusing existing security suites alongside 8 new PostgreSQL-backed regressions in [test_tr014_015_018_019_security_closure.py](file:///b:/Trulin/backend/tests/integration/test_tr014_015_018_019_security_closure.py).

| Finding | Original Severity | Local Status | Defects Found & Fixed in This Batch |
|---|---|---|---|
| **TR-014** — Dev identity fallbacks | High | **Locally Verified / Closed** (with residual note on ignored `x_user_role` header in `documents.py`) | Migrated the last router caller of legacy `require_permission` in [claims.py](file:///b:/Trulin/backend/app/api/v1/claims.py) to `require_authenticated_permission(Permission.CLAIMS_EXTRACT)` and removed the unused `user_role` query parameter. Verified dev-only auth endpoints return `403` outside dev+flag. |
| **TR-015** — Auth dependency variants / route matrix | High | **Locally Verified / Ready for Re-review** | Enumerated all **197 `/v1` routes + 3 root routes (200 total)** directly from the composed FastAPI application (`app.routes`, including `documents.batch_router` `GET /v1/document-batches/{batch_id}/ingestion-status`). Verified **162** use strict FastAPI `Depends(...)` auth guards and **35** are explicitly allowlisted (public auth/health/invites, dev-gated, optional-auth matrix, pure math Merkle verifier, MCP static discovery, and handler-authenticated MCP routes). Confirmed **0** router callers of legacy `require_permission` and **0** duplicate or unclassified routes. |
| **TR-018** — Tenant / workspace isolation | Critical | **Locally Verified / Closed** | Fixed cross-workspace claim leakage in [server.py](file:///b:/Trulin/backend/app/mcp/server.py) `execute_mcp_resource("context://documents/{did}")` (`claim_folder_scope` + `_claim_in_scope`), enforced admin + workspace scoping (`folders` + `visible`) on `context://audit/health`, and fixed pre-existing `Document.source_type` `AttributeError` on `context://documents/active` and `context://documents/{did}` by eager-loading `Document.source` with fallback to `document_type`. |
| **TR-019** — MCP execution security contract | Critical | **Locally Verified / Closed** (with residual note on simulated-only proxy external execution) | Added explicit `DuplicateExecutionError` handling in [mcp.py](file:///b:/Trulin/backend/app/api/v1/mcp.py) `handle_mcp_jsonrpc` (`POST /v1/mcp` `tools/call`) returning JSON-RPC code `-32009` via `_sanitize_public_mcp_error` (matching REST `409`). Verified fail-closed proxy execution (`simulated=False`) and concurrent atomic PostgreSQL permit replay blocking (`[False, True]`). |

---

## 2. Exact Files Changed

### Modified Tracked Files (3)
- [backend/app/api/v1/claims.py](file:///b:/Trulin/backend/app/api/v1/claims.py) — Replaced `require_permission(Permission.CLAIMS_EXTRACT)` with `require_authenticated_permission(Permission.CLAIMS_EXTRACT)` and removed unused `user_role` query parameter on `POST /v1/claims/extract/{document_id}`.
- [backend/app/api/v1/mcp.py](file:///b:/Trulin/backend/app/api/v1/mcp.py) — Handled `DuplicateExecutionError` explicitly in `handle_mcp_jsonrpc` `tools/call` and returned JSON-RPC error code `-32009` with sanitized message.
- [backend/app/mcp/server.py](file:///b:/Trulin/backend/app/mcp/server.py) —
  - `context://documents/active`: eager-loaded `Document.source` and emitted `d.source.source_type if d.source else d.document_type` plus `d.status` (fixes pre-existing `AttributeError` on `d.source_type`).
  - `context://audit/health`: enforced `principal.is_org_admin() or principal.is_platform_operator` and scoped `steward.run_context_audit(org_id, folders=allowed_folder_ids, visible=visible_claim_ids)` using `claim_folder_scope(org_id, allowed_folder_ids, current_only=True)`.
  - `context://documents/{did}`: eager-loaded `Document.source` and `Claim.evidence -> ClaimEvidence.document`, filtered claims with `claim_folder_scope(org_id, allowed_folder_ids, current_only=True)` and `_claim_in_scope(...)`, and emitted `doc.source.source_type if doc.source else doc.document_type`.

### Added Untracked Files (2, including this report)
- [backend/tests/integration/test_tr014_015_018_019_security_closure.py](file:///b:/Trulin/backend/tests/integration/test_tr014_015_018_019_security_closure.py) — 8 targeted unit/PostgreSQL integration regressions covering all 4 findings.
- `docs/TR014_015_018_019_SECURITY_CLOSURE.md` — This report.

### Documentation Updated
- `docs/DEVELOPMENT_STATUS.md` — Prepended closure summary (all prior entries preserved verbatim).

### Protected Frontend Components (Unchanged)
- `frontend/src/components/CandidateApprovalsStudio.jsx` — SHA-256 `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`
- `frontend/src/components/PatternApprovalBoard.jsx` — SHA-256 `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`

---

## 3. Complete Route Policy Matrix (TR-015)

Enumerated from the actual composed FastAPI application (`app.routes`, walking root `APIRoute` entries, FastAPI's `_IncludedRouter.effective_route_contexts()` including `documents.batch_router`, and verifying exact built-in docs `Route` entries) under `APP_ENV=production` with synthetic non-empty JWT and permit secrets across all 23 router modules under `app/api/v1`:

- **Total `/v1` routes:** `197` (`162` strict FastAPI `Depends(...)`, `35` explicitly allowlisted below; includes `documents.batch_router` `GET /v1/document-batches/{batch_id}/ingestion-status`, guarded by `Depends(folder_scope)`)
- **Root routes:** `3` (`GET /`, `GET /health`, `GET /ready`)
- **Total HTTP routes:** `200` (`200` unique, `0` duplicates, `0` unclassified entries)
- **Built-in FastAPI docs routes (verified exact set, non-`/v1`):** `/openapi.json`, `/docs`, `/docs/oauth2-redirect`, `/redoc`
- **Legacy `require_permission(` callers in `app/api/v1`:** `0` (`deps.require_permission` remains strictly aliased to `require_authenticated_permission` for backward test compatibility)

| Module | Routes | Module | Routes | Module | Routes |
|---|---:|---|---:|---|---:|
| `audit` | 7 | `folders` | 12 | `red_team` | 3 |
| `auth` | 13 | `health` | 1 | `review` | 9 |
| `chat` | 11 | `hitl` | 3 | `sources` | 32 |
| `claims` | 4 | `lineage` | 4 | `steward` | 2 |
| `conflicts` | 6 | `mcp` | 21 | `users` | 8 |
| `context` | 1 | `merkle` | 4 | `webhooks` | 6 |
| `decisions` | 2 | `monitoring` | 2 | | |
| `documents` | 20 | `organizations` | 23 | | |
| `drift` | 3 | | | | |

> Note: `documents` comprises `19` routes on `documents.router` (`/v1/documents...`) plus `1` route on `documents.batch_router` (`GET /v1/document-batches/{batch_id}/ingestion-status`). `drift` (`3` routes) mounts under the `/v1/steward` prefix alongside `steward` (`2` routes).

### Explicit Allowlist of 35 `/v1` Routes Without Strict `Depends(...)`

| Category | Count | Routes | Control |
|---|---:|---|---|
| Health | 1 | `GET /v1/health` | Liveness probe (no tenant data) |
| Public Auth / OIDC Onboarding | 6 | `POST /v1/auth/register`, `POST /v1/auth/login`, `POST /v1/auth/refresh`, `GET /v1/auth/sso/providers`, `GET /v1/auth/sso/authorize/{provider}`, `POST /v1/auth/sso/callback` | Credential / signed refresh / OAuth transaction-bound exchange |
| Dev-only Identity Endpoints | 3 | `GET /v1/auth/personas`, `POST /v1/auth/persona-login`, `POST /v1/auth/sso/sandbox-login` | Fail closed with HTTP `403` when `not settings.is_dev_env() or not settings.enable_dev_identities` |
| Optional-auth Permissions Catalog | 1 | `GET /v1/auth/permissions/matrix` | `get_optional_current_user`: returns static matrix + `viewer` default when anonymous; returns HTTP `401` on invalid supplied Bearer token |
| Public Token-bearing Invites | 2 | `GET /v1/organizations/invites/inspect`, `POST /v1/organizations/invites/accept` | Cryptographic invite token lookup; locked `OrganizationInvite -> Organization -> User` (PB1 concurrency-verified) |
| MCP Static Discovery | 2 | `GET /v1/mcp/manifest`, `GET /v1/mcp/tools` | Static metadata only (zero DB/tenant data) |
| MCP Handler-authenticated Routes | 19 | `POST /v1/mcp/invoke`, `GET /v1/mcp/resources`, `GET /v1/mcp/resources/read`, `GET /v1/mcp/prompts`, `POST /v1/mcp/prompts/{prompt_name}`, `POST /v1/mcp`, `GET /v1/mcp/sse`, `POST /v1/mcp/messages`, `GET /v1/mcp/telemetry`, `DELETE /v1/mcp/telemetry`, `GET /v1/mcp/tokens`, `POST /v1/mcp/tokens`, `DELETE /v1/mcp/tokens/{token_id}`, `GET /v1/mcp/proxies`, `POST /v1/mcp/proxies`, `POST /v1/mcp/proxies/execute`, `POST /v1/mcp/permits/verify`, `POST /v1/mcp/intercept-tool`, `POST /v1/mcp/workflow/evaluate` | In-handler `require_mcp_token` / `require_mcp_or_ui_auth` / `mcp_token_service.resolve_token` with org/workspace/tool/scope/rate-limit enforcement |
| Pure Stateless Crypto Verifier | 1 | `POST /v1/merkle/verify` | Pure SHA-256 hash math check on caller-supplied proof; zero DB or tenant access |

---

## 4. Verification Evidence (Freshly Executed)

### Canonical Disposable Docker Backend Verifier
Command:
```powershell
.\scripts\verify_backend.ps1 -ProjectName "trulin-verify-trsec-20261227" -DisposableDb "trulin_test_fresh_2612272101" -OutputDir "verify-artifacts\tr-security-closure-20261227\backend-verify"
```
- **Exit status:** `0`
- **Migrations (`migrations.log`):** `i6d2e3f4a5b7 (head)`, `No new upgrade operations detected.` (`MIGRATIONS_EXIT=0`)
- **Collection (`pytest_collect.log`):** `1652 tests collected in 18.17s` (`COLLECT_EXIT=0`) — all `1,644` prior nodes + `8` new regressions
- **Execution (`pytest_run.log`):** **`1642 passed, 10 skipped, 5 warnings, 5 subtests passed in 167.82s (0:02:47)`** (`PYTEST_EXIT=0`)
- **10 documented skips (unchanged):** 2 pre-seeded `DOC-057` DB cases, 1 missing Microsoft Store PDF, 3 missing EPCS PDF cases, 1 optional `browserstack.local` import, 3 missing Northbridge DOCX corpus cases.

### Source & Inventory Fingerprints
- `GIT_STATUS_SHA256`: `DAE357B7619DE430650AEA7819C6A4536AD21D2859E43ACAEAD7067E3ADD0B0A`
- `EXEC_SOURCE_SHA256`: `7167BB2772322782D8B042F57C193AD802FA4C61C506E3AB293F0EE5C4D1A4A5` (`412` files)
- `TEST_FIXTURE_SHA256`: `EC142DE7AD7621D8B39CD4BA4F67BB752305B964D7F520ACE952A54F310459C6` (`975` files)
- `TEST_DOCS_SHA256`: `0D8725951E585EF17A291694B50E92066548DDFD3FB887D48DF571C8BB64F4E0` (`57` files)
- `DEPENDENCY_SHA256`: `7F94451FA384C96BF553397813279D36FCCC941904B5059077AF1BCAECC32241` (`13` files)
- `SOURCE_CONTENT_SHA256`: `0D924C072C15BB3EE486CFCBAFB203583216CFAFC1840E44CCD95BC7680D6749` (`1457` files)
- `TEST_INVENTORY_SHA256`: `C7F2C69E8B77FF313370D0BD5BC5368878DE22BD7D8B9BCF1FB9D92C32F44669` (`1652` nodes)

### Artifact SHA-256 (`verify-artifacts/tr-security-closure-20261227/backend-verify/`) — Retained Canonical Run
- `fingerprint.txt`: `5381651B2D44F0147EC007312F18A5D05E9EC7C50BED30EFDBD77D3C33442261`
- `migrations.log`: `B2216D10468B9DA58CBF44773C3113988A853E77644A9F836484C10ABC22E197`
- `pytest_collect.log`: `11AED1FF5F13A47C70E66C69233D1A2AFDC0E132DF4ABB7265720DC6A36DA71A`
- `pytest_run.log`: `DCF39A40AA3DF23F4AEEBAB7E0278DE653818ECC228574E1AB960DE2E3A03E13`
- `source_manifest.sha256`: `5C3D03E32A793F0710D3B2C22D446D80B22E28232CC792013D7095925E8F685B`

### TR-015 Composed Route-Policy Targeted Correction & Rerun (2026-12-28)
Per [TR014_015_018_019_SECURITY_CLOSURE_INDEPENDENT_ACCEPTANCE.md](TR014_015_018_019_SECURITY_CLOSURE_INDEPENDENT_ACCEPTANCE.md), updated `test_tr015_all_v1_routes_have_strict_auth_or_explicit_allowlist` in [test_tr014_015_018_019_security_closure.py](file:///b:/Trulin/backend/tests/integration/test_tr014_015_018_019_security_closure.py) to enumerate routes from the actual composed FastAPI application (`app.routes`, via `APIRoute`, `_IncludedRouter.effective_route_contexts()`, and explicit docs `Route` verification), fail on any unexpected or unclassified route entry, verify `GET /v1/document-batches/{batch_id}/ingestion-status` is strict-authenticated, and assert exact counts (`197` `/v1` = `162` strict + `35` allowlisted; `3` root; `200` total). Zero production application files were modified.

- **Command:** `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/integration/test_tr014_015_018_019_security_closure.py -k "test_tr015_all_v1_routes_have_strict_auth_or_explicit_allowlist"` (with `APP_ENV=production`, `LLM_PROVIDER=mock`, synthetic test secrets)
- **Result:** **`1 passed, 7 deselected in 4.47s`** (`PY_COMPILE_EXIT=0`, `PYTEST_EXIT=0`)
- **Inventory verification:** `TOTAL_HTTP=200 UNIQUE=200 DUPLICATES=[] V1=197 STRICT=162 ALLOWLISTED=35 ROOT=3`
- **Updated fingerprints (`verify-artifacts/tr-security-closure-20261227/tr015-route-policy/`):**
  - `EXEC_SOURCE_SHA256`: `7167BB2772322782D8B042F57C193AD802FA4C61C506E3AB293F0EE5C4D1A4A5` (`412` files — unchanged from retained canonical run)
  - `TEST_FIXTURE_SHA256`: `48185DF11DA8F305581F591849CF0928E997B37F112EB897162475FE8B81FF3C` (`975` files — updated test file only)
  - `TR015_TEST_FILE_SHA256`: `D2FCF7642AB9940369F5C01EF22676B336A85B32B309D39F156A969DD187E4B4`
  - `pytest_tr015_route_policy.log`: `5B2CB2590535A0959437F3856BEB0A8DE8A4BB7ADB26999C2DCB85E511D9AB31`
  - `route_inventory_summary.txt`: `CB8F9196F1947813337FDE4F04DAACBB68303A20D58A43B4C3C7BA10F48340DF`
  - `fingerprints.txt`: `2C86429B81A6669025D485810BFFC1F874D296CFBED3796569FC3FBF27A9C132`

### Frontend, PB1 Helpers, and Comparator (Zero Regression)
- `npm.cmd test`: **`20/20` passed** (`FRONTEND_EXIT=0`)
- `node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js`: **`15/15` passed** (`HELPERS_EXIT=0`)
- `python benchmarks/performance/batch1/compare_responses.py --self-test`: **`12/12` passed** (`COMPARATOR_EXIT=0`)

### Cleanup & Integrity
- Residual `trsec` Docker containers, networks, volumes, and `trulin-verify-trsec-20261227-backend-tests` image: **all removed (empty listings)**
- `.token` files under `verify-artifacts/`: **`0`**
- `git diff --check`: exit `0`; `STAGED=0`

---

## 5. Residual Limitations & Open Items (Honest Caveats)

1. **`documents.py` unused `x_user_role` header:** Three upload routes still declare an unused `x_user_role` header parameter; it is ignored because `_authorize_ingestion_scope` + `folder_scope` enforce strict JWT/RBAC/org/workspace authorization. Left untouched to avoid breaking legacy callers passing an ignored header.
2. **Optional-auth `GET /v1/auth/permissions/matrix`:** Intentionally readable pre-login by `AuthContext.jsx` (returns public role/permission matrix with `viewer` default; rejects invalid supplied Bearer tokens with `401`).
3. **`mcp_proxy_service` external execution:** Currently operates in fail-closed / simulated mode (`simulated=False` returns `success=False`, `permit_token=None`, `simulated_output=None`) with an in-memory tool registry; real third-party proxy provider dispatch is not implemented or tested in local environments.
4. **Skipped corpus/optional tests:** 10 pytest cases remain skipped due to absent external corpus files, pre-seeded `DOC-057` data, or optional `browserstack.local`.
5. **Independent review & commit:** No staging, commit, push, or deployment has been performed; Chrome E2E was not rerun because zero frontend or E2E files were modified.
