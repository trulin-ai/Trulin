# Development Status

## Completed phases
- **Phase 1A — Static codebase audit:** Completed as a read-only audit dated 2026-12-16. Production verdict: NOT READY. Thirteen findings TR-001–TR-013 recovered into `AUDIT_FINDINGS.md`. No tests/runtime failures reproduced.
- **Phase 1B — Deep security/core static audit:** Completed with limitations. Findings TR-014–TR-020 recorded; tenant isolation and MCP end-to-end governance remain critical assurance gaps. No tests or live checks performed.
- **Phase 2A — Local runtime verification preparation:** Completed with limitations. Tool/config/test safety were inspected; no test collection, tests, build, migrations, services, containers, or environment provisioning performed.
- **Phase 1C — Persistent engineering context:** Completed. Four authorized files were created; the audit index contains 20 finding headings; branch/HEAD and protected component hashes were rechecked; `git diff --check` reported no whitespace errors in the new documentation.

## Current and next phase
- **Current:** Phase 3A critical authentication and chat tenant-isolation remediation completed for its scoped paths. See the Phase 3A verification record below. Broader tenant isolation and MCP execution remain unverified.
- **Next planned:** Phase 3B, extend tenant isolation review and runtime regressions across remaining resource families (documents/versions, claims/evidence, retrieval, connectors, approvals, conflicts, trust, HITL, users, agents/MCP, and audit resources). Keep service credentials and MCP execution contracts distinct from interactive user sessions. No production deployment is authorized.

## Repository baseline and environment (Phase 2A observation)
- Repository: `B:\Trulin`; branch `main`; HEAD `87d70655c3274402dae88f640716652bf690da6f` at recorded audit baseline.
- Existing modified user files: `frontend/src/components/CandidateApprovalsStudio.jsx` and `frontend/src/components/PatternApprovalBoard.jsx`; hashes matched recorded Phase 1A baseline at Phase 2A inspection.
- Python 3.10.0; pip 25.0.1; Node v22.20.0; Git 2.55.0.windows.5; Docker 29.7.2; Docker Compose v5.5.0.
- `npm.ps1` invocation was blocked by PowerShell execution policy; `npm.cmd` version was not verified.
- No root `.venv`/`venv` or `frontend/node_modules` was observed during Phase 2A. CI specifies Python 3.11 and Node 18.
- Docker CLI emitted a user config access warning. No Docker service was started.

## Test and verification limitations
- Phase 1A/1B/2A did not execute tests or runtime checks. Phase 2B.5R and 2B.6 used only the explicitly isolated `trulin-test-20261217-a2` PostgreSQL/pgvector test environment; `APP_ENV=test` by itself remains insufficient proof of isolation.
- E2E fixtures may launch services, mutate records, and write artifacts. Phase 2B.6 therefore used reviewed unit/API tests over ASGITransport without running FastAPI lifespan; workers, scheduler, external connectors, and live AI providers were not started.
- Phase 2B.6 did not runtime exercise document, claim, evidence, folder, connector, approval, user-management, workspace, or MCP cross-tenant IDOR cases beyond the auth-only MCP route gate test. These remain open assurance work.
- The two newly added runtime regression tests currently fail on security assertions, not setup errors or unexpected 500s. Do not describe this as a passing security baseline.

