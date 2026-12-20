# Consolidated Audit Findings

## Status semantics
**Confirmed static defect** means the inspected code demonstrates the behavior, not a runtime incident. **Assurance gap** means required security/correctness evidence is missing; it is not a demonstrated exploit. **Unverified** means runtime or complete path behavior was not tested. No remediation below is recorded as completed.

Phase 1A was a read-only static audit (2026-12-16); no runtime failures were reproduced. Phase 1B was also static. Findings TR-001–TR-013 below are transcribed from the supplied original report. TR-014–TR-020 retain the follow-up descriptions; those records did not include precise source line numbers or complete call-graph evidence. Do not invent line references.

## Findings TR-001–TR-020

### TR-001 — Ingestion completion can overstate processing success
- **Severity:** High. **Type:** Confirmed static defect.
- **Evidence:** Ingestion worker can mark a job `READY` after trust or conflict processing times out; original audit identifies worker and ingestion-job state handling.
- **Impact/root cause:** Persisted status may claim readiness when required downstream governance work did not complete.
- **Remediation:** Define required stages and terminal/degraded states; only report READY after required stages succeed; persist stage errors and retry state.
- **Dependencies:** Stable job-state contract; coordinates with TR-003 and TR-002.
- **Acceptance/tests:** Timeout/failure at each stage never produces false READY; successful path remains READY; retry/reprocess yields consistent records.
- **Resolution:** Open; no runtime reproduction.

### TR-002 — Uploaded file durability depends on local filesystem availability
- **Severity:** High. **Type:** Confirmed architectural limitation.
- **Evidence:** Upload source recovery uses local filesystem storage in the inspected upload/worker/deployment paths; original backlog scopes documents API, worker, Compose and deployment configuration.
- **Impact/root cause:** Container replacement, host loss, or non-shared storage can make source bytes unavailable for recovery/reprocessing.
- **Remediation:** Define durable storage contract and deployment persistence; preserve stable object identity and verify restore/retrieval.
- **Dependencies:** Storage contract; precedes evidence/version recovery work (TR-004).
- **Acceptance/tests:** Uploaded bytes survive process/container replacement and documented restore drill; hashes and references remain valid.
- **Resolution:** Open; deployment/runtime durability not verified.

### TR-003 — Job recovery needs explicit multi-instance coordination
- **Severity:** High. **Type:** Assurance gap with identified coordination limitation.
- **Evidence:** Jobs persist in DB, but original audit requires explicit multi-instance ownership/recovery; worker scheduling and acquisition need concurrency verification.
- **Impact/root cause:** Concurrent workers or interrupted execution may duplicate, strand, or inconsistently complete jobs.
- **Remediation:** Use atomic DB job acquisition/leases, idempotent stage writes, bounded retries, stale-lease recovery, and explicit shutdown behavior.
- **Dependencies:** TR-001 state contract.
- **Acceptance/tests:** Competing workers acquire each job safely; crash/restart recovers; duplicate delivery has one consistent result.
- **Resolution:** Open; DB concurrency behavior was not verified.

### TR-004 — Citation verification failure does not universally produce abstention
- **Severity:** High. **Type:** Confirmed static defect.
- **Evidence:** Original audit found citation-verification failure may result in a partial answer rather than universal abstention; chat service, answer verifier, synthesizer, and schemas are identified in remediation scope.
- **Impact/root cause:** A response can include unsupported factual material after citation verification fails; response policy is inconsistent.
- **Remediation:** Define policy for unsupported assertions; verify each factual assertion against stable evidence and either safely retain independently verified statements or abstain according to an explicit contract.
- **Dependencies:** Product response contract; TR-007 and TR-020.
- **Acceptance/tests:** Invalid/fabricated citations, unsupported claims, conflict, and partial evidence produce only contract-compliant output; citations trace to source version/evidence.
- **Resolution:** Open; no runtime behavior tested.

