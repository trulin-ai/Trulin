# MCP Execution Assurance

## Canonical Governed Tool Execution Contract

`execute_mcp_tool()` in [backend/app/mcp/server.py](../backend/app/mcp/server.py) enforces strict pre-dispatch durable intent before any tool handler executes:

1. **Tool lookup** â€” unknown tool names fail with `ValueError`.
2. **Actor authentication** â€” missing `McpPrincipal` fails closed with `PermissionError`.
3. **Tool & role authorization** â€” enforces `principal.can_use_tool(tool_name)` and `ADMIN_ONLY_TOOLS` membership against `ADMIN_CAPABLE_ROLES` / `is_platform_operator`.
4. **Scope & digest binding** â€” strips reserved caller-supplied keys, resolves `organization_id` / `workspace_id`, and computes canonical SHA-256 `args_hash`.
5. **Pre-dispatch durable intent** â€” inserts a `McpExecutionRecord` (`status="IN_PROGRESS"`, `dispatched_at=now`, optional unique `idempotency_key` and `permit_jti`) into PostgreSQL `mcp_execution_records` (migration `g4b9d2e3f0c5`) inside a savepoint and **commits before dispatching the handler** (`commit_intent=True` by default).
   - If organization validation, DB insert, uniqueness constraint, or commit fails, **the handler is never invoked**.
6. **Handler dispatch** â€” runs only after durable intent is committed.
7. **Outcome recording & crash safety**:
   - Normal completion â†’ writes `UserActivityLog` audit entry and transitions record to `SUCCEEDED` with `verdict` and `completed_at`.
   - `asyncio.TimeoutError` / `asyncio.CancelledError` / `TimeoutError` â†’ transitions record to `RECONCILIATION_REQUIRED` (never silently retried).
   - Deterministic handler exception â†’ transitions record to `FAILED` with sanitized error summary and re-raises.
   - Outcome/audit persistence failure **after** handler dispatch â†’ transitions record to `RECONCILIATION_REQUIRED` and raises `RuntimeError` so callers never mistake an unrecorded side effect for a clean failure or safe retry.

## Execution States (`mcp_execution_records.status`)
| State | Meaning | Safe to Retry Automatically? |
|---|---|---|
| `PREPARED` | Reserved schema default before dispatch | N/A |
| `IN_PROGRESS` | Durable intent committed; handler dispatched or crashed mid-flight | **No** â€” reconcile first |
| `SUCCEEDED` | Handler completed and audit + outcome committed | Idempotent via `idempotency_key` / `permit_jti` |
| `FAILED` | Handler raised a known exception; failure persisted | Inspect error before retry |
| `RECONCILIATION_REQUIRED` | Timeout, cancellation, or outcome persistence failed after possible side effect | **No** â€” manual/reconciliation check required |

## Startup Recovery, Active-Lease Protection & Proxy Fail-Closed Controls (IA-03, IA-04, IA-06)
- **Active-operation lease & heartbeat (IA-04):** `heartbeat_execution(session, exec_id)` refreshes `updated_at` on `IN_PROGRESS` executions. `recover_abandoned_executions()` checks `COALESCE(updated_at, dispatched_at) <= cutoff` with `FOR UPDATE SKIP LOCKED`, protecting legitimate long-running operations (`>300s`) and preventing races across concurrent recovery instances.
- **Automatic startup & periodic recovery (IA-04):** `app.main.lifespan()` runs `recover_abandoned_executions(..., stale_after_seconds=300)` at startup **and** spawns a 60-second periodic background sweep (cancelled cleanly on shutdown).
- **Non-simulated proxy fail-closed (IA-03):** In `mcp_proxy_service.py`, requests with `simulated=False` fail closed (`success=False, permit_token=None, simulated=False, simulated_output=None`) while preserving genuine `guardrail_verdict`; simulated previews always mark `simulated=True`.
- **Sanitized error contracts (IA-06):** `_sanitize_public_mcp_error()` in `backend/app/api/v1/mcp.py` scrubs DB/path/trace details behind correlation IDs (`mcp-...`, `rpc-...`, `res-...`, `prm-...`, `prx-...`) on **both** unexpected exceptions and domain `PermissionError`/`ValueError` messages.