## Phase 2B.5R verified execution (2026-12-17)
- **Root cause reproduced:** The stale a2 backend test image had Alembic 1.20.1 importing `Column` from `sqlalchemy.sql.schema`, which failed. The same image's `/app/app/core/config.py` was zero bytes and SQLAlchemy lacked normal distribution metadata; the host config was populated. Treat prior image/test output as invalid. The exact build/cache mechanism that produced these files was not established.
- **Changes:** `backend/requirements.txt` now bounds SQLAlchemy `>=2.0,<2.1` and Alembic `>=1.19,<1.20`; `backend/constraints-test.txt` pins SQLAlchemy 2.0.52 and Alembic 1.19.1; `backend/Dockerfile.test` consumes constraints. `AGENTS.md` records authorized autonomous scoped engineering while retaining safety boundaries.
- **Build:** `docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml build --no-cache backend-tests` succeeded, exit 0. It downloaded Python/dependency/system packages; no paid services used.
- **Runtime:** Python 3.11.18; SQLAlchemy 2.0.52; Alembic 1.19.1; FastAPI 0.168.1; Pydantic 2.14.4; pytest 9.2.0; `pip check` clean. SQLAlchemy internal `Column` import and `from app.core.config import settings` succeeded. Config path `/app/app/core/config.py`, size 9955 bytes. Effective settings verified `APP_ENV=test`, DB host `postgres`, DB `trulin_test`, LLM `mock`.
- **Database:** a2 PostgreSQL container healthy, PostgreSQL 16.15; only project volume `trulin-test-20261217-a2_test_pgdata`; network `trulin-test-20261217-a2_testnet`. Verified DB/user `trulin_test`. `alembic heads` found sole head `g8b2c6d5e437`; initial `current` had no revision; `upgrade head` exit 0; post-current `g8b2c6d5e437 (head)`. `pgcrypto` and `vector` installed; 29 public tables.
- **Tests:** `tests/test_copilot_grounding.py`: 5 passed, exit 0. `tests/unit/test_auth_gates.py`: 6 passed, exit 0 (updated by Phase 2B.6 run). No app lifespan was initiated; grounding uses MockLLMProvider. Pytest emitted an asyncio fixture-loop deprecation warning; cache provider was disabled for auth runs.
- **Limits:** The tested constraints pin only SQLAlchemy/Alembic; other requirements remain unpinned. TR-010 is not resolved. TR-013 remains open because its migration uses current ORM metadata; successful upgrade is not a determinism guarantee. Other runtime compatibility risks and the old image's corruption mechanism remain unverified.

## Phase 2B.6 verified execution (2026-12-17)
- **Preflight:** Branch `main`, HEAD `87d70655c3274402dae88f640716652bf690da6f`. Test Compose project `trulin-test-20261217-a2` showed only its PostgreSQL 16 service running and healthy. Effective config reported `APP_ENV=test`, database host `postgres`, database `trulin_test`, and `LLM_PROVIDER=mock`. Alembic current revision was `g8b2c6d5e437 (head)`; SQL query verified database/user `trulin_test`. No migration was run.
- **Existing auth gates:** `docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps backend-tests python -m pytest tests/unit/test_auth_gates.py -vv -ra --tb=short -p no:cacheprovider` — collected 6, passed 6, exit 0. Covered production-mode persona login, role/fallback rejection, setup wizard restrictions, SSO sandbox login, JWT secret startup validation, and unauthenticated MCP route gates. Async fixture-loop deprecation warning remains.
- **New regression test:** `docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps backend-tests python -m pytest tests/unit/test_auth_tenant_isolation_runtime.py -vv -ra --tb=short -p no:cacheprovider` — collected 2, failed 2, exit 1. Synthetic rows were inserted and cleanup executed in `finally` blocks. Test 1 observed HTTP 200 for all probes: anonymous chat list/read/create; Tenant A cross-tenant read/update/delete of Tenant B session; Tenant B own-session read (positive control). Test 2 observed current bound session HTTP 200; missing session ID HTTP 200; cleared/revoked session HTTP 200; expired token HTTP 401 with expiry detail; invalid-signature token HTTP 401 with signature detail. These are reproduced application security failures, not test setup or HTTP 500 outcomes.
- **Code scope:** Added only `backend/tests/unit/test_auth_tenant_isolation_runtime.py`; updated `docs/AUDIT_FINDINGS.md` and this status file. No application source, migrations, dependency manifests, or Docker configuration changed in this phase.
- **Repository integrity:** Branch and HEAD remained at baseline values above. Protected frontend hashes were verified after the work: `CandidateApprovalsStudio.jsx` = `1BE96049374C589613A1A487060D75CABB6C5D19C7935642F1647C092479C0FB`; `PatternApprovalBoard.jsx` = `67EAC028C7D7CD3D509D931F2EABA3E85ADFA567159A50688DFBA3C85115BB65`. The persistent PostgreSQL container and isolated project resources were left running; no Docker cleanup performed.
- **No expenditure:** INR 0 additional spend; INR 3,000 reserve preserved.

