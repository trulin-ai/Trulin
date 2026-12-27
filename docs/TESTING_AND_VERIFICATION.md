# Testing and Verification Guide

## Durable Performance Benchmark Suite (Batch 1)

Version-controlled benchmark infrastructure lives in `benchmarks/performance/batch1/` (see `benchmarks/performance/batch1/README.md`). Pinned baseline commit: `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`. Run on disposable PostgreSQL only:

```powershell
.\benchmarks\performance\batch1\run.ps1 -PooledOnly
```

Negative-control semantic equivalence check (no Docker required; 12 controls, zero global field stripping):

```powershell
python benchmarks/performance/batch1/compare_responses.py --self-test
```

## Durable Multi-Org Auth Freshness Chrome E2E (`PB1-F01`–`PB1-F03`)

Provisions an invocation-owned disposable PostgreSQL + FastAPI (`MockLLMProvider`) + Vite preview stack with a legitimate 2-organization synthetic user (`backend/scripts/seed_pb1_multiorg_e2e.py`) and runs `frontend/e2e/pb1_security_and_multiorg.mjs`:

```powershell
.\scripts\run_pb1_browser_e2e.ps1
```

## Canonical Backend Verification Procedure

Both engineers and automated reviewers should execute the exact same reproducible command using only disposable PostgreSQL 16 + pgvector containers (no dev/prod databases, no ad-hoc Docker volume flags):

```powershell
# PowerShell (Windows)
.\scripts\verify_backend.ps1 `
  -ProjectName "trulin-verify-run1" `
  -DisposableDb "trulin_test_fresh_2026121911" `
  -OutputDir "verify-artifacts\run1"