## Limitations
- Trulin does not claim exactly-once external side effects across arbitrary third-party HTTP APIs. External idempotency keys and downstream reconciliation remain required for non-transactional external targets.
- Live external MCP execution against real third-party production systems remains unverified locally.

## Regression Coverage
Fault-injection and concurrency suite: [backend/tests/unit/test_mcp_durable_execution_faults.py](../backend/tests/unit/test_mcp_durable_execution_faults.py) (`13` unique tests)
- Verifies `IN_PROGRESS` row visibility from an independent DB connection during handler execution.
- Verifies intent insert failure results in `handler_invocations == 0`.
- Verifies timeout â†’ `RECONCILIATION_REQUIRED`, low-risk exception â†’ `FAILED`, high-risk exception â†’ `RECONCILIATION_REQUIRED`, post-dispatch audit failure â†’ `RECONCILIATION_REQUIRED`.
- Verifies concurrent duplicate `permit_jti` dispatches exactly once (`1` success, `1` `DuplicateExecutionError`, `invocations == 1`) and duplicate `idempotency_key` never re-dispatches.
- Verifies `recover_abandoned_executions()` directly, via FastAPI `lifespan()` startup sweep, active heartbeat protection (`>300s`), concurrent `FOR UPDATE SKIP LOCKED` single-transition safety, and IA-06 error sanitization.

## Integrated verification continuation checkpoint (2026-12-19)

- Actual environment: branch `develop/security-hardening`, HEAD `bf37e1676c7bc30553f6421372c312a1a0622b9a`, working tree remained at 163 porcelain entries before this checkpoint. Docker CLI 29.7.2 and Compose v5.5.0 are installed; Docker Engine named-pipe access is denied in this Codex process. No container/database identity was available and no Docker resource was started, stopped, or removed.
- BrowserStack credentials were present in process environment (values were not read into output or stored). A read-only Automate plan API query returned Free plan, 5 parallel sessions allowed, 0 running, 0 queued. No BrowserStack session or Local tunnel was started because no isolated test application was reachable; no session evidence exists. Existing entitlement only; spend remained â‚¹0.
- Dedicated `backend/.venv` is Python 3.10.0 with Selenium 4.54.0 and browserstack-local 1.2.16. Project container is Python 3.11. Chrome is installed (159.0.8154.110); local Playwright browser inventory could not be read because access to `%LOCALAPPDATA%\ms-playwright\.links` was denied. `backend/.venv/Scripts/python.exe -m pytest backend/tests/e2e/test_smoke_e2e.py -m e2e --collect-only -q` collected all 9 scenarios (exit 0); no scenarios executed. Without `-m e2e`, repository pytest defaults deselect all 9 (exit 1, no tests collected).
- Frontend verification executed in `frontend`: `npm.cmd test` passed 16/16 (exit 0); `npm.cmd run build` passed (exit 0, 7.99s), with Vite's existing large-chunk warning for PDF/vendor assets. `git diff --check` exited 0 with existing LF/CRLF notices.
- No new backend, Selenium runtime, Playwright, migration, database, persistence, or BrowserStack workflow result is claimed. Earlier canonical backend and local cross-browser results remain historical evidence only, not reruns in this checkpoint. The 3 named authoritative audit reports remain absent and explicit evidence blockers.
- Continuation: in normal PowerShell with Docker Engine access, first run `docker version` and `docker compose version`; then execute the isolated Playwright runner using `& .\scripts\run_e2e_isolated.ps1 -ProjectName trulin-e2e-20261219smoke -DisposableDb trulin_test_fresh_2026121919 -Browsers @('chromium','firefox','webkit')`. It refuses collisions and cleans only invocation-owned resources. For Selenium, use isolated test services with an explicitly mapped local disposable PostgreSQL endpoint; set `APP_ENV=test`, matching `TRULIN_DISPOSABLE_DB` and `DATABASE_URL`, then run `backend/.venv/Scripts/python.exe -m pytest backend/tests/e2e/test_smoke_e2e.py -m e2e -vv -ra --tb=short` from the repository root. Set `BROWSERSTACK_TARGETS=chrome:Windows:11` for the first remote smoke only after the isolated app is reachable, then inspect plan usage before adding targets. Never put credentials in commands or artifacts.