### TR-005 — Decision vocabulary differs from intended product contract
- **Severity:** High. **Original priority:** P0-05 (preserved). **Type:** Confirmed static contract inconsistency.
- **Evidence:** Original report found observed decision terminology differs from intended public contract. Internal REVIEW values coexist with intended `REQUIRE_REVIEW` naming; API schemas, chat and frontend are in scope.
- **Impact/root cause:** Clients may interpret review-required outcomes inconsistently, causing unsafe or misleading behavior.
- **Remediation:** Approve one canonical public contract and compatibility mapping; serialize and display consistently without silently elevating/reducing decisions.
- **Dependencies:** Product decision; answer contract/TR-004. Do not lower original P0 priority without explicit approval.
- **Acceptance/tests:** Contract tests cover ALLOW, REQUIRE_REVIEW, BLOCK, CLARIFY and legacy mapping across persistence/API/UI/MCP.
- **Resolution:** Open.

### TR-006 — Synchronization locks are process-local
- **Severity:** Medium. **Type:** Confirmed static limitation.
- **Evidence:** Original report identifies `_SYNC_LOCKS` in process memory for connector synchronization.
- **Impact/root cause:** Multiple application instances do not share those locks; duplicate concurrent sync is possible.
- **Remediation:** Use database/distributed coordination or a single durable scheduler with leases; retain idempotency.
- **Dependencies:** Worker coordination TR-003.
- **Acceptance/tests:** Concurrent sync across independent processes does not duplicate or lose source changes; lease expiry/recovery works.
- **Resolution:** Open.

### TR-007 — Chat confidence uses minimum values
- **Severity:** Medium. **Type:** Confirmed static defect.
- **Evidence:** Original report identifies hardcoded minimum values in chat confidence calculations; remediation depends on TR-004.
- **Impact/root cause:** Confidence may be artificially elevated or fail to reflect actual evidence quality, misleading users and downstream decisions.
- **Remediation:** Derive confidence from explainable verified inputs; calibrate against labeled fixtures; do not use arbitrary floors as evidence.
- **Dependencies:** TR-004 response/evidence contract.
- **Acceptance/tests:** Fixed evaluation cases show confidence tracks supported/unsupported, stale, conflicting and insufficient evidence; calculations are reproducible.
- **Resolution:** Open; calibration/runtime performance unverified.

### TR-008 — Review queue loading has fixed collection limits
- **Severity:** Medium. **Type:** Confirmed static limitation.
- **Evidence:** Original report identifies fixed collection limits for approval queue retrieval.
- **Impact/root cause:** Larger queues may be incomplete or difficult to navigate, risking overlooked reviews and misleading counts.
- **Remediation:** Add consistent pagination, sorting, filtering, and total/count semantics with tenant scope.
- **Dependencies:** Pagination contract; tenant isolation TR-018.
- **Acceptance/tests:** Multi-page queues return every authorized item exactly once; counts and filters remain correct under updates.
- **Resolution:** Open.

### TR-009 — Frontend test command has narrow coverage
- **Severity:** Medium. **Type:** Confirmed quality gap.
- **Evidence:** `frontend/package.json` test command runs Node tests for `src/utils/claimDisplay.test.js`; original report notes narrow scope.
- **Impact/root cause:** Critical UI workflows and component state transitions are not covered by that command.
- **Remediation:** Add focused tests for critical auth, workspace, approval, connector, evidence and decision workflows.
- **Dependencies:** Stable contracts, including TR-005.
- **Acceptance/tests:** CI executes meaningful workflow assertions; tests cover errors/loading/empty states and auth boundaries.
- **Resolution:** Open; no tests executed in audit.

