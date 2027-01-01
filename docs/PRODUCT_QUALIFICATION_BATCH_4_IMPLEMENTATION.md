# Trulin — Product Qualification Batch 4-B Implementation Report

**Date:** 2026-12-30  
**Repository:** `B:\Trulin` (`main`, baseline `HEAD=0b3ada86000e370d6a6e59c3c88777988600014e`)  
**Alembic head:** `m1a2b3c4d5e6` (revises `l9a5b6c7d8e0`)  
**Status:** `PQ4-B IMPLEMENTATION COMPLETE — READY FOR BOUNDED INDEPENDENT REVIEW` *(Not independent acceptance; not production readiness proof.)*  
**Spend:** ₹0 (remaining founder budget: ₹3,000)

---

## 1. Scope Implemented

- **`PQ4-D01` — MCP workspace-token contract (`mcp_token_service.py`, `api/v1/mcp.py`, `McpIntegrationStudio.jsx`):**
  - Preserved existing `mcp_agent_tokens.workspace_id` FK (`folders.id` root UUID) while accepting authorized governance workspace slugs (`ws_<hex>`) and resolving them uniquely to their provisioned root folder (`parent_id IS NULL`).
  - Zero-root workspaces fail closed (`400`); multi-root workspaces fail closed (`409`); unauthorized same-org restricted workspaces fail closed (`403`, both slug & UUID); cross-org UUIDs fail closed (`403`); non-root folders fail closed (`400`); invalid/empty/whitespace/`all`/`global` slugs fail closed (`400`).
  - Workspace-scoped `mcp_token` callers cannot widen to org-wide or switch workspace (`403`). Human `ui_jwt` admins carrying an ambient browser `X-Workspace-Id` header can still explicitly issue org-wide or authorized workspace-scoped tokens.
  - Token views & list API expose enriched `workspace_slug` and `workspace_name`.
  - `McpIntegrationStudio.jsx` adds explicit **Organization-wide** vs **Workspace-scoped** radio controls + workspace dropdown, blocks missing/stale workspace selections (never silently falling back to org-wide), displays honest server `403`/`400` errors, displays scope badges on token cards and the one-time secret banner, and supports revocation.
- **`PQ4-D02` — Exact-byte webhook signatures (`webhook_service.py`):**
  - Added `serialize_and_sign_webhook_body()` serializing the final JSON payload **exactly once** to UTF-8 bytes (`separators=(",", ":")`, `ensure_ascii=False`, `default=str`), signing those exact bytes (`X-CTL-Signature: sha256=<hex>`), and transmitting them via `client.stream("POST", ..., content=body_bytes)`.
  - Preserved `build_generic_payload()`, `build_slack_payload()`, `build_pagerduty_payload()`, and `build_teams_payload()`.
- **`PQ4-D03` — Encrypted webhook signing secrets (`models/webhook.py`, `schemas/webhook.py`, `api/v1/webhooks.py`, `webhook_service.py`, migration `m1a2b3c4d5e6`):**
  - Expanded `webhook_subscriptions.secret_token` to `TEXT` and encrypted existing plaintext rows in place via `EncryptionService` (`trulin:v2:<kid>:<fernet>`).
  - Migration checks live column/index metadata to handle both fresh DBs (where historical `f7a1b5c4d326` used current ORM metadata) and true historical populated DBs safely. Downgrade refuses to decrypt secrets back to plaintext or truncate ciphertext.
  - Added `secret_action` (`preserve`/`replace`/`clear`) and `has_secret: bool` on `WebhookResponse` (never returns secret or ciphertext); rejects masked placeholder (`422`); returns HTTP `503` on encryption failure without persisting unusable rows.
  - Delivery-time `decrypt_webhook_secret()` fails closed on unmigrated plaintext, corrupt ciphertext, or missing keys without logging raw secrets.
- **`PQ4-D08` — Webhook delivery reliability (`models/webhook.py`, `schemas/webhook.py`, `webhook_service.py`, migration `m1a2b3c4d5e6`):**
  - Bounded streaming response read (`MAX_WEBHOOK_RESPONSE_BYTES = 65536` + `Content-Length` pre-check; stops chunk loop immediately on overflow).
  - Stable `event_id` (`X-CTL-Event-ID` header + `event_id` payload field + indexed `webhook_dispatch_logs.event_id`).
  - Bounded transient retry (`MAX_WEBHOOK_RETRY_ATTEMPTS = 3`, backoff `(0.05, 0.15)`) strictly for `5xx` and timeout/transport failures, preserving identical `event_id` across attempts (`attempt_number = 1..3`, `delivery_status = retrying | failed | delivered | blocked`). Does **not** retry `4xx`, redirects, SSRF blocks, oversized responses, or decryption errors. Does **not** claim exactly-once external delivery.