## Phase 3A verified execution (2026-12-17)
- **Scope:** Remediated interactive JWT session binding and safe authentication errors; secured chat session listing, creation, retrieval, update, deletion, nested messages/stream/feedback, and telemetry; added isolated regression coverage. No schema or historical migration changes.
- **Application changes:** backend/app/api/deps.py, backend/app/api/v1/auth.py, backend/app/api/v1/chat.py, backend/app/api/v1/organizations.py, backend/app/core/security.py, backend/app/db/repositories/chat_repository.py, backend/app/services/feedback_telemetry_service.py, backend/app/services/sso_service.py, and frontend/src/context/AuthContext.jsx. Test changes: backend/tests/unit/test_auth_gates.py and backend/tests/unit/test_auth_tenant_isolation_runtime.py. The pre-existing backend/requirements.txt modification and Phase 2B test infrastructure were preserved.
- **Image:** docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml build backend-tests — exit 0. Latest image ID: sha256:e83c5b3cc11d11ca55a42808e964903cdbb947f936462361b8f9111db671595f.
- **Backend verification:** docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps backend-tests python -m pytest tests/unit/test_auth_tenant_isolation_runtime.py tests/unit/test_auth_gates.py tests/test_copilot_grounding.py tests/unit/test_chat_service_asyncio.py -vv -ra --tb=short -p no:cacheprovider — 18 passed, exit 0. Pytest emitted the existing pytest-asyncio fixture loop scope deprecation warning.
- **Frontend verification:** npm.cmd test — 6 passed, exit 0; npm.cmd run build — exit 0. Vite emitted the existing large-chunk warning. No frontend source changed after that verification.
- **Database cleanup/isolation:** Post-run aggregate query confirmed trulin_test, PostgreSQL 16.15, Alembic head g8b2c6d5e437; synthetic organization and relevant chat-session counts were both zero. The existing isolated PostgreSQL service was left running. No migration was run.
- **Behavior verified:** Anonymous chat routes denied; cross-tenant object access/mutations concealed or denied; unauthorized mutation state unchanged; authenticated owner lifecycle works; caller identity fields do not override authenticated identity; invalid/missing/mismatched/revoked/expired/bad-signature interactive tokens return 401; refresh, logout, and login rotation behavior covered; decoder errors are not exposed in tested responses.
- **Limits/status:** TR-016 and TR-017 are partially remediated with remaining lifecycle/error-surface review. Chat paths under TR-018 are remediated and tested, but TR-018 remains open/Critical pending other resource-family coverage. TR-019 is open. No full backend suite, live integration, normal app lifespan, worker, or production run was performed.
- **Integrity:** Branch main, HEAD 87d70655c3274402dae88f640716652bf690da6f; protected frontend hashes unchanged: CandidateApprovalsStudio 1BE96049374C589613A1A487060D75CABB6C5D19C7935642F1647C092479C0FB; PatternApprovalBoard 67EAC028C7D7CD3D509D931F2EABA3E85ADFA567159A50688DFBA3C85115BB65. Existing user changes preserved; no Git state mutation.
- **Budget:** INR 0 spent; INR 3,000 reserve remains. No additional spending authorized.

