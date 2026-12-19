
## Phase 3B.1 - provisional resource authorization

TR-014, TR-015 and TR-018 remain open. Active membership scopes organization listing
and nested management routes. Workspace writes use settings permission, role changes
use member management and folder reads/writes provisionally use source read/manage.
Workspace metadata lives in governance JSON. Folder rows lack workspace binding.
Python AST checks (4 files) and git diff --check exited 0. Protected hashes matched.
Compose ps for trulin-test-20261217-a2 exited 1 (engine denied). Zero tests run.
Next verify DB, image, role mapping, folder ownership and two-admin workflows.
Documents, claims, evidence, connectors and tools remain unverified.

## Phase 3B.1R - 2026-12-17 - pending runtime verification

Approved hierarchy follows organization, workspace, folder, subfolder and associated documents.
Folders inherit workspace access with existing source and system folder restrictions.
TR-014 and TR-015 remain open. TR-018 and TR-019 remain critical and open.

Active membership and organization status precede workspace resolution using X-Workspace-Id
or workspace_id against governance_config.workspaces. Existing entries without member_ids
are treated as tenant-shared based on the previous organization list. Optional member_ids
is a new narrowing convention for membership UUID strings without management UI.
Duplicate IDs and malformed restrictions deny selection. Folder and scoped document reads
require SOURCES_READ and writes require SOURCES_MANAGE. Workspace administration uses
ORG_SETTINGS_MANAGE and role changes use ORG_MEMBERS_MANAGE. The client sends the selected
workspace. Listing folders no longer provisions the hierarchy.

Revision a4c71f0b32de follows g8b2c6d5e437, adding nullable folders.workspace_id,
workspace-specific root/inbox uniqueness and parent and JSON ownership triggers.
IngestionJob.workspace_id can contain a folder UUID. No reliable legacy mapping was found.
Preserve all IDs and associations. Inventory NULL ownership by tenant and tree. Administrators
must establish ownership of the whole tree and associated documents before assigning it
transactionally with the folder constraint deferred. Conflicts stay unassigned.
Unscoped connector writes remain unassigned. Downgrade requires a reviewed migration.

- From backend, python -B -m unittest tests.unit.test_workspace_selection passed 5 pure
  selection tests on host Python 3.10, exit 0. Python compile() checked 12 files, exit 0.
- From frontend, npm.cmd test passed 6 unique utility tests twice and npm.cmd run build
  -- --outDir .phase3b1r-build succeeded twice, all exit 0. Large chunk warning.
  Build output retained after cleanup was blocked. Browser interactions untested.
- git diff --check and git diff --cached --quiet exited 0. Both protected hashes matched.
- docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml ps --services
  exited 1. Docker config and docker_engine named pipe access denied. No DB connection,
  image rebuild, migrations, ASGI tests or synthetic data cleanup. The two-admin workflow
  and fresh/legacy schema tests remain unexecuted. Full migration chain still required.
- PROJECT_CONTEXT.md, DEVELOPMENT_STATUS.md and AUDIT_FINDINGS.md denied write access.
  Transfer this record when writable. Verify the disposable stack, migration and role
  coverage before closure. Claims, evidence, retrieval and MCP remain unverified.


## Phase 3B.1V verified record (2026-12-17)

This record supersedes the provisional and 3B.1R access limitations above. The original Compose project, database and user changes remain in place. Phase 3B.1 passed the scoped acceptance checks. TR-018 and TR-019 remain open.

### Membership and folder access

An authenticated active membership and active organization precede selection. IDs use ASCII letters, digits, underscore or hyphen. Empty IDs, reserved all/global and duplicate IDs cannot select a folder workspace. For an existing workspace, omitted member_ids means tenant-shared. An empty list means no access. A populated list requires the current membership's canonical lowercase hyphenated UUID string. Every entry must be a canonical UUID string. A malformed item, null or non-list denies the entire restriction. Removal takes effect on the next authorization check. Neither settings privileges nor an admin role overrides an explicit restriction. An absent workspace collection can still provision the starter workspace for a settings administrator. An explicit empty list is not a starter request.