- **`PQ4-D06` — MongoDB fail-closed containment (`api/v1/sources.py`, `ingestion/sync_engine.py`):**
  - Unconditional fail-closed containment across all reachable runtime entry points (`POST /v1/sources/test-connection`, `POST /v1/sources/discover`, `POST /v1/sources/{id}/test-connection`, `POST /v1/sources/{id}/sync`, `SyncEngine._sync_owned()`, `SyncEngine.fetch_native_assets()` covering all 5 preview routes) with honest `blocked`/`503` messaging (`error_code="egress_unqualified"`), preserving stored credentials and existing synced evidence.
  - Fixed `except HTTPException: raise` in `discover_source_resources` so `503` is preserved honestly instead of rewritten to `400`.
  - Fixed `start_time` variable name inside `_sync_owned()`'s containment return path.
  - Unit-level `MongoDbConnector` TLS/SRV/TXT policy tests remain intact; no unrestricted bypass flag introduced.
- **`PQ4-D09` — Offline local connector icons (`ConnectorIcon.jsx`):**
  - Added accessible local inline SVG badges (`LOCAL_LIVE_PROVIDER_BADGES`, `data-icon-source="local-bundled"`) for all 6 live-flagged providers (`github`, `jira`, `confluence`, `slack`, `postgresql`, `mongodb` + aliases), eliminating external `api.iconify.design` requests and 404s with zero new packages.

## 2. Out-of-Scope / Preserved

- **Not modified:** `PQ4-D04`, `PQ4-D05`, `PQ4-D07` (deferred to **PQ4-C**), dedicated Agent CRUD, PQ3 `answer_verifier.py` / D8 / canonical decision vocabulary / `CandidateApprovalsStudio.jsx` / `PatternApprovalBoard.jsx` / `OperationalFactEvidence` trust boundary, financial controls, and the 3 unrelated PB3 scripts.
- **No production `OperationalFactEvidence` producer activated.**

## 3. Verification Evidence

- **Populated historical migration (`targeted_pg_and_migration.log`):** Seeded plaintext `secret_token` + secretless row on simulated old-shape `l9a5b6c7d8e0` (`VARCHAR(255)`, no `event_id`/`attempt_number`/`delivery_status`) → upgraded to `m1a2b3c4d5e6 (head)` → `alembic check` clean (`No new upgrade operations detected.`) → **`POPULATED_MIGRATION_VERIFY=PASS`**.
- **Targeted backend (disposable PostgreSQL + loopback HTTP receiver):**
  - 8 existing regression suites: **`80 passed, 0 failed`** (`targeted_pytest_final.log`).
  - New `test_pq4b_integration_contracts.py` (W1–W11, S1–S10, D03, H1–H10, D06): **`3 passed, 0 failed`** (`PQ4B_NEW_GREEN_EXIT=0`, `pq4b_new_tests_green.log`).
  - Combined targeted: **`83 passed, 0 failed`**.
- **Frontend:** **`73/73 passed` (`FE_TEST_EXIT=0`)**, **`1914 modules transformed`, `built in 24.93s` (`FE_BUILD_EXIT=0`)**.
- **Real Chrome verification (`pq4b_browser_report.json`):** **`PQ4B_BROWSER_EXIT=0`, `pass: true`, `6/6` checks passed, `iconify_requests: 0`**, zero page/console errors. Screenshots visually confirmed (`01_d09_local_live_provider_icons.png`, `02_d01_workspace_token_created_and_scoped.png`, `03_d01_org_and_revoked_ws_tokens.png`).
- **Docker cleanup:** `MATCH_COUNT=0` across containers, networks, volumes, and images for `trulin-verify-pq4b-20261230`.
- **Canonical backend run:** Intentionally reserved for **PQ4-D** after PQ4-C stabilizes.

## 4. Remaining Limitations & Next Step