```

### What `scripts/verify_backend.ps1` Enforces
1. Validates `DisposableDb` against `^trulin_test_(?:cp|local|ci|fresh)_[0-9]{6,12}$`.
2. **IA-07 collision safety:** Auto-generates a unique Compose project name (`trulin-verify-YYYYMMDDHHmmss-<6hex>`) unless explicitly supplied, checks for pre-existing containers/networks/volumes with that prefix, and aborts with exit `2` without mutating any Docker resources on collision.
3. **IA-08 complete mounted-input fingerprint:** Records `git_branch.txt`, `git_head.txt`, `git_status.txt`, `GIT_STATUS_SHA256`, `source_manifest.sha256`, and deterministic `SOURCE_CONTENT_SHA256` across `backend/app`, `backend/alembic`, `backend/tests`, `backend/scripts`, `frontend/src`, `frontend/e2e`, `research/`, `docs/`, manifests, Dockerfiles, and scripts (excluding caches, logs, `.env`, `node_modules`, `.phase3b1r-build`, browser/verify artifacts).
4. Builds `backend/Dockerfile.test`, records `IMAGE_ID`, and starts an isolated internal-network `pgvector/pgvector:pg16` tmpfs container (`docker-compose.test.yml`).
5. Captures exact `python --version` and `pip freeze` output (`pip_freeze.txt`).
6. Runs `alembic upgrade head && alembic current && alembic check` (`migrations.log`).
7. Captures full non-browser collection inventory and computes `TEST_INVENTORY_SHA256` (`pytest_collect.log`).
8. Runs `python -m pytest tests --ignore=tests/e2e -rs --tb=short --junitxml=/tmp/junit.xml -q` (`pytest_run.log`).
9. Tears down **only** the Compose project stack created by that invocation (`$stackCreated`-guarded `down -v`).

### Read-Only Test Mounts in `docker-compose.test.yml`
Production Docker images (`backend/Dockerfile`) intentionally exclude test corpora and research scripts. The test runner (`docker-compose.test.yml`) mounts these read-only:
- `./backend/tests:/app/tests:ro`
- `./backend/scripts:/app/scripts:ro` (includes `scripts/baseline/malformed_31_inventory.json`)
- `./docs:/docs:ro` and `./docs:/app/docs:ro`
- `./research:/research:ro` and `./research:/app/research:ro` (includes `research/evaluation/benchmark_harness.py`)

### Excluded `tests/e2e` Classification
`backend/tests/e2e/test_smoke_e2e.py` is a Selenium browser test suite requiring ChromeDriver, Selenium, and live running frontend/backend servers. It is excluded from the headless pytest image (`--ignore=tests/e2e`) and superseded locally by Playwright (`frontend/e2e/authenticated_workflows.spec.js`).

### Selenium smoke suite and BrowserStack

The Selenium file contains nine scenarios and must be selected explicitly with `-m e2e` because `backend/pytest.ini` excludes E2E tests by default. The runner uses `backend/.venv/Scripts/python.exe`, provisions an invocation-specific PostgreSQL 16/pgvector container, validates its live `current_database()` identity, migrates it, and starts FastAPI plus Vite on loopback-only ports with `APP_ENV=test` and `LLM_PROVIDER=mock`. The fixtures accept these runner-owned application URLs and do not start duplicate services. The optional browser dependencies are declared in `backend/requirements-e2e.txt`.

### Isolated Selenium runner commands

Run these from the repository root in normal Windows PowerShell with Docker Engine available. The runner chooses unique Compose/database names and unused loopback ports, refuses Docker/report-directory collisions before provisioning, records sanitized logs/JUnit/session evidence under `verify-artifacts\selenium\<project>`, and removes only its Compose project and application processes in `finally`. `-KeepStack` retains the invocation-owned PostgreSQL Compose project for inspection. BrowserStack credentials must already be present in the process environment; do not put credential values in commands or reports.

Local Chrome, all nine Selenium scenarios:

```powershell
& .\scripts\run_selenium_isolated.ps1 -Mode Local
```

BrowserStack Chrome smoke, one greeting scenario (run this before the full remote suite):

```powershell
if (-not $env:BROWSERSTACK_USERNAME -or -not $env:BROWSERSTACK_ACCESS_KEY) { throw "Set BrowserStack credentials in the process environment first." }
& .\scripts\run_selenium_isolated.ps1 -Mode BrowserStack -BrowserStackSmoke
```

BrowserStack Chrome, all nine scenarios:

```powershell
if (-not $env:BROWSERSTACK_USERNAME -or -not $env:BROWSERSTACK_ACCESS_KEY) { throw "Set BrowserStack credentials in the process environment first." }
& .\scripts\run_selenium_isolated.ps1 -Mode BrowserStack
```

BrowserStack Local is restricted with its `--only` allowlist to the invocation's loopback Vite frontend port. The browser reaches FastAPI only through that frontend's `/v1` proxy; the backend and PostgreSQL ports are not allowed through the tunnel. Local mode clears BrowserStack variables only in the child PowerShell process environment during execution, then restores their prior values. Reports record the mode, selection, duration, exit codes, sanitized JUnit/log output and BrowserStack session IDs without credentials. BrowserStack remote execution uses the existing account entitlement and does not request or initiate paid upgrades.

The document download scenario asserts the parsed download URL remotely; local filesystem download inspection is local-only.

Current Selenium-to-Playwright reconciliation:

| Selenium scenario | Selenium test | Existing Playwright equivalent | Latest evidence |
|---|---|---|---|
| Greeting | `test_e2e_greeting_returns_reply_with_zero_citations` | None | Not run in this session |
| Verified Q&A | `test_e2e_verified_qa_renders_answer_badge_and_citation_card` | `authenticated multi-org workflow...` has a chat submission but no equivalent answer/citation assertion | Not reconciled by an executed equivalent |
| Citation navigation | `test_e2e_clicking_citation_shows_evidence_span` | None | Not run in this session |
| Unsupported abstention | `test_e2e_unsupported_question_shows_abstention_with_zero_citations` | None | Not run in this session |
| Quoted JSON question | `test_e2e_quoted_json_question_is_treated_as_clean_question` | None | Not run in this session |
| Candidate-only evidence exclusion | `test_e2e_candidate_only_claim_shows_no_verified_rule_found` | None | Not run in this session |
| Missing approval authority | `test_e2e_approval_authority_abstains_without_approver_evidence` | None | Not run in this session |
| Conflict pathways | `test_e2e_genuine_conflict_renders_dispute_pathways` | Curator conflict counts only; no equivalent chat pathway assertion | Not reconciled by an executed equivalent |
| Preview and parsed download | `test_e2e_document_preview_and_parsed_download` | Document route visit only; no preview/download assertion | Not reconciled by an executed equivalent |

The existing Playwright E2E file is an authentication, routing, isolation and limited chat smoke suite. It does not yet implement the requested UI-driven document/governance/membership/audit/connector/MCP mutation workflows. Do not treat route screenshots or API-only checks as those workflow results.

Runner preparation status for this checkout: Docker Engine access is denied inside Codex, so no PostgreSQL/FastAPI/browser execution or Docker resource mutation was attempted. Runtime Selenium or BrowserStack success is not claimed. Use the commands above from normal PowerShell with Docker Engine access; run the one-scenario BrowserStack smoke before the nine-scenario remote suite. BrowserStack Playwright SDK integration is not configured.

### Enterprise matrix, suite profiles and usage controls

`config/browserstack-matrix.json` is the credential-free selector matrix. `SMOKE` resolves Windows 11 Chrome/Edge/Firefox and the latest Safari capability returned for macOS; `DESKTOP` adds macOS Chrome and the previous available Chrome/Edge/Firefox versions on Windows 11. `MOBILE` and `TABLET` resolve representative device/browser combinations from the live Automate catalog, including Safari on a discovered iPhone/iPad. `FULL` is their deduplicated union. `CUSTOM` accepts API-validated `browser:os:os_version:browser_version[:device]` selections. Synthetic resolution produced SMOKE 4, DESKTOP 8, MOBILE 3, TABLET 2 and FULL 13 targets; this is not live BrowserStack evidence. The runner records exact selected OS/browser/device versions. The catalog lists global capabilities; the account plan and actual session creation still determine entitlement.

The Automate plan endpoint reports plan name and concurrency, not remaining automation minutes. A multi-session run therefore requires the explicit `-FounderApprovedUsage` switch after the dry-run estimate is reviewed. `-MaxSessions`, `-MaxAutomationMinutes`, and `-Workers` bound the proposal; the selected test process is terminated at its time limit. Default worker count is one. Parallel workers use pytest-xdist load groups, with per-worker synthetic organization/user fixtures. Mobile/tablet execution is refused unless the plan response indicates mobile entitlement; the current Free plan snapshot is not evidence of mobile entitlement.

`backend/tests/e2e/test_profiles.json` maps the six suite profiles to the existing nine Selenium test IDs and lists uncovered product functionality. `SMOKE`, `CRITICAL`, `FULL_FUNCTIONAL`, and `RELEASE` select existing tests. `SECURITY` and `RESPONSIVE` currently contain no implemented Selenium cases and a real run refuses an empty selection. Existing Playwright routes and API assertions do not fill that gap. Document upload/version replacement, governance mutations, membership changes, audit export, connector sync, MCP execution/recovery, session lifecycle, and touch-responsive mutation journeys remain unimplemented in browser automation.

Run a no-session local preflight:

```powershell
& .\scripts\run_selenium_isolated.ps1 -Mode Local -DryRun -MatrixProfile SMOKE -SuiteProfile SMOKE
```

After installing the optional E2E dependencies in the dedicated backend environment, execute the nine Selenium cases in three available local desktop browsers. The runner provisions a newly named disposable PostgreSQL stack and binds application services to loopback:

```powershell
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-e2e.txt
& .\scripts\run_selenium_isolated.ps1 -Mode Local -MatrixProfile SMOKE -LocalBrowsers @('chrome','edge','firefox') -SuiteProfile SMOKE -Workers 1 -MaxSessions 3 -MaxAutomationMinutes 60
```

It refuses existing name collisions and cleans only the invocation-owned Compose project unless `-KeepStack` is explicitly supplied. On the current Codex host, invoking the script was rejected by PowerShell execution policy; no relaxation or bypass was attempted. The founder will run these commands in normal PowerShell as specified for this handover.

Refresh the BrowserStack account plan and capabilities without creating a test session:

```powershell
& .\scripts\run_selenium_isolated.ps1 -Mode BrowserStack -DiscoverCapabilities
```

Review the remote matrix and budget. This command makes no Docker changes and starts no Automate sessions:

```powershell
& .\scripts\run_selenium_isolated.ps1 -Mode BrowserStack -DryRun -MatrixProfile SMOKE -SuiteProfile SMOKE -MaxSessions 4 -MaxAutomationMinutes 20 -Workers 1
```

After all nine local Selenium scenarios pass, pass the successful local run report as `-LocalPassEvidence`. The runner refuses any BrowserStack session without a clean local 9-scenario JUnit report whose E2E source fingerprints match the current checkout. First, run one Chrome greeting remotely:

```powershell
& .\scripts\run_selenium_isolated.ps1 -Mode BrowserStack -BrowserStackSmoke -MaxSessions 1 -MaxAutomationMinutes 10 -LocalPassEvidence 'verify-artifacts\selenium\<successful-local-project>\run-report.json'
```

Only after that succeeds, review the refreshed plan and dry-run report, then authorize the four-target, nine-test desktop smoke matrix:

```powershell
& .\scripts\run_selenium_isolated.ps1 -Mode BrowserStack -MatrixProfile SMOKE -SuiteProfile SMOKE -MaxSessions 4 -MaxAutomationMinutes 20 -Workers 1 -FounderApprovedUsage -LocalPassEvidence 'verify-artifacts\selenium\<successful-local-project>\run-report.json'
```

Use `-Workers 2` only after the plan reports at least two currently available sessions and the founder approves that concurrent load. `-KeepStack` is for an explicit local diagnostic and should not be combined with BrowserStack acceptance runs.

The runner uses a unique invocation Local identifier and BrowserStack Local `--only` equivalent restricted to `localhost,<frontend-port>,0` (HTTP frontend only). The frontend Vite proxy reaches the isolated FastAPI backend on the host; the PostgreSQL loopback port is excluded from the tunnel allowlist. Cleanup stops only the Local instance started by that pytest invocation. Reports are placed under `verify-artifacts\selenium\<project>` and include JUnit counts, source/test file SHA256 values, account concurrency snapshot, resolved matrix, session IDs/links, screenshots on failure, durations and cleanup status. BrowserStack dashboard video is linked by session ID when Automate provides it. Credentials are read only from environment variables and scrubbed from logs/JUnit; no credentials are written to reports.

Latest implementation verification in Codex: Windows PowerShell 5.1 parser passed for the runner; extracted native-process helper preserved a deliberate exit code `7` and captured stdout/stderr; synthetic catalog resolution produced SMOKE `4`, DESKTOP `8`, MOBILE `3`, TABLET `2`, FULL `13`, including `latest-1` selection. The nine Selenium E2E cases were collected successfully (`9 tests collected`, exit 0); no test body ran. Frontend `npm.cmd test` passed 16/16 and `npm.cmd run build` passed (20.04s; Vite's existing >500 kB chunk advisory). These are harness/unit/build checks only, not live BrowserStack capability or Selenium execution. The runner invocation was rejected by the current PowerShell execution policy; no workaround was attempted. This process has no BrowserStack credentials and cannot launch the isolated service stack. No local Selenium, BrowserStack session, live capability/entitlement refresh, mutation workflow, canonical backend rerun, or final browser regression is claimed. The earlier Free-plan/five-parallel query is historical; the runner refreshes plan state before a later remote session.

### Selenium runner Alembic path correction (2026-12-19)

The repository-root path is now resolved explicitly to `backend\alembic.ini` and `backend\alembic`. Before any Docker provisioning, the runner validates the `[alembic]` section and confirms that `script_location = %(here)s/alembic` resolves to that directory. It loads the configured migration heads with `python -m alembic -c <absolute-backend-config> heads` using `backend` as the child working directory. The migration invocation also passes the absolute `-c` path and explicitly runs from `backend`.

`backend/alembic/env.py` sets Alembic's database URL from `app.core.config.settings.database_url`. The runner sets `APP_ENV=test`, `PYTHONPATH=<repo>\backend`, and `DATABASE_URL` to the invocation's loopback PostgreSQL port/database; it verifies PostgreSQL's `current_database()` before migration and separately verifies the settings URL host and database name before Alembic runs. After upgrade, `alembic current` must report the head discovered before provisioning or the run fails. The API process starts in `backend` with that same `PYTHONPATH`; the Vite process starts in `frontend`. The separate Playwright Compose runner builds `backend/Dockerfile.test` with `/app` as `WORKDIR`, copies `alembic.ini` to `/app/alembic.ini`, sets `PYTHONPATH=/app`, and provides its invocation-specific disposable database URL.

The config-only checks passed: from repository root, the regression test resolved the backend config and migration directory; Alembic `heads` loaded with the backend child working directory and resolved one head, `g4b9d2e3f0c5`; the synthetic settings URL guard passed. The runner and regression test passed syntax checks; `backend/tests/unit/test_selenium_runner_alembic_config.py` passed 1/1. **No migration or database was run by these checks**, and the corrected Selenium runner has not yet been executed. Founder rerun command, from normal Windows PowerShell with Docker available:

```powershell
& .\scripts\run_selenium_isolated.ps1 -Mode Local -MatrixProfile SMOKE -LocalBrowsers @('chrome') -SuiteProfile SMOKE -Workers 1 -MaxSessions 1 -MaxAutomationMinutes 20 -ProjectName trulin-selenium-20261219-alembicfix -DisposableDb trulin_test_fresh_2612191234
```

### Complete Selenium database endpoint and startup correction (2026-12-19)

The reported connection refusal occurred after the container-internal database identity check but before Alembic. The initial correction used `docker compose port postgres 5432` as its mapping validation source. The current runner instead validates effective merged Compose JSON before startup and uses Docker inspect structured bindings after startup; it still validates inherited `APP_ENV`, disposable DB name, effective `DATABASE_URL`, individual `POSTGRES_*` settings, port and credential consistency; performs a bounded loopback TCP readiness wait; and uses the application's own SQLAlchemy asyncpg engine to authenticate and assert `SELECT current_database()` equals the invocation database. Credentials and complete URLs are never logged. Alembic is not started unless each check succeeds.

Settings use Pydantic `BaseSettings` with dotenv files from repository root, `backend`, and current working directory. The runner starts Python children in `backend`, sets explicit process environment values, and `UseShellExecute=false` inherits those values. The helper validates the effective settings after dotenv loading: environment-provided URL and PostgreSQL fields must all identify the same invocation endpoint/database. A deliberately conflicting synthetic dotenv regression test verifies environment values win. The existing `docker-compose.test.yml` PostgreSQL service and invocation-specific override remain in use. `verify_backend.ps1` runs migrations and tests inside the `backend-tests` container on the Compose network; `run_e2e_isolated.ps1` runs migrations/seeding there and serves the API from a container. Those flows keep PostgreSQL private because their DB clients are containers. The current Selenium fixture instead directly creates and removes ORM records through `AsyncSessionLocal` in the host pytest process. Moving all Selenium infrastructure into Docker with PostgreSQL internal would require a fixture/runner rewrite; this correction retains the shared Compose DB service, publishes only its random loopback port, and authenticates that endpoint before migration.

Startup checkpoints now cover Alembic config/head validation, PostgreSQL start and container identity, Compose mapping, host TCP endpoint, authenticated DB identity, migrations start/completion/head verification, synthetic fixture seeding, backend and frontend/API-proxy readiness, authenticated Selenium startup/completion, and invocation-owned cleanup. Vite readiness checks both `/` and the `/v1/health` proxy response. Pytest is explicitly run from `backend`; the backend and frontend processes retain their explicit `backend`/`frontend` working directories. The Compose Playwright runner's Alembic config path remains valid inside `/app` (`Dockerfile.test` copies `alembic.ini` there and sets `PYTHONPATH=/app`).

Remote BrowserStack sessions now require `-LocalPassEvidence` pointing to a successful local run report. The runner verifies the local mode, all nine scenario IDs, successful Selenium exit, zero failed/errored/skipped JUnit cases, cleanup success, and matching current E2E source fingerprints before creating any remote session. Capability discovery and dry-run remain session-free. Do not provide this evidence or start BrowserStack sessions until all nine local Selenium scenarios pass.

Non-Docker regression results: `backend/tests/unit/test_selenium_runner_runtime_checks.py` and `test_selenium_runner_alembic_config.py` passed **7/7**; Python syntax compilation and PowerShell 5.1 parsing passed; config-only Alembic `heads` returned `g4b9d2e3f0c5`; the Compose mapping parser accepted the expected loopback mapping. Tests cover bad/missing/wrong-port mappings, incorrect host/database/APP_ENV, conflicting dotenv values, inherited child environment, and bounded readiness timeout, plus runner startup/migration/cleanup contracts. No Docker command, migration, PostgreSQL connection, Selenium run, or BrowserStack session was executed in this Codex continuation. The authenticated DB check and runtime checkpoints require the founder's local rerun.

Use the exact local rerun command above. To start the later one-session BrowserStack smoke only after a successful local report exists:

```powershell
& .\scripts\run_selenium_isolated.ps1 -Mode BrowserStack -BrowserStackSmoke -MaxSessions 1 -MaxAutomationMinutes 10 -LocalPassEvidence 'verify-artifacts\selenium\<successful-local-project>\run-report.json'
```

## Frontend & Isolated Cross-Browser Verification
Self-contained runner (auto-provisions disposable PostgreSQL, MockLLMProvider FastAPI server, Vite preview proxy, runtime random credentials, 2 orgs / 3 workspaces, and sequential Chromium + Firefox + WebKit runs):
```powershell
.\scripts\run_e2e_isolated.ps1
```
Standalone unit tests and production build:
```powershell
cd frontend
npm test
npm run build
```
Playwright runs against local installed Chrome, Firefox (`162.0.1`), and WebKit (`27.2`) with zero external spend (`â‚¹0`). Expected unload cancellations are handled cleanly via `isExpectedAbort()` in [frontend/src/utils/apiClient.js](../frontend/src/utils/apiClient.js).

## Known External Corpus Prerequisites (Explicit Skips)
9 backend tests skip explicitly because legacy external/pre-seeded corpora are not stored in Git:
- `DOC-057` pre-seeded DB rows (2 skips in `test_claim_certification_gates.py`)
- `Microsoft Store Refund & Return Policy (Surface, Xbox, etc.).pdf` (1 skip in `test_extraction_generalization_regressions.py`)
- `EPCS PDF` (3 skips across `test_extraction_parity.py` and `test_full_stack_parity.py`)
- `Northbridge_Benefits_Leave_Claims_Policy.docx` (3 skips in `test_northbridge_table_regression.py`; 2 JSON baseline checks pass)

## Integrated verification continuation checkpoint (2026-12-19)

- Actual environment: branch `develop/security-hardening`, HEAD `bf37e1676c7bc30553f6421372c312a1a0622b9a`, working tree remained at 163 porcelain entries before this checkpoint. Docker CLI 29.7.2 and Compose v5.5.0 are installed; Docker Engine named-pipe access is denied in this Codex process. No container/database identity was available and no Docker resource was started, stopped, or removed.
- BrowserStack credentials were present in process environment (values were not read into output or stored). A read-only Automate plan API query returned Free plan, 5 parallel sessions allowed, 0 running, 0 queued. No BrowserStack session or Local tunnel was started because no isolated test application was reachable; no session evidence exists. Existing entitlement only; spend remained â‚¹0.
- Dedicated `backend/.venv` is Python 3.10.0 with Selenium 4.54.0 and browserstack-local 1.2.16. Project container is Python 3.11. Chrome is installed (159.0.8154.110); local Playwright browser inventory could not be read because access to `%LOCALAPPDATA%\ms-playwright\.links` was denied. `backend/.venv/Scripts/python.exe -m pytest backend/tests/e2e/test_smoke_e2e.py -m e2e --collect-only -q` collected all 9 scenarios (exit 0); no scenarios executed. Without `-m e2e`, repository pytest defaults deselect all 9 (exit 1, no tests collected).
- Frontend verification executed in `frontend`: `npm.cmd test` passed 16/16 (exit 0); `npm.cmd run build` passed (exit 0, 7.99s), with Vite's existing large-chunk warning for PDF/vendor assets. `git diff --check` exited 0 with existing LF/CRLF notices.
- No new backend, Selenium runtime, Playwright, migration, database, persistence, or BrowserStack workflow result is claimed. Earlier canonical backend and local cross-browser results remain historical evidence only, not reruns in this checkpoint. The 3 named authoritative audit reports remain absent and explicit evidence blockers.
- Continuation: in normal PowerShell with Docker Engine access, first run `docker version` and `docker compose version`; then execute the isolated Playwright runner using `& .\scripts\run_e2e_isolated.ps1 -ProjectName trulin-e2e-20261219smoke -DisposableDb trulin_test_fresh_2026121919 -Browsers @('chromium','firefox','webkit')`. It refuses collisions and cleans only invocation-owned resources. For Selenium, use isolated test services with an explicitly mapped local disposable PostgreSQL endpoint; set `APP_ENV=test`, matching `TRULIN_DISPOSABLE_DB` and `DATABASE_URL`, then run `backend/.venv/Scripts/python.exe -m pytest backend/tests/e2e/test_smoke_e2e.py -m e2e -vv -ra --tb=short` from the repository root. Set `BROWSERSTACK_TARGETS=chrome:Windows:11` for the first remote smoke only after the isolated app is reachable, then inspect plan usage before adding targets. Never put credentials in commands or artifacts.

## Selenium Docker loopback publication correction (2026-12-19)

- Compose's canonical `testnet` remains `internal: true` in `docker-compose.test.yml`. Docker documents internal networks as externally isolated, so this setting can interfere with host access to a published port. That is a plausible cause of the reported Windows refusal, but no Engine runtime was available here to establish causation.
- The Selenium runner now generates an invocation-owned override setting only that temporary project's `testnet.internal: false`, while retaining the explicit `127.0.0.1:<random-port>:5432` publication. The canonical Compose file and its isolation policy are unchanged by this correction. The Selenium network loses its internal-only egress restriction for that invocation; therefore it must only contain the isolated PostgreSQL service, with application processes still bound to host loopback and no remote database tunnel. No public port binding is allowed.
- Before starting PostgreSQL, `docker compose config --format json` is validated in memory and piped to the Python validator over stdin. The effective model must attach postgres to the Compose-owned `testnet`, set `internal: false`, and contain exactly one TCP publication on the expected loopback port. Resolved Compose output is not written or displayed because it may contain environment values.
- After startup, the runner obtains the invocation project's container ID and validates Docker inspect's structured `.NetworkSettings.Ports` JSON. It prints only normalized expected/actual host, port, target and protocol values; missing, wildcard, extra, duplicate or conflicting bindings fail closed. The previous text parser remains covered for compatibility but is no longer used as runtime authorization. Authenticated host-side asyncpg connection and `SELECT current_database()` checks still precede migration; Alembic config, head, app startup, UI suite and owned-resource cleanup gates remain in place.
- Regression verification: `backend/.venv/Scripts/python.exe -m pytest backend/tests/unit/test_selenium_runner_runtime_checks.py backend/tests/unit/test_selenium_runner_alembic_config.py -q` passed 9/9. These checks cover effective network/mapping validation and Docker inspect missing, wildcard, unexpected, duplicate and extra publications. Docker runtime, host connectivity, migrations and Selenium scenarios have not been executed in this environment; the correction has no runtime-success claim.
- Vite's browser-facing API requests are same-origin relative `/v1/...` requests. The runner binds Vite to `127.0.0.1`, sets its server-side `VITE_API_BASE_URL` to the loopback FastAPI listener, exposes only the Vite endpoint to BrowserStack Local, and checks `/v1/health` through that proxy. The browser therefore does not need or receive the Windows API address directly. Existing `vite.config.js` has a general `0.0.0.0` server default, but the isolated runner's explicit `--host 127.0.0.1` takes precedence for this workflow.
- Expected sanitized diagnostics for a successful invocation are `EXPECTED_COMPOSE_MAPPING=postgres=127.0.0.1:<port>->5432/tcp`, `ACTUAL_COMPOSE_MAPPINGS=postgres=127.0.0.1:<port>->5432/tcp`, `EXPECTED_DOCKER_BINDING=127.0.0.1:<port>->5432/tcp`, and `ACTUAL_DOCKER_BINDINGS=127.0.0.1:<port>->5432/tcp`. A mismatch prints normalized actual values and exits before migration.
- Founder rerun (normal Windows PowerShell with Docker Engine access):
  ```powershell
  & .\scripts\run_selenium_isolated.ps1 -Mode Local -MatrixProfile SMOKE -LocalBrowsers @('chrome') -SuiteProfile SMOKE -Workers 1 -MaxSessions 1 -MaxAutomationMinutes 20 -ProjectName trulin-selenium-20261219-netfix -DisposableDb trulin_test_fresh_2612191930
  ```
  Replace the invocation suffixes if either generated project or disposable database already exists. BrowserStack remains gated on successful complete local evidence.

## Selenium shared authentication timeout remediation (2026-12-19)

### Evidence and confirmed cause

- Founder evidence in `verify-artifacts/selenium/trulin-selenium-20261219181003-c52dd1` shows 9/9 failures, all `TimeoutException`, with JUnit durations from 25.372 to 27.612 seconds. Migration, backend readiness, frontend proxy health, and cleanup passed; BrowserStack sessions were zero.
- All nine screenshots show Trulin's sign-in screen. The backend log records `GET /v1/auth/me`, `/v1/organizations/my-organizations`, `/v1/organizations/my-invitations`, workspace and chat API calls returning 401. The greeting then waits for `chat-input`; the other seven chat tests wait for the AI Copilot navigation; document preview waits for the navigation button. The app's 401 handling logs out and clears the invalid browser token, explaining the shared login state.
- Confirmed fixture defect: `e2e_seeded_corpus` signed an access token with user, role and organization claims only, and the seeded User had no `active_session_id`. `get_current_user` requires a token `session_id` equal to the persisted active session; otherwise it returns `SESSION_SUPERSEDED`/401. The fixture's `authenticated_fixture=true` checkpoint was emitted without checking API identity or rendered UI.
- A separate stale selector was also confirmed: current navigation is titled `Documents`, while the Selenium test looked for `Document Explorer`. The old download assertion expected `data-testid=document-download` and `parsed=true`, neither of which exists in current DocumentReader. Current UI offers an extracted-text download. These selector defects were hidden behind the earlier authentication failure.

### Correction and coverage reconciliation

| Scenario | Evidence failure | Current correction / retained assertion |
|---|---|---|
| Greeting | `chat-input` absent on sign-in page | Seed a matched active session; verify authenticated user, organization, application shell, and workspace before tests; retain greeting response and zero-citation assertions. |
| Verified Q&A | AI Copilot navigation absent on sign-in page | Same session/UI gate; keep verified badge, citation and source assertions. |
| Citation navigation | AI Copilot navigation absent | Same gate; keep citation click and evidence-span assertion. |
| Unsupported abstention | AI Copilot navigation absent | Same gate; keep abstention, no-verified-rule badge and zero-citation assertions. |
| Quoted JSON question | AI Copilot navigation absent | Same gate; keep clean-question, supported badge and citation assertions. |
| Candidate-only exclusion | AI Copilot navigation absent | Same gate; keep no-verified-rule and zero-citation assertions. |
| Missing approval authority | AI Copilot navigation absent | Same gate; keep abstention/missing-authority and zero-citation assertions. |
| Conflict pathways | AI Copilot navigation absent | Same gate; keep Path A/Path B, dispute language and incompatible-duration assertions. |
| Document preview and download | Sign-in page; additionally obsolete `Document Explorer` selector | Use current `Documents` navigation and document title button; retain preview-content assertion and download extracted plain text, verifying the downloaded seeded quote. |

The synthetic seed now supplies an active workspace, a workspace-scoped folder containing the synthetic documents, and a password-hashed user. The fixture obtains its access token through the existing `/v1/auth/login` endpoint, which creates the matching persisted active session; the browser fixture independently checks `/v1/auth/me` identity and waits for the authenticated shell plus selected workspace. No application authorization or security behavior was relaxed.

Timeouts now attach the test name, expected UI state, selector, sanitized URL/title/page text, screenshot path, browser console errors and failed `/v1` requests where the driver supports those logs. Credentials, bearer values, JWTs and email addresses are redacted; network diagnostics retain only sanitized API paths/status.

The runner adds local-only `-GreetingDiagnostic` to execute only the greeting while debugging shared fixture startup. This diagnostic report cannot qualify for BrowserStack: remote acceptance still requires all nine local scenario IDs, passing JUnit, successful cleanup and the complete current source fingerprint. The fingerprint follows the canonical sorted `SHA256  relative/path` manifest method and includes backend/frontend source, all migrations, relevant config/dependencies, fixtures, tests, scripts and docs. Any change to those inputs invalidates the local evidence digest.

### Current verification and rerun commands

- Non-Docker regressions: the Selenium runtime, Alembic path and diagnostic redaction modules passed **14/14** via `backend/.venv/Scripts/python.exe -m pytest backend/tests/unit/test_selenium_runner_runtime_checks.py backend/tests/unit/test_selenium_runner_alembic_config.py backend/tests/unit/test_selenium_diagnostic_redaction.py -q`; `py_compile` passed for the modified Selenium fixture and scenario file; Windows PowerShell **5.1** parsed `scripts/run_selenium_isolated.ps1` successfully; collection produced all **9** named scenarios. Collection did not execute test bodies. No Selenium scenario was rerun because this environment cannot access Docker Engine; no BrowserStack session was started. The supplied two failed Selenium executions remain the only browser runtime evidence, so success is not claimed.
- Single-scenario diagnostic, normal Windows PowerShell with Docker Engine access:
  ```powershell
  & .\scripts\run_selenium_isolated.ps1 -Mode Local -MatrixProfile SMOKE -LocalBrowsers @('chrome') -SuiteProfile SMOKE -GreetingDiagnostic -Workers 1 -MaxSessions 1 -MaxAutomationMinutes 20 -ProjectName trulin-selenium-20261219-authdiag -DisposableDb trulin_test_fresh_2612192101
  ```
- Full nine-scenario local acceptance (required after the diagnostic passes):
  ```powershell
  & .\scripts\run_selenium_isolated.ps1 -Mode Local -MatrixProfile SMOKE -LocalBrowsers @('chrome') -SuiteProfile SMOKE -Workers 1 -MaxSessions 1 -MaxAutomationMinutes 20 -ProjectName trulin-selenium-20261219-authfull -DisposableDb trulin_test_fresh_2612192102
  ```
  Use unused invocation names if these already exist. Do not start BrowserStack until this full local report passes.


## Selenium password-login validation correction (2026-12-19)

- Founder run `trulin-selenium-20261219195530-2ff2ca` passed all infrastructure and API proxy checks but failed while seeding its user, before executing the greeting scenario. The retained backend log shows `POST /v1/auth/login` returned HTTP 422; no response validation body was captured.
- The endpoint is `POST /v1/auth/login` with JSON `UserLoginRequest`: required `email: EmailStr`, required password with minimum length 4, and optional `device_id`. Frontend login and Playwright also use JSON email/password. The Selenium fixture already had the correct URL, JSON encoding, content type, field names and password length. The exact mismatch was `@trulin.test`: Pydantic rejects `.test` as a reserved-use domain. This was reproduced directly against the installed schema validator. No production authentication rule was changed.
- The fixture now generates `e2e_<id>@example.com`. A 422 now reports sanitized `loc` and `type` only; it never emits validation `msg`, `input`, `ctx`, request body, password, token or credential. The synthetic user remains an active admin linked to an active organization; setup is complete and its workspace is configured in the organization. The actual login route assigns and commits the session used by `/v1/auth/me`; the browser readiness check remains in place.
- Added `test_selenium_login_contract.py`: it validates the fixture-generated JSON payload with the actual request schema, exercises the real FastAPI login and `/auth/me` routes through ASGI with a fake in-memory DB, and asserts user/org membership, role, setup, workspace configuration and matching active session. It is route-level regression evidence, not proof of PostgreSQL persistence or browser runtime.
- Verification: login/runner/Alembic/redaction tests passed **16/16** (`backend/.venv/Scripts/python.exe -m pytest backend/tests/unit/test_selenium_login_contract.py backend/tests/unit/test_selenium_runner_runtime_checks.py backend/tests/unit/test_selenium_runner_alembic_config.py backend/tests/unit/test_selenium_diagnostic_redaction.py -q`, exit 0); Python compilation passed for the fixture, Selenium scenario and new regression; Windows PowerShell 5.1 parsed `scripts/run_selenium_isolated.ps1`; E2E collection listed all **9** scenarios; `git diff --check` exited 0 with existing LF/CRLF notices. No Docker, database, migration, Selenium browser or BrowserStack session was run. The founder's greeting remains unverified; no runtime success is claimed.
- Single greeting diagnostic rerun, normal Windows PowerShell with Docker Engine access (use unused project/database names if either already exists):
  ```powershell
  & .\scripts\run_selenium_isolated.ps1 -Mode Local -MatrixProfile SMOKE -LocalBrowsers @('chrome') -SuiteProfile SMOKE -GreetingDiagnostic -Workers 1 -MaxSessions 1 -MaxAutomationMinutes 20 -ProjectName trulin-selenium-20261219-loginfix -DisposableDb trulin_test_fresh_2612192120
  ```
- After the diagnostic passes, run the full nine-scenario command above. Do not run BrowserStack until that complete local report passes.

## Selenium greeting history redaction correction (2026-12-19)

### Runtime evidence and cause

- Founder run `trulin-selenium-20261219210824-d04234` completed isolated PostgreSQL identity verification, migration to `g4b9d2e3f0c5`, backend/frontend/API proxy readiness, password login, `/auth/me`, and the authenticated browser UI/workspace gate. The runner selected only the greeting; Selenium exited 1 after 13.40s (16.769s Selenium duration, 49.942s total). The chat session create, streaming message, and session retrieval requests all returned HTTP 200. JUnit reports 1 failed and 8 deselected. Cleanup exited 0, and BrowserStack session IDs were empty.
- The screenshot and failure text show the deterministic Trulin greeting replaced by `[Content withheld: underlying workspace or evidence access has been revoked.]`. The direct cause in source is that ChatService's conversational early-return metadata omitted `workspace_id`; the scoped session serializer redacts messages whose workspace metadata is absent. The serializer also rejected every assistant message without evidence/audit references, which would redact a greeting even after adding its workspace.

### Correction and safeguards

- Both conversational early-return paths now store the effective workspace in assistant metadata. The serializer may return an evidence-free assistant message only when its workspace is visible to the current user and its `mode` and `answer_status` explicitly mark it as conversational or a greeting clarification.
- Missing message workspace metadata, revoked workspace membership, and evidence-free non-conversational assistant messages remain redacted. Existing claim, document and decision audit reference checks are unchanged. The fail-closed revocation behavior is covered alongside the new exception.

### Verification and rerun

- Targeted non-Docker tests passed **12/12** (5.35s): `backend/.venv/Scripts/python.exe -m pytest backend/tests/unit/test_chat_workspace_scoped_serialization.py backend/tests/unit/test_chat_service_asyncio.py backend/tests/unit/test_selenium_login_contract.py -q`. Python compilation passed for `backend/app/api/v1/chat.py`, `backend/app/services/chat_service.py`, and the chat serialization regression. `git diff --check` exited 0 with existing LF/CRLF notices.
- No post-fix browser or database run is claimed. `docker version --format '{{.Server.Version}}'` exited 1 because this Codex process cannot read the Docker config or connect to `npipe:////./pipe/docker_engine`; no restriction was bypassed. The founder's earlier disposable run cleaned successfully. No BrowserStack session was started.
- Rerun from normal Windows PowerShell with Docker Engine access:
  ```powershell
  & .\scripts\run_selenium_isolated.ps1 `
      -Mode Local `
      -MatrixProfile SMOKE `
      -LocalBrowsers @('chrome') `
      -SuiteProfile SMOKE `
      -GreetingDiagnostic `
      -Workers 1 `
      -MaxSessions 1 `
      -MaxAutomationMinutes 20
  ```