### TR-010 — Backend dependencies lack reproducible version constraints
- **Severity:** Medium. **Type:** Confirmed reproducibility gap.
- **Evidence:** Original report identifies insufficient version constraints in backend dependency manifest.
- **Impact/root cause:** Clean installations may resolve different dependency versions and behavior.
- **Remediation:** Establish tested, reproducible constraints/lock strategy and update CI to use it.
- **Dependencies:** Verified Python/runtime baseline.
- **Acceptance/tests:** Clean isolated install resolves expected versions and CI passes without unreviewed dependency drift.
- **Resolution:** Partially mitigated for SQLAlchemy/Alembic compatibility: requirements now constrain SQLAlchemy to `>=2.0,<2.1` and Alembic to `>=1.19,<1.20`; test constraints pin 2.0.52/1.19.1 and are consumed by `Dockerfile.test`. Python 3.11 test image reported pip check clean and these imports succeeded. This does not lock the complete dependency graph or establish production reproducibility; retain open pending full lock strategy and CI verification.

### TR-011 — Development migration fallback can conceal schema inconsistencies
- **Severity:** Medium. **Type:** Confirmed static risk.
- **Evidence:** Original report identifies development migration fallback behavior that can mask schema mismatch; startup/migration utilities are in remediation scope.
- **Impact/root cause:** Developer schema may diverge from deterministic Alembic history, hiding upgrade failures until deployment.
- **Remediation:** Make migration errors visible; use explicit migration procedures; remove/limit implicit fallback that masks inconsistency.
- **Dependencies:** TR-013 migration determinism.
- **Acceptance/tests:** Fresh and upgraded disposable databases converge to expected schema; failures are explicit and recoverable.
- **Resolution:** Open; migrations not executed.

### TR-012 — Frontend application composition is excessively centralized
- **Severity:** Medium. **Type:** Confirmed maintainability concern.
- **Evidence:** Original report records central frontend component at 6,627 lines; scope includes `App.jsx`, hooks and components.
- **Impact/root cause:** High coupling makes workflows harder to test and changes more regression-prone.
- **Remediation:** Extract bounded feature components/hooks incrementally, preserving observable behavior.
- **Dependencies:** TR-009 tests and stable API contracts.
- **Acceptance/tests:** Feature extraction has focused regression tests and no unrelated UI behavior changes.
- **Resolution:** Open.

### TR-013 — Historical migration depends partly on current ORM metadata
- **Severity:** Medium. **Original backlog priority:** P0-07 (preserved). **Type:** Confirmed static migration-design concern.
- **Evidence:** Original report states migration implementation partly depends on current ORM metadata; Alembic migrations and ORM are scoped.
- **Impact/root cause:** Historical migration results may vary with current models rather than being a deterministic record of schema transitions.
- **Remediation:** Make historical revisions explicit and independent of mutable current metadata; verify clean and upgrade paths.
- **Dependencies:** Database inventory; TR-011.
- **Acceptance/tests:** Fresh and historical upgrade paths yield equivalent expected schemas; migration checks pass on disposable databases.
- **Resolution:** Open; migrations not executed.

### TR-014 — Development identity fallbacks in permission dependency
- **Severity:** High. **Type:** Confirmed static behavior; deployment exposure is conditional.
- **Evidence:** `backend/app/api/deps.py`, `require_permission`, contains development-mode role query and fallback-user resolution after token handling.
- **Impact/root cause:** If an untrusted reachable deployment is classified as development, actions can resolve to an identity not proven to belong to the caller.
- **Remediation:** Make deployed environment classification fail closed; require authenticated caller identity on protected routes; confine demo identity behavior to explicit isolated contexts.
- **Dependencies:** Route policy matrix TR-015.
- **Acceptance/tests:** Anonymous/invalid/forged-role attempts fail on every protected route under production and misconfiguration scenarios.
- **Resolution:** Open; no exploit demonstrated.

