# Unified remediation register

Baseline bf37e1676c7bc30553f6421372c312a1a0622b9a, develop/security-hardening. Tracked state clean, fsck exit 0, twelve pre-existing build artifacts excluded. Recover original tracked bytes with git show HEAD:path. Protected SHA256 before edits

- CandidateApprovalsStudio.jsx 1BE96049374C589613A1A487060D75CABB6C5D19C7935642F1647C092479C0FB
- PatternApprovalBoard.jsx 67EAC028C7D7CD3D509D931F2EABA3E85ADFA567159A50688DFBA3C85115BB65

Non-TR numbering within the supplied groups is provisional pending the original full report. See AUDIT_FINDINGS.md for historical TR evidence. Unassigned severity and linkage need confirmation. OPEN means correction and positive and negative runtime evidence are outstanding.

|ID|Scope|Disposition|
|---|---|---|
|SEC-001|SSO assertion forgery|OPEN|
|SEC-002|Persona directory|OPEN|
|SEC-003|MCP session revocation|OPEN|
|SEC-004|MCP workspace scope|IMPLEMENTED â€” VERIFICATION PENDING|
|SEC-005|Caller controlled evidence|IMPLEMENTED â€” VERIFICATION PENDING|
|SEC-006|Permit bindings|OPEN|
|SEC-007|Intent durability|OPEN|
|SEC-008|Job authority|OPEN|
|SEC-009|Source ownership|IMPLEMENTED â€” VERIFICATION PENDING|
|SEC-010|History and aggregates|OPEN|
|SEC-011|Outbound destinations|OPEN|
|HIST-001|Historical provenance and revocation|OPEN|
|WORK-001|Delegation|OPEN|
|WORK-002|Recovery|OPEN|
|WORK-003|Lease expiry|OPEN|
|WORK-004|Publication fencing|OPEN|
|WORK-005|Storage durability|OPEN|
|WORK-006|Version hash|OPEN|
|WORK-007|Readiness|OPEN|
|WORK-008|Scheduled sync|OPEN|
|MCP-001|Transport parity|OPEN|
|MCP-002|Tool risk|OPEN|
|MCP-003|Workflow permits|OPEN|
|MCP-004|Replay and simulation|OPEN|
|MCP-005|Crash reconciliation|OPEN|
|DB-001|Schema drift|VERIFIED RESOLVED (e29b7d4a1c8f auditor + f3a8c1d2e9b4 conflict_status; alembic check clean; test_schema_enum_consistency green)|
|DB-002|Historical upgrades|LOCALLY VERIFIED (`b32c921473ef -> g4b9d2e3f0c5` preserved rows + `pg_dump`/`psql` restore verified `g4b9d2e3f0c5`, restored `mcp_execution_records` row & all 5 indexes, exit 0)|
|AI-001|Current trust|OPEN|
|AI-002|Confidence floor|OPEN|
|AI-003|Evidence eligibility|OPEN|
|AI-004|Ranking|OPEN|
|AI-005|Citation failures|OPEN|
|AI-006|Prompt boundaries|OPEN|
|AI-007|Cache identity|OPEN|
|UI-001|Drift URL|OPEN|
|UI-002|Workspace readiness|OPEN|
|UI-003|Authenticated export|OPEN|
|UI-004|Origin isolation|OPEN|
|UI-005|Review pagination|OPEN|
|QA-001|Regression failures|LOCALLY VERIFIED â€” INDEPENDENT VERIFICATION PENDING (`acc-r1` & `acc-r2` both `EXEC_SOURCE_SHA256=8ADEC934...393D` [`399`], `TEST_FIXTURE_SHA256=4B472402...0F45` [`952`], `TEST_DOCS_SHA256=6AC13DD5...2F33` [`29`], `DEPENDENCY_SHA256=7AF2EFFB...472` [`13`], `TEST_INVENTORY_SHA256=9E7195C8...790D` [`1,439` nodes], `1,430 passed, 0 failed, 9 skipped, 0 errors`, exit 0)|
|QA-002|Fixtures|VERIFIED RESOLVED locally (portable manifest paths, deterministic read-path E2E fixture, disposable staging schema bootstrap, folder golden eval user/workspace scoping; Northbridge .docx externally absent and explicitly skipped)|
|QA-003|Nested routes|OPEN|
|QA-004|Vacuous assertions|OPEN|
|QA-005|Browser coverage|IN PROGRESS (latest founder full local Chrome run `trulin-selenium-20261219215136-4f9114`: 8/9 passed, 1 failed, cleanup exit 0. The remaining document check read the reader toolbar before seeded page text finished rendering; the test now waits for visible seeded content within the existing 25s limit. Focused compilation/collection pass; a fresh full run is required. BrowserStack remains gated on local 9/9; UI mutation/security/responsive coverage remains open.)|
|ENG-001|Membership states|OPEN|
|ENG-002|Last administrator|OPEN|
|ENG-003|Approval idempotency|OPEN|
|ENG-004|Escalation linkage|OPEN|
|ENG-005|Review history|OPEN|
|ENG-006|Duplicate routes|OPEN|
|ENG-007|Error contracts|OPEN|
|ENG-008|Ledger visibility|OPEN|
|ENG-009|Migration safety|OPEN|
|ENG-010|Feedback durability|OPEN|
|ENG-011|Diagnostics|OPEN|
|ENG-012|Frontend composition|OPEN|
|TR-001|Ingestion completion can overstate processing success|OPEN|
|TR-002|Uploaded file durability depends on local filesystem availability|OPEN|
|TR-003|Job recovery needs explicit multi-instance coordination|OPEN|
|TR-004|Citation verification failure does not universally produce abstention|OPEN|
|TR-005|Decision vocabulary differs from intended product contract|OPEN|
|TR-006|Synchronization locks are process-local|OPEN|
|TR-007|Chat confidence uses minimum values|OPEN|
|TR-008|Review queue loading has fixed collection limits|OPEN|
|TR-009|Frontend test command has narrow coverage|OPEN|
|TR-010|Backend dependencies lack reproducible version constraints|INDEPENDENT PASS - accepted Python package scope remains unchanged. This run matched all 87 production/test lock versions against canonical `pip freeze` and `pip check` was clean; no full TR-010 requalification was repeated. OS package/bit-for-bit image reproducibility is not established. See `docs/PQ5_FOUNDATION_INDEPENDENT_ACCEPTANCE.md` and `verify-artifacts/pq5-foundation-requalification-independent-20270102/`.|
|TR-011|Development migration fallback can conceal schema inconsistencies|INDEPENDENT PASS - current test image contains `/app/start.sh` matching repository bytes; shell syntax, `pip check`, and canonical startup regression pass. Canonical suite: 2,170 passed, 0 failed. See `docs/PQ5_FOUNDATION_INDEPENDENT_ACCEPTANCE.md` and `verify-artifacts/pq5-foundation-requalification-independent-20270102/`.|
|TR-012|Frontend application composition is excessively centralized|OPEN|
|TR-013|Historical migration depends partly on current ORM metadata|CORRECTED (v3) — READY FOR INDEPENDENT REQUALIFICATION (prior v2 HOLD: index rename/recreate TOCTOU race and default-only `def_sha256` omission. Fixed with v3 in `f7a1b5c4d326`: atomic PL/pgSQL `_drop_table_verified`/`_drop_index_verified` verifying exact pre-drop identity + post-drop OID removal with transaction rollback; expanded `_fetch_table_definition_sha256` hashing `pg_get_expr(d.adbin, d.adrelid)`, identity/generated/collation, full `pg_constraint`, and `relkind`/`relpersistence`/`reloptions`; v1/v2 markers fail closed. 16/16 targeted PQ5 tests, post-fix default probe `EXIT=1`, real `pg_restore` drill fail-closed, 35 tables / 297 relational stmts EXACT_MATCH, canonical suite 2,178 passed, 0 failed, 10 skipped. `IDREQUAL_RESIDUE_COUNT=0`, `TR013V3_RESIDUE_COUNT=0`. Evidence: `verify-artifacts/pq5-tr013-txsafety-20270102/`.)|
|TR-014|Development identity fallbacks in permission dependency|OPEN|
|TR-015|Authentication dependency variants create inconsistent endpoint policy|OPEN|
|TR-016|JWT session check does not require a session claim|OPEN|
|TR-017|JWT decode errors are exposed in authentication responses|OPEN|
|TR-018|Tenant isolation not demonstrated across resource paths|IMPLEMENTED â€” VERIFICATION PENDING (resource_isolation_3a 24/24, lineage_security, MCP reviews 1-5 green)|
|TR-019|MCP execution security contract not verified end to end|LOCALLY VERIFIED â€” INDEPENDENT VERIFICATION PENDING (pre-dispatch durable intent `mcp_execution_records` migration `g4b9d2e3f0c5`, `execute_mcp_tool()` ordering, `test_mcp_durable_execution_faults.py` fault/concurrency suite + MCP E2E green across both canonical runs)|
|TR-020|Grounding, citation validation and abstention not verified end to end|LOCALLY VERIFIED â€” INDEPENDENT VERIFICATION PENDING (AnswerVerifier phrase bypass removed, strict cited-passage numeric/unit verification, `PARTIALLY_GROUNDED` never `is_verified=True`, `build_application_abstention()`, `Section Context` uncited numeric redaction, `action_evaluation` single-line handling, `test_answer_verifier_adversarial.py`, IA-02 gold-set `TP=17 FP=0 FN=0` / `100.00%` exact P/R/coord/modality/unit, green in both clean runs)|
|IA-01|Claim-level / cited-passage answer grounding (`PARTIALLY_GROUNDED` must never be `is_verified=True`)|LOCALLY VERIFIED â€” INDEPENDENT VERIFICATION PENDING (semantic checks on polarity/modality/condition/wrong-source/uncited normative claims; `Section Context` redacts uncited numeric/normative quotes; explicit `evaluated_action` parameter rejects forged headers; `test_answer_verifier_adversarial.py` + GCP golden eval green in `acc-r1` & `acc-r2`; deterministic checks, not NLI)|
|IA-02|Gold-set benchmark strict one-to-one TP/FP/FN matching & self-test|LOCALLY VERIFIED â€” INDEPENDENT VERIFICATION PENDING (17-row inventory reconciled: `TP=17 FP=0 FN=0 Duplicates=0`, `16 approve + 1 review` [`Joining Bonus Recovery`], exact modality/coord/unit `100.00%`, expanded negative self-tests green in `acc-r1` & `acc-r2`)|
|IA-03|MCP proxy non-simulated fail-closed behavior|LOCALLY VERIFIED â€” INDEPENDENT VERIFICATION PENDING (`mcp_proxy_service.py`: non-simulated fails closed with `success=False, permit_token=None, simulated=False, simulated_output=None`, genuine `guardrail_verdict` preserved; simulated sets `simulated=True`; tests green in `acc-r1` & `acc-r2`)|
|IA-04|Startup + periodic recovery & active-operation lease protection|LOCALLY VERIFIED â€” INDEPENDENT VERIFICATION PENDING (`heartbeat_execution()`, `COALESCE(updated_at, dispatched_at)`, `FOR UPDATE SKIP LOCKED`, 60s periodic sweep + startup sweep in `app/main.py`; verified directly by lifespan, long-running heartbeat, and concurrent recovery tests in `acc-r1` & `acc-r2`)|
|IA-05|Frontend fail-closed verification metadata rendering (`AgentChatPlayground`)|LOCALLY VERIFIED â€” INDEPENDENT VERIFICATION PENDING (`verificationDisplay.js`, `npm test` `16/16`, `npm run build` `9.24s`; end-to-end visually confirmed in Chromium/Firefox/WebKit via `04_historical_ia05.png`)|
|IA-06|Sanitize unexpected REST, JSON-RPC, and domain MCP exception strings|LOCALLY VERIFIED â€” INDEPENDENT VERIFICATION PENDING (`_sanitize_public_mcp_error()` scrubs DB/path/trace strings behind correlation IDs across `PermissionError`/`ValueError` & unexpected exceptions; green in `acc-r1` & `acc-r2`)|
|IA-07|Unique Compose project identity & multi-resource collision refusal|LOCALLY VERIFIED â€” INDEPENDENT VERIFICATION PENDING (auto-unique project, collision refusal `exit 2` verified simultaneously against container+network+volume: `COLLISION_EXIT=2, NET/VOL/CTR_EXISTS=True`)|
|IA-08|Categorized non-recursive mounted-input content fingerprinting|LOCALLY VERIFIED â€” INDEPENDENT VERIFICATION PENDING (`EXEC_SOURCE_SHA256`, `TEST_FIXTURE_SHA256`, `TEST_DOCS_SHA256`, `DEPENDENCY_SHA256`, `SOURCE_CONTENT_SHA256` [`1,393` files] identical across `acc-r1` & `acc-r2`)|