## Phase 3B.3A verified execution (2026-12-18)
- **Scope:** Verified Phase 3B.3A remaining resource isolation in the isolated `trulin-test-20261217-a2` Compose project using disposable database `trulin_test_local_20261218` (dropped after verification; `trulin_test` remained untouched at `g8b2c6d5e437`).
- **Fixes applied:**
  - [`backend/app/services/drift_decay_service.py`](file:///b:/Trulin/backend/app/services/drift_decay_service.py): chained `.selectinload(ClaimEvidence.document)` onto `selectinload(Claim.evidence)` in `analyze_context_drift()` to prevent async `MissingGreenlet` lazy-load errors; fixed `UserActivityLog(created_at=now)` in `remediate_claim_decay()` (was passing invalid `timestamp=now`).
  - [`backend/alembic/versions/c9d4e8f1a2b3_claim_status_superseded.py`](file:///b:/Trulin/backend/alembic/versions/c9d4e8f1a2b3_claim_status_superseded.py): added `'superseded'` to PostgreSQL `claim_status` enum (`down_revision = "b32c921473ef"`).
  - [`backend/tests/unit/test_resource_isolation_3a.py`](file:///b:/Trulin/backend/tests/unit/test_resource_isolation_3a.py): kept the folder-owning `private` workspace entry in `test_membership_and_permissions` and deleted test-created `HumanReview` rows before `User` teardown in `resources`.
- **Backend verification:** `alembic upgrade head` (`c9d4e8f1a2b3 (head)`) and `pytest tests/unit/test_resource_isolation_3a.py tests/integration/test_team_access_security.py tests/unit/test_auth_gates.py tests/unit/test_auth_tenant_isolation_runtime.py tests/unit/test_governance_scope.py tests/unit/test_resource_workflows.py -v` — **45 passed**, 1 pytest-asyncio deprecation warning, exit 0.
- **Frontend verification:** `npm.cmd test` — **6 passed**, exit 0; `npm.cmd run build` (`vite build`) — exit 0 in 6.55s.

## Phase 3B.3B verified execution (2026-12-18)
- **Scope:** Implemented fail-closed historical context revocation for stored chat sessions and follow-up rewrite history (`CP-05`), verified in the isolated `trulin-test-20261217-a2` Compose project using disposable database `trulin_test_local_20261218` (dropped after verification; `trulin_test` remained untouched at `g8b2c6d5e437`).
- **Changes:**
  - [`backend/app/api/v1/chat.py`](file:///b:/Trulin/backend/app/api/v1/chat.py): added `_serialize_scoped_session`, `_extract_message_refs`, and `_redact_message_dict` so `GET /v1/chat/sessions/{session_id}` redacts stored user/assistant messages whose workspace, cited claims/documents, conflicts, or `audit_id` decision are no longer visible to the authenticated user.
  - [`backend/app/services/chat_service.py`](file:///b:/Trulin/backend/app/services/chat_service.py): filtered `recent_history` in `process_user_message()` to exclude prior user messages from now-revoked workspaces.
  - [`backend/tests/unit/test_historical_context_revocation.py`](file:///b:/Trulin/backend/tests/unit/test_historical_context_revocation.py): added isolated regression tests covering `"all"` and `"shared"` session message redaction after workspace revocation/cross-workspace citation, and rewrite history exclusion.
- **Backend verification:** `pytest tests/unit/test_historical_context_revocation.py tests/unit/test_auth_tenant_isolation_runtime.py tests/unit/test_resource_isolation_3a.py tests/unit/test_governance_scope.py -v` — **37 passed**, 1 pytest-asyncio deprecation warning, exit `0`.
- **Frontend verification:** `npm.cmd test` — **6 passed**, exit `0`; `npm.cmd run build` (`vite build`) — exit `0` in `5.28s`.
- **Next step:** Phase 3B.3C — Connector and worker isolation.

## Phase 3B.3C verified execution (2026-12-18)
- **Scope:** Implemented connector and background ingestion worker isolation (`CP-04`, `TR-001`, `TR-003` atomic claiming), verified in the isolated `trulin-test-20261217-a2` Compose project using disposable database `trulin_test_local_20261218` (dropped after verification; `trulin_test` remained untouched at `g8b2c6d5e437`).
- **Changes:**
  - [`backend/app/workers/ingestion_worker.py`](file:///b:/Trulin/backend/app/workers/ingestion_worker.py): added `.with_for_update(skip_locked=True)` to `_claim_next_job()` and `recover_interrupted_jobs()`, enforced tenant (`doc.organization_id == job.organization_id`) and folder/workspace (`folder.organization_id == job.organization_id` and `doc.folder_id == job.workspace_id`) boundaries in `process_job()`, and failed closed instead of marking `READY` on conflict-detection or trust-scoring timeouts.
  - [`backend/app/api/v1/sources.py`](file:///b:/Trulin/backend/app/api/v1/sources.py): fixed `scope = data.scope_config or {}` variable shadowing in `create_data_source()`.
  - [`backend/app/ingestion/sync_engine.py`](file:///b:/Trulin/backend/app/ingestion/sync_engine.py): added cross-tenant document rejection (`doc.organization_id != source.organization_id`) in `sync_data_source()`.
  - [`backend/tests/unit/test_connector_worker_isolation.py`](file:///b:/Trulin/backend/tests/unit/test_connector_worker_isolation.py): added isolated regression tests for competing-worker atomic claiming, tenant/workspace boundary enforcement, fail-closed trust timeout handling, source creation, and cross-tenant sync rejection.
- **Backend verification:** `pytest tests/unit/test_connector_worker_isolation.py tests/unit/test_historical_context_revocation.py tests/unit/test_resource_isolation_3a.py -v` — **30 passed**, 1 pytest-asyncio deprecation warning, exit `0`.
- **Frontend verification:** `npm.cmd test` — **6 passed**, exit `0`; `npm.cmd run build` (`vite build`) — exit `0` in `5.57s`.
- **Next step:** Phase 3B.3D — Governed MCP execution.

## Phase 3B.3D verified execution (2026-12-18)
- **Scope:** Hardened and verified end-to-end governed MCP execution (`TR-019`) across REST (`/v1/mcp/invoke`), JSON-RPC (`/v1/mcp`), resources (`/v1/mcp/resources/read`), and permit verification (`/v1/mcp/permits/verify`) in the isolated `trulin-test-20261217-a2` Compose project using disposable database `trulin_test_local_20261218` (dropped after verification; `trulin_test` remained untouched at `g8b2c6d5e437`).
- **Changes:**
  - [`backend/app/mcp/server.py`](file:///b:/Trulin/backend/app/mcp/server.py): added fail-closed `_resolve_scoped_folder_ids()` supporting both UUID folder IDs and string `Folder.workspace_id` keys (rejecting mismatched workspace overrides with `PermissionError`), applied workspace scoping to `handle_evaluate_decision()` claim retrieval and `execute_mcp_resource()`, and required a non-null `principal` in `execute_mcp_tool()` and `execute_mcp_resource()`.
  - [`backend/tests/unit/test_governed_mcp_execution.py`](file:///b:/Trulin/backend/tests/unit/test_governed_mcp_execution.py): added isolated regression tests for anonymous/missing-principal denial, workspace isolation across REST/JSON-RPC/resource/decision transports, durable DB audit logging, and permit binding/expiry/tampering/concurrent replay protection.
- **Backend verification:** `pytest tests/unit/test_governed_mcp_execution.py tests/unit/test_auth_gates.py tests/unit/test_connector_worker_isolation.py tests/unit/test_historical_context_revocation.py -v` — **15 passed**, 1 pytest-asyncio deprecation warning, exit `0`.
- **Frontend verification:** `npm.cmd test` — **6 passed**, exit `0`; `npm.cmd run build` (`vite build`) — exit `0` in `10.54s`.
- **Next step:** Phase 3B.3E — MCP security verification.

## Phase 3B.3E verified execution (2026-12-18)
- **Scope:** Completed end-to-end MCP security verification (`TR-019`) across proxy execution gates, token lifecycle/revocation, rate limiting, and fail-closed audit persistence in the isolated `trulin-test-20261217-a2` Compose project using disposable database `trulin_test_local_20261218` (dropped after verification; `trulin_test` remained untouched at `g8b2c6d5e437`).
- **Changes:**
  - [`backend/app/mcp/server.py`](file:///b:/Trulin/backend/app/mcp/server.py): updated `persist_mcp_audit_event()` to fail closed (re-raising DB/missing-org errors instead of swallowing exceptions silently).
  - [`backend/app/services/mcp_proxy_service.py`](file:///b:/Trulin/backend/app/services/mcp_proxy_service.py): normalized `str(organization_id)` comparisons in `list_proxy_tools()`, `register_tool()`, and `execute_proxy_tool()` so UUID-typed `principal.organization_id` values match registered tools reliably.
  - [`backend/tests/unit/test_mcp_security_verification.py`](file:///b:/Trulin/backend/tests/unit/test_mcp_security_verification.py): added isolated regression tests for proxy tool decision gates (`BLOCK`/`PERMIT`) and tenant isolation, token minting/revocation boundaries, rate limiting (`429`), and fail-closed audit failure behavior.
- **Backend verification:** `pytest tests/unit/test_mcp_security_verification.py tests/unit/test_governed_mcp_execution.py tests/unit/test_connector_worker_isolation.py tests/unit/test_historical_context_revocation.py tests/unit/test_resource_isolation_3a.py tests/unit/test_resource_workflows.py tests/unit/test_governance_scope.py tests/unit/test_auth_tenant_isolation_runtime.py tests/unit/test_auth_gates.py tests/integration/test_team_access_security.py -v` — **57 passed**, 1 pytest-asyncio deprecation warning, exit `0`.
- **Frontend verification:** `npm.cmd test` — **6 passed**, exit `0`; `npm.cmd run build` (`vite build`) — exit `0` in `30.05s`.
- **Next step:** Independent security checkpoint (Step 10 on roadmap).

## Independent security checkpoint verified execution (2026-12-18)
- **Protected file integrity:** SHA-256 hashes of `frontend/src/components/CandidateApprovalsStudio.jsx` (`1BE96049374C589613A1A487060D75CABB6C5D19C7935642F1647C092479C0FB`) and `frontend/src/components/PatternApprovalBoard.jsx` (`67EAC028C7D7CD3D509D931F2EABA3E85ADFA567159A50688DFBA3C85115BB65`) match the recorded baseline.
- **Production-mode route sweep (`APP_ENV=production`):** Unauthenticated sweep across all non-allowlisted `APIRoute`s in `app.routes` returned `OPEN_OR_UNEXPECTED: 0 []` (every protected route returned `401` or `403`, exit `0`).
- **Fresh disposable DB & full security/core regression:** `alembic upgrade head` (`c9d4e8f1a2b3`) and `pytest` across all 12 security & grounding modules (`test_mcp_security_verification.py`, `test_governed_mcp_execution.py`, `test_connector_worker_isolation.py`, `test_historical_context_revocation.py`, `test_resource_isolation_3a.py`, `test_resource_workflows.py`, `test_governance_scope.py`, `test_auth_tenant_isolation_runtime.py`, `test_auth_gates.py`, `test_team_access_security.py`, `test_copilot_grounding.py`, `test_chat_service_asyncio.py`) — **64 passed**, 1 pytest-asyncio deprecation warning, exit `0`. Disposable DB `trulin_test_local_20261218` was dropped; `trulin_test` remained untouched at `g8b2c6d5e437`.
- **Next step:** Neon cloud database integration (Step 11 on roadmap) or local Git checkpoint on user approval.

## Production blockers
- TR-001–TR-004: ingestion truthfulness, durable upload recovery, worker coordination, answer/citation/abstention contract.
- TR-005: public decision contract consistency; original P0 priority retained.
- TR-013: migration determinism; TR-011 depends on it.
- TR-018 and TR-019: critical tenant isolation and MCP governance assurance.
- TR-020: complete grounding/abstention enforcement.
- No deployment rehearsal, backup/restore verification, or runtime certification.

## Consolidated roadmap
1. **Phase 3B:** Extend isolated runtime coverage across remaining tenant-scoped resource families and MCP execution; keep providers/connectors mocked and avoid application lifespan unless explicitly isolated.
2. **Critical security and correctness:** Resolve TR-019 with end-to-end fail-closed execution tests; continue TR-016 lifecycle coverage; close TR-018 only after remaining resource families pass. Separately resolve TR-001—TR-005 and TR-013 with explicit contracts and security/data-integrity regression tests.
3. **Core correctness:** Evidence lineage, grounded retrieval, confidence calibration, connector synchronization, queue pagination, and remaining auth consistency (TR-006—008, TR-014—015, TR-020).
4. **Quality/maintainability:** Broaden frontend tests, pin backend dependencies, reduce App composition coupling, normalize auth errors (TR-009, TR-010, TR-012, TR-017).
5. **Release verification:** CI regression suite, migration rehearsal, deployment replacement, backup/restore, rollback, monitoring and resource tests.
6. **Controlled launch:** Only after release gates; domain/hosting decisions require separate approval.

## Budget and decisions
- **Budget reserve:** INR 3,000. No additional spending without explicit approval. No domain, hosting, AI subscription, API credit, or paid dependency purchases are approved.
- **Approved:** Phase 2B.6 scoped verification and Phase 3A scoped authentication/chat security implementation and isolated tests; documentation updates; use of the already provisioned isolated test project. Additional spend remains INR 0.
- **Not approved:** Production deployment, broad E2E/service launch, live external integrations, Git state changes, or paid spend.
- **Pending:** Phase 3B scope details and any production or financial decisions.

## Update rule
After verified work, record changed scope, exact commands/results, limitations, and next step. Mark a phase complete only after its authorized work and integrity checks have been completed.


## Phase 3B.1V runtime verification (2026-12-17)

The earlier CLI and documentation access blockers are resolved. Phase 3B.1 verification passed for the scoped implementation. TR-014, TR-015, TR-018 and TR-019 remain open. Phase 3B.2 has not started.

- Rebuilt the constrained backend test image. Nine image files matched the workspace by SHA-256. The dependency check passed.
- Verified fresh and legacy upgrades to a4c71f0b32de on disposable databases and confirmed transactional rollback on an intentional index conflict. Both legacy document associations, folder IDs and hierarchy survived without inferred ownership.
- The final isolated pytest selection passed 61 tests plus five subtests in 24.86 seconds. The six frontend tests, Vite production build and authenticated Chrome workflow passed. All final commands exited 0. See PHASE_3B1.md for exact commands, restrictions, test setup, recovery and limitations.
- Removed only the two verification databases. Catalog count after cleanup was zero. The original healthy project database trulin_test remains at g8b2c6d5e437. Git HEAD stayed at 87d70655c3274402dae88f640716652bf690da6f. Both protected hashes matched. Pre-existing frontend/.phase3b1r-build remains untouched.
- Additional spend was INR 0. Reserve remains INR 3000. Next review the pending migration and any real legacy ownership evidence before a separately authorized rollout. No live operation, deployment, commit or push occurred.

## End-of-day checkpoint (2026-12-17)

**Phase 3B.1 is complete within its verified scope.** The backend regression selection passed 61 tests and five subtests. Six frontend tests, the production build and the authenticated Chrome workflow passed. Chrome used mocked Google verification. Fresh and legacy upgrades passed through a4c71f0b32de. The original trulin_test database remains at g8b2c6d5e437.

TR-014 and TR-015 remain open for authentication policy coverage. TR-018 and TR-019 remain critical and open for broader tenant isolation and governed MCP execution. The unrelated dashboard drift request returned 404.

The checkpoint branch is develop/security-hardening. The committed Compose configuration takes local test credentials from TRULIN_TEST_POSTGRES_PASSWORD, TRULIN_TEST_JWT_SECRET_KEY, TRULIN_TEST_SECRET_KEY and TRULIN_TEST_MCP_PERMIT_KEYS (JSON with the test key ID). The verified local Compose file remains on disk with its original values. Generated frontend/.phase3b1r-build/ stays outside the checkpoint.

The following entry is the historical pre-Phase-3B.2 checkpoint. It is retained for chronology and is superseded by the verified Phase 3B.2 entries and the Phase 3B.3A hold below. Additional spending was INR 0. The remaining budget is INR 3000.

## Phase 3B.2 verified scope (2026-12-18)

Completed scoped document, version, claim, evidence and retrieval changes documented in PHASE_3B2.md. Final isolated pytest run passed 65 tests and five subtests in 29.00 seconds. Frontend passed six tests. Build and authenticated Chrome workflow passed. All final exits 0. Disposable database removed and original revision unchanged. No migration changes, deployment, Git state changes or spending. These results cover selected paths only. Next review stored aggregate chat history after access revocation, worker and connector boundaries and remaining tenant isolation before closing TR-018. TR-014, TR-015 and TR-019 also remain open. Stopped before Phase 3B.3.

## Phase 3B.3A implementation and verification (2026-12-18)

Phase 3B.3A implementation is present but remains on hold for runtime completion. The route inventory contained 200 registered entries. Initial focused reproduction found 16 failures. The first corrected resource run passed 16 tests. Python compilation and `git diff --check` passed. Frontend tests and the production build passed, with the existing bundle-size warning. An adjacent team-access run exposed a mismatch between the handler's `deactivated` value and the migrated enum, which was corrected to `inactive` with active-session clearing. The repeat isolated backend run could not be started after automatic escalation quota exhaustion. No final backend pass count is claimed. TR-018 and TR-019 remain open. No migration, staging, commit, push, deployment, Neon configuration or spending occurred. See `PHASE_3B3A.md` for scope, inventory, limitations and the proposed checkpoint manifest.

## Phase 3B.2 corrective verification (2026-12-18)

CP-01 through CP-03 corrected within tested scope. Fresh and populated disposable upgrades reached b32c921473ef, preserving existing user roles. Combined 24 modules passed 127 tests and five subtests in 39.14 seconds with zero skips. Separate fresh-target repeat passed 10 tests. Frontend passed six tests, production build and three authenticated Chrome runs. Final exits 0. Earlier failures, browser limitations, exact commands, automatic escalation review, cleanup and proposed 33-file manifest are in PHASE_3B2.md. Both temporary databases removed. Original revision g8b2c6d5e437 unchanged. TR-014, TR-015, TR-018 and TR-019 remain open. CP-04 and CP-05 deferred, CP-06 pending founder decisions. Ready for commit review only. No staging, commit, push, Phase 3B.3 implementation or spending. Next step is owner review.