### TR-015 — Authentication dependency variants create inconsistent endpoint policy
- **Severity:** High. **Type:** Confirmed static inconsistency; impact is an assurance gap until routes are fully mapped.
- **Evidence:** `backend/app/api/deps.py` has `require_permission` and `require_authenticated_permission`; inspected routers use differing dependency patterns, including optional identity helpers.
- **Impact/root cause:** Route-level policy variation may leave protected operations weaker than intended.
- **Remediation:** Build and enforce endpoint auth/RBAC matrix; standardize protected route dependencies and tenant checks.
- **Dependencies:** TR-014, TR-018.
- **Acceptance/tests:** Anonymous, invalid-token, role, cross-organization and wrong-workspace tests cover each protected route.
- **Resolution:** Open; complete endpoint matrix not inspected.

### TR-016 — JWT session check does not require a session claim
- **Severity:** Medium. **Type:** Confirmed static and runtime defect.
- **Evidence:** `backend/app/api/deps.py`, `get_current_user` (session comparison around lines 94–95), rejects only when token and user session IDs are both present and differ. Runtime test `backend/tests/unit/test_auth_tenant_isolation_runtime.py::test_auth_me_rejects_unbound_revoked_and_malformed_tokens_without_crypto_details` returned HTTP 200 for a token without `session_id` while the user had an active session, and HTTP 200 for a token carrying an old session ID after `active_session_id` was cleared.
- **Impact/root cause:** A token missing `session_id` is not rejected by this check even if the user has an active session ID.
- **Remediation:** Define mandatory session-claim and revocation lifecycle; enforce missing, stale, and superseded claims.
- **Dependencies:** Token issuance/refresh lifecycle.
- **Acceptance/tests:** Missing/stale/superseded/revoked session tests fail closed; intended multi-device policy is documented.
- **Resolution:** Open; runtime defect reproduced in isolated PostgreSQL test environment. A correctly bound token returned 200, confirming the positive case.

### TR-017 — JWT decode errors are exposed in authentication responses
- **Severity:** Low. **Type:** Confirmed static and runtime defect.
- **Evidence:** `backend/app/api/deps.py`, `get_current_user` (exception handling around line 73), includes `str(e)` in invalid/expired token 401 detail. Runtime coverage observed HTTP 401 for expired and invalid-signature tokens, with response details containing “expired” and “signature” respectively.
- **Impact/root cause:** Exposes parser/library detail and creates unstable client-facing errors.
- **Remediation:** Return stable generic error; keep necessary diagnostics in protected logs.
- **Dependencies:** Logging policy.
- **Acceptance/tests:** Malformed/expired/bad-signature responses are uniform and do not contain exception detail.
- **Resolution:** Open; error disclosure reproduced in isolated runtime test.

### TR-018 — Tenant isolation not demonstrated across resource paths
- **Severity:** Critical. **Type:** Confirmed runtime defect in chat session API; broader resource isolation remains an assurance gap.
- **Evidence:** `backend/app/api/v1/chat.py`, `list_chat_sessions`, `create_chat_session`, `get_chat_session`, `update_chat_session`, and `delete_chat_session` (around lines 35–109) have no authentication dependency and accept caller-supplied organization/user/workspace identifiers or look up records by session ID. `backend/app/db/repositories/chat_repository.py` resolves session operations by ID. Runtime regression `backend/tests/unit/test_auth_tenant_isolation_runtime.py::test_chat_session_reads_and_writes_are_authenticated_and_tenant_scoped` used two synthetic organizations and observed HTTP 200 for all seven probes: unauthenticated list, unauthenticated read, Tenant A read/update/delete of Tenant B's session, Tenant B positive own-session read, and unauthenticated create. The positive read worked, but so did every unauthorized operation.
- **Additional static evidence:** `backend/app/api/v1/documents.py`, `get_document` and `list_documents`, and `backend/app/api/v1/claims.py`, `get_claim` and `list_claims`, have no authentication dependency in their signatures; document/claim object and list tenant isolation was not exercised at runtime in this phase. `backend/app/api/v1/folders.py` derives organization from authenticated user in non-development mode and rejects an anonymous request, but object-level operations were not runtime tested. The `users.py` and retrieval scoped checks previously noted are not evidence that all resources are protected.
- **Impact/root cause:** Chat content can be read or modified and sessions created without identity; the identifier-only lookup permits cross-tenant object access. Other unauthenticated or caller-scoped API paths may expose tenant data; those paths require independent verification.
- **Remediation:** Deny anonymous access by default; derive organization/user scope from authenticated membership; scope every repository read/write and nested resource operation; apply workspace/folder membership checks; verify DB constraints where applicable.
- **Dependencies:** TR-015 route inventory; resource/repository mapping; coordinate with TR-016 and TR-019.
- **Acceptance/tests:** The new chat regression suite must pass after remediation with anonymous requests denied, Tenant A cross-tenant read/update/delete denied, Tenant B own-session access retained, and no 500 responses. Add synthetic cross-tenant positive/negative tests for documents/versions, claims/evidence, retrieval, connectors, approvals, conflicts, trust, HITL, agents/MCP and audit events.
- **Resolution:** Open; chat IDOR and missing-auth behavior confirmed in isolated runtime. Broader route families and MCP execution remain unverified; production blocker.

