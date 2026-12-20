# Phase 3B.2 verification log

## 2026-12-18 checkpoint

Branch develop/security-hardening at 620db27412b2fb82a5fac7595a56fcea90820dd7. Workspace-write with automatic review of escalations. Direct Docker access was denied. Approved commands verified client/server 29.7.2, Compose 5.5.0, internal testnet and original trulin_test at g8b2c6d5e437. Created previously absent trulin_3b2_1218. Fresh Alembic upgrade exited 0 at a4c71f0b32de. No schema changes.

Before remediation the authenticated mixed-evidence regression failed with a document count of 2 instead of 1 (exit 1). The next run stopped on a missing organization parameter in the new test (422, exit 1). After correcting it the initial 17 suites passed. Additional review and source checks passed in the focused run. Chrome revealed two folder document 500 responses after the count helper changed. Updated the caller, added an explicit folder list assertion and made the browser harness reject any server error.

## Reproduction in the disposable environment

Run only after creating and verifying an empty isolated database with this name. The test service has APP_ENV=test, LLM_PROVIDER=mock and an internal network. The mounted tests are read only.

~~~powershell
docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml build backend-tests
docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps -e DATABASE_URL= -e POSTGRES_DB=trulin_3b2_1218 backend-tests alembic upgrade head
docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps -e DATABASE_URL= -e POSTGRES_DB=trulin_3b2_1218 backend-tests python -m pytest -q -p no:cacheprovider --tb=short --disable-warnings tests/unit/test_resource_workflows.py -k restricted
docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps -e DATABASE_URL= -e POSTGRES_DB=trulin_3b2_1218 backend-tests python -m pytest -q -p no:cacheprovider --tb=short --disable-warnings tests/unit/test_resource_workflows.py tests/unit/test_workspace_and_session_persistence.py tests/unit/test_agent_smoke_retrieval.py tests/unit/test_retrieval_pruning_regression.py tests/unit/test_retrieval_scoring_regression.py tests/unit/test_workspace_selection.py tests/unit/test_folder_scope_revision.py tests/unit/test_auth_tenant_isolation_runtime.py tests/unit/test_auth_gates.py tests/unit/test_grounding_verifier.py tests/unit/test_chat_service_asyncio.py tests/unit/test_document_deletion_and_folder_sync.py tests/unit/test_folder_routing_and_dedup.py tests/test_copilot_grounding.py tests/test_folder_workspace.py tests/test_api_documents.py tests/test_chat_sessions.py
Set-Location frontend; npm.cmd test; "TEST=$LASTEXITCODE"; if($LASTEXITCODE){exit 1}; npm.cmd run build -- --outDir "$env:TEMP/trulin32verify/site"
Set-Location ..
node "$env:TEMP/trulin32verify/run.cjs"
~~~

## Contract and findings

The Phase 3B.1 active_member and folder_scope dependencies check active membership, workspace visibility, header/query agreement and source permissions. Review mutations also require CLAIMS_EDIT and conflict mutations require CONFLICTS_RESOLVE. Reviewer identity and permanent deletion role come from the authenticated user. The frontend fetch wrapper supplies the selected workspace to review, lineage, conflict and source paths. Both protected components remain unchanged.

Static inspection found several inconsistent consumers. Document counts, summaries, impact reports, review queues and source artifacts used document or organization predicates alone. Conflict lookup evaluated a tenant or a single endpoint. Logical lineage workspace keys could fall back to unfiltered organization data. Reuse claim_folder_scope for primary version and every evidence document. Apply that predicate before aggregation, pagination and clustering. Require both conflict endpoints and any resolved claim. Include only decisions whose explicit claim references all resolve. Deny cascading writes on ambiguous relationships. A source spanning multiple workspaces or lacking documents cannot be deleted through this workspace route. Product owners must decide how to authorize cross-workspace remediation, shared source administration and redacted mixed claims before relaxing these defaults.

Version access follows document ownership. Canonical store keys use the authorized document and mismatched embedded IDs are rejected. Existing external ID and hash collision checks prohibit transfers across workspace boundaries. Batch code previously committed each item before later checks. Both paths now defer commit and file writes until all items pass. Disk and database failures are still not atomic. File persistence was mocked in the synchronous rollback test.