- **PQ4-C pending:** `PQ4-D04` (HITL silent in-memory fallback), `PQ4-D05` (permit `ws_id=None` / revocation), `PQ4-D07` (HITL expiry/action-evidence binding/agent-owner SoD).
- **External qualification pending (`Q4-14`):** All 6 live providers require founder-provided sandboxes/credentials; MongoDB remains contained fail-closed until qualified network-layer egress controls exist.
- **Webhook limitation:** Bounded inline retry does not guarantee delivery across process crashes or provide exactly-once external delivery; receivers should deduplicate using `X-CTL-Event-ID`.

---

## 5. Corrective Pass 1 (2026-12-31) — Closing Independent Acceptance Hold

Addressed all five HOLD items from [PRODUCT_QUALIFICATION_BATCH_4_INDEPENDENT_ACCEPTANCE.md](PRODUCT_QUALIFICATION_BATCH_4_INDEPENDENT_ACCEPTANCE.md) (preserved verbatim):

- **D01 (`W9-A`..`W9-H`):** Replaced constructed `McpPrincipal` test with real API-issued tokens against authenticated `POST /v1/mcp` and `POST /v1/mcp/invoke`, seeded isolated workspace claims/evidence (`ALPHA_WS1`, `BETA_WS2`, `RESTRICTED_WS`, `ORGB`), verified ambient `X-Workspace-Id` / conflicting `arguments.workspace_id` / forged `X-Organization-Id` (`count == 0, claims == []`), positive same-workspace control, revoked token JSON-RPC `-32001` + HTTP `401`, and non-enumerating human JWT `404`.
- **D02 (`S1`–`S8`):** Replaced always-200 receiver with `_IndependentHmacReceiver` (stdlib `hmac`/`hashlib` only, zero app imports) rejecting tampered body (`S2`) and wrong secret (`S3`) with HTTP `401`, plus end-to-end wrong-secret dispatch (`401`, 1 attempt).
- **D03 (`M1`–`M12` + recovery runbook):** Rewrote `classify_and_convert_webhook_secret()` in `m1a2b3c4d5e6_pq4b_webhook_security.py` to detect and decrypt unprefixed legacy Fernet tokens (JSON `{"secret_token": ...}` and raw UTF-8) instead of double-encrypting them, leave valid `trulin:v2:` envelopes untouched, validate all rows before updating, abort atomically without echoing secrets on corrupt/wrong-key/missing-key inputs, and refuse destructive `downgrade()` whenever *any* `trulin:v2:` envelope or value >255 chars exists. Added [PQ4_WEBHOOK_ENCRYPTION_MIGRATION_RECOVERY.md](PQ4_WEBHOOK_ENCRYPTION_MIGRATION_RECOVERY.md).
- **D08 (`R1`–`R8` + UI status fix):** Replaced response-body buffering with byte-count-only `_count_bounded_stream_bytes()` and strict metadata diagnostics (`delivered`, `http_error`, `redirect_blocked`, `response_size_exceeded`, `outbound_policy_blocked`, `timeout`, `transport_error`, `secret_decryption_failed`) plus allowlist read-time suppression (`redacted_historical_diagnostic`) in `webhooks.py`. Fixed `WebhookSettingsModal.jsx` to render `2xx` as `OK`, `>=300` as `Error`, and `0` as `Failed`. Updated stale expectation in `test_mcp_agent_hub_completion.py` to `outbound_policy_blocked`.
- **D06 (`U1`–`U7`):** Added authoritative `availability_status`, `containment_notice`, and `capability_manifest.containment_active`/`containment_reason` in `/v1/sources/catalog` (`sources.py`). Updated `LiveConnectorsHub.jsx` and `ConnectDataSourceWizard.jsx` to display pre-credential containment banners, hide/disable MongoDB credential inputs, setup, test, discover, schedule, sync, and activate controls, while preserving existing MongoDB `Docs`, `Disconnect`, and all 5 other live providers.