Additional assurance work remains open for backup, restoration, synthetic journeys A through J, lifespan, configuration, reproducibility, CI, load, accessibility of unavailable features and managed database readiness.

## Integrated verification continuation checkpoint (2026-12-19)

- Actual environment: branch `develop/security-hardening`, HEAD `bf37e1676c7bc30553f6421372c312a1a0622b9a`, working tree remained at 163 porcelain entries before this checkpoint. Docker CLI 29.7.2 and Compose v5.5.0 are installed; Docker Engine named-pipe access is denied in this Codex process. No container/database identity was available and no Docker resource was started, stopped, or removed.
- BrowserStack credentials were present in process environment (values were not read into output or stored). A read-only Automate plan API query returned Free plan, 5 parallel sessions allowed, 0 running, 0 queued. No BrowserStack session or Local tunnel was started because no isolated test application was reachable; no session evidence exists. Existing entitlement only; spend remained â‚¹0.
- Dedicated `backend/.venv` is Python 3.10.0 with Selenium 4.54.0 and browserstack-local 1.2.16. Project container is Python 3.11. Chrome is installed (159.0.8154.110); local Playwright browser inventory could not be read because access to `%LOCALAPPDATA%\ms-playwright\.links` was denied. `backend/.venv/Scripts/python.exe -m pytest backend/tests/e2e/test_smoke_e2e.py -m e2e --collect-only -q` collected all 9 scenarios (exit 0); no scenarios executed. Without `-m e2e`, repository pytest defaults deselect all 9 (exit 1, no tests collected).
- Frontend verification executed in `frontend`: `npm.cmd test` passed 16/16 (exit 0); `npm.cmd run build` passed (exit 0, 7.99s), with Vite's existing large-chunk warning for PDF/vendor assets. `git diff --check` exited 0 with existing LF/CRLF notices.
- No new backend, Selenium runtime, Playwright, migration, database, persistence, or BrowserStack workflow result is claimed. Earlier canonical backend and local cross-browser results remain historical evidence only, not reruns in this checkpoint. The 3 named authoritative audit reports remain absent and explicit evidence blockers.
- Continuation: in normal PowerShell with Docker Engine access, first run `docker version` and `docker compose version`; then execute the isolated Playwright runner using `& .\scripts\run_e2e_isolated.ps1 -ProjectName trulin-e2e-20261219smoke -DisposableDb trulin_test_fresh_2026121919 -Browsers @('chromium','firefox','webkit')`. It refuses collisions and cleans only invocation-owned resources. For Selenium, use isolated test services with an explicitly mapped local disposable PostgreSQL endpoint; set `APP_ENV=test`, matching `TRULIN_DISPOSABLE_DB` and `DATABASE_URL`, then run `backend/.venv/Scripts/python.exe -m pytest backend/tests/e2e/test_smoke_e2e.py -m e2e -vv -ra --tb=short` from the repository root. Set `BROWSERSTACK_TARGETS=chrome:Windows:11` for the first remote smoke only after the isolated app is reachable, then inspect plan usage before adding targets. Never put credentials in commands or artifacts.