Context queries bind the authenticated user. A missing workspace in both header and body yields zero candidates. Explicit aggregate chat scope still intersects current workspace membership. Active documents, current primary versions and evidence are filtered in SQL before embedding, lexical and semantic scoring, section expansion, ranking and citation assembly. Conflict hydration has its own scoped query. The embedding cache supplies vectors only after SQL selection. Follow-up rewrite uses prior user questions and retrieves fresh evidence because prior assistant text can outlive permissions. This limits follow-ups dependent on prior answer wording. Stored conversation display after permission changes, connector-native previews, background workers, live providers, all historical decision payloads, MCP and concurrent revocation during an in-flight request remain outside the verified guarantees.

## Final evidence

The final command added a synthetic 224-claim rollback fixture to the previous selection.

~~~powershell
docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps -e DATABASE_URL= -e POSTGRES_DB=trulin_3b2_1218 backend-tests python -m pytest -q -p no:cacheprovider --tb=short --disable-warnings tests/unit/test_resource_workflows.py tests/unit/test_workspace_and_session_persistence.py tests/unit/test_agent_smoke_retrieval.py tests/unit/test_retrieval_pruning_regression.py tests/unit/test_retrieval_scoring_regression.py tests/unit/test_workspace_selection.py tests/unit/test_folder_scope_revision.py tests/unit/test_auth_tenant_isolation_runtime.py tests/unit/test_auth_gates.py tests/unit/test_grounding_verifier.py tests/unit/test_chat_service_asyncio.py tests/unit/test_document_deletion_and_folder_sync.py tests/unit/test_folder_routing_and_dedup.py tests/test_copilot_grounding.py tests/test_folder_workspace.py tests/test_api_documents.py tests/test_chat_sessions.py tests/unit/test_cross_tab_claims_consistency.py
~~~

Rebuild and pytest exited 0. **65 tests and five subtests passed in 29.00 seconds** across 18 selected modules. Prior runs are excluded from this count. The previous 17-module run passed 61 and five in 33.17 seconds after the folder fix. The expanded resource workflow uses real ASGI dependencies, two synthetic organizations, restricted, removed and unresolved memberships or folders, multiple versions and mixed evidence. Public32 appeared in mock rewrite messages and embedding inputs. Mixed32 and Private32 appeared in neither and were absent from the answer. The test seeded a private cached vector and stale assistant message. It checked direct evidence, counts, denied review, reprocessing, extraction, file and export access, rollback of a two-item batch and a successful single-item batch. This captures rewrite and embedding inputs. It does not establish every provider-specific generation path.

Frontend tests passed 6 of 6 and production build exited 0 with the existing chunk warning. Temporary Playwright Core harness under TEMP/trulin32verify used local Chrome, blocked external requests, mocked Google verification and relayed API calls to ASGI without lifespan. Final exit 0 with no 500. Verified login, nested folders, rename, document move, workspace switch, authorized evidence, alternate-workspace claim 404 and restricted folder 404. Pre-login 401 and unrelated drift 404 observed. No worker execution or production E2E claim.

Cleanup guard initially exited 1 with one other session. After it exited, the identity and head check found zero other sessions. DROP DATABASE trulin_3b2_1218 exited 0. Catalog count zero, original trulin_test still g8b2c6d5e437, internal network back to one container. Remote git ls-remote origin HEAD exited 0 after escalation (a2fc3e683b220e543d0e4d2f50863b60aa4dd21a). No fetch or branch changes. Git connectivity check, diff --check and cached --quiet exited 0. Protected SHA-256 values matched Phase 3B.1. Existing Compose modification and frontend/.phase3b1r-build preserved. No spend, deployment, live integration or migration of an existing database.

## Corrective checkpoint, 18 December 2026

This supersedes the earlier no-schema-change statement, historical runner commands and completion assessment. The original 65-test result describes the earlier build. The corrected checkpoint is ready for commit review only. Commit authorization remains on hold.

### Findings and corrections

CP-01. workspace_claim_ids inherited SOURCES_MANAGE on every POST, denying legitimate reviewers and compliance officers. workspace_membership now checks active authenticated membership, organization and workspace agreement, current visibility and the existing organization row lock for writes. folder_scope retains SOURCES_READ and SOURCES_MANAGE for its callers. governance_claim_ids applies CLAIMS_EDIT on review mutations and CONFLICTS_RESOLVE on conflict mutations before returning the same provenance-scoped selection. Actor IDs come from active_member. No role gained source permissions. Audited callers in claims, documents, folders, lineage, sources, review and conflicts. Direct resolution now reloads authorized nested claims with evidence, scores and validity, then validates the response before commit. This fixes an admin MissingGreenlet serialization error after a previously committed change.