### Corrective Pass 1 Verification Evidence (Disposable Infrastructure Only)
- **9-file targeted pytest suite (`pytest_targeted_9files.log`):** **`84 passed, 0 failed, 1 warning`** in 40.57s (`PYTEST_EXIT=0`).
- **D03 migration/rollback/recovery matrix (`docker_checks.log`):** Fresh `alembic upgrade head` + `alembic check` (`M1`), `POPULATED_UPGRADE_M2_M5_M9=PASS`, `MIGRATED_SECRET_INDEPENDENT_HMAC_M10=PASS`, `DOWNGRADE_REFUSAL_M11=PASS`, `ROLLBACK_*` & `RECOVERY_*` across corrupt legacy Fernet, wrong-key legacy Fernet, corrupt `trulin:v2:`, and missing keyring (`PASS`).
- **Backup/restore drill (`pg_backup_restore_drill.log`):** Real `pg_dump --format=custom` → `pg_restore --list` (`297` lines) → `pg_restore` into separate disposable DB (`34` tables, `m1a2b3c4d5e6`) → **`PG_BACKUP_RESTORE_DRILL=PASS`** (`DRILL_EXIT=0`).
- **Host unit checks (`host_unit_checks.log`):** **`6 passed, 0 failed`** (`HOST_UNIT_EXIT=0`).
- **Frontend & real Chrome (`frontend_test.log`, `frontend_build.log`, `pq4b_c1_browser_report.json`):** `npm.cmd test` **`73/73 passed`**, `npm.cmd run build` **`1,914 modules`** (`EXIT=0`), real Chrome controlled-route component checks **`8/8 passed`** (`U1`–`U7` + `D08` status labels, `iconify_requests: 0`, zero page/console errors).
- **Docker cleanup:** `MATCH_COUNT=0` for `trulin-verify-pq4bc1-20261230`.
- **Note:** Canonical backend suite and live-backend Chrome E2E remain reserved for **PQ4-D**. Evidence retained under `verify-artifacts/pq4-b-corrective-1-20261230/`.

---

## 6. Corrective Pass 2 (2026-12-31) — D03 Ambiguous Fernet Classification Only

Following independent re-verification (`verify-artifacts/pq4-b-independent-reverification-20261231/`, which accepted D01, D02, D03 backup/recovery, D08, D06, and bounded FE/browser verification while holding only D03 ambiguous legacy Fernet classification):

- **Pre-fix reproduction (`pre_fix_repro.json`):** Mutating the first character of a valid 120-char (89-byte decoded) legacy Fernet token changed version byte `0x80` → `0x7c`, bypassed the `gAAAAA` prefix check, and caused `classify_and_convert_webhook_secret()` to return `plaintext_encrypted` (`defect_reproduced: true`).
- **Minimal fix (`backend/alembic/versions/m1a2b3c4d5e6_pq4b_webhook_security.py`):** Replaced version-byte-only detection with `_classify_fernet_candidate()`. Values that match canonical padded URL-safe base64, Fernet envelope geometry (`len >= 73`, `(len - 57) % 16 == 0`), a non-`0x80` version byte, and zeroed upper timestamp bytes (`raw[2:5]` or `raw[1:4] == b"\x00\x00\x00"`) are classified `fernet_ambiguous` and abort the migration atomically with a sanitized error (no secrets/ciphertext logged, no automatic repair or guessing). Valid `gAAAAA`/version `0x80`, valid `trulin:v2:`, ordinary and unambiguous base64url plaintext, and NULL/empty semantics are preserved.
- **Tests & runbook:** Added `test_d03_c1_to_c12_ambiguous_fernet_classification_matrix` in `backend/tests/integration/test_pq4b_integration_contracts.py` and Scenario D + boundary limitations in [PQ4_WEBHOOK_ENCRYPTION_MIGRATION_RECOVERY.md](PQ4_WEBHOOK_ENCRYPTION_MIGRATION_RECOVERY.md).
- **Verification (`verify-artifacts/pq4-b-corrective-2-20261231/docker_checks.log`):**
  - Fresh `alembic upgrade head` + `alembic check`: clean (`m1a2b3c4d5e6`).
  - `C1`–`C12` classification matrix: **12/12 PASS** (`classification_matrix.json`, zero secret leakage).
  - Real PostgreSQL historical `l9a5b6c7d8e0` (`VARCHAR(255)`, no D08 columns) damaged-version rollback: **`PG_DAMAGED_VERSION_ROLLBACK=PASS`**.
  - Recovery & reapplication: **`PG_RECOVERY_AND_REAPPLICATION=PASS`**, **`INDEPENDENT_HMAC_POST_RECOVERY=PASS`**, **`DOWNGRADE_REFUSAL=PASS`**, **`PG_C3_INVALID_VERSION_ROLLBACK=PASS`**.
  - Complete corrected 9-file targeted backend pytest suite: **`85 passed, 0 failed, 2 warnings`** in 42.87s (`DOCKER_CHECKS_EXIT=0`).
  - Frontend source, dependencies, and config unchanged; independently accepted 73/73 FE tests, 1,914-module build, and 8/8 Chrome checks remain applicable (not rerun).

---