- If the greeting passes, run all nine local Selenium scenarios. Do not run BrowserStack until the full local suite passes.

## Selenium greeting diagnostic passed (2026-12-19)

- Founder run `trulin-selenium-20261219212018-b8abcf` is successful runtime evidence for the **single greeting diagnostic only**. It passed PostgreSQL identity validation, Alembic upgrade and head verification (`g4b9d2e3f0c5`), backend/frontend/API proxy readiness, password login, authenticated UI readiness, greeting response, and cleanup. Report fields show runner exit 0, Selenium exit 0, cleanup exit 0, pytest 1 passed / 8 deselected, test duration 10.001s (JUnit suite time 10.064s), Selenium duration 13.175s, and total runner duration 36.214s. BrowserStack session IDs are empty.
- Review artifacts: `verify-artifacts/selenium/trulin-selenium-20261219212018-b8abcf/junit.xml`, `pytest.log`, `backend.log`, and `run-report.json`. The disposable database was `trulin_test_fresh_261219216939`; cleanup removed only invocation-owned Compose project `trulin-selenium-20261219212018-b8abcf`.
- Captured source digest was `0D3187D74D1942E10DAAA87145BE56045CAE004C88B1DB03E1A7F56B935389B4` over 879 files. Documentation was updated after that run; this diagnostic digest is not current acceptance evidence and does not satisfy the full-suite gate.
- Full nine-scenario local acceptance, normal Windows PowerShell with Docker Engine access:
  ```powershell
  & .\scripts\run_selenium_isolated.ps1 `
      -Mode Local `
      -MatrixProfile SMOKE `
      -LocalBrowsers @('chrome') `
      -SuiteProfile SMOKE `
      -Workers 1 `
      -MaxSessions 1 `
      -MaxAutomationMinutes 20
  ```
- Run BrowserStack only after a fresh full local report shows all nine scenarios passing, successful cleanup, and the current complete source fingerprint.

## Selenium full-suite failure corrections (2026-12-19)

### Founder run evidence

- Full local Chrome project: `trulin-selenium-20261219212726-bb8e3b`; artifacts: `verify-artifacts/selenium/trulin-selenium-20261219212726-bb8e3b/`.
- Isolated PostgreSQL identity, migration/head `g4b9d2e3f0c5`, backend/frontend/API proxy, and authenticated browser readiness passed. Pytest ran all nine cases: 7 passed, 2 failed in 39.83s. Selenium duration was 42.988s and total runner duration 65.617s. Invocation-owned cleanup exited 0; reported spend was ₹0; BrowserStack session IDs were empty.
- Conflict failure showed a dispute card but generic “Agreement A / Source A / Rule A” and “Agreement B / Source B / Rule B”, omitting the seeded 30-day and 90-day rules.
- Document preview failure showed the seeded title and Preview action in the active workspace. It was a selector mismatch: Selenium queried `button[title="Google Cloud Platform Terms Of Service"]`; current UI renders the title as table-row text and gives the Preview action its own title.

### Corrections and local regression checks

- Retrieval returns `source_a`, `source_b`, `claim_a_text`, `claim_b_text`, and `claim_a_id`/`claim_b_id`; the UI fallback expected legacy `claim_1_*`/`claim_2_*` keys. Added `frontend/src/utils/conflictPathways.js` to use complete retrieval records and retain structured pathways as fallback. Missing conflict details no longer turn into fabricated rule placeholders. The chat component uses this resolver; three tests cover current schema, structured fallback and incomplete data.
- Changed the Selenium document action locator to identify the exact seeded title in a table row and click that row's “Preview” button. The preview text and plain-text download/content assertions are unchanged.
- Actual post-edit checks: `npm.cmd test` passed **19/19**; Vite production build passed with the existing large-chunk warning using a temporary output directory; the new document XPath matched exactly one “Preview” button in the saved founder DOM; Python compilation exited 0; Selenium collection found **9**; and `git diff --check` exited 0 with existing LF/CRLF notices. The temporary build output was removed after its resolved path was verified.
- No Docker, database, migration, Selenium browser or BrowserStack execution occurred after these edits. The founder's report digest `6A99A8C35C9F5859F861CB2B21F8B2773AF9E4F8991367F3CA3012F6A931F914` is pre-correction and stale. The 7/9 run is not acceptance evidence.
- Docker CLI version read succeeded (`29.7.2`), but two attempts to launch the isolated PowerShell runner stopped before script execution with `PSSecurityException` (“running scripts is disabled”). `Get-ExecutionPolicy -List` showed `Undefined` for every scope. No execution-policy change or bypass was attempted; the runner did not start and created no infrastructure. The full local rerun must be performed from the founder's approved PowerShell environment that successfully ran the previous suite.

### Founder rerun

Run the full local nine-case Chrome suite from `B:\Trulin` in normal Windows PowerShell with Docker Engine access:

```powershell
& .\scripts\run_selenium_isolated.ps1 `
    -Mode Local `
    -MatrixProfile SMOKE `
    -LocalBrowsers @('chrome') `
    -SuiteProfile SMOKE `
    -Workers 1 `
    -MaxSessions 1 `
    -MaxAutomationMinutes 20
```