### TR-019 — MCP execution security contract not verified end to end
- **Severity:** Critical. **Type:** Critical security assurance gap; no bypass demonstrated.
- **Evidence:** MCP API/services/models and permit/replay tests exist, but Phase 1B did not prove every tool/transport enforces identity, scope, permit expiry/signature/replay, decision gates, approval, execution and durable audit.
- **Impact/root cause:** A missing check in any execution route could allow unauthorized or unaudited actions.
- **Remediation:** Route every tool through one fail-closed execution boundary; bind permits to caller/scope/tool/arguments/expiry; consume replay IDs atomically and persist outcomes.
- **Dependencies:** TR-018 tenant scope; decision/approval contract (TR-005).
- **Acceptance/tests:** Anonymous, unauthorized tool/workspace, invalid/expired/tampered permit, concurrent replay, pending/rejected approval, denied decision and audit failure tests across transports.
- **Resolution:** Open; assurance required before production.

### TR-020 — Grounding, citation validation and abstention not verified end to end
- **Severity:** High. **Type:** Assurance gap; retrieval abstention metadata is statically present.
- **Evidence:** `backend/app/retrieval/engine.py` filters/ranks claims and emits `abstained`; Phase 1B did not trace every answer synthesis and citation-validation path.
- **Impact/root cause:** Retrieval filtering alone does not prove generated output contains only supported assertions.
- **Remediation:** Trace and enforce answer claim verification at response boundary; define evidence sufficiency and abstention contract; treat source text as untrusted.
- **Dependencies:** TR-004 response behavior; TR-005 decision/response vocabulary.
- **Acceptance/tests:** No evidence, partial evidence, fabricated citations, contradiction, stale evidence, unsupported claims and prompt injection produce contract-compliant verified output or abstention.
- **Resolution:** Open; runtime behavior unverified.

## Phase 2B.6 runtime authorization matrix (2026-12-17)

This is a targeted route inventory, not a certification of every operation. “Not runtime tested” is deliberate; no result is inferred from route presence. Cross-tenant authorization is checked independently from mere authentication.