## 7. Corrective Pass 3 (2026-12-31) — Conservative Geometry-Only Classification Boundary

Following final independent re-verification (`verify-artifacts/pq4-b-final-independent-20261231/`, which held only D03 classification after demonstrating version+timestamp damage and unpadded damaged-version tokens fell through to `plaintext_encrypted`):

- **Both pre-fix failures reproduced (`pre_fix_repro.json`):** Failure A (`0x7c`, mutated timestamp bytes, 120 chars / 89 decoded bytes) and Failure B (damaged version + removed padding, 119 chars / 89 decoded bytes) both returned `plaintext_encrypted`, encrypting damaged ciphertext as the literal signing secret.
- **Conservative fix (`backend/alembic/versions/m1a2b3c4d5e6_pq4b_webhook_security.py`):** Removed all timestamp-byte heuristics and strict padding prerequisites. Added `_decode_fernet_candidate_bytes()` (bounded URL-safe base64 decode restoring missing trailing `=` strictly for structural classification without altering stored values). `_classify_fernet_candidate()` now rejects **every** non-`0x80` value matching Fernet envelope geometry (`decoded_len >= 73` and `(decoded_len - 57) % 16 == 0`) as `fernet_ambiguous`, regardless of timestamp bytes or padding presence.
- **Tests & runbook:** Updated C9 colliding 89-byte base64url expectation to require rejection (explicit rationale documented); added `test_d03_p1_to_p16_conservative_classification_and_mutation_matrix` (P1–P16 + 78-case bounded structural mutation matrix across 15B/23B/40B plaintext lengths, 4 invalid versions, 3 timestamp variants, and padded/unpadded/single-stripped representations); updated Scenario D in [PQ4_WEBHOOK_ENCRYPTION_MIGRATION_RECOVERY.md](PQ4_WEBHOOK_ENCRYPTION_MIGRATION_RECOVERY.md).
- **Verification (`verify-artifacts/pq4-b-corrective-3-20261231/docker_checks.log`):**
  - Fresh `alembic upgrade head` + `alembic check`: clean (`m1a2b3c4d5e6`).
  - Bounded mutation matrix (`mutation_matrix_results.json`): **`78` cases, `6` valid accepted, `72` mutated rejected, `0` plaintext fallbacks (`pass: true`)**.
  - Actual PostgreSQL: **`PGA_ROLLBACK=PASS`**, **`PGA_RECOVERY_AND_HMAC=PASS`**, **`DOWNGRADE_REFUSAL=PASS`**, **`PGB_ROLLBACK=PASS`**, **`PGB_RECOVERY_AND_HMAC=PASS`**, **`PG_COLLIDING_PLAINTEXT_ROLLBACK=PASS`**, **`PG_UNAMBIGUOUS_80B_PLAINTEXT_RECOVERY_AND_HMAC=PASS`**.
  - Complete corrected 9-file targeted backend pytest suite: **`86 passed, 0 failed, 3 warnings`** in 37.21s (`DOCKER_CHECKS_EXIT=0`).
  - Frontend source, dependencies, and config unchanged (`FRONTEND_SRC_SHA256` & `DEPENDENCY_SHA256` match accepted baseline); independently accepted 73/73 FE tests, 1,914-module build, and 8/8 Chrome checks retained (not rerun).

---

## 8. PQ4-C (2026-12-31) — Durable Governed Agent Authorization & Execution Security

Design doc: [PQ4C_GOVERNED_AUTHORIZATION_DESIGN.md](PQ4C_GOVERNED_AUTHORIZATION_DESIGN.md). Evidence retained under `verify-artifacts/pq4-c-20261231/`.