BrowserStack remains gated until a fresh full local run passes all nine, cleans up successfully and records the current source fingerprint.

## Selenium document preview readiness follow-up (2026-12-19)

- Latest founder run: project `trulin-selenium-20261219215136-4f9114`, artifacts `verify-artifacts/selenium/trulin-selenium-20261219215136-4f9114/`. Local Chrome suite passed **8/9** in 24.65s; Selenium duration 28.223s; total runner duration 55.262s; cleanup exit 0; additional spend ₹0; BrowserStack sessions empty. Disposable database identity and migration head `g4b9d2e3f0c5`, backend/frontend/proxy health, and authenticated UI readiness passed.
- The remaining document test found the preview root before the reader displayed page text, then immediately read only toolbar text (`Thumbnails`, page controls, `Export`). The failure screenshot shows loading placeholders. The saved DOM captured shortly afterward contains “Billing and refunds” and the seeded refund claim. Document detail/structured/artifact calls returned 200. `/file` returned 409 because the synthetic fixture has no persisted original upload; the scenario verifies parsed preview/export, not the original binary.
- Changed the test to wait for the seeded heading or claim text to be visible within `[data-testid="document-preview"]`, then keep the explicit content assertion. It uses the existing 25-second limit; no timeout was increased. Python compilation passed, pytest collection found all 9 cases, and `git diff --check` exited 0 with existing line-ending notices. This final change has not been browser-executed.
- Run the full local Chrome command from the prior section in the approved PowerShell environment. The run's source digest `F55AFBC75923B2A77907EE48953F25A9D42009391EE0FB1AD1CCB81C2D7A64C6` over 881 files predates this change; a fresh digest is required. BrowserStack remains gated on a fresh 9/9 local pass and successful cleanup.