| Method / route | Auth / permission evidence | Tenant / object scope evidence | Coverage and runtime result |
|---|---|---|---|
| GET `/v1/auth/me` | `get_current_user` | Resolves user from JWT subject; session binding check is defective (TR-016) | Runtime: valid session 200; missing/revoked session also 200; expired/bad-signature 401 but token error detail leaked (TR-017). |
| GET/POST `/v1/chat/sessions` | No auth dependency | Organization/user/workspace supplied by caller | Runtime regression: anonymous list/create both 200; defect confirmed (TR-018). |
| GET/PATCH/DELETE `/v1/chat/sessions/{session_id}` | No auth dependency | Service/repository lookup by session ID; no caller ownership check in route | Runtime regression: anonymous read and Tenant A read/update/delete on Tenant B session all 200 (TR-018). Tenant B own read 200. |
| POST `/v1/chat/sessions/{session_id}/messages[/stream]` | No auth dependency | Request includes organization/user/workspace; session ownership not checked in route | Static route review only; execution not tested to avoid invoking LLM/retrieval path. |
| GET `/v1/documents/{document_id}`; GET `/v1/documents` | No auth dependency on inspected handlers | Object route loads by ID; list uses caller-supplied organization ID | Static concern; cross-tenant data fixture and runtime request not exercised. |
| GET `/v1/claims/{claim_id}`; GET `/v1/claims` | No auth dependency on inspected handlers | Object lookup by claim ID; list uses caller-supplied organization ID | Static concern; runtime request not exercised. |
| GET/POST/PATCH/DELETE `/v1/folders...` | Optional user plus `_resolve_organization_id`; anonymous request is rejected outside dev, authenticated scope derives from user's organization | Service methods receive resolved organization ID | Static route review only; no runtime folder/object test in this phase. |
| GET/POST/PATCH/DELETE `/v1/sources...` | Mixed: selected write/read operations use `require_permission`; several list/get/delete/sync-all paths have no dependency | Organization scoping varies by handler and caller-provided ID | Static selected-route review only; no connector execution or runtime tenant test. |
| GET/POST/PATCH/DELETE `/v1/users...` | Most inspected routes use `get_current_user` or `require_authenticated_permission` | `_resolve_authorized_org` exists; full mutation mapping not completed | Existing auth tests cover selected strict routes; cross-tenant user management not tested here. |
| GET/POST review queue/action and HITL escalation routes | Review routes inspected without auth dependencies; HITL resolve uses `get_current_user`, list/summary signatures do not | Full organization/object ownership mapping not completed | Static inspection only; no approval mutation executed. |
| MCP tool/permit routes | Existing targeted `test_mcp_routes_require_auth_in_production` | End-to-end principal/workspace/permit/approval ownership remains TR-019 | Runtime auth gate test passed; it does not verify governed tool execution or cross-tenant access. |

Phase 2B.6 test evidence: `tests/unit/test_auth_gates.py` collected 6 and passed 6 (exit 0). `tests/unit/test_auth_tenant_isolation_runtime.py` collected 2 and failed 2 (exit 1) on expected security assertions after synthetic data setup and HTTP execution; neither failure was a 500 or fixture/setup failure. The suite intentionally remains red until the application defects are fixed. No app lifespan, worker, scheduler, live connector, or live AI provider was started.

## Phase 3A remediation update (2026-12-17)

**Static code changes plus isolated runtime regression verification; this is not a production certification.** The tested paths below are limited to interactive authentication and chat sessions. TR-018 remains open overall because other resource families and MCP execution have not been tested for tenant isolation.

### TR-016 — JWT session binding
- **Phase status:** Partially remediated for interactive user access/refresh tokens; targeted runtime coverage passed. Access tokens require an active matching `session_id`; refresh tokens require the matching persisted active session. Login rotates the session, refresh retains its binding, and logout clears the active session. SSO token issuance is also session-bound by code inspection.
- **Evidence:** `backend/app/api/deps.py::get_current_user`; `backend/app/core/security.py::create_refresh_token`; `backend/app/api/v1/auth.py` login/refresh/logout; `backend/app/services/sso_service.py`. `tests/unit/test_auth_tenant_isolation_runtime.py` exercises missing, mismatched, cleared, expired, invalid-signature, refresh, logout, and session rotation cases.
- **Compatibility:** Previously issued interactive user tokens without a `session_id` are rejected and require reauthentication. Service/API/MCP credential contracts were not globally changed or certified.
- **Acceptance remaining:** Add lifecycle tests for password changes and all SSO/session revocation paths; verify service-token boundaries independently. Finding remains open until those contracts are reviewed.