- **Scope:** Resolved `PQ4-D04` (durable HITL persistence, no silent in-memory fallback), `PQ4-D07` (approval lifecycle, binding, expiry, revocation cascade, direct + agent-owner-mediated SoD, historical unbound non-executability), and `PQ4-D05` (permit `scope_mode`/`workspace_id` enforcement, durable `mcp_issued_permits` registry, unconsumed-permit revocation, token-revocation cascade, strict lock ordering, `require_durable_record=True`).
- **Alembic migration:** `backend/alembic/versions/n2b3c4d5e6f7_pq4c_durable_authz.py` (`down_revision = m1a2b3c4d5e6`). Fresh install + `alembic check` clean; populated `m1a2b3c4d5e6` → `n2b3c4d5e6f7` upgrade preserves historical rows with `binding_complete = FALSE` (`POPULATED_UPGRADE_AND_CONSTRAINTS_M2_M5=PASS`); safe downgrade refuses dropping populated data (`DOWNGRADE_REFUSAL_M7=PASS`).
- **Test contract updates (zero security weakening):** Updated `test_governed_mcp_execution.py`, `test_mcp_phase1_security.py`, `test_mcp_second_review.py`, and `test_tr014_015_018_019_security_closure.py` to record durable permits via `issue_and_record_permit()`, pass explicit `allow_org_wide=True` where verifying org-wide permits, seed a real disposable `Organization` in `test_tr019`, and register the 3 new routes (`201` `/v1` / `165` strict / `36` allowlisted / `3` root / `204` total).
- **UI verification bugs caught & fixed in `HitlEscalationModal.jsx`:** Fixed Refresh button `onClick={() => fetchData()}` (previously passed click event as `AbortSignal`), added `boxSizing: 'border-box'` to the search input, and cleared stale `summary` KPIs when `/v1/hitl/escalations` or `/v1/hitl/summary` returns `503`.
- **Verification results:**
  - Targeted 15-file backend pytest suite (disposable PostgreSQL `trulin-verify-pq4c-20261231`): **`118 passed, 0 failed, 3 warnings`** in `52.74s` (`DOCKER_CHECKS_EXIT=0`).
  - Frontend unit tests: **`73/73` passed** (`FRONTEND_TEST_EXIT=0`); Vite build: **`1,914` modules transformed** (`FRONTEND_BUILD_EXIT=0`).
  - Real Chrome controlled-route component verification (`pq4c_browser_e2e.mjs`, mocked `/v1/**`, distinct from PQ4-D live-backend E2E): **`pass: true`** (`U1`–`U12`, `$9,000.00` absent during `503`, `0` page/console errors, `BROWSER_EXIT=0`).
  - **Note:** Canonical backend suite and full-stack live-backend Chrome E2E remain reserved for **PQ4-D**. External providers, MongoDB activation, and real external MCP execution remain blocked/disabled.

---

## 9. PQ4-C Targeted Corrections (2026-12-31) — Independent Acceptance Blockers Closed

Following Codex's independent PQ4-C **HOLD** (`verify-artifacts/pq4-c-independent-20261231/`), evidence retained under `verify-artifacts/pq4-c-corr-20261231/`:

- **D05A (Org-wide permit bypass):** Fixed `verify_permit_token()` in `backend/app/services/mcp_middleware_service.py` to reject `org_wide` permits whenever `not allow_org_wide` (removed `and workspace_id is None`). Added `require_caller_digests=False` strictly for `consume_permit_and_verify()` where live PostgreSQL digests are recomputed and enforced.
- **D05B (Cross-workspace permit revocation):** Enforced `workspace_id`, `allowed_workspaces`, and `allow_org_wide` inside `revoke_issued_permit()` SQL predicate and `POST /v1/mcp/permits/{jti}/revoke`; fixed `ui_jwt` revoker UUID lookup (`principal.agent_id`). Non-admin UI users without `X-Workspace-Id` are constrained to `visible_workspaces(...)`.
- **D07C (Approval-to-permit binding & policy/evidence revalidation):** Added optional `tool_name`, `target_resource`, `arguments` on `DecisionEvaluateRequest`; forwarded from `decisions.py::evaluate_decision`. Required non-empty workspace/tool/target/structured arguments/policy/evidence digests for `binding_complete = True`. Closed NULL-skip checks in `validate_approval_for_authorization()`. Removed caller overrides in `POST /v1/hitl/escalations/{id}/issue-permit`. Added `compute_authoritative_policy_digest()`, `compute_authoritative_evidence_digest()`, and `revalidate_approval_authoritative_state()` verifying live PostgreSQL `Organization`, `DecisionEvaluation`, `Claim`, `DocumentVersion`, and `Document` records at both issuance and consumption.
- **Two-permit concurrency:** Added sequential and concurrent two-permit issuance + concurrent consumption regressions (`test_d07_two_permit_sequential_and_concurrent_issuance_and_consumption`); exact single-use enforcement verified (`[False, True]`, one `mcp_consumed_permits` row, loser retry rejected).
- **D04 independent-process persistence:** Added `verify_d04_restart_persistence.py` executed as two separate OS Python interpreters (`writer_pid=18`, `reader_pid=21`, `distinct_os_processes: true`, `binding_complete: true`, `status: "PENDING"`).
- **Legacy PQ3 observation:** `test_pq3_governance_closure.py::test_a17_a18_decisions_api_escalation_and_hitl` expects deferred `BackgroundTasks` HITL queueing with `db=None`; documented separately as an obsolete pre-PQ4-C expectation (not weakened, not modified in PQ4-C).
- **Verification:** `alembic upgrade head` & `alembic check` clean (`n2b3c4d5e6f7`); exact 15-file bounded suite + 5 new regression tests **`123 passed, 0 failed, 3 warnings`** in `49.11s` (`DOCKER_CHECKS_EXIT=0`). Frontend source unchanged (`73/73`, `1,914` modules, controlled-route Chrome 6 grouped checks retained).