## Selenium host port publication correction (2026-12-19)

- Disposition: IMPLEMENTED; RUNTIME VERIFICATION PENDING. Canonical test Compose network remains internal-only. The generated Selenium-only override relaxes internal mode for the invocation project and retains a 127.0.0.1-only port. The exact reported Windows failure has not been reproduced, so internal-network causality is unconfirmed.
- Effective Compose JSON is validated before `up`; Docker inspect structured binding JSON replaces `docker compose port` output as the runtime authorization source. Sanitized expected/actual mapping diagnostics are emitted. Tests cover valid and invalid effective network mappings and missing, wildcard, unexpected, duplicate and extra runtime bindings.
- Authenticated host DB settings, bounded loopback readiness, asyncpg authentication, database identity, Alembic head, app/frontend readiness and cleanup gates remain. Vite requests stay same-origin `/v1` and route through the loopback backend proxy; BrowserStack Local only needs frontend access.
- Verification: focused pytest result 9 passed. Docker Engine access was unavailable; no Docker container, database, migration, Selenium scenario, BrowserStack session or tunnel was run. No runtime pass is claimed; ₹0 additional expenditure.
- Follow-up: run local Selenium smoke in normal PowerShell. If loopback host connectivity remains refused, adopt the containerized backend fixture architecture instead of further host networking changes.