PostgreSQL rejected compliance_officer even though UserRole and the permission map define it. Forward Alembic revision b32c921473ef adds only that enum value, without assigning the role or rewriting previous migrations. Upgrade from a4c71f0b32de preserved two existing synthetic user IDs and roles. A fresh full upgrade produced the same head and enum. Downgrade retains the label because removing it requires rebuilding the type. Review existing assignments before rolling back application support. No original database migration.

Authenticated ASGI checks covered reviewer conflict resolution 200 and claim edit 403, compliance officer 200 for both, data owner 403 and 200, viewer 403 for both, admin 200 for both. Reviewer, compliance officer and viewer received 403 for source scheduling. Each case checked unauthorized organization and private workspace selection, revoked membership, inactive actor, persisted state and reviewer identity. Adjacent tests replaced hardcoded loopback/persona assumptions with authenticated ASGI requests and mocked sync. Caller role spoofing is denied. The retrieval matrix mock now supplies role, visible workspace and folder data.

CP-02. The old per-test name lists could silently skip required checks. tests/unit/disposable_db.py requires explicit TRULIN_DISPOSABLE_DB and POSTGRES_DB agreement, test/mock in environment and resolved settings, the isolated postgres host, port 5432, test account, no URL options and a trulin_test_ prefix followed by cp, fresh, local or ci and an underscore plus 6-12 digits. It verifies current_database() and current_user before fixture writes. Failures raise. Rejected configurations use in-memory URL values or a mocked mismatched connection. These guards supplement operator verification of a newly created disposable database. Never reuse an existing installation.

CP-03. The earlier mixed claim also used a historical version. test_current_and_historical_evidence_in_model_inputs now uses comparable verified claims, identical trust and neutral query terms. Alpha32 uses current authorized evidence, Bravo32 current mixed evidence, Charlie32 historical authorized evidence, Delta32 current restricted-only evidence. All share an authorized primary document. Only Alpha32 loaded as an ORM candidate and reached embeddings, assembled context, generation input, citations and answer content. The rewrite contained the prior user question. All restricted markers and claim IDs were absent across captures. The mock wording provider returns an empty rewrite list so the original grounded text is retained. No live generation was attempted.

### Execution record

Workspace-write sandbox, automatic review of requested escalations. Docker and protected workspace writes used approved escalation. Internal Compose network, test/mock, no paid calls. The initial backend image was rebuilt before reproduction. All pytest times below are pytest-reported. No skips reported.

| Run | Result | Seconds | Exit |
|---|---|---:|---:|
| Initial role baseline | 5 failed including reviewer 403, missing enum, workspace removal guard and referenced reviewer fixture cleanup | 9.13 | 1 |
| Corrected fixtures and enum, before authorization repair | 3 failed, 2 passed. Reviewer and compliance officer 403, admin lazy loading error | 6.65 | 1 |
| Corrected roles and initial safety tests | 8 passed | 7.98 | 0 |
| Independent evidence case | 1 passed, 5 deselected | 5.02 | 0 |
| Initial adjacent selection | 6 failed, 19 passed, 21 setup errors. Old HTTP and retrieval fixtures and missing baseline mounts | 3.93 | 1 |
| Diagnostic output pipeline | Early Select-Object termination, no valid suite total | 6.35 wall | -1 |
| Corrected adjacent selection | 52 passed | 9.38 | 0 |
| Fresh database corrective repeat | 10 passed | 9.88 | 0 |
| Combined 24 modules including previous 18 | 127 passed and 5 subtests | 39.14 | 0 |
| Frontend Node tests | 6 passed, zero skipped | 0.280 | 0 |
| Vite production build | 1900 modules, existing large chunk warning | 21.98 | 0 |
| Chrome reviewer | Conflict 200, review 403, source schedule 403 | 10.45 | 0 |
| Chrome compliance officer | Conflict 200, review 200, source schedule 403 | 10.74 | 0 |
| Chrome admin | Folder creation, rename, move, workspace switch, evidence access and restricted denials | 20.75 | 0 |

