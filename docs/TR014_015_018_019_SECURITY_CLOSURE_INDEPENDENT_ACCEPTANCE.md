# Independent Acceptance — TR-014, TR-015, TR-018, TR-019 Security Closure

- **Review date:** 2026-12-28
- **Repository baseline:** `main` / `a701a986a96bb1e15dd63a919d05e6e7fbd9efa3`
- **Consolidated verdict:** **PASS — READY FOR FOUNDER COMMIT APPROVAL**
- **Scope:** Independent source, retained-evidence and route-inventory review. This continuation verified the scoped TR-015 correction and updated documentation only; no application source or test file was changed during this review.

## Summary

The retained canonical backend run and artifact hashes remain valid for the reported source and test tree. TR-014, TR-018 and TR-019 are carried forward from the previously completed independent review and retained runtime evidence. The TR-015 correction now inventories the composed FastAPI application, including `documents.batch_router`; its targeted regression passed. It verifies 197 `/v1` policy routes (162 strict and 35 explicitly allowlisted) plus 3 root routes, for 200 policy routes total, and separately checks the exact four built-in documentation routes.

## Finding-by-Finding Review

### TR-014 — Dev identity fallbacks

- `claims.py` now uses `require_authenticated_permission(Permission.CLAIMS_EXTRACT)` and no longer accepts a caller-controlled `user_role` query parameter.
- `require_authenticated_permission` depends on `get_current_user`; the legacy `require_permission` factory delegates to that strict checker. The retained route source scan reports zero router callers of `require_permission(`.
- The retained closure test covers anonymous and viewer attempts with a forged `user_role=admin` hint, plus all three dev-identity endpoints under production configuration with the dev flag set; they are expected to return `401`/`403` as appropriate.
- **Assessment:** no material TR-014 defect found in the reviewed change.

### TR-015 — Route authentication policy matrix

- The closure report’s module counts sum to 196, but `backend/app/api/v1/router.py` includes both `documents.router` and `documents.batch_router`.
- `documents.py` has 19 routes on `router` and one additional route on `batch_router`: `GET /v1/document-batches/{batch_id}/ingestion-status`. The static route-decorator inventory across the 23 modules finds **197 `/v1` routes**. The three root routes are `GET /`, `GET /health`, and `GET /ready`, giving **200 total HTTP routes**.
- The additional batch route is strict-authenticated: its handler takes `scope = Depends(folder_scope)`, queries jobs by the authenticated organization, and constrains the joined folder to the authenticated workspace. It is not an unguarded route.
- The corrected `test_tr015_all_v1_routes_have_strict_auth_or_explicit_allowlist` traverses `app.routes` and included-router effective route contexts, including `documents.batch_router`. It recognizes and checks the exact four built-in FastAPI documentation routes and fails on unexpected or unclassified entries, stale or overlapping allowlist entries, and count mismatches.
- The test explicitly verifies `GET /v1/document-batches/{batch_id}/ingestion-status` is strict-authenticated. Corrected counts are **197 `/v1` routes = 162 strict FastAPI dependency routes + 35 explicitly allowlisted routes**, plus 3 root routes = **200 policy routes**. The `documents` module count is 20. The four built-in documentation routes are checked separately.
- **Targeted evidence:** retained pytest log records `1 passed, 7 deselected in 4.47s`, `PYTEST_EXIT=0`. The inventory summary records `TOTAL_HTTP=200 UNIQUE=200 DUPLICATES=[] V1=197 STRICT=162 ALLOWLISTED=35 ROOT=3` and the batch route above. Test, log and summary SHA-256 values are recorded below and were rechecked against the files.

### TR-018 — Tenant and workspace isolation

- `execute_mcp_resource` rejects a missing principal, derives the organization from that principal, and resolves allowed folders from its workspace scope.
- `context://documents/active` filters documents by principal organization and allowed folders. `context://documents/{did}` filters by document ID and organization and applies `claim_folder_scope` plus `_claim_in_scope`; the latter requires claim and every evidence document to match the principal organization and allowed folder set. `context://audit/health` requires an organization admin or platform operator and passes scoped folders and visible claim IDs to the audit service.
- The new PostgreSQL regression seeds two workspaces and a claim with evidence spanning both. It checks the workspace-one principal cannot see the workspace-two document/claim, non-admin audit denial, and workspace-scoped admin audit output. The retained MCP integration suite also includes organization-B attempts against organization-A context and conflicts.
- Eager loading `Document.source` and falling back to `document_type` fixes the reported `source_type` access error on the two document resources.
- **Assessment:** no material TR-018 defect found in the reviewed change or retained runtime evidence.