## BrowserStack timeout lifecycle evidence and correction (2026-12-19)

### Founder-provided runs

- Local Chrome: `verify-artifacts/selenium/trulin-selenium-20261219220452-670491/run-report.json`. JUnit reports 9 tests, 9 passed, 0 failures/errors/skips, in 35.119s. The report records Selenium 42.884s, total runner 78.270s, runner/test/cleanup exit 0, and fingerprint `837C10E481D75A0282913BA5E51761031B77E1C7FBFD6F30D5474EBC5E62EE8D` across 881 files.
- BrowserStack: `verify-artifacts/selenium/trulin-selenium-20261219220707-7d4300/`. The report records 300.494s Selenium duration, exit 124, overall duration 323.834s, successful invocation-owned Compose cleanup, zero BrowserStack session IDs, no JUnit, and no BrowserStack evidence directory. `pytest.log` contains only `Native command timed out after 300 seconds.` Backend logs contain the runner's readiness/proxy-health requests but no synthetic login request. Thus the run did not establish fixture authentication or browser application readiness.
- Account preflight succeeded: the Automate plan/catalog calls returned Free plan data (5 parallel sessions allowed; 0 running/queued; 1 requested). The resolved capability was Windows 11 Chrome `160.0 beta`, although the matrix selector requested `latest`. No Local-tunnel log, pytest stage output, session identifier, or teardown record exists. Backend logs show the fixture did not make its synthetic login request, so authenticated fixture completion was not reached. The missing timeline prevents distinguishing a Local startup stall from pre-fixture work or remote WebDriver session creation; navigation/authentication/chat were not demonstrated.