Do not sum overlapping runs. Chrome used a temporary local harness, mocked SSO and intercepted same-origin fetches routed to ASGI without lifespan. Non-admin governance checks used browser fetch through the production frontend wrapper, not full UI clicks. External requests blocked. Pre-login 401s, non-admin MCP token 403s and unrelated drift 404 observed. No 500. Pytest emitted an asyncio fixture loop-scope deprecation warning.

### Commands and cleanup

Historical commands below require newly created and independently verified disposable databases. Both named databases have been removed. Use fresh names and update both environment variables and any temporary harness on subsequent runs. Only the three tracked calibration files were mounted read-only. The temporary browser script is outside the manifest.

~~~powershell
docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml build backend-tests
docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps -e DATABASE_URL= -e POSTGRES_DB=trulin_test_cp_921473 -e TRULIN_DISPOSABLE_DB=trulin_test_cp_921473 backend-tests alembic upgrade head
docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps -e DATABASE_URL= -e POSTGRES_DB=trulin_test_fresh_921474 -e TRULIN_DISPOSABLE_DB=trulin_test_fresh_921474 backend-tests alembic upgrade head
docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps -e DATABASE_URL= -e POSTGRES_DB=trulin_test_cp_921473 -e TRULIN_DISPOSABLE_DB=trulin_test_cp_921473 backend-tests python -m pytest -q -ra -p no:cacheprovider --tb=short --disable-warnings tests/unit/test_governance_scope.py
docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps -e DATABASE_URL= -e POSTGRES_DB=trulin_test_cp_921473 -e TRULIN_DISPOSABLE_DB=trulin_test_cp_921473 backend-tests python -m pytest -q -ra -p no:cacheprovider --tb=short --disable-warnings tests/unit/test_governance_scope.py -k historical
docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps -e DATABASE_URL= -e POSTGRES_DB=trulin_test_cp_921473 -e TRULIN_DISPOSABLE_DB=trulin_test_cp_921473 backend-tests python -m pytest -q -ra -p no:cacheprovider --tb=short --disable-warnings tests/integration/test_phase2_authorization_matrix.py tests/integration/test_rbac_permissions.py tests/unit/test_phase2_5_conflict_resolution.py tests/unit/test_conflict_engine_key_compatibility.py
docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps -e DATABASE_URL= -e POSTGRES_DB=trulin_test_cp_921473 -e TRULIN_DISPOSABLE_DB=trulin_test_cp_921473 -v ./backend/scripts/baseline/phase2_3b_repaired_extraction_v1.json:/app/scripts/baseline/phase2_3b_repaired_extraction_v1.json:ro -v ./backend/scripts/baseline/phase2_5d_rationale_audit.json:/app/scripts/baseline/phase2_5d_rationale_audit.json:ro -v ./backend/scripts/baseline/phase2_5d_rationale_before_after_diff.json:/app/scripts/baseline/phase2_5d_rationale_before_after_diff.json:ro backend-tests python -m pytest -q -ra -p no:cacheprovider --tb=short --disable-warnings tests/integration/test_phase2_authorization_matrix.py tests/integration/test_rbac_permissions.py tests/unit/test_phase2_5_conflict_resolution.py tests/unit/test_conflict_engine_key_compatibility.py
docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps -e DATABASE_URL= -e POSTGRES_DB=trulin_test_fresh_921474 -e TRULIN_DISPOSABLE_DB=trulin_test_fresh_921474 backend-tests python -m pytest -q -ra -p no:cacheprovider --tb=short --disable-warnings tests/unit/test_governance_scope.py tests/unit/test_disposable_db.py
docker compose -p trulin-test-20261217-a2 -f docker-compose.test.yml run --rm --no-deps -e DATABASE_URL= -e POSTGRES_DB=trulin_test_cp_921473 -e TRULIN_DISPOSABLE_DB=trulin_test_cp_921473 -v ./backend/scripts/baseline/phase2_3b_repaired_extraction_v1.json:/app/scripts/baseline/phase2_3b_repaired_extraction_v1.json:ro -v ./backend/scripts/baseline/phase2_5d_rationale_audit.json:/app/scripts/baseline/phase2_5d_rationale_audit.json:ro -v ./backend/scripts/baseline/phase2_5d_rationale_before_after_diff.json:/app/scripts/baseline/phase2_5d_rationale_before_after_diff.json:ro backend-tests python -m pytest -q -ra -p no:cacheprovider --tb=short --disable-warnings tests/unit/test_resource_workflows.py tests/unit/test_workspace_and_session_persistence.py tests/unit/test_agent_smoke_retrieval.py tests/unit/test_retrieval_pruning_regression.py tests/unit/test_retrieval_scoring_regression.py tests/unit/test_workspace_selection.py tests/unit/test_folder_scope_revision.py tests/unit/test_auth_tenant_isolation_runtime.py tests/unit/test_auth_gates.py tests/unit/test_grounding_verifier.py tests/unit/test_chat_service_asyncio.py tests/unit/test_document_deletion_and_folder_sync.py tests/unit/test_folder_routing_and_dedup.py tests/test_copilot_grounding.py tests/test_folder_workspace.py tests/test_api_documents.py tests/test_chat_sessions.py tests/unit/test_cross_tab_claims_consistency.py tests/unit/test_governance_scope.py tests/unit/test_disposable_db.py tests/integration/test_phase2_authorization_matrix.py tests/integration/test_rbac_permissions.py tests/unit/test_phase2_5_conflict_resolution.py tests/unit/test_conflict_engine_key_compatibility.py
Set-Location frontend; $t=Get-Date; npm.cmd test; "TEST=$LASTEXITCODE time=$((Get-Date)-$t)"; if($LASTEXITCODE){exit 1}; $t=Get-Date; npm.cmd run build -- --outDir "$env:TEMP/trulincpverify/site"
Set-Location ..
foreach($role in 'reviewer','compliance_officer','admin'){ $t=Get-Date; node "$env:TEMP/trulincpverify/run.cjs" $role; "$role exit=$LASTEXITCODE duration=$((Get-Date)-$t)"; if($LASTEXITCODE){exit 1} }
~~~