Folder requests use X-Workspace-Id or workspace_id. Contradictory selections or tenant hints fail. Reads require SOURCES_READ and writes require SOURCES_MANAGE. Workspace changes require ORG_SETTINGS_MANAGE. Member role changes require ORG_MEMBERS_MANAGE. Generic settings cannot overwrite the workspace list. Workspace create/update payloads reject extra membership fields. There is no new membership editor. Folder descendants inherit the same tenant and workspace. System-folder restrictions still apply. Both ends of document moves must be in scope. A duplicate external ID or hash is insufficient authority to reassign content.

### Legacy recovery

Ordinary protected routes cannot select NULL ownership. Operators must establish ownership independently, inventory the complete root tree and every attached document, and record the review reference. Do not use an ingestion job workspace value as proof. The server accepts a single externally approved JSON inventory in TRULIN_FOLDER_RECONCILIATION with organization_id, workspace_id, operator_id (membership UUID), root_id, folder_ids (including root), document_ids and evidence_ref (1–128 ASCII letters, digits, dots, underscores or hyphens). Keep it unset unless applying a reviewed inventory. Remove it after use. The server checks the inventory and identity. The external reviewer is responsible for the truth of the evidence reference.

The named active operator needs both source management and organization settings rights plus target workspace visibility. POST /v1/folders/{root_id}/reconcile with the target workspace header takes no caller-supplied mapping. The handler locks the organization, tree and documents, compares exact ID sets, defers enforce_folder_scope and records folder_reconciled in user_activity_logs in the same transaction. Missing approval, wrong scope, stale inventory, an already assigned tree or conflicting names prevent assignment. No broad legacy browsing route was added. Only synthetic records were reconciled. Real unresolved ownership stays NULL.

### Executed verification

From the repository root, the following PowerShell variables describe the actual runner arguments. The standard Compose DATABASE_URL takes precedence over POSTGRES_DB. The disposable runner clears it so settings assemble the URL from the existing isolated credentials. Host, effective database, test mode and mock provider were checked before migrations. The initial database override alone failed the identity assertion and was stopped before migration.

```powershell
$dc = @('compose','-p','trulin-test-20261217-a2','-f','docker-compose.test.yml')
$v = $dc + @('run','--rm','--no-deps','-e','DATABASE_URL=','-e','POSTGRES_DB=trulin_test_v31','backend-tests')
$fresh = $dc + @('run','--rm','--no-deps','-e','DATABASE_URL=','-e','POSTGRES_DB=trulin_test_v31fresh','backend-tests')
docker version
docker compose version
docker @dc ps -a
docker network inspect trulin-test-20261217-a2_testnet --format '{{.Internal}} {{len .Containers}}'
docker @dc build backend-tests
docker @dc run --rm --no-deps backend-tests python -m pip check
```

Docker client and server 29.7.2, Compose 5.5.0, healthy postgres, internal network with one container at rest. All exited 0. The base runner resolved test, mock, postgres and trulin_test. SHA-256 matched for the folder model, resource_access, workspace_scope, folders, documents, organizations, retrieval engine, pending migration and constraints-test.txt. No dependency changes were required.

The following commands used newly created disposable databases only. These databases were removed after verification. Do not redirect the commands to an existing installation.

