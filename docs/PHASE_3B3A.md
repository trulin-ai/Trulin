# Phase 3B.3A Resource Authorization and Tenant Isolation

Status: HOLD pending repeat isolated database verification.

## Scope

This phase addresses remaining HTTP resource authorization for audit, decisions, drift, HITL, monitoring, Merkle reports, sources, steward actions, users, webhooks, review artifacts, red-team administration and tenant reset. It reuses authenticated membership, workspace membership, operation permissions, folder scope, claim scope and conflict scope. MCP execution, worker execution, connector redesign, historical revocation, shared-source recovery policy and deployment remain deferred.

## Implemented controls

- Added workspace operation guards and evidence-aware decision filtering in `resource_access.py`.
- Removed caller-controlled organization, actor, role and reviewer authority from the changed routes.
- Scoped source lists and mutations, including bulk sync fail-closed behavior.
- Scoped audit aggregates, exports, lineage, HITL queues, Merkle trees, drift analysis, steward targets, activity records and monitoring metrics.
- Removed webhook and HITL in-memory fallback responses from the changed HTTP paths.
- Prevented tenant-wide demo reset when existing tenant resources are present.
- Restricted offline certification files until an owned workspace report exists.
- Extended the frontend workspace header set to the newly protected resource families.

## Inventory

The registered FastAPI inventory was generated from `app.main.app.routes`. It contained 200 route entries including framework, health, authentication, chat, document, claim, conflict, lineage, MCP, organization, folder, source, governance, audit, HITL, Merkle, review, monitoring and red-team routes. Public framework and health routes are explicitly public. Existing chat, document, folder, claim, conflict, organization, lineage and MCP controls were reviewed as adjacent paths. MCP and worker execution are recorded as deferred.

## Regression evidence

The first focused run reproduced 16 failures across anonymous access, organization and workspace mismatches, source ownership, webhook ownership and aggregate leakage. After the first correction, the focused resource test module reported 16 passing tests. A later adjacent team-access run exposed a schema mismatch where the handler wrote `deactivated` while the migrated PostgreSQL enum accepts `inactive`. The handler and test expectation were aligned with the actual migrated enum and session revocation behavior.

The required repeat run after that correction was blocked by the automatic escalation quota. Therefore no claim of final backend runtime success is made. Python compilation passed and `git diff --check` reported no whitespace errors. Frontend tests passed and the Vite production build exited 0 with the existing chunk-size warning.

## Security invariants

Authenticated organization membership is authoritative. Workspace membership and operation permission are separate checks. Caller-supplied organization IDs, roles, actor IDs, reviewer IDs and nested claim IDs cannot expand access. Mixed or malformed provenance fails closed. Aggregates, pagination and exports use the same scope as direct reads. Rejected mutations must leave persisted state unchanged. Governance permissions do not grant source-management permissions.

## Remaining limitations

TR-018 and TR-019 remain open. Final backend runtime evidence is incomplete because the repeat isolated Compose run was not permitted after the escalation quota was exhausted. Worker, connector, MCP permit and execution, historical conversation revocation, live providers, normal application lifespan and production deployment were not exercised.

## Recommendation

HOLD until the disposable database is available for a complete rerun of the focused resource suite, adjacent security suites, migration identity checks, cleanup checks and authenticated browser verification.