## Selenium shared authentication timeout root cause (2026-12-19)

- Disposition: IMPLEMENTED; SELENIUM RUNTIME VERIFICATION PENDING. Supplied evidence confirms all nine browser cases timed out on a login page, with `/auth/me` and dependent organization/workspace/chat API requests returning 401. The Selenium fixture omitted JWT `session_id` and persisted `User.active_session_id`; the auth dependency correctly rejected the session, and AuthContext logged out/cleared the token.
- The fixture now obtains an access token through the existing password-login API, which creates a matching persisted active session. It also seeds a real synthetic workspace and folder-scoped documents, then checks browser `/auth/me` identity and authenticated-shell/workspace readiness before scenarios begin. This preserves session enforcement and exercises password auth.
- Reconciled current selectors. `Documents` replaces obsolete `Document Explorer`; download check now exercises current extracted plain text export and verifies seeded content rather than a nonexistent `document-download`/`parsed=true` endpoint. All nine original scenario names and functional answer/citation/abstention/conflict checks remain.
- Added per-timeout redacted diagnostics (test/UI state/selector/URL/title/visible text/screenshot/console/API failures), local-only greeting diagnostic mode, and a full app/migration/config/dependency/fixture/test source fingerprint required for local acceptance and BrowserStack gating.
- Focused no-Docker runtime/Alembic/redaction unit tests: 14 passed. Python and PowerShell parsing and Selenium collection results are documented in `docs/TESTING_AND_VERIFICATION.md`. The 9/9 founder run is failure evidence, not a pass; no new Selenium or BrowserStack execution occurred. ₹0 additional expenditure.
- Follow-up: run the single greeting diagnostic in normal PowerShell. Only after it passes should the full nine-case local acceptance run be attempted; BrowserStack remains blocked until full local pass evidence matches the current complete source digest.

