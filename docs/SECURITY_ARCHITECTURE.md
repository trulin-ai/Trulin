# Security Architecture

## Trust Boundaries & Fail-Closed Design

1. **Identity, Session & Tenant Scope**
   - Protected routes derive `user_id`, `organization_id`, `role`, and `workspace_id` from authenticated server-validated sessions/tokens rather than caller-supplied identifiers.
   - Revoked or superseded sessions fail closed (`401`). Cross-organization and unauthorized workspace accesses return `403`/`404` without disclosing tenant records or mutating state.
   - Database role/status/conflict enums are reconciled with forward Alembic migrations up to `g4b9d2e3f0c5` (`d18a6c3f907b` â†’ `e29b7d4a1c8f` â†’ `f3a8c1d2e9b4` â†’ `g4b9d2e3f0c5`).

2. **Connector & Document Ownership Isolation**
   - `DocumentRepository.get_or_create_version_with_dedup()` scopes title/`content_hash` deduplication to `(organization_id, source_id)` so separate or reconnected connectors cannot collide across source ownership boundaries.
   - `SyncEngine` independently enforces `doc.organization_id == source.organization_id`, `doc.source_id == source.id`, and workspace folder match before ingestion/extraction.

3. **Answer Verification & Trusted Abstention (No Phrase-Based Bypass, IA-01, IA-05)**
   - `AnswerVerifier.verify()` ([backend/app/services/answer_verifier.py](../backend/app/services/answer_verifier.py)) **never** inspects natural-language text for abstention phrases to authorize `is_verified=True` or bypass citation checks.
   - In `document_qa` mode:
     - Zero citations â†’ always `UNVERIFIED`, `is_verified=False`, `grounding_score=0.0`.
     - Invalid/fabricated `[Source X]` markers â†’ always `CITATION_MISMATCH`, `is_verified=False`.
     - Missing inline citations when evidence exists â†’ emits warning, `is_verified=False`.
     - Numeric/entity assertions are validated strictly against **`cited_text_block`** (never uncited retrieved passages) and require matching number **and** compatible unit/currency.
     - `PARTIALLY_GROUNDED` (including unverified numbers, missing inline markers, or omitted active conflicts) can **never** return `is_verified=True`.
   - `PolicyAnswerSynthesizer.render_markdown()` redacts raw uncited numeric `Section Context` quotes so unrelated sibling clauses cannot leak into verified answer text.
   - In server-controlled `mode == "action_evaluation"`, at most one leading `**Evaluated Action:**` caller-input line is excluded from policy-entity checks; `document_qa` rejects `**Evaluated Action:**` bypasses.
   - Legitimate abstentions are produced strictly by server-controlled evidence evaluation in `ChatService` via `AnswerVerifier.build_application_abstention(status=...)`, emitting deterministic synthesizer text with `is_abstention=True`, `is_verified=False`, `answer_verified=False`, `mcp_eligible=False`, `citations=[]`, and `confidence=0.0`.
   - Frontend display ([frontend/src/utils/verificationDisplay.js](../frontend/src/utils/verificationDisplay.js)) fails closed: missing historical verification metadata renders `VERIFICATION UNAVAILABLE (HISTORICAL)` with `groundingScore=null, isVerified=false, mcpEligible=false`.
   - Adversarial suites: [backend/tests/unit/test_answer_verifier_adversarial.py](../backend/tests/unit/test_answer_verifier_adversarial.py), [frontend/src/utils/verificationDisplay.test.js](../frontend/src/utils/verificationDisplay.test.js).

4. **MCP Execution & Permit Replay Protection**
   - See [MCP_EXECUTION_ASSURANCE.md](MCP_EXECUTION_ASSURANCE.md) for the pre-dispatch durable intent contract (`mcp_execution_records`), single-use permit ledger (`mcp_consumed_permits`), and `RECONCILIATION_REQUIRED` failure model.

5. **Claim Quality & Polarity Preservation**
   - `ClaimQualityNormalizer` preserves explicit `PROHIBITION` modalities and never silently inverts prohibitions (e.g., sublicense bans) into `PERMISSION`.
   - `UniversalGateEvaluator` checks `prior_text_integrity` before quality-gate quarantine so missing/unlocated evidence stays `REJECTED`, and headerless table claims stay `REVIEW_REQUIRED` (ineligible for trusted answers).

6. **Remaining External Security Verifications**
   - Authoritative audit documents (`docs/INDEPENDENT_ENGINEERING_AUDIT.md`, `docs/audits/INDEPENDENT_ACCEPTANCE_AUDIT_2026-12-19.md`, `docs/audits/INDEPENDENT_FINAL_ACCEPTANCE_AUDIT_2026-12-19.md`) are absent from the workspace and remain required for full audit closure.
   - Live SSO/OIDC IdPs, managed PostgreSQL (Neon) TLS/connectivity, live AI providers, live connectors, and real external MCP target enforcement remain unverified locally.

## Integrated verification continuation checkpoint (2026-12-19)