### TR-017 — Authentication error sanitization
- **Phase status:** Remediated in the covered bearer-token authentication and refresh handlers; targeted runtime assertions passed.
- **Evidence:** `backend/app/api/deps.py::get_current_user` returns generic invalid/expired-token detail; `backend/app/api/v1/auth.py` refresh errors are generic. Expired and invalid-signature test responses remain 401 and contain no decoder exception text.
- **Acceptance remaining:** Audit other authentication handlers and ensure safe protected operational logging. No claim is made that all API errors are globally sanitized.

### TR-018 — Tenant isolation
- **Phase status:** Chat session API paths remediated and tested; overall finding remains open and Critical.
- **Evidence:** `backend/app/api/v1/chat.py` requires authenticated identity and scopes session operations by authenticated user and organization; nested message/stream/feedback/telemetry paths verify owned sessions. `backend/app/db/repositories/chat_repository.py` no longer returns ownerless legacy sessions. `tests/unit/test_auth_tenant_isolation_runtime.py` verifies anonymous denial, cross-tenant concealment/denial, unchanged records after unauthorized mutations, owner-scoped lifecycle, forged identity fields, and workspace validation.
- **Legacy behavior:** Ownerless session records are concealed (404); no ownership is inferred or assigned.
- **Acceptance remaining:** Runtime coverage for documents/versions, claims/evidence, retrieval, connectors, approvals, conflicts, trust, HITL, users, agents/MCP, and audit resources. MCP execution remains separately open under TR-019. The tested chat coverage does not justify resolving the broader tenant-isolation requirement.

### Phase 3A focused verification evidence
- Test image rebuild: `docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml build backend-tests` — exit 0; image `sha256:e83c5b3cc11d11ca55a42808e964903cdbb947f936462361b8f9111db671595f`.
- Focused suite: `tests/unit/test_auth_tenant_isolation_runtime.py tests/unit/test_auth_gates.py tests/test_copilot_grounding.py tests/unit/test_chat_service_asyncio.py` — 18 passed, exit 0.
- Database check: isolated database `trulin_test`, PostgreSQL 16.15, Alembic revision `g8b2c6d5e437`; aggregate synthetic organization and session counts were both zero after the tests.
- No migration was created or run during Phase 3A. Frontend tests/build were run after the minimal logout integration change: 6 tests passed and Vite build exited 0; existing bundle-size warning remains.
- Limitations: only the listed focused suites ran; no full suite, live provider, connector, normal application lifespan, worker, or production environment was exercised.

## Consolidated priority backlog

Priority retains original Phase 1A assignments where supplied: TR-005 stays P0-05 and TR-013 stays P0-07. TR-018/TR-019 are P0 security assurance gates. TR-001–004 are original P0 correctness/data-integrity tasks. This is a dependency-aware consolidation, not a renumbering of findings.

| Priority | Findings | Outcome / key dependencies |
|---|---|---|
| P0 | TR-001 | Truthful ingestion state; coordinate with TR-003 and TR-004. |
| P0 | TR-002 | Durable source bytes and restore evidence; prerequisite to reliable provenance/reprocessing. |
| P0 | TR-003 | Atomic job ownership/recovery; depends TR-001 state contract. |
| P0 | TR-004 | Explicit verified-answer/abstention contract; informs TR-007, TR-020. |
| P0-05 (original) | TR-005 | Canonical public decision contract; preserve priority pending explicit approval. |
| P0 security gate | TR-018 | Tenant/workspace isolation evidence; depends route/auth mapping TR-015. |
| P0 security gate | TR-019 | End-to-end MCP governance; depends TR-018 and TR-005. |
| P0-07 (original) | TR-013 | Deterministic migration history; TR-011 depends on it. |
| P1 | TR-006 | Shared sync coordination; depends TR-003. |
| P1 | TR-007 | Explainable confidence calibration; depends TR-004. |
| P1 | TR-008 | Complete paginated review queues; depends tenant scoping TR-018. |
| P1 | TR-014, TR-015, TR-016 | Consistent identity/auth/session controls; TR-015 and TR-018 are linked. |
| P1 | TR-020 | Verify grounded responses and abstention; depends TR-004/TR-005. |
| P1 | TR-011 | Visible/recoverable migrations; depends TR-013. |
| P2 | TR-009, TR-010, TR-012, TR-017 | Test breadth, reproducible dependencies, UI maintainability, generic auth errors. TR-012 depends TR-009. |