## Selenium full-suite failure corrections (2026-12-19)

- Founder run `trulin-selenium-20261219212726-bb8e3b` exercised all nine Chrome scenarios: 7 passed and 2 failed in 39.83s; Selenium duration was 42.988s, total runner duration 65.617s, cleanup exit 0, and reported additional spend ₹0. Database identity, migration head `g4b9d2e3f0c5`, backend/frontend/proxy readiness and authenticated UI readiness passed. No BrowserStack sessions were created.
- Conflict display root cause: retrieval emits `source_a`/`source_b`, `claim_a_text`/`claim_b_text`, and `claim_a_id`/`claim_b_id`; the chat UI fallback only read the older `claim_1_*`/`claim_2_*` schema and rendered generic placeholders. The UI now uses actual retrieval claim text and source names, retains structured pathways as fallback, and no longer invents rule placeholders. Three Node regressions cover both data paths and incomplete records.
- Document preview root cause: Selenium searched for a button whose `title` equaled the document name, but the page renders that name as table-row text and has a separate “Preview” button. The test now clicks “Preview” inside the exact seeded document row and retains preview-content and plain-text export checks.
- Post-edit verification: frontend tests passed 19/19; Vite production build passed with the existing large-chunk warning; the new document XPath matched exactly one “Preview” button in the saved founder DOM; Python compilation passed; pytest collection found all 9 scenarios; and `git diff --check` exited 0 with existing LF/CRLF notices. The temporary build output was removed after verifying its path. Docker CLI version read succeeded (29.7.2), but the isolated runner could not load: PowerShell raised `PSSecurityException` because scripts are disabled; `Get-ExecutionPolicy -List` showed all scopes `Undefined`. No policy was changed or bypassed, and the runner did not create infrastructure. No migration, Selenium browser or BrowserStack run occurred after these edits. The founder report digest `6A99A8C35C9F5859F861CB2B21F8B2773AF9E4F8991367F3CA3012F6A931F914` predates the changes and is stale.
- Next: rerun the full local SMOKE command documented in `TESTING_AND_VERIFICATION.md` from normal Windows PowerShell with Docker Engine access. BrowserStack remains gated until a fresh full report shows 9/9 passing, successful cleanup and the current source fingerprint.