---

## 10. PQ4-C Second Targeted Correction (2027-01-01) — D07 Transactional Consistency & M8 Closure

Following Codex's targeted independent requalification **HOLD** (`verify-artifacts/pq4-c-requalification-independent-20261231/`), evidence retained under `verify-artifacts/pq4-c-corr2-20261231/`:

- **Root cause (D07 TOCTOU race):** `revalidate_approval_authoritative_state()` previously executed unlocked `SELECT`s, allowing concurrent policy updates (`organizations`) or evidence mutations (`documents`, `document_versions`, `claims`) to commit after revalidation yet before `consume_permit_and_verify()` / `issue_permit_from_approval()` committed.
- **Consistency mechanism:** Added `lock_for_share=True` across `compute_authoritative_policy_digest()`, `compute_authoritative_evidence_digest()`, and `revalidate_approval_authoritative_state()` in `backend/app/services/hitl_service.py`, invoked by both `hitl.py::issue_permit_from_approval` and `mcp_middleware_service.py::consume_permit_and_verify`. Holds PostgreSQL `FOR SHARE` locks through transaction commit in strict global order: `organizations` (`FOR SHARE`/`FOR UPDATE`) → `hitl_escalations` (`FOR UPDATE`) → `decision_evaluations` (`FOR SHARE`) → `documents` (`FOR SHARE`, UUID-sorted) → `document_versions` (`FOR SHARE`, UUID-sorted) → `claims` (`FOR SHARE`, UUID-sorted) → `mcp_agent_tokens` (`FOR SHARE`) → `mcp_issued_permits` (`FOR UPDATE`) → `mcp_consumed_permits` → `user_activity_logs`.
- **Deterministic concurrency tests:** Added `test_d07_transactional_consistency_under_concurrent_policy_and_evidence_mutations` using real PostgreSQL `pg_stat_activity` (`wait_event_type='Lock'`) barriers covering Scenarios A–F (policy/evidence races in both `op < mutate` and `mutate < op` orderings at both consumption and issuance, plus unchanged-state positive control).
- **M8 recovery & populated-downgrade drill (`m8_verification.json`, `M8_EXIT=0`):** Verified `empty_feature_downgrade_and_reupgrade`, all 4 populated refusal conditions (`refusal_a_issued_permits`, `refusal_b_binding_complete`, `refusal_c_revoked_at`, `refusal_d_consumed_at`), and real `pg_dump`/`pg_restore` pre-migration forward-upgrade and post-migration integrity drills on isolated disposable databases (zero migration edits required).
- **Verification:** Fresh `alembic upgrade head` & `alembic check` clean (`n2b3c4d5e6f7`); exact 15-file bounded suite + TOCTOU regressions **`124 passed, 0 failed, 3 warnings`** in `63.04s`. Frontend source unchanged (`73/73`, `1,914` modules, controlled-route Chrome 6 grouped checks retained).

---

## 11. PQ4-D Integrated Local Qualification (2027-01-01)

Evidence retained under `verify-artifacts/pq4-d-20270101/`. Baseline HEAD: `28a49ca9381b9823555947bcef84b3a341ae97fe` (PQ4-B and PQ4-C committed). Authorized spend: ₹0 (₹3,000 remaining).