- Actual environment: branch `develop/security-hardening`, HEAD `bf37e1676c7bc30553f6421372c312a1a0622b9a`, working tree remained at 163 porcelain entries before this checkpoint. Docker CLI 29.7.2 and Compose v5.5.0 are installed; Docker Engine named-pipe access is denied in this Codex process. No container/database identity was available and no Docker resource was started, stopped, or removed.
- BrowserStack credentials were present in process environment (values were not read into output or stored). A read-only Automate plan API query returned Free plan, 5 parallel sessions allowed, 0 running, 0 queued. No BrowserStack session or Local tunnel was started because no isolated test application was reachable; no session evidence exists. Existing entitlement only; spend remained â‚¹0.
- Dedicated `backend/.venv` is Python 3.10.0 with Selenium 4.54.0 and browserstack-local 1.2.16. Project container is Python 3.11. Chrome is installed (159.0.8154.110); local Playwright browser inventory could not be read because access to `%LOCALAPPDATA%\ms-playwright\.links` was denied. `backend/.venv/Scripts/python.exe -m pytest backend/tests/e2e/test_smoke_e2e.py -m e2e --collect-only -q` collected all 9 scenarios (exit 0); no scenarios executed. Without `-m e2e`, repository pytest defaults deselect all 9 (exit 1, no tests collected).
- Frontend verification executed in `frontend`: `npm.cmd test` passed 16/16 (exit 0); `npm.cmd run build` passed (exit 0, 7.99s), with Vite's existing large-chunk warning for PDF/vendor assets. `git diff --check` exited 0 with existing LF/CRLF notices.
- No new backend, Selenium runtime, Playwright, migration, database, persistence, or BrowserStack workflow result is claimed. Earlier canonical backend and local cross-browser results remain historical evidence only, not reruns in this checkpoint. The 3 named authoritative audit reports remain absent and explicit evidence blockers.
- Continuation: in normal PowerShell with Docker Engine access, first run `docker version` and `docker compose version`; then execute the isolated Playwright runner using `& .\scripts\run_e2e_isolated.ps1 -ProjectName trulin-e2e-20261219smoke -DisposableDb trulin_test_fresh_2026121919 -Browsers @('chromium','firefox','webkit')`. It refuses collisions and cleans only invocation-owned resources. For Selenium, use isolated test services with an explicitly mapped local disposable PostgreSQL endpoint; set `APP_ENV=test`, matching `TRULIN_DISPOSABLE_DB` and `DATABASE_URL`, then run `backend/.venv/Scripts/python.exe -m pytest backend/tests/e2e/test_smoke_e2e.py -m e2e -vv -ra --tb=short` from the repository root. Set `BROWSERSTACK_TARGETS=chrome:Windows:11` for the first remote smoke only after the isolated app is reachable, then inspect plan usage before adding targets. Never put credentials in commands or artifacts.

## BrowserStack tunnel boundary and latest harness checks (2026-12-19)

- Selenium's isolated runner gives BrowserStack Local a unique invocation identifier and `only=localhost,<random-frontend-port>,0` (the third value marks HTTP). Only the loopback Vite frontend endpoint is allowlisted; its proxy reaches the isolated FastAPI process. The separate PostgreSQL port and all other host ports are omitted. The Selenium fixture requires an explicit nonempty allowlist before it starts Local and stops only the Local object owned by that invocation.
- BrowserStack credentials are loaded from process environment only. Reports omit credentials and redact them from logs and JUnit. Matrix selectors contain no secrets. BrowserStack's plan API does not expose remaining automation minutes; execution beyond one smoke requires explicit founder usage approval after a bounded dry run.
- Current verification did not execute the runner: PowerShell execution policy rejected the invocation, and no bypass was attempted. No BrowserStack tunnel/session or database service was started by this continuation. Synthetic capability resolution, parser, Python syntax and native process helper checks are harness-only evidence, not remote security verification.

## Selenium disposable database connection boundary (2026-12-19)

- The runner accepts only an invocation-owned PostgreSQL Compose service and requires `docker compose port` to resolve its host endpoint to `127.0.0.1` at the selected random port. It confirms internal `current_database()`, then validates process environment and effective Pydantic settings (`APP_ENV=test`, URL host/port/database, and individual PostgreSQL fields) before host-side connectivity.
- It performs a bounded loopback TCP readiness check and authenticates using the application's configured SQLAlchemy asyncpg engine, querying `current_database()` and requiring the invocation database name before Alembic begins. Database URL and credential values are never logged. Any mismatch or refusal aborts before migration.
- Environment variables override the configured dotenv files; the effective settings check detects if child-process inheritance or precedence changes that result. PostgreSQL is not exposed beyond loopback, and the BrowserStack Local allowlist remains only the Vite frontend endpoint.
- These safeguards have non-Docker unit coverage. No PostgreSQL connection or migration ran from this continuation, so the actual founder-reported network refusal remains pending runtime recheck.

## BrowserStack Local Selenium boundary (2026-12-19)

- Credentials are fetched only from process environment variables and are used in memory for the BrowserStack API and WebDriver connection. Log/JUnit sanitization removes known credentials, synthetic test secrets, bearer tokens and common token/password JSON fields.
- BrowserStack Local receives a unique ID per pytest invocation and the exact `only` allowlist `localhost,<invocation-frontend-port>,0`. The remote browser can resolve only the HTTP Vite frontend endpoint through Local. Vite's proxy reaches the FastAPI API locally. PostgreSQL receives a loopback host port for the test runner but that database port is not in the Local allowlist. Do not add `--force-local` or broaden this allowlist.
- Each xdist worker's session fixtures create separate synthetic organizations and users; `loadgroup` keeps a browser target's Selenium session on one worker. Default is one worker. Account plan concurrency is refreshed before launch, requested session/time caps are enforced, and multi-target runs require explicit founder usage confirmation because remaining automation minutes are not exposed by the plan response.
- Mobile/tablet targets are matched against the live Automate catalog and are launchable only when the returned plan name identifies mobile entitlement. A capability in the global catalog alone is not proof of account entitlement. This framework check has not been remotely executed in this workspace.