## Selenium document preview readiness follow-up (2026-12-19)

- Founder rerun `trulin-selenium-20261219215136-4f9114` passed 8/9 local Chrome scenarios in 24.65s (Selenium 28.223s; total runner 55.262s), then cleaned the invocation-owned Compose project with exit 0. Database identity, migrations/head `g4b9d2e3f0c5`, backend/frontend/API proxy and authenticated UI readiness passed. No BrowserStack sessions; additional spend ₹0.
- The only failure was the preview-content assertion immediately after `[data-testid="document-preview"]` first appeared. At that moment Selenium saw only the reader toolbar; the saved failure screenshot shows loading placeholders, while the saved DOM captured shortly afterward contains the expected billing heading and claim text. Document detail, structured and artifact requests returned 200; the synthetic fixture's `/file` request returned 409 because it has no persisted original upload. The test is about parsed preview/export, so this response is not treated as evidence of a failed API-read path.
- Replaced the presence-only wait with a content-readiness condition requiring the seeded heading or verified claim text to be visible in the preview. It reuses the existing 25-second limit and retains the explicit assertion. `py_compile`, collection of all 9 cases and `git diff --check` passed after the change. No post-change browser run is claimed.
- Founder report digest was `F55AFBC75923B2A77907EE48953F25A9D42009391EE0FB1AD1CCB81C2D7A64C6` over 881 files; it predates this final readiness change and is stale. Rerun the full local suite using the command in `TESTING_AND_VERIFICATION.md`; no BrowserStack run until the result is 9/9 with successful cleanup and a current fingerprint.


## Selenium fixture login validation follow-up (2026-12-19)

- The latest founder greeting diagnostic reached the isolated app but fixture setup received HTTP 422 from password login. The fixture used the reserved-use `.test` email domain, rejected by the endpoint's `EmailStr` request validation; URL, JSON request fields/content type, and password length matched the endpoint contract.
- Corrected generated synthetic addresses to `@example.com`; added redacted field-location/error-type diagnostics and a route-level contract/session regression for login followed by `/auth/me`. Authentication validation and session enforcement are unchanged.
- Regression verification passed 16/16 targeted tests, Python compilation, PowerShell 5.1 parsing, nine-test collection, and `git diff --check`. PostgreSQL, browser and BrowserStack runtime verification remain pending; QA-005 stays in progress. See the corresponding entry in `TESTING_AND_VERIFICATION.md` for the founder rerun command.

## Selenium greeting history redaction follow-up (2026-12-19)

- Latest founder diagnostic confirms login and authenticated UI readiness, then fails because chat history returns the fail-closed withheld-content placeholder for an evidence-free greeting. Root cause: conversational service early returns omitted `workspace_id`; serializer required workspace scope and also misclassified all unreferenced assistant messages as revoked.
- Added effective workspace metadata to conversational early returns and a narrow serializer exception for workspace-visible, explicitly conversational/greeting-clarification messages with no evidence references. Revoked or missing workspace scope and unreferenced non-conversational assistant messages remain fail closed.
- Targeted non-Docker tests passed 12/12, Python compilation and `git diff --check` passed. Founder run cleanup exited 0. Post-fix browser run is pending because Docker Engine access is denied to this Codex process; no BrowserStack session occurred. QA-005 remains in progress. See `TESTING_AND_VERIFICATION.md` for the exact rerun command.

## Selenium greeting diagnostic result (2026-12-19)

- The corrected local Chrome greeting diagnostic passed in founder project `trulin-selenium-20261219212018-b8abcf`: JUnit 1/1 passed, Selenium and runner exit 0, Alembic head verified, and invocation-owned cleanup exit 0. Evidence is stored in `verify-artifacts/selenium/trulin-selenium-20261219212018-b8abcf/`.
- This verifies only the greeting case. The full nine-scenario local Selenium suite remains pending; no BrowserStack session was started. The recorded 879-file digest predates this documentation update, so the next acceptance run must generate current evidence. QA-005 remains in progress.

## BrowserStack remote timeout lifecycle correction (2026-12-19)

