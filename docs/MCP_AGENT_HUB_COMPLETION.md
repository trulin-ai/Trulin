# MCP and Agent Hub Completion Batch

**Date:** 2026-12-28
**Baseline:** `main` at `1a1a31cd0bfbfb06b514480798e482f27549d0b3` (clean worktree; zero Alembic migrations; ₹0 spend; zero Git state changes)
**Status:** TARGETED CORRECTIONS LOCALLY VERIFIED — READY FOR TARGETED INDEPENDENT ACCEPTANCE (real external third-party tool execution remains disabled/fail-closed; no live external providers contacted)

## 1. Existing Capabilities Retained

The existing MCP, Agent Hub, decision, and HITL architecture was audited and preserved without rebuilding working subsystems:

- **Protocol & Transport (`backend/app/api/v1/mcp.py`, `backend/app/mcp/server.py`):** JSON-RPC 2.0 (`2024-11-05`), SSE transport with per-token concurrent connection caps, manifest/discovery endpoints, 7 governed tools, 5 static resources, 2 resource templates, and 4 governed prompts.
- **Durable Execution & Recovery (`backend/app/mcp/server.py`, `backend/app/main.py`):** Pre-dispatch `McpExecutionRecord` (`IN_PROGRESS` -> `SUCCEEDED` / `FAILED` / `RECONCILIATION_REQUIRED`), idempotency key & `permit_jti` uniqueness constraints, `heartbeat_execution()`, and startup/periodic `recover_abandoned_executions()` using `FOR UPDATE SKIP LOCKED`.
- **Scoped Token Lifecycle (`backend/app/services/mcp_token_service.py`):** PostgreSQL-backed SHA-256 hashed tokens, role/scope/tool grant ceilings, recursive-CTE cascading revocation, org/user status checks, throttled `last_used_at`, and atomic `UserActivityLog` audit records on creation/revocation.
- **Permit Signing & Replay Protection (`backend/app/services/mcp_middleware_service.py`):** HMAC-SHA256 permit keyring with `kid`, `jti`, org/workspace/agent/tool/`args_hash`/`exp`/`simulated` bindings, and PostgreSQL atomic `INSERT ... ON CONFLICT (jti) DO NOTHING`.
- **Tenant & Workspace Isolation:** Strict org/workspace scoping on MCP tools, resources, telemetry (`mcp_telemetry_events`), HITL queues (`hitl_escalations`), decisions (`decision_evaluations`), and webhooks (`webhook_subscriptions`).
- **Fail-Closed Proxy Boundary (`backend/app/services/mcp_proxy_service.py`):** Non-simulated proxy calls (`simulated=False`) continue to return `success=False`, `permit_token=None`, `simulated=False`, `simulated_output=None` while preserving the genuine policy verdict.
- **Rate Limiting & Telemetry:** PostgreSQL fixed-window per-token rate limiter (`mcp_rate_limit_windows`) and durable org-scoped telemetry (`mcp_telemetry_events`).

## 2. Material Defects Discovered