### Implemented lifecycle diagnostics

- The PowerShell native process wrapper now consumes stdout and stderr as they arrive, redacts each line before console/file output, flushes the sanitized `pytest.log`, and preserves captured output in the timeout result. Pytest runs unbuffered. The 300-second outer limit is unchanged.
- Selenium records flushed, per-process JSONL checkpoints for Local startup/connection/stop, remote session creation, first and second navigation, auth storage injection, authenticated UI verification, chat submission/response, session status update, and WebDriver quit. The report retains the last checkpoints even if the Python process is killed.
- BrowserStack Local runs in a child process with a 75-second parent timeout; binary download sockets have a 25-second bound. Local teardown is bounded at 20 seconds and is retried by the PowerShell parent if pytest did not record a completed stop. Local binary logging is directed to `NUL` to avoid persisting possible secret-bearing logs.
- Remote WebDriver uses HTTP Basic auth from environment-backed Selenium `ClientConfig`, not credentials embedded in its URL. WebDriver HTTP commands are bounded at 60 seconds; page loads at 45 seconds; script commands at 30 seconds. A returned session ID and nonsecret metadata are atomically written before navigation.
- Every remote run uses its unique invocation name as BrowserStack build name and a matching session-name prefix. On failed execution, the runner checks only that uniquely named build/sessions, closes any still-running invocation-owned WebDriver session, and records cleanup status. No other account sessions are targeted. `latest`/`latest-N` selectors now exclude beta, alpha, RC, dev, canary, preview, nightly and unstable versions before selecting a release.
- Tunnel access remains `localhost,<Vite loopback port>,0` (HTTP only). The Selenium runner starts Vite with `--host 127.0.0.1`, sets `VITE_API_BASE_URL` to the invocation backend, and opens the frontend through `http://localhost:<port>`; browser `/v1` calls therefore go through Vite's same-origin proxy. PostgreSQL and the backend port are not in the Local allowlist.