### TR-019 — MCP execution contract and replay protection

- JSON-RPC tool calls resolve an MCP token before dispatch, build the principal from the resolved token, apply rate limits and tool authorization, and route execution through `execute_mcp_tool`. A `DuplicateExecutionError` maps to JSON-RPC `-32009` with `_sanitize_public_mcp_error`.
- Permit verification binds signature/key ID, expiry, simulation state, tool, organization, workspace, agent, and argument digest. Consumption uses PostgreSQL `INSERT ... ON CONFLICT (jti) DO NOTHING RETURNING jti`; only the inserted request succeeds. The new concurrent regression expects `[False, True]` and a replay/consumed reason for the loser.
- The retained tests also check duplicate-execution JSON-RPC mapping and that a non-simulated proxy request fails closed without returning a permit or simulated output. The full backend artifact reports zero failures.
- **Assessment:** no material TR-019 defect found in the reviewed change or retained runtime evidence. The report’s caveat that third-party proxy dispatch is not implemented remains accurate and is not represented as an authorization bypass.

## Retained Evidence and Independent Checks

The closure artifact directory is `verify-artifacts/tr-security-closure-20261227/backend-verify/`. Recomputed hashes match the closure report:

- `fingerprint.txt`: `5381651B2D44F0147EC007312F18A5D05E9EC7C50BED30EFDBD77D3C33442261`
- `migrations.log`: `B2216D10468B9DA58CBF44773C3113988A853E77644A9F836484C10ABC22E197`
- `pytest_collect.log`: `11AED1FF5F13A47C70E66C69233D1A2AFDC0E132DF4ABB7265720DC6A36DA71A`
- `pytest_run.log`: `DCF39A40AA3DF23F4AEEBAB7E0278DE653818ECC228574E1AB960DE2E3A03E13`
- `source_manifest.sha256`: `5C3D03E32A793F0710D3B2C22D446D80B22E28232CC792013D7095925E8F685B`

The retained suite reports 1,642 passed, 10 skipped, and 5 subtests; its 1,652-node collection includes all 8 new closure tests. Recomputed current executable-source and test-fixture fingerprints match the run’s `7167BB...A4A5` (412 files) and `EC142D...59C6` (975 files). Retained migration evidence reports head `i6d2e3f4a5b7` and no new upgrade operations. The reported frontend/helper/comparator checks are retained evidence and were not rerun in this targeted review.

The targeted TR-015 pytest was executed in the project virtual environment and passed; no full database-backed suite or unrelated checks were rerun. The artifact fingerprints report executable source `7167BB2772322782D8B042F57C193AD802FA4C61C506E3AB293F0EE5C4D1A4A5` (412 files), test fixtures `48185DF11DA8F305581F591849CF0928E997B37F112EB897162475FE8B81FF3C` (975 files), and test file `D2FCF7642AB9940369F5C01EF22676B336A85B32B309D39F156A969DD187E4B4`. The target pytest log hash is `5B2CB2590535A0959437F3856BEB0A8DE8A4BB7ADB26999C2DCB85E511D9AB31`; the route inventory summary hash is `CB8F9196F1947813337FDE4F04DAACBB68303A20D58A43B4C3C7BA10F48340DF`; `fingerprints.txt` hash is `2C86429B81A6669025D485810BFFC1F874D296CFBED3796569FC3FBF27A9C132`. These artifact hashes were recomputed during this review.

## Repository Integrity and Next Step

At this continuation, HEAD remains `a701a986a96bb1e15dd63a919d05e6e7fbd9efa3`; no files are staged. Only this report and `DEVELOPMENT_STATUS.md` are being updated for the acceptance record. No production access, deployment, spending, or Git operation occurred. The evidence satisfies the outstanding TR-015 acceptance condition. No material blocker remains within this consolidated closure acceptance.