- Founder local run `trulin-selenium-20261219220452-670491` passed **9/9** Chrome scenarios (JUnit 35.119s; runner/test/cleanup exit 0). Founder BrowserStack run `trulin-selenium-20261219220707-7d4300` timed out after 300.494s with exit 124 and cleanup exit 0; its report has no session IDs, JUnit, or BrowserStack evidence directory.
- Confirmed instrumentation defect: `Invoke-NativeSafely` used `ReadToEndAsync()` and discarded captured stdout/stderr on timeout, then killed pytest before Python teardown. No exact remote hang stage can be confirmed. Backend logs contain no synthetic fixture login request; the remote browser did not demonstrate an authenticated application state. BrowserStack preflight/plan discovery succeeded and selected Windows 11 Chrome `160.0 beta` for `latest`.
- Remediation: native output now streams with per-line secret redaction to a flushed `pytest.log`; Selenium writes durable JSONL stage checkpoints; BrowserStack Local startup/stop and Selenium remote commands have explicit finite timeouts; session IDs are atomically recorded immediately on creation; parent cleanup closes only still-running sessions under this invocation's unique build/session names and retries its exact Local tunnel stop. Dynamic `latest` selectors filter prerelease browser versions. The existing frontend-only `localhost,<port>,0` allowlist and loopback Vite-to-FastAPI proxy are preserved; no database/backend tunnel or application behavior change was made.
- Focused no-Docker tests passed **21/21**; Selenium collected **9/9**; Python compilation, PowerShell 5.1 parsing, isolated live-output timeout verification, and `git diff --check` passed. No Docker, Selenium browser, BrowserStack tunnel/session, DB, or additional spend was used for this correction. The 9/9 founder report's 881-file digest is stale after the harness changes; the next step is a fresh full local run from founder-controlled Windows PowerShell. Further BrowserStack sessions require founder approval and current matching local acceptance evidence.

## BrowserStack Local standalone diagnosis (2026-12-19)

- Founder host evidence: account/API and binary preflight succeeded, but Local startup exceeded 75 seconds; no remote session was recorded; the Local stop helper exited 1 while the runner reported cleanup exit 0.
- The latest report `trulin-selenium-20261219230139-d8e4bf` has start/timed-out JSONL checkpoints 75.102s apart, only a timeout in `pytest.log`, no BrowserStack session, and readiness-only backend logs. The repository's Selenium reports do not contain a prior successful Local handshake artifact.
- Installed SDK 1.2.16 source confirms an unbounded `Local.start()` `communicate()` call after spawning the binary with pipes; `Local.stop()` swallows exceptions. This is a confirmed wrapper/lifecycle risk. The historical run has no native handshake, output log, or tunnel checkpoint, so the underlying host transport result is not yet known.
- Added a standalone, bounded diagnostic using the SDK's cached-binary validation and command generator, one ephemeral `127.0.0.1` HTTP endpoint, a unique Local identifier, and only `localhost,<port>,0`. It captures and redacts native output, then verifies Local stop/process disappearance and endpoint cleanup. It creates no remote session, Docker/app/database resource, or paid operation.
- Fixed Selenium runner cleanup reporting so a Local stop failure or other cleanup error produces nonzero `cleanup_exit_code`. Targeted BrowserStack tests passed 17/17; Python compilation and Windows PowerShell 5.1 parsing passed. Live Local connection/shutdown is still pending founder execution; this Codex process has no BrowserStack credential environment values and effective PowerShell policy is `Restricted`. No policy bypass/change or tunnel attempt was made; no tunnel fix is claimed. Additional expenditure ₹0.
- Founder command: `Set-Location B:\Trulin; & .\scripts\diagnose_browserstack_local.ps1` in the approved Windows PowerShell process with `BROWSERSTACK_ACCESS_KEY` supplied by environment. See `TESTING_AND_VERIFICATION.md` for the full command and artifact contract.


## PQ5 Foundation Targeted Corrections ? 2027-01-01

This section records the targeted correction pass after the original independent HOLD above. It preserves that independent report and does not convert it into an independent acceptance.