### Verification and next step

- Focused no-Docker Selenium runtime/Alembic/redaction/login, bounded remote configuration, and lifecycle tests passed **21/21**. Selenium collection found all **9** scenarios. Python compilation and PowerShell 5.1 parsing passed. An isolated child-process check confirmed flushed stdout/stderr reached the console and the redacted log before a forced timeout, preserved separate stdout/stderr results, and returned exit 124 with captured output. `git diff --check` exited 0 with existing line-ending notices.
- No Docker, database, application, local Selenium browser, BrowserStack Local tunnel, or BrowserStack session was run for this correction. Additional spend remains ₹0. The founder's 9/9 evidence predates harness/fixture edits and no longer matches the current source fingerprint.
- Rerun the complete local Chrome suite from normal founder-controlled Windows PowerShell with Docker Engine access before any further remote run:

  ```powershell
  & .\scripts\run_selenium_isolated.ps1 `
      -Mode Local `
      -MatrixProfile SMOKE `
      -LocalBrowsers @('chrome') `
      -SuiteProfile SMOKE `
      -Workers 1 `
      -MaxSessions 1 `
      -MaxAutomationMinutes 20
  ```

- Do not create another BrowserStack session without founder approval. If approved later, require the new local 9/9 report and current matching source fingerprint first.

## BrowserStack Local standalone diagnosis (2026-12-19)

### Evidence and root-cause boundary

- Founder host checks show BrowserStack API authentication, account entitlement, capability discovery, binary version/signature, SDK import, direct TCP 443 connectivity, and the absence of stale Local processes all succeeded. The Local startup exceeded 75 seconds; its stop helper returned exit 1. No remote WebDriver session was created.
- Repository artifact `verify-artifacts/selenium/trulin-selenium-20261219230139-d8e4bf/` confirms `local_tunnel_start_started` followed by `local_tunnel_start_timed_out` 75.102 seconds later. Its pytest log contains only that timeout, backend log contains readiness checks only, and the report has zero session IDs. It records `cleanup_error` for stop-helper exit 1 while `cleanup_exit_code` is 0. The earlier 300.494-second run also has no JUnit/session/native tunnel artifacts. No successful historical BrowserStack Local connection report was found in the checked Selenium run reports.
- Inspection of the installed `browserstack-local` 1.2.16 source confirms that `Local.start()` invokes `Popen(..., stdout=PIPE, stderr=PIPE)` followed by `communicate()` with no timeout. The SDK also permits `LocalBinary.get_binary()` to download a replacement when the binary is missing/invalid. Its `Local.stop()` catches exceptions and returns without exposing stop failure. The existing Trulin helper avoids SDK `start()` only when building the explicit stop command, but the Selenium fixture still uses SDK `start()` for tunnel startup.
- This confirms an SDK wrapper hang risk and an inadequate stop API, but the supplied host run did not capture native output or a connected response. It therefore does not establish whether the reported 75-second stall was a BrowserStack transport failure, native startup failure, or inherited pipe/SDK wait. The standalone run below separates those cases; no tunnel success is claimed yet.
- Corrected `scripts/run_selenium_isolated.ps1`: a BrowserStack stop-helper failure now sets nonzero `cleanup_exit_code`; any remaining cleanup error also forces that report field nonzero. This addresses the reported mismatch where the stop helper failed while the overall cleanup field remained 0.

### Diagnostic behavior

- `scripts/diagnose_browserstack_local.ps1` verifies the cached executable's Authenticode signer and delegates to `backend/tests/e2e/browserstack_local_diagnostic.py`. It never downloads/reinstalls the binary, changes host settings, starts Docker/PostgreSQL/Trulin, queries account APIs, or creates a remote browser session.
- The Python diagnostic asks SDK 1.2.16 to validate the existing `binarypath` and generate both native start/stop argument vectors via `start(onlyCommand=True)`. It checks the invocation ID and exact allowlist, then supervises the native process directly with bounded output readers rather than the SDK's unbounded `communicate()` call. Startup remains bounded at 75 seconds, stop at 20 seconds; binary version verification is bounded at 10 seconds.
- It binds one synthetic HTTP handler only to `127.0.0.1` on an OS-assigned port. The allowlist is exactly `localhost,<that-port>,0`; there is no `force-local`, Vite/API, database, or other host entry. Native setup logs use verbosity 1 in a temporary location, are redacted before being copied to the report directory, and the temporary raw log is removed. Captured process output is size bounded and redacted. Reports contain no credentials or argv values.
- The report distinguishes binary/SDK configuration, endpoint health, native connection handshake, launcher exit, pipe EOF behavior, Local stop exit, reported PID/process absence, loopback server shutdown, and cleanup exit. `PASS` requires a `connected` handshake and confirmed Local shutdown. `BLOCKED` is used for missing credentials, cached binary, or SDK; transport or cleanup failures are `FAIL`.

### Regression evidence and founder command

- `backend/.venv/Scripts/python.exe -m pytest tests/unit/test_browserstack_local_diagnostic.py tests/unit/test_browserstack_lifecycle_diagnostics.py -q` from `backend`: **17 passed**. Tests exercise actual installed SDK command generation while mocking only its version subprocess, bounded pipe draining, native status parsing/failure classification, credential redaction, missing-key classification, and the Selenium runner cleanup exit mapping.
- Python compilation passed for the diagnostic and tests. Windows PowerShell 5.1 parser accepted both `scripts/diagnose_browserstack_local.ps1` and `scripts/run_selenium_isolated.ps1`. No BrowserStack tunnel, remote browser, Docker resource, Trulin application, or database was started in this verification; added expenditure is ₹0. The current Codex process has neither BrowserStack environment variable, and its effective PowerShell execution policy is `Restricted`; no policy bypass/change was attempted. Founder host execution is required for the live tunnel result.
- Run this standalone Local-only diagnostic in the founder's approved Windows PowerShell session, with `BROWSERSTACK_ACCESS_KEY` already set in that process. Do not use execution-policy bypass switches or change host policy:

  ```powershell
  Set-Location B:\Trulin
  & .\scripts\diagnose_browserstack_local.ps1
  ```

- The runner prints a single sanitized `BROWSERSTACK_LOCAL_DIAGNOSTIC=PASS|FAIL|BLOCKED` summary and writes `verify-artifacts/browserstack-local/<diagnostic-id>/run-report.json`, native stdout/stderr captures, and sanitized `native-diagnostics.log`. Exit 0 means the local tunnel handshake and shutdown were both confirmed; exit 1 is a diagnostic/transport/cleanup failure; exit 2 is blocked preflight. A pass confirms the Local native handshake and local shutdown only; it does not claim BrowserStack browser navigation or application E2E verification.

## GitHub Actions disposable database guard correction (2026-12-20)

- PR #43 backend and Selenium jobs initially failed before their database-backed tests because the workflow created `context_trust_test` as `context_user` and did not set `TRULIN_DISPOSABLE_DB`. The fixture guard correctly rejected that target; Selenium reported all selected scenarios as setup errors. This was a CI environment configuration defect, not evidence of an application regression.
- Backend and E2E CI services now use `trulin_test_ci_20261220` / `trulin_test`, set matching `DATABASE_URL`, `POSTGRES_DB`, and `TRULIN_DISPOSABLE_DB`, and retain the mock provider. Local Compose tests still use the `postgres` service alias; GitHub-hosted runner jobs use the published service on `localhost`. The backend guard allows only those service/loopback host names and still checks exact database name, database user, port, mock provider, and absence of URL query overrides. Wildcard and unrelated remote hosts remain rejected.
- Regression coverage in `backend/tests/unit/test_disposable_db.py` accepts `postgres`, `localhost`, and `127.0.0.1` under the exact disposable identity and rejects wildcard/remote hosts. Authoritative post-push verification is the PR's Backend Tests & DB Migrations and all three Selenium E2E checks.
- This workflow correction uses only the existing GitHub Actions ephemeral PostgreSQL services; it does not target or change development databases. No BrowserStack tunnel/session or paid service is involved.

### Follow-up CI failures after the database guard correction

- The first corrected CI run passed Chromium, Edge, frontend build, production security, and secret scanning. Backend tests then ran and exposed 12 test failures: four `Invalid folder workspace` fixture inserts, an MCP telemetry test with no successful invocation, and seven authorization checks returning 404 before their expected role denial. Firefox reached the UI but all nine cases failed at navigation with `ElementNotInteractableException` while attempting to scroll the `AI Copilot` button into view. These are failures; no merge is permitted until reruns are green.
- Inspection traced the folder/authorization setup to the CI seed order: `seed_demo_knowledge.py` inserts the synthetic demo organization without a workspace list, while MCP fixtures assumed `default` existed. The MCP test seed now adds that one synthetic workspace idempotently and keeps other governance configuration. The telemetry test now invokes through its workspace-bound MCP token, consistent with the current workspace-bound tool contract.
- The first Firefox correction added an explicit desktop viewport, but the next run still failed all nine cases at the same click. Inspection of run `50589775273`'s saved screenshot and HTML confirmed the application loaded with a visible global header and a separate `button.nav-item[title="AI Copilot"]` inside the collapsing sidebar. The Selenium locator selected the sidebar item; Firefox reported that it could not scroll that element into view. The scenario helpers now click the visible global-header navigation buttons by their exact accessible text for Copilot and Documents. Functional assertions are unchanged, and the ineffective Firefox viewport override was removed.
- After the selector correction, the Selenium runtime regression module plus disposable-host guard passed **14/14**; Python compilation passed for changed MCP/Selenium fixture and test files; and `git diff --check` exited 0 (line-ending notices only). These do not exercise PostgreSQL or a Firefox browser. No BrowserStack session was created.

## PR #43 final code verification (2026-12-20)

- GitHub Actions run `50590613444` completed successfully on source commit `e6d411bf86c951013f67b2e63033241931227128`.
- Backend Tests & DB Migrations passed. Its two pytest groups reported **113 passed** and **67 passed**; the migration round-trip and schema check step also completed successfully.
- Selenium passed all nine scenarios in each supported CI browser: Chrome **9/9 in 24.53s**, Firefox **9/9 in 38.68s**, and Edge **9/9 in 19.43s**.
- Frontend Production Build, Production-Mode Security Gate, Secret Scan (Gitleaks), and CI Quality Gate Summary all passed. Vercel Preview Comments completed successfully.
- BrowserStack Local tunnel and remote browser execution remain unverified; this CI run did not create BrowserStack sessions. The founder's earlier Local startup timeout is documented above. Additional spend: ₹0.
- The final documentation update is a later commit and requires a fresh successful PR check set before merge.