## Evidence limitations
Original Phase 1A file paths/functions/line numbers are not repeated in every recovered finding above because they were not available in the recovered report excerpt at documentation time beyond the cited names/areas. The supplied report itself contains detailed sections; consult its original text for additional exact evidence before implementation. Phase 1B did not include runtime verification. No tests, builds, migrations, DB checks, or external integrations were run.


## Phase 3B.1V evidence update (2026-12-17)

This entry supersedes the earlier static-only folder findings for the tested paths. TR-014 and TR-015 remain open for the broader route policy. **TR-018 and TR-019 remain critical and open.**

- Membership checks now reject mixed malformed allowlists. Password and SSO organization responses omit workspace definitions. The client loads authorized workspaces from the current membership. Settings updates cannot replace their restrictions.
- Folder and document operations enforce organization and workspace ownership. Database checks reject cycles, incompatible parent assignments, ownership transfers, deletion of referenced governance IDs and incompatible document reassignment. Deduplication checks scope before changing a matched document.
- Selected claim reads and user-scoped retrieval check both the primary document version and evidence folders. The legacy regression used a real unassigned document, version, claim and evidence with a forged request for an unrestricted query. It returned zero candidates. A denied recovery with an incomplete inventory preceded a successful audited recovery.
- Final selection passed 61 pytest tests plus five subtests, six Node tests and one mocked-provider Chrome workflow. Exit codes were 0. No 500 counted as a denial. See PHASE_3B1.md for the exact scope and commands.
- This evidence does not certify all claim, evidence, conflict, connector, job, MCP, permit or tool execution paths. No live identity, provider, scheduler, or worker behavior was tested. The dashboard requested /v1/drift and received 404, outside this phase.

## Phase 3B.2 scoped remediation (2026-12-18)

TR-014 and TR-015 remain open. Static review found missing workspace checks on review and conflict routes and caller-controlled purge roles. Changed paths use membership and server-side permissions. TR-018 remains critical and open. An authenticated test reproduced two claims counted for one visible assertion. Document aggregates, review, source projections, lineage, conflict pairs and retrieval now share provenance checks. The fixed regression returned one and denied mixed assertions. Mock model inputs excluded private sentinels. TR-019 remains critical and open pending governed MCP execution verification. See PHASE_3B2.md for coverage and limits.

## Phase 3B.2 corrections (2026-12-18)

CP-01 reproduced incorrect 403s for reviewer and compliance officer governance actions, an absent PostgreSQL enum label and an admin response serialization error. Operation-specific checks and scoped eager loading now pass authenticated role tests. CP-02 replaced historical name-based skips with explicit disposable environment and connected identity checks. CP-03 separated current mixed evidence from historical version exclusion and captured retrieval, rewrite, generation, citations and answer content. See PHASE_3B2.md for the full evidence. TR-014, TR-015, TR-018 and TR-019 remain open. CP-04 worker execution and CP-05 historical authorization remain deferred. CP-06 shared-source, mixed provenance and recovery policies remain fail closed pending founder decisions.

## Phase 3B.3A update (2026-12-18)

TR-018 remains Critical and open. The remaining resource routes now use authenticated membership, workspace scope, operation permissions and provenance-aware collection filters in the implementation. Initial focused reproduction found 16 authorization failures. The first corrected focused run passed 16 tests. A subsequent adjacent run found a PostgreSQL enum mismatch in the existing user lifecycle path. The implementation now uses the migrated `inactive` value and clears the active session. The required repeat isolated run was blocked by automatic escalation quota, so this entry records implementation progress and static evidence only. TR-019 remains open and MCP execution is deferred.