- **Scope:** Execute the final locally authorized PQ4-D qualification gates: full canonical backend suite (`scripts/verify_backend.ps1`), frontend unit tests & production build, live-backend Playwright suite (`authenticated_workflows.spec.js`), and real Chrome live-backend PQ4-D integration workflows (`pq4d_live_e2e.mjs`, `mocked_v1_routes: 0`) against disposable PostgreSQL 16 (`n2b3c4d5e6f7`). Zero production code changes (`EXEC_SOURCE_SHA256=9AB56B8392034A0757E4D5E7C7AC7C2C3CC3F6142F991600F8C5FF501201A061`, 438 files — exact match to accepted PQ4-C executable source).
- **Test-only contract updates (3 files, zero production edits, zero security weakening):**
  - `backend/tests/integration/test_pq3_governance_closure.py`: Updated obsolete `test_a17_a18_decisions_api_escalation_and_hitl` to verify synchronous PQ4-C D04 persistence, fail-closed HTTP `503` on `HitlPersistenceError` (no `BackgroundTasks` fallback, no webhook dispatch), and Case 2b fresh `req_rev_ok` happy path.
  - `backend/tests/integration/test_performance_batch4.py`: Updated `test_pb4_bootstrap_hitl_and_workspace_authorization_isolation` to replace pre-`chk_hitl_status` lowercase `'pending'` insert with `'EXPIRED'` plus an explicit nested-savepoint `IntegrityError` assertion proving PostgreSQL rejects lowercase `'pending'`.
  - `backend/tests/integration/test_mcp_e2e_client.py`: Updated `test_mcp_e2e_context_advisory_and_sandbox_enforcement` (where `tok_a` is workspace-scoped to `org_a["folder_id"]`) to assert `workspace_id=None` fails closed (`executed=False`, `execution_counter=0`) before succeeding with `workspace_id=org_a["folder_id"]`.
- **Verification results:**
  - **Canonical backend suite (`canonical-backend-green/`, `trulin-verify-pq4d-green-20270101`):** `alembic upgrade head`, `alembic current`, and `alembic check` clean (`n2b3c4d5e6f7`, `MIGRATIONS_EXIT=0`); `2,172` collected (`COLLECT_EXIT=0`); **`2,162 passed, 0 failed, 10 skipped, 12 warnings, 5 subtests passed`** in `202.43s` (`PYTEST_EXIT=0`, `VERIFY_BACKEND_EXIT=0`). All 10 skips are unchanged environmental skips (2 pre-seeded DOC-057, 7 absent external corpora, 1 optional `browserstack.local` import).
  - **Frontend unit tests & production build:** `npm.cmd test` **`73/73` passed, `0` failed** (`FRONTEND_TEST_EXIT=0`); `npm.cmd run build` **`1,914` modules transformed** (`FRONTEND_BUILD_EXIT=0`).
  - **Live-backend Playwright (`authenticated_workflows.spec.js`, Chromium):** **`2 passed (48.9s)`** (`PLAYWRIGHT_CHROMIUM_EXIT=0`, `MockLLMProvider` + disposable PostgreSQL 16).
  - **Live-backend Chrome PQ4-D integration (`pq4d_live_e2e.mjs`, `mocked_v1_routes: 0`):** **`pass: true`** (`PQ4D_LIVE_E2E_EXIT=0`, `PQ4D_LIVE_RUNNER_EXIT=0`) — `LIVE1` (MongoDB `Temporarily unavailable` + `503` contained, GitHub `Verify & Connect` + `Sync unavailable` + `403` sync refusal, `0` Iconify CDN requests), `LIVE2` (`ws_<hex>` MCP token create/persist/revoke), `LIVE3` (HITL approve not-executed / expired / historical unbound warning / persisted revoke), `LIVE4` (webhook `201 Created`, `has_secret: true`, no plaintext secret leak, unreachable test failed closed, `204 No Content` delete), `LIVE5` (`0` server 5xx, `0` page errors, `0` console errors, `0` Iconify requests).
  - **Note on scope distinction:** Local `MockLLMProvider` and synthetic/unreachable webhook/connector fixtures **do not** satisfy genuine external-provider qualification (`Q4-14`). `Q4-14` (live GitHub, Jira, Confluence, Slack, PostgreSQL, MongoDB Atlas sandboxes/credentials), MongoDB production egress activation (`PQ4-D06`), real external MCP proxy execution, `OperationalFactEvidence` production producer (`Q4-07`), and PQ5 production infrastructure remain blocked/gated pending founder authorization and external sandboxes.
  - **Hygiene:** All 3 PQ4-D `_test_tmp` volumes removed (`PQ4D_RESIDUE_COUNT=0`; 55 pre-existing unrelated `trulin-*` resources left untouched); 25 historical manifests / 557 entries verified (`BAD=0`); 5 protected/PB3 file hashes unchanged; `STAGED_COUNT=0`.