- **TR-011 correction verified:** `backend/Dockerfile.test` copies the current `start.sh`; `docker-compose.test.yml` mounts it at `/app/start.sh` read-only. The built canonical test image contains the same SHA-256 as `backend/start.sh`; shell syntax and `pip check` pass. The complete canonical suite now includes and passes `test_tr011_start_sh_has_no_silent_migration_fallback`.
- **TR-013 correction verified:** migration `f7a1b5c4d326` records created/preserved ownership for all nine target tables and all 28 indexes in a checksummed `alembic_version` table comment. A downgrade without a valid ownership record refuses before DDL; recorded migration-owned tables are dropped, pre-existing tables/data survive, f7-created indexes on pre-existing tables are removed, and the previous Alembic comment is restored. Revision IDs and ancestry are unchanged.
- **Regression coverage:** the populated and empty pre-existing table cases, mixed ownership, owned-table downgrade, ambiguous legacy refusal with data/revision preservation, and fresh later migration chain all passed in the complete run.
- **Fresh canonical backend suite:** 2,180 tests collected; 2,170 passed, 0 failed, 10 skipped, 12 warnings, 5 subtests passed in 287.28s; exit 0. Fresh `alembic upgrade head`, `alembic current` (`n2b3c4d5e6f7`), and `alembic check` passed.
- **Schema comparison:** fresh corrected PostgreSQL 16 schema has the same 35 application tables and identical schema SQL statements after excluding one intentional `COMMENT ON TABLE public.alembic_version` ownership record. No relational schema changes were introduced by the ownership mechanism.
- **TR-010:** accepted lock files and package inventory are unchanged. The previous accepted 13-path fingerprint comparison has 11 exact matches; the two intended differences are the f7 ownership correction and test-image startup-script packaging.
- **PQ4-D artifact reconciliation:** 28 historical manifests contain 683 entries, not 680. All 17 curated Git blobs match their manifest. Five current worktree hash differences resolve to three CRLF conversions and two preserved logs with trailing whitespace on five lines; no original evidence or manifest was rewritten.
- **Evidence:** `verify-artifacts/pq5-foundation-correction-20270101/`, including canonical runner logs, corrected schema dump, manifest reconciliation, and `SHA256SUMS.txt`.
- **Disposition:** targeted corrections are verified and ready for independent requalification. This remains distinct from independent acceptance and production readiness.


### TR-013 v2 independent requalification amendment (2027-01-02)

The v2 correction passes its 14 targeted tests, fresh migration checks and the independent canonical backend suite (2,176 passed, 10 skipped, 12 warnings; 5 subtests). Independent PostgreSQL boundary probes nevertheless found two downgrade safety defects: rename/recreate of an owned index can race the identity check and a name-based DROP deletes the replacement; a default-only change is omitted from the table definition fingerprint and downgrade deletes the changed table. Status remains **HOLD** pending atomic index validation/drop and complete material table-definition fingerprinting. Evidence: `verify-artifacts/pq5-tr013-identity-independent-20270102/`.


### TR-013 v3 independent requalification amendment (2027-01-02)

The v3 migration passes all 16 focused PQ5 tests. Independent transaction-boundary and real backup/restore probes confirm the index postcondition exception rolls back earlier table drops and that restored-database downgrade refuses safely while forward upgrade remains available. The corrected canonical backend run has one unrelated PQ2 regression assertion failure (2,177 passed, 10 skipped, 1 failed, 13 warnings, 5 subtests); no PQ2 source/test change was made. TR-013 safety findings are closed by the probes, but foundation independent requalification remains **HOLD** until the required canonical runner is green. Evidence: `verify-artifacts/pq5-tr013-txsafety-independent-20270102/`.


### PQ5 foundation final independent acceptance (2027-01-02)

The three test-only corrections independently pass. The original PQ2 message assertion is unchanged and now passes with the intended pending-cleanup guard; test cleanup removes only exact test-created MCP permit JTIs. Full canonical backend: 2,178 passed, 0 failed, 10 skipped, 12 warnings, 5 subtests, exit 0. The post-suite same-database PQ2 rerun passed; permits, bound HITL escalations and pending cleanup rows were zero; Alembic head/check passed. Eight prior PQ5 manifests and the nine-entry correction manifest verify. **PQ5 foundation independent acceptance PASS**; broader qualification remains separate. Evidence: `verify-artifacts/pq5-foundation-final-independent-20270102/`.