```powershell
docker @v alembic upgrade g8b2c6d5e437
# Seed synthetic legacy inbox, child, source and two linked documents. Snapshot IDs and create a conflicting ix_folder_scope relation.
docker @v alembic upgrade head
# Verify rollback and remove only the synthetic conflicting relation.
docker @v alembic upgrade head
docker @fresh alembic upgrade head
$tests = @(
  'tests/unit/test_resource_workflows.py'
  'tests/unit/test_workspace_and_session_persistence.py'
  'tests/unit/test_agent_smoke_retrieval.py'
  'tests/unit/test_retrieval_pruning_regression.py'
  'tests/unit/test_retrieval_scoring_regression.py'
  'tests/unit/test_workspace_selection.py'
  'tests/unit/test_folder_scope_revision.py'
  'tests/unit/test_auth_tenant_isolation_runtime.py'
  'tests/unit/test_auth_gates.py'
  'tests/unit/test_grounding_verifier.py'
  'tests/unit/test_chat_service_asyncio.py'
  'tests/unit/test_document_deletion_and_folder_sync.py'
  'tests/unit/test_folder_routing_and_dedup.py'
  'tests/test_copilot_grounding.py'
  'tests/test_folder_workspace.py'
  'tests/test_api_documents.py'
  'tests/test_chat_sessions.py'
)
docker @v python -m pytest -q -p no:cacheprovider --tb=short --disable-warnings @tests
```

- Prior revision upgrade exited 0. Forced duplicate relation exited 1 as expected. The version remained g8b2c6d5e437 with zero workspace_id columns on folders. The first diagnostic pipeline terminated early with status -1. The untruncated retry confirmed exit 1. Legacy retry and fresh full chain both exited 0 at a4c71f0b32de. Both legacy snapshot joins matched including parent IDs and NULL workspace ownership. No stamping or historical revision edits.
- Two transaction-local schema tests additionally checked root and system inbox uniqueness, invalid identifiers, ownership changes, parent mismatch, cycles, removal or renaming of referenced workspaces and document transfers. Expected SQLSTATEs were 23505 and 23514. Concurrent opposite folder moves returned one 200 and one 400, with one root remaining.
- Earlier selection errors included an incorrect grounding test path (exit 4), ten obsolete anonymous folder/document fixtures (38 passed, 10 failed, exit 1) and a transient mock document without active status (60 passed, 1 failed, exit 1). Updated fixtures use authenticated synthetic memberships and explicit active state. The final run passed **61 tests plus five subtests**, exit 0, 24.86 seconds. It includes anonymous, cross-tenant, restricted admin, removed membership, inactive user, viewer, denied mutations with persisted state checks, two-tenant positive workflows, recovery and audit, auth, chat, grounding and retrieval regressions.

From frontend, npm.cmd test passed six tests and npm.cmd run build -- --outDir "$env:TEMP/trulin31verify/site" exited 0 with a large chunk warning. From the root, node "$env:TEMP/trulin31verify/run.cjs" exited 0. This temporary Playwright Core harness used installed Chrome, served the production bundle by request interception and relayed local API requests to httpx ASGITransport in the fresh runner. External browser requests were blocked. Google credential verification was mocked. The real callback, auth state and workspace APIs ran without application lifespan, workers or schedulers. The browser listed folders, created Reports and its child, renamed the child Monthly, moved a document, switched Finance to Operations and back, and verified persisted parent and document IDs. Restricted discovery was absent and explicit selection returned 404. The final run had no document or claim 422s. Pre-login requests returned 401 and the unrelated dashboard drift request returned 404. No live SSO, production networking or full application E2E certification is implied.

### Cleanup and integrity

Verified both disposable database identities and absence of other sessions before dropping only trulin_test_v31 and trulin_test_v31fresh. The catalog returned zero remaining matches. The original trulin_test database retained revision g8b2c6d5e437. The internal network returned to one container. The previous frontend/.phase3b1r-build was preserved separately. git diff --check and git diff --cached --quiet exited 0. CandidateApprovalsStudio.jsx retained SHA-256 1BE96049374C589613A1A487060D75CABB6C5D19C7935642F1647C092479C0FB. PatternApprovalBoard.jsx retained SHA-256 67EAC028C7D7CD3D509D931F2EABA3E85ADFA567159A50688DFBA3C85115BB65.

No production migration, live connector, MCP execution, deployment, paid spending or Git state change. Broader authorization and governed execution coverage remain open. Stop at Phase 3B.1.