1. **Cross-tenant proxy overwrite & unvalidated outbound URL (`mcp_proxy_service.py`, `api/v1/mcp.py`):** `register_tool()` blindly overwrote `self._tools[scoped.id]` without checking existing organization ownership (enabling Org B to hijack Org A's tool definition), did not validate `endpoint_url` against SSRF/loopback/metadata/userinfo/non-HTTP(S) schemes or credential-bearing query parameters, and emitted no audit event on registration.
2. **Financial guardrail bypasses & crash edge cases (`mcp_middleware_service.py`):** `intercept_tool_call()` parsed amounts with `float(v)` without checking `math.isfinite()` (so `NaN` bypassed `> 2500.0`), did not reject/review negative financial amounts, treated `*_cents` keys as dollars (`amount_cents: 450000` evaluated as `$450,000`), only checked top-level keys (taking the last match rather than the maximum across nested structures), and `scan_arguments_for_threats()` called `json.dumps(arguments)` without `default=str`.
3. **JSON-RPC resource/prompt error code flattening (`api/v1/mcp.py`):** `resources/read` flattened `PermissionError` and `ValueError` to generic `-32000`, and `prompts/get` flattened `PermissionError` to `-32602`.
4. **HITL hardcoded compliance rate, missing audit trail, and self-approval gap (`api/v1/hitl.py`):** `get_hitl_summary()` returned hardcoded `compliance_rate = 100.0` even when 100% of escalations were `PENDING`; `resolve_escalation()` wrote no `UserActivityLog` audit record; and callers could `APPROVE` their own escalated actions.
5. **Decision-triggered webhook SSRF / env-proxy / redirect gaps (`api/v1/webhooks.py`, `services/webhook_service.py`):** Webhook create/update accepted arbitrary URLs (including loopback/metadata/userinfo/non-HTTP(S)), and `dispatch_single_webhook()` used raw `httpx.AsyncClient(timeout=5.0)` without DNS pinning, `trust_env=False`, `follow_redirects=False`, or explicit TLS verification, and returned raw exception text.
6. **Frontend HITL auth omission & misleading copy (`HitlEscalationModal.jsx`):** All 4 `fetch()` calls omitted the `Authorization: Bearer` header (causing `401` on authenticated sessions), `canResolve` omitted `compliance_officer` (mismatching `Permission.CONFLICTS_RESOLVE`), errors were swallowed silently, coverage defaulted to `100% Compliant`, and resolutions claimed `(Cryptographically Signed)`.
7. **Frontend MCP Hub placeholders, silent errors, & stale badge (`McpIntegrationStudio.jsx`):** Initial state contained hardcoded fake `invocationResult` (`94.8` / `147` claims) and fake `telemetryStats`, terminal headers/footers showed hardcoded `200 OK` / `45 ms` / `450 ms`, non-2xx responses across fetch/resource/prompt/revoke/proxy/intercept handlers were silently dropped, telemetry displayed `"In-Memory Ring Buffer (300 events)"` instead of PostgreSQL `mcp_telemetry_events`, and `handleExecuteMcp` fell back to a hardcoded demo org UUID.

## 3. Corrections Implemented

- **`backend/app/services/mcp_proxy_service.py`:** Enforced non-empty trimmed `tool_id`, cross-tenant ownership protection (raises `PermissionError` when an existing tool belongs to another org), and `_validate_proxy_endpoint_url()` using `validate_outbound_url(..., resolve_dns=False, allow_userinfo=False)` plus regex rejection of credential-bearing query parameters (`api_key`, `token`, `secret`, `password`, etc.).
- **`backend/app/api/v1/mcp.py`:** Mapped `PermissionError` -> `403` and `ValueError`/`OutboundNetworkError` -> `400` in `POST /v1/mcp/proxies`, persisted `mcp_proxy:registered` audit log entries in PostgreSQL, and mapped `PermissionError`/`ValueError` cleanly in JSON-RPC `resources/read` (`-32003` / `-32002`) and `prompts/get` (`-32003` / `-32602`).
- **`backend/app/services/mcp_middleware_service.py`:** Added `default=str` to `scan_arguments_for_threats()`; added recursive `_extract_financial_amounts()` normalizing `*_cents` to dollars, returning the max positive dollar amount, and detecting non-finite (`NaN`/`Inf`) and negative amounts. Non-finite values fail closed to `BLOCK` (`TIER_4_DANGEROUS`); negative amounts route to `REQUIRE_REVIEW` for non-finance/admin roles.
- **`backend/app/api/v1/hitl.py`:** Computed honest adjudication coverage `round(((approved + rejected) / total) * 100.0, 1) if total > 0 else 0.0`; blocked self-`APPROVE` (`403` Separation of Duties) while permitting self-`REJECT`; atomically persisted `hitl_escalation:resolved` `UserActivityLog` entries in the same DB transaction.
- **`backend/app/api/v1/webhooks.py` & `backend/app/services/webhook_service.py`:** Validated webhook URLs on create/update via `validate_outbound_url(..., resolve_dns=False)` (`400` on invalid/SSRF URL); hardened `dispatch_single_webhook()` with `resolve_and_pin_outbound_url(..., resolve_dns=True)`, `_build_pinned_request_target()`, `follow_redirects=False`, `verify=True`, `trust_env=False`, and sanitized error reporting.
- **`frontend/src/components/HitlEscalationModal.jsx`:** Added `getAuthHeaders()` across all 4 `fetch()` calls, aligned `canResolve` with backend `Permission.CONFLICTS_RESOLVE` (`admin`, `reviewer`, `compliance_officer`), added `loadError` UI banner, replaced hardcoded `100% Compliant` with `OVERSIGHT COVERAGE` (`% Reviewed` / `—`), and removed the inaccurate `(Cryptographically Signed)` claim.
- **`frontend/src/components/McpIntegrationStudio.jsx`:** Replaced fake initial `invocationResult`/`telemetryStats` with honest empty/zero states, wired explicit error banners/toasts and `revokingTokenId` loading state across handlers, rendered actual HTTP status, `Simulated` / `Fail-Closed` badges, and real `latency_ms`/`execution_ms`, updated telemetry badge to `mcp_telemetry_events (PostgreSQL)`, added empty states for telemetry/tokens, and removed the hardcoded demo org fallback from `handleExecuteMcp`.

## 4. Changed Files

**Modified (8):**
- `backend/app/api/v1/hitl.py`
- `backend/app/api/v1/mcp.py`
- `backend/app/api/v1/webhooks.py`
- `backend/app/services/mcp_middleware_service.py`
- `backend/app/services/mcp_proxy_service.py`
- `backend/app/services/webhook_service.py`
- `frontend/src/components/HitlEscalationModal.jsx`
- `frontend/src/components/McpIntegrationStudio.jsx`

**Added (1 test file + this report):**
- `backend/tests/integration/test_mcp_agent_hub_completion.py` (6 persisted PostgreSQL integration/security regressions)
- `docs/MCP_AGENT_HUB_COMPLETION.md`
- `docs/DEVELOPMENT_STATUS.md` (updated with prepended entry)

**Protected components (verified unchanged via SHA-256):**
- `frontend/src/components/CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`
- `frontend/src/components/PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`

## 5. Test Results & Verification Artifacts

All verification runs used fresh disposable local infrastructure only (no production/dev DBs, no external providers, ₹0 spend):

- **Python syntax check:** `py_compile` on all 7 modified/added Python files → `PY_COMPILE_EXIT=0`.
- **Canonical Docker backend verification (`trulin-verify-mcpcomp3-20261228`, DB `trulin_test_fresh_2612281525`, invocation `e6709c767d6e4982b1ad1bb5d76e123d`):**
  - `MIGRATIONS_EXIT=0` (`No new upgrade operations detected.`, Alembic head `i6d2e3f4a5b7`).
  - `COLLECT_EXIT=0` (`1,673` collected nodes, incl. 6 new regressions in `test_mcp_agent_hub_completion.py`).
  - `PYTEST_EXIT=0`: **`1,663 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests passed in 195.64s`**.
  - Fingerprints: `EXEC_SOURCE_SHA256=4139D1E4CD5CA9139FA2D1CC15DE2CFAAC7D410F349BCE235D80AAB23DF24FEE` (`412` files), `TEST_FIXTURE_SHA256=DE8ADE0C79A9867A40CE74E93CE38531FB5D217412FF182B3909BCF7A98E9825` (`977` files), `SOURCE_CONTENT_SHA256=BD4F84381E34B4B9B299279A74AE949AE0D91FE38715D96EC98B961DA663636A` (`1463` files), `TEST_INVENTORY_SHA256=2946C53B2375138706A40BAE15C55C4A0E2630A926BB971CC2474E5C831E3CF4`.
  - Artifacts:
    - `verify-artifacts/mcp-agent-hub-20261228/backend-verify-3/fingerprint.txt` (`ECD3C7234F79823927E1891F89A7F77F98717FC7ADD1B43937AAC3105E333E07`)
    - `verify-artifacts/mcp-agent-hub-20261228/backend-verify-3/migrations.log` (`B54C7D1CC7C612CDCC19DBC59A2C555A1FA272FE4BC4D46A8D947EDE41F1F536`)
    - `verify-artifacts/mcp-agent-hub-20261228/backend-verify-3/pytest_run.log` (`AF42B54ECDD9F8756B70EAF3CA515BAE310BFDE19C21439402A56839C358382D`)
- **Frontend tests & production build:**
  - `npm.cmd test`: **`20/20` passed** (`FE_TEST_EXIT=0`).
  - `npm.cmd run build`: **`1,908` modules in `22.33s`** (`FE_BUILD_EXIT=0`; existing `pdf-vendor` `500.16 kB` chunk warning unchanged).
- **Real Chrome browser-to-disposable-backend E2E (`trulin-e2e-mcpcomp-20261228`, DB `trulin_test_fresh_2612281555`):**
  - `MCP_BROWSER_E2E_EXIT=0`, `passed: true`, `pageErrors: []`, `http5xx: []`.
  - Passed checks: `api_login`, `mcp_hub_loaded`, `no_fake_steward_result`, `honest_empty_terminal`, `token_created_once_banner`, `token_revoked_ui`, `telemetry_postgres_badge`, `sandbox_honest_banner`, `no_fake_proxy_latency`.
  - Artifact: `verify-artifacts/mcp-agent-hub-20261228/browser/mcp-hitl-browser-report.json` (`A8154FE9F2A9748A071CE99E8BE270421C2DBEA91522AD81D865950032CFD45E`).
- **Cleanup & integrity:** `CONTAINERS=0 NETWORKS=0 VOLUMES=0 IMAGES=0` for `*mcpcomp*`, `TOKEN_FILES_COUNT=0`, `STAGED=0`, `git diff --check` exit `0`.

## 6. Remaining External Dependencies & Production Blockers

1. **Real external proxy tool execution remains intentionally disabled (fail-closed):** `mcp_proxy_service.py` stores proxy definitions in-memory (lost on restart) and does not execute real outbound third-party actions (Stripe, PostgreSQL, GitHub, Slack, AWS). Persistent DB storage, encrypted external credential binding, and authorized sandbox qualification are required before enabling live third-party tool execution.
2. **HITL browser modal interaction not triggered in E2E script:** `hitl_modal_opened: false` because the HITL modal trigger was not exposed on the `/integrations/overview` view. HITL auth, honest coverage, SoD self-approval (`403`), cross-tenant isolation (`404`), duplicate conflict (`409`), and atomic `UserActivityLog` persistence are verified via persisted PostgreSQL integration tests; a dedicated UI click-path check can be added in a subsequent UI E2E batch.
3. **Stale documentation string:** `frontend/src/data/docsContent.js:310` still states telemetry reads from an in-memory ring buffer (300 events); update in a follow-up docs pass alongside a frontend rebuild.
4. **Pre-existing external skips & MongoDB qualification:** The 10 existing backend skips (2 pre-seeded DB, 7 missing external corpora, 1 optional `browserstack.local`) and MongoDB's real-provider qualification blocker from prior batches remain unchanged.
5. **No dedicated Agent CRUD API:** `agents` records are created implicitly by org/retrieval flows rather than via a dedicated `/v1/agents` CRUD router; MCP credentials (`/v1/mcp/tokens`) remain the authoritative agent identity lifecycle in this baseline.

## 7. Readiness for Independent Acceptance

See Section 8 below for the targeted corrections resolving the three material findings from [MCP_AGENT_HUB_INDEPENDENT_ACCEPTANCE.md](MCP_AGENT_HUB_INDEPENDENT_ACCEPTANCE.md), plus the bonus `HitlEscalationModal` role-prop bug fix, `docsContent.js` telemetry update, full HITL Chrome E2E pass, and retained raw Docker cleanup listing.

## 8. Targeted Corrections (2026-12-28)

Resolved all three material findings from [MCP_AGENT_HUB_INDEPENDENT_ACCEPTANCE.md](MCP_AGENT_HUB_INDEPENDENT_ACCEPTANCE.md) plus the three small outstanding items (and one additional UI bug uncovered during HITL browser E2E).

### Pre-fix Reproduction (`verify-artifacts/mcp-agent-hub-targeted-20261228/pre_fix_repro.log`, SHA-256 `E0C613AB53CC446CA92D579AB1E670C8683AD81560B00E46FBC15444B851EF6B`)
- `FINDING_1_PRE_FIX verdict=PERMIT liability=0.0` for `{"items": [{"refund_amount": 2000}, {"refund_amount": 2000}]}`.
- `FINDING_2_PRE_FIX ok_at_exact_exp=True reason=Valid permit token` at `now == exp` (`1060.0 == 1060`).
- `FINDING_3_PRE_FIX schema_fields=['approved_count', 'eu_act_compliance_rate', 'pending_count', 'rejected_count', 'total_count', 'total_liability_prevented_usd']`.

### Corrections Applied
1. **Fix 1 — Aggregate financial exposure (`backend/app/services/mcp_middleware_service.py`):** Replaced max-item logic with `_evaluate_financial_exposure()` using exact `decimal.Decimal` arithmetic. Sums nested line items/arrays (incl. raw scalar amount lists and mixed dollar/`*_cents` fields), prevents double-counting when parent `total`/`subtotal` or dollar/`*_cents` pairs agree, flags inconsistent declared totals / conflicting pairs / excessive nesting / malformed structures for `REQUIRE_REVIEW` using conservative exposure (`max(declared, itemized)`), flags mixed currencies (all roles) and non-USD currencies (non-finance/admin) for `REQUIRE_REVIEW`, never lets negative amounts offset positive exposure, and fails closed to `BLOCK` on `NaN`/`Infinity`. Exact threshold boundaries: `$2,500.00` permits; `$2,500.01` requires review.
2. **Fix 2 — Exact permit expiration (`backend/app/services/mcp_middleware_service.py`):** Updated `verify_permit_token()` to validate finite numeric `exp` and reject when `exp_val <= time.time()` (single captured clock comparison). Enforced across `verify_permit_token()`, `consume_permit_and_verify()`, `POST /v1/mcp/permits/verify`, and `SandboxLedgerTool`.
3. **Fix 3 — API contract rename (`backend/app/schemas/hitl.py`, `backend/app/api/v1/hitl.py`, `frontend/src/components/HitlEscalationModal.jsx`):** Replaced `eu_act_compliance_rate` with `adjudication_coverage_rate`, explicitly documented as `(approved_count + rejected_count) / total_count * 100.0` (`0.0` when `total_count == 0`) — an operational adjudication coverage ratio, **not** regulatory compliance or EU AI Act certification. Zero remaining `eu_act_compliance_rate` references exist in `backend/` or `frontend/`.
   - **Breaking API contract change:** `GET /v1/hitl/summary` now returns `adjudication_coverage_rate` instead of `eu_act_compliance_rate`.
4. **Additional UI bug caught & fixed during browser E2E (`frontend/src/components/HitlEscalationModal.jsx`):** The modal previously destructured `currentRole` from `useAuth()`, but `AuthContext` exports `effectiveRole` — leaving the adjudication controls permanently disabled (`disabled`) for every role in the browser. Fixed to `const { effectiveRole, user } = useAuth(); const currentRole = (effectiveRole || user?.role || '').toLowerCase();`.
5. **Stale telemetry docs fixed (`frontend/src/data/docsContent.js`):** Updated `Audit Events & Telemetry` copy to accurately reflect PostgreSQL `mcp_telemetry_events` and `user_activity_logs` persistence.

### Fresh Verification Evidence (Targeted Batch)
- **Syntax & grep:** `py_compile` exit `0`; zero `eu_act_compliance_rate` matches in `backend/` or `frontend/`.
- **Canonical Docker backend (`trulin-verify-mcptgt-20261228`, DB `trulin_test_fresh_2612281620`, invocation `14acfcc19ca546f380cf96ebebe90d4d`):**
  - `MIGRATIONS_EXIT=0` (`No new upgrade operations detected.`, head `i6d2e3f4a5b7`).
  - `COLLECT_EXIT=0` (`1,674` nodes incl. new `test_middleware_aggregate_financial_exposure_double_count_and_boundaries` plus expanded boundary tests for permit expiry and `adjudication_coverage_rate`).
  - `PYTEST_EXIT=0`: **`1,664 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests passed in 166.38s`**.
  - Fingerprints: `EXEC_SOURCE_SHA256=7D08A59C05CD5C764AD6CB4791160E0764B0D80FB143E5CD406C8D0702CBF42D` (`412` files), `TEST_FIXTURE_SHA256=BA92AF2CBD709E2FB285F75714826165523AC8514F06A3F0008536660E80A233` (`977` files), `SOURCE_CONTENT_SHA256=9BE99EEE899AF8CDD07E1F6F40A4DBF7A1C0CF6A2FC2720FCA9C9E090CC7328A` (`1,465` files), `TEST_INVENTORY_SHA256=907877DF7C4B1527A1CFA0FD95099BA1F8F6FFD8BF86965B95CFF7CE4DADFE88`.
  - Artifacts:
    - `verify-artifacts/mcp-agent-hub-targeted-20261228/backend-verify/fingerprint.txt` (`2286DA3CEECE74BD1B31943572BAD087AE878503B81E415CEB4FA88D2D0227DF`)
    - `verify-artifacts/mcp-agent-hub-targeted-20261228/backend-verify/migrations.log` (`1CA4EE19E08B1DB049C6F985B6A7DB06BCF59908058DD80E0E98037EEF38FC45`)
    - `verify-artifacts/mcp-agent-hub-targeted-20261228/backend-verify/pytest_run.log` (`B1ED8ACCAFDC2153336E281CB8F13D5AAAFD376E3C0609A067254EA2C2632149`)
- **Frontend tests & production build (after `HitlEscalationModal.jsx` `effectiveRole` fix):**
  - `npm.cmd test`: **`20/20`** (`FE_TEST_EXIT=0`).
  - `npm.cmd run build`: **`1,908` modules in `21.64s`** (`FE_BUILD_EXIT=0`; existing `pdf-vendor` `500.16 kB` warning unchanged).
- **Real Chrome HITL modal + docs browser E2E (`trulin-e2e-hitltgt3-20261228`, DB `trulin_test_fresh_2612281645`):**
  - `HITL_BROWSER_E2E_EXIT=0`, **`passed: true`**, `15/15` checks passed, `pageErrors: []`, `http5xx: []`.
  - Opened modal via real `HomeOverview` `Decide →` trigger, verified all 5 `/v1/hitl/` requests carried `Authorization: Bearer` with HTTP `200`, verified `adjudication_coverage_rate` transitioned `0` → `100` (zero `eu_act_compliance_rate`), verified `AUDITOR RESOLUTION RECORD` rendered without `(Cryptographically Signed)`, and verified updated `docsContent.js` PostgreSQL telemetry text in `/docs`.
  - Artifact: `verify-artifacts/mcp-agent-hub-targeted-20261228/browser/hitl-modal-browser-report.json` (`032F4932C0D9FDFF25C0003786854639761D83EB3CB431762159F7FEDF0801C8`).
- **Retained raw Docker cleanup listing:** `verify-artifacts/mcp-agent-hub-targeted-20261228/docker_cleanup_listing.txt` (`CEBBCC60923D61F78DBF9D9878C8F7A4083E07D89D4AB3AB75D9A74129BC857A`) — `EXIT=0 MATCH_COUNT=0` across `ps -a`, `network ls`, `volume ls`, and `images` for `mcpcomp|mcptgt|hitltgt`.
- **Integrity:** `TOKEN_FILES_COUNT=0`, `STAGED=0`, `git diff --check` exit `0`, protected component SHA-256 hashes unchanged (`CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`; `PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`).

### Reused Unchanged Evidence
- Prior real-Chrome MCP Hub E2E (`verify-artifacts/mcp-agent-hub-20261228/browser/mcp-hitl-browser-report.json`, SHA-256 `A8154FE9F2A9748A071CE99E8BE270421C2DBEA91522AD81D865950032CFD45E`) remains valid for `McpIntegrationStudio.jsx` (unchanged in this targeted pass).

### Remaining Limitations
- Real external MCP proxy execution remains intentionally disabled/fail-closed (in-memory registry, no encrypted provider credentials, no live qualification).
- Dedicated `/v1/agents` CRUD API remains a future capability.
- 10 pre-existing backend skips and MongoDB real-provider qualification blocker remain unchanged.

## 9. Final Financial Guard Correction (2026-12-28)

Resolved the final material finding from [MCP_AGENT_HUB_INDEPENDENT_ACCEPTANCE.md](MCP_AGENT_HUB_INDEPENDENT_ACCEPTANCE.md) (unparseable values under recognized monetary keys silently treated as zero exposure and returning `PERMIT`). Zero frontend files were modified.

### Pre-fix Reproduction (`verify-artifacts/mcp-agent-hub-final-guard-20261228/pre_fix_repro.log`, SHA-256 `2D4D2C6A4FF6B696203F3BD26421BDCA9EAA6018048428F85CE92BC6F22F5788`)
All 8 malformed payloads returned `verdict=PERMIT liability=0.0`:
- `{"amount": "not-a-number"}`, `{"items": [{"refund_amount": "bad"}]}`, `{"items": [{"refund_amount": 100}, {"refund_amount": "bad"}]}`, `{"amount_cents": "12abc"}`, `{"amount": True}`, `{"amount": None}`, `{"amount": ""}`, and `{"total": "bad", "items": [{"amount": 100}, {"amount": 200}]}`.

### Correction Implemented (`backend/app/services/mcp_middleware_service.py`)
- Set `ev.has_ambiguous_structure = True` whenever a recognized monetary field or raw monetary array element fails to parse as a finite `Decimal` (explicitly covering `null`, booleans, empty/whitespace strings, comma-formatted/non-numeric strings, unsupported objects, and empty/non-monetary nested dicts/lists).
- Valid positive exposure continues to accumulate alongside ambiguity flags, and `has_ambiguous_structure` routes to `REQUIRE_REVIEW` (no permit token issued) for **every** role (`support`, `finance`, `admin`).
- Excluded non-monetary metadata suffixes (`_id`, `_ids`, `_reason`, `_status`, `_type`, `_method`, `_code`, `_currency`, `_name`, `_description`, `_note`, `_notes`, `_date`, `_at`, `_time`, `_timestamp`, `_url`, `_email`, `_flag`, `_enabled`) from `_is_monetary_key()` so legitimate fields like `charge_id: "ch_3MtwL24JyNd9"` and `refund_reason: "duplicate"` do not trigger false positives.
- Preserved exact `Decimal` precision, aggregate summation, double-counting prevention, currency validation, negative-amount handling, `NaN`/`Infinity` blocking, and `$2,500.00` / `$2,500.01` thresholds.

### Fresh Verification Evidence
- **Added regression (`backend/tests/integration/test_mcp_agent_hub_completion.py`):** `test_middleware_malformed_monetary_values_fail_closed` covers 23 malformed payloads across `support`, `finance`, and `admin` roles (69 assertions proving `verdict in ("REQUIRE_REVIEW", "BLOCK")` and `permit_token is None`), plus valid transactions below (`$2,499.99`), at (`$2,500.00`), and above (`$2,500.01`) the threshold and metadata fields (`charge_id`, `refund_reason`, `amount: 0`).
- **Syntax check:** `py_compile` exit `0`.
- **Canonical Docker backend (`trulin-verify-mcpfg-20261228`, DB `trulin_test_fresh_2612281655`, invocation `baddb82eb0104fd28923b86744411c80`):**
  - `MIGRATIONS_EXIT=0` (`No new upgrade operations detected.`, Alembic head `i6d2e3f4a5b7`).
  - `COLLECT_EXIT=0` (`1,675` collected nodes).
  - `PYTEST_EXIT=0`: **`1,665 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests passed in 168.50s`**.
  - Fingerprints: `EXEC_SOURCE_SHA256=E9E386A4FE7130B5FAF7DE08E1D38B3B065DA036DCA8D51A261D19E778D4AC13` (`412` files), `TEST_FIXTURE_SHA256=4E18873AF012A5E685B0E3EB750D9BBBF9BCF83239530B9FF39BFE05AAA9DF2E` (`977` files), `SOURCE_CONTENT_SHA256=BF06439401A3C1644CF5B9C7B8A9426E3CD99EA154228F1BC755BFF916056329` (`1,465` files), `TEST_INVENTORY_SHA256=B6F07F421AFC1C08E9BA0E57D92BF944B31CB022CBAF9C9B51F09900F765CAE1`.
  - Artifacts:
    - `verify-artifacts/mcp-agent-hub-final-guard-20261228/backend-verify/fingerprint.txt` (`F3724BB2066ECF60E0956DFEC160E79C2485224E6C19F85CCA8E912E7566230F`)
    - `verify-artifacts/mcp-agent-hub-final-guard-20261228/backend-verify/migrations.log` (`5FE7CA602EE257549D345EE155D8753FC06D44B24043679A0613942CCAC171B1`)
    - `verify-artifacts/mcp-agent-hub-final-guard-20261228/backend-verify/pytest_run.log` (`55B29DB94AE7307FBB1363AAF784BACD0F77EE670AA6E242C72BFF5953C1A761`)
- **Retained raw Docker cleanup listing:** `verify-artifacts/mcp-agent-hub-final-guard-20261228/docker_cleanup_listing.txt` (`144584776B9EF6629F06A366B0D076E311D7E52892F0AE52FA038B9995F97E49`) — `EXIT=0 MATCH_COUNT=0` across `ps -a`, `network ls`, `volume ls`, and `images` for `mcpcomp|mcptgt|hitltgt|mcpfg`.
- **Integrity:** `TOKEN_FILES_COUNT=0`, `STAGED=0`, `git diff --check` exit `0`, protected hashes unchanged (`CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`; `PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`).

### Reused Unchanged Evidence
- Frontend tests (`20/20`), production build (`1,908` modules), HITL modal + docs Chrome E2E (`hitl-modal-browser-report.json`, SHA-256 `032F4932C0D9FDFF25C0003786854639761D83EB3CB431762159F7FEDF0801C8`, `15/15`), and MCP Hub Chrome E2E (`mcp-hitl-browser-report.json`, SHA-256 `A8154FE9F2A9748A071CE99E8BE270421C2DBEA91522AD81D865950032CFD45E`) are unchanged because zero frontend files were modified in this pass.
