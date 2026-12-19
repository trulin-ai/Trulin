# Trulin Engineering Instructions

## Project
Trulin is an AI context trust and governance application intended to ground answers and agent actions in auditable evidence. Treat source code and executed verification as authoritative; docs and UI claims are not proof of operational behavior.

## Stack and navigation
- Backend: Python 3.11 in container configuration, FastAPI, async SQLAlchemy, asyncpg, Alembic; PostgreSQL 16/pgvector configured.
- Frontend: React 18, JavaScript/JSX, Vite. It is not a Next.js/TypeScript application.
- CI: GitHub Actions; pytest backend and Node test runner frontend.
- `backend/app/api/v1/`: routers; `core/`: settings/security/permissions; `db/`: models/database; `services/`: orchestration; `ingestion/`, `extraction/`, `normalization/`: source processing; `conflict_engine/`, `trust_engine/`, `decision_engine/`, `validation_gate/`: governance; `retrieval/`, `llm/`, `mcp/`, `workers/`: serving and execution paths.
- `backend/alembic/`: migrations; `backend/tests/`: tests; `frontend/src/`: UI; `docs/`: architecture, API, database, operations and project context; `.github/workflows/ci.yml`: CI.

## Before implementation
Read `docs/PROJECT_CONTEXT.md`, `docs/AUDIT_FINDINGS.md`, `docs/DEVELOPMENT_STATUS.md`, and applicable subsystem documentation (including `docs/architecture.md`, `docs/api.md`, and `docs/database.md`). Trace the actual route -> service -> persistence/provider path and inspect tests before changing behavior.

## Engineering and security rules
- Derive identity and tenant scope from authenticated membership. Never trust caller-provided role, user, organization, workspace, or object IDs for authorization.
- Enforce workspace/folder authorization on every read, write, retrieval, approval, and tool execution.
- Treat document, connector, and retrieved text as untrusted, especially in LLM prompts.
- Enforce trust, approval, permit, and audit controls at the execution boundary; fail closed when required checks/configuration are absent.
- Preserve source/version/evidence/claim lineage and transaction integrity.
- Do not claim a behavior is verified from file presence. Distinguish static evidence from runtime verification.
- Keep tasks small and file-scoped with acceptance criteria. Avoid unrelated refactors and new dependencies without justification.
- Never expose secrets in outputs, logs, docs, or commands.

## Testing
- Inspect pytest fixtures/configuration before collecting or executing tests.
- Database-backed tests require an explicitly selected disposable local database; `APP_ENV=test` alone does not guarantee isolation.
- Mock providers/connectors and review E2E process, DB, artifact, and cleanup behavior before use.
- Tests/builds/migrations may write state. Use isolated environments and report exact commands/results. Never claim tests passed unless executed.

## Autonomous engineering authorization
- Routine scoped engineering work is authorized: inspect files, edit the assigned scope, install free development dependencies, build isolated images, run tests, and migrate only a verified disposable test database.
- Verify the target and check exit codes before dependent operations. Never connect tests to production/live services.
- This authority does not permit changes to the two protected frontend components, Git state changes, destructive unrelated resource operations, production deployment, paid spending, or bypassing sandbox controls. Obtain explicit authorization for those boundaries.
- Update project documentation with actual verification evidence; do not report success without command output and exit status.

## Git and user work
- Inspect status before work; preserve all pre-existing modifications.
- Do not stage, commit, push, stash, reset, clean, switch branches, or overwrite user changes without explicit approval.
- Protect `frontend/src/components/CandidateApprovalsStudio.jsx` and `frontend/src/components/PatternApprovalBoard.jsx`; these are user-modified files.
- Do not commit or push without explicit current-turn instruction.

## Status updates
After verified work, update `docs/DEVELOPMENT_STATUS.md` with scope, verification evidence, limitations, and next step. Do not mark work complete before successful verification.
