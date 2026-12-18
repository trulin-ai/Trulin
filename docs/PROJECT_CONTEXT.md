# Trulin Project Context

## Vision
Trulin aims to make AI-generated answers and agent actions evidence-grounded, explainable, tenant-scoped, and auditable. Intended capabilities include document/version ingestion, live connectors, atomic claims, source lineage, retrieval and abstention, conflict/trust/decision gates, human approval, and governed MCP execution.

## Actual architecture (static inspection)
React 18/Vite/JSX frontend (`frontend/src`) calls FastAPI (`backend/app/main.py`, `api/v1`). Routers delegate to services/domain engines; async SQLAlchemy/asyncpg persists to PostgreSQL with pgvector configured. Alembic manages schema. Ingestion workers process database-backed jobs; connector drivers and a scheduler feed ingestion. LLM providers are abstracted. MCP has API, services, models, server and transport-related code. GitHub Actions configures backend/database, frontend, production-mode and E2E lanes.

```text
React/Vite -> FastAPI routers -> auth/dependencies -> services/domain engines
                                            |-> PostgreSQL/pgvector
                                            |-> LLM provider abstraction
                                            |-> connector sync -> ingestion worker -> parsing/extraction
                                            |                               -> claims/evidence/conflict/trust
                                            |-> retrieval/chat/answer verification (full enforcement partly unverified)
                                            `-> MCP API/services/server -> governed tool execution (full chain unverified)
```

## Static implementation evidence
- JWT/password helpers, RBAC dependencies and production secret checks exist.
- Database models/migrations, ingestion job records, upload/worker code, connector drivers and sync scheduling exist.
- Extraction/normalization/validation, conflict/trust/decision, retrieval, LLM provider, review/HITL and MCP modules exist.
- Retrieval code applies organization/workspace/folder filters, ranking/trust filters, and emits abstention metadata.
- Citation verification code and tests exist. Phase 1A identified a path where verification failure can still yield partial answers.
- MCP permit/replay/security tests and persistence models exist. Complete enforcement across all tool and transport paths remains an assurance requirement.

Static implementation does not certify runtime behavior, completeness, security, quality, or production readiness. See `AUDIT_FINDINGS.md` for evidence and status.

## Important flows and limitations
- **Manual ingestion:** upload/API -> storage/document/job -> worker -> parsing/chunking/extraction/normalization -> claim/evidence persistence -> conflict/trust work -> retrieval. Completion state can overstate downstream success (TR-001); local filesystem durability (TR-002) and multi-instance recovery (TR-003) need remediation/verification.
- **Connector sync:** provider driver -> sync engine/scheduler -> source records -> ingestion processing. Sync locks are process-local (TR-006); live provider operation was not runtime-verified.
- **Grounded answers:** chat -> retrieval filters/ranks evidence -> synthesis -> citation verification/response. Partial-answer behavior on verification failure is a confirmed static concern (TR-004); complete abstention contract remains to verify (TR-020).
- **Governance/review:** conflict/trust/decision engines and persisted review records feed API/UI. Decision vocabulary is inconsistent with intended contract (TR-005); approval pagination is fixed-limit (TR-008).
- **MCP:** authentication/principal/permissions/permit/trust/approval/tool/audit controls are represented across services and persistence. End-to-end tenant and execution guarantees are not established (TR-018/TR-019).

## Phase 3B.3A status (2026-12-18)

Resource authorization changes are present for the remaining HTTP resource families and are documented in `PHASE_3B3A.md`. Static compilation and frontend verification passed. The initial resource regression reproduced 16 defects and the first corrected run passed 16 focused tests. A repeat backend run was blocked by the automatic escalation quota after an adjacent test exposed a migrated enum mismatch, which was corrected to use the actual `inactive` enum value. Final backend runtime verification remains incomplete. TR-018 and TR-019 remain open. No staging, commit, push, deployment, Neon configuration or paid operation occurred.

## Constraints
- Authenticated organization membership is authoritative; request-supplied tenant/workspace IDs are not authorization.
- Scope all related records and jobs by tenant/workspace; preserve document-version evidence provenance.
- External source content is untrusted, including for prompts.
- Process-local locks are not distributed coordination. Durable state and idempotency are required for multi-instance work.
- Test DB URLs must explicitly target disposable local databases. E2E tests can start services, mutate DB records and write artifacts.
- The product's intended ALLOW/REQUIRE_REVIEW/BLOCK/CLARIFY contract must be reconciled with observed legacy REVIEW values before changing interfaces.

## Phase 3A verified changes (2026-12-17)
- Interactive access tokens are required to carry a session identifier matching the user's persisted active session. Refresh tokens are session-bound; login rotates the active session; logout clears it. Existing unbound interactive tokens are rejected and require reauthentication. This contract does not certify separately designed service, API, or MCP credentials.
- Chat session routes now require authenticated identity and enforce user/organization scope for session CRUD, nested messages, streaming, feedback, and telemetry. Caller-supplied user identity fields do not override authenticated identity. Workspace identifiers are validated against the authenticated organization's configured workspaces. Legacy ownerless chat sessions are concealed rather than reassigned.
- Covered auth and chat behavior was exercised through ASGI transport in the isolated PostgreSQL test project, without starting FastAPI lifespan, workers, connectors, or live AI providers. The focused backend suite passed 18 tests. This is limited runtime evidence, not a general tenant-isolation certification.
- TR-018 remains Critical and open outside the tested chat paths; TR-019 MCP execution security remains unverified. TR-016 and TR-017 have targeted fixes but additional session lifecycle and auth error surfaces remain to review. See Phase 3A verification in DEVELOPMENT_STATUS.md and finding status in AUDIT_FINDINGS.md.


## Phase 3B.1V workspace contract (2026-12-17)

The runtime results in PHASE_3B1.md supersede the earlier Docker and write-access blockers. The test image uses Python 3.11 and the existing dependency constraints. The persistent test database is still at g8b2c6d5e437. Apply the reviewed forward migration before using workspace-bound code in another environment.

An active organization membership identifies the caller. Unique governance workspace IDs without member_ids retain tenant-wide visibility. An explicit list grants visibility only to the listed membership UUIDs. Empty or malformed lists grant none. Settings administration does not confer access to restricted workspaces. A selected workspace and source permissions govern folder and document operations. A NULL workspace quarantines a legacy tree until separately approved reconciliation. See PHASE_3B1.md for the recovery contract.

Focused verification covered PostgreSQL, ASGI, and Chrome with a mocked identity provider. TR-018 and TR-019 remain open. No production deployment or Phase 3B.2 work was authorized.

## Phase 3B.2 checkpoint (2026-12-18)

See PHASE_3B2.md for verified document, claim, evidence, review, lineage and context paths. Reuse folder_scope, workspace_claim_ids, claim_folder_scope and conflict_scope. Require every evidence document and both conflict endpoints. Missing direct context scope abstains. Prior assistant text is excluded from rewrite. No schema changes. TR-014, TR-015, TR-018 and TR-019 remain open.

## Phase 3B.2 corrective checkpoint (2026-12-18)

Supersedes the earlier no-schema-change note. Forward head b32c921473ef adds the already-defined compliance_officer PostgreSQL enum label. Downgrade preserves that label. workspace_membership retains active membership and write locking. folder_scope retains source permissions. governance_claim_ids applies CLAIMS_EDIT or CONFLICTS_RESOLVE with evidence-aware scope. Required database tests now use explicit disposable targets and actual identity verification. See PHASE_3B2.md for exact commands, verification, deferred boundaries and the 33-file manifest. Workspace-write with automatic escalation review. Commit on hold.