Both corrective databases returned the expected name, test user, b32c921473ef and zero other sessions before guarded removal. DROP DATABASE succeeded for both. Catalog count zero, original trulin_test still g8b2c6d5e437, internal network one container. Git HEAD 620db27412b2fb82a5fac7595a56fcea90820dd7, index empty, connectivity and diff checks passed. Protected component hashes match Phase 3B.1. No Git state change or spending.

### Open boundaries and founder decisions

CP-04 asynchronous worker execution and CP-05 historical context after permission revocation remain deferred. CP-06 continues to deny ambiguous operations. Founder decisions remain on shared-source remediation authority, mixed-evidence redaction, historical decision visibility and separately approved recovery. No administrative bypass. TR-014, TR-015, TR-018 and TR-019 remain open. No Phase 3B.3 work authorized.

### Proposed dedicated commit manifest (33 paths)

Exclude docker-compose.test.yml, frontend/.phase3b1r-build/, protected components, temporary harnesses, local configuration, secrets and generated outputs.

~~~text
backend/alembic/versions/b32c921473ef_compliance_officer_role.py
backend/app/api/resource_access.py
backend/app/api/v1/claims.py
backend/app/api/v1/conflicts.py
backend/app/api/v1/context.py
backend/app/api/v1/documents.py
backend/app/api/v1/folders.py
backend/app/api/v1/lineage.py
backend/app/api/v1/review.py
backend/app/api/v1/sources.py
backend/app/conflict_engine/detector.py
backend/app/db/repositories/claim_repository.py
backend/app/db/repositories/conflict_repository.py
backend/app/retrieval/engine.py
backend/app/services/chat_service.py
backend/app/services/claim_clustering_engine.py
backend/app/services/conflict_service.py
backend/app/services/folder_service.py
backend/app/services/lineage_service.py
backend/tests/integration/test_phase2_authorization_matrix.py
backend/tests/integration/test_rbac_permissions.py
backend/tests/unit/disposable_db.py
backend/tests/unit/test_auth_tenant_isolation_runtime.py
backend/tests/unit/test_cross_tab_claims_consistency.py
backend/tests/unit/test_disposable_db.py
backend/tests/unit/test_folder_scope_revision.py
backend/tests/unit/test_governance_scope.py
backend/tests/unit/test_resource_workflows.py
docs/AUDIT_FINDINGS.md
docs/DEVELOPMENT_STATUS.md
docs/PHASE_3B2.md
docs/PROJECT_CONTEXT.md
frontend/src/main.jsx
~~~
