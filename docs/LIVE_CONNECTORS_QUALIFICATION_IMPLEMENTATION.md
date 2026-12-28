# Trulin — Live Connector Completion Batch & Qualification Readiness Report

**Date:** 2026-12-28  
**Baseline:** Branch `main`, commit `af0174df3d04340fc0283314b765dfa0e1d1740d` (PB1 and TR-014/015/018/019 committed and independently accepted; clean worktree at start)  
**Status:** **LOCALLY VERIFIED** (all feasible local implementation, canonical disposable-DB backend suite, frontend tests/build, and real browser-to-disposable-backend connector workflow with intercepted provider traffic **GREEN**). **Real-provider qualification: NOT PERFORMED (no external provider access authorized; ₹0 spend; zero commits/pushes/deployments).**

---

## 1. All Six Live Connector Statuses

| Connector | Local Engineering Verification | Real-Provider Qualification | Production Status | Key Corrections Implemented in This Batch |
|---|---|---|---|---|
| **GitHub** | **Locally Verified** (unit + persisted engine + real browser-to-disposable-backend E2E with intercepted `api.github.com`) | Not performed | **Blocked — Real-Provider Qualification Pending** | Bounded, resumable tree traversal (>50 files) with deterministic path sorting + `continuation` cursor; explicit empty `selected_assets=[]` vs unset `None` distinction; `fetch_native_assets()` uses same-origin Blobs API when authenticated; `capabilities.pagination_type="cursor"`; bounded streaming responses via `PinnedAsyncHTTPTransport`. |
| **Jira** | **Locally Verified** (unit + AST + hostile-proxy + capability parity) | Not performed | **Blocked — Real-Provider Qualification Pending** | Provider-compatible pagination supporting **both** Cloud v3 (`nextPageToken`/`isLast`) and legacy offset (`startAt`/`total`); proper `params=` URL encoding; repeated/malformed cursor & page-cap loop guards; honors `selected_assets`/`selected_entities` with empty-selection fail-closed; sets truthful `last_sync_meta`; `capabilities`: `supports_incremental=False`, `pagination_type="cursor"`. |
| **Slack** | **Locally Verified** (unit + incremental delta + oversized download + cursor loop + no-auto-join) | Not performed | **Blocked — Real-Provider Qualification Pending** | Uses `SyncMode.INCREMENTAL_DELTA` when a valid `sync_checkpoint.last_synced_at` exists (marks `is_incremental=True`, never authorizes deletion); sets truthful `inventory_complete=True` on clean passes; bounds `download_file_bytes()` with streaming byte cap + `Content-Length` pre-check (rejects oversized files without buffering, marks incomplete); `_paginate()` detects repeated/malformed cursors and caps pages; explicit empty `selected_asset_ids=[]` fail-closed; preserves 429/5xx backoff and zero auto `conversations.join`. |
| **Confluence** | **Locally Verified** (unit + pagination loop + empty-selection + capability parity) | Not performed | **Blocked — Real-Provider Qualification Pending** | Explicit empty `selected_assets=[]` and `selected_asset_ids=[]` fail-closed; unified `_paginate_space_content()` via `safe_http_request()` across `discover_assets()`, `fetch_native_assets()`, and `_sync_live_confluence()`; blocks cross-origin `next` links, detects repeated/malformed links, caps pages; truthful `capabilities`: `supports_incremental=False`, `pagination_type="cursor"`. |
| **PostgreSQL** | **Locally Verified** (disposable fixtures; NLC-04/05/06/07/08/09 retained + capability alignment verified) | Not performed | **Blocked — Real-Provider Qualification Pending** | Preserved truthful `capabilities` (`supports_incremental=False`, `pagination_type="none"`), aligned `connector_registry.py` default capabilities to match driver, preserved explicit column projection (no `SELECT *`), empty/missing/unrestricted-empty inventory completeness protections, TLS-by-default discovery & sync, and `_PinnedLoopProxy` IP pinning. |
| **MongoDB** | **Locally Verified** (unit + capability/sampling + explicit-scope + TLS/SRV validation retained) | Not performed | **Blocked — Replica Topology Pinning, Controlled Egress & Live Qualification Required** | Aligned `capabilities` to truthful bounded sampling (`supports_incremental=False`, `pagination_type="sample"`, `sampling_mode="bounded_sample"`, `sample_limit`); distinguished unset vs explicit empty selection; added missing-collection & unrestricted-empty warnings; marked `document_inventory_authoritative=False` so sampling can never trigger document deletion; documented bounded sampling in generated markdown; avoided unnecessary `list_collection_names()` on explicit scopes in `fetch_native_assets()`. |

---

## 2. Implemented Corrections Summary

### 2.1 Shared Outbound Security ([outbound_security.py](file:///b:/Trulin/backend/app/core/outbound_security.py))
- Added `_BoundedAsyncByteStream(httpx.AsyncByteStream)`, `_check_content_length_limit()`, and `_default_max_response_bytes()`.
- Enforced bounded streaming response sizes inside `PinnedAsyncHTTPTransport.handle_async_request()` (used by **all** connector HTTP clients via `create_pinned_http_client(..., max_bytes=...)`) — fast-fails on oversized declared `Content-Length`, aborts streaming immediately if cumulative bytes exceed limit, and closes the underlying stream without buffering unbounded memory.
- Added upfront `Content-Length` pre-check in `safe_http_request()` alongside its existing streaming chunk cap.
- Preserved DNS IP pinning, TLS `verify=True` + SNI hostname validation, `trust_env=False`, `follow_redirects=False`, credential binding, and secret redaction.

### 2.2 Connector Registry Capability Alignment ([connector_registry.py](file:///b:/Trulin/backend/app/ingestion/connector_registry.py))
- Updated `get_default_capabilities()` to return exact provider-aligned capability flags for `postgresql`, `mongodb`, `github`, `jira`, `confluence`, and `slack` (matching each connector class's actual `.capabilities` property — verified programmatically by `test_capabilities_alignment_and_mongodb_sampling_metadata`).
- Updated stale assertions in [test_layer1_data_sources.py](file:///b:/Trulin/backend/tests/test_layer1_data_sources.py) to match truthful capabilities.

### 2.3 Shared Sync Governance & Deletion Safety ([sync_engine.py](file:///b:/Trulin/backend/app/ingestion/sync_engine.py))
- **Checkpoint forwarding:** Passes `prior_checkpoint` to connectors via `connector._sync_checkpoint` so GitHub resumes bounded batches and Slack executes incremental deltas cleanly.
- **LC-13 Deletion & Checkpoint Safety:**
  - Never executes `_reconcile_authoritative_deletions()` unless `inventory_complete and not meta_errors and not is_incremental and doc_inventory_authoritative`.
  - On resumable partial runs with a non-empty `dict` `next_cursor` (e.g., GitHub >50 files), persists **only** `sync_checkpoint["continuation"]` while leaving `last_synced_at` and `last_successful_sync_at` unchanged.
  - On non-resumable incomplete runs or oversized `OutboundNetworkError` failures, leaves `sync_checkpoint` completely untouched and publishes zero claims/assets.
- **LC-18 Quarantine vs. Supersede Contract:**
  - `skip`: skips conflict detection.
  - `flag_for_review`: detects conflicts and leaves claims for human review.
  - `quarantine`: marks **incoming** conflicting claims (`status in (ACTIVE, CANDIDATE)`) as `ClaimStatus.CONFLICTED` and emits `CONFLICT_QUARANTINED` (never mutating existing `VERIFIED` claims).
  - `supersede`: refuses silent automated supersession of existing `VERIFIED` claims; quarantines incoming conflicting claims as `ClaimStatus.CONFLICTED` and emits `CONFLICT_SUPERSESSION_REQUIRES_REVIEW` (`auto_superseded=False`).

### 2.4 Connector-Specific Changes
- [github_connector.py](file:///b:/Trulin/backend/app/ingestion/connectors/github_connector.py)
- [jira_connector.py](file:///b:/Trulin/backend/app/ingestion/connectors/jira_connector.py)
- [slack_connector.py](file:///b:/Trulin/backend/app/ingestion/connectors/slack_connector.py)
- [confluence_connector.py](file:///b:/Trulin/backend/app/ingestion/connectors/confluence_connector.py)
- [mongodb_connector.py](file:///b:/Trulin/backend/app/ingestion/connectors/mongodb_connector.py)

---

## 3. LC-01 through LC-22 Reconciliation

| ID | Original Severity | Current Status | Basis (Fresh vs. Retained Evidence) |
|---|---|---|---|
| **LC-01** | Critical | **Locally Verified** | Credential binding, origin-change `409`, redirect blocking, same-origin GitHub Blobs API in both `sync()` and `fetch_native_assets()`. |
| **LC-02** | High | **Locally Verified** | Shared pre-dial target validation & TLS enforcement on PostgreSQL and MongoDB; MongoDB replica-topology dynamic egress stays blocked for production qualification. |
| **LC-03** | High | **Locally Verified** | Zero raw `httpx.AsyncClient` calls across `*_connector.py`; `16 create_pinned_http_client + 2 safe_http_request = 18` enforced by AST test (`test_nlc01`). Added bounded streaming response caps in `PinnedAsyncHTTPTransport`, `safe_http_request`, and Slack `download_file_bytes()`. |
| **LC-04** | High | **Locally Verified** | Recursive redaction, sanitized `/test-connection`, `/discover`, and preview errors; browser E2E confirmed secret canary absent from storage and `GET /v1/sources`. |
| **LC-05** | High | **Locally Verified** | Action-only clear, no ambient env token fallback, unknown active key fail-closed, key rotation verified in backend suite and browser E2E. |
| **LC-06** | High | **Locally Verified** | Slack auto-join removed and preserved; preview routes require `SOURCES_MANAGE`. |
| **LC-07** | High | **Locally Verified** | Source-scoped idempotency unique index & `409` fingerprint conflict (retained + re-executed in full canonical suite). |
| **LC-08** | High | **Locally Verified** | Persisted mid-fetch delegation revocation regression green inside canonical suite. |
| **LC-09** | High | **Locally Verified** | Manual document writes to managed connector sources rejected with `403`. |
| **LC-10** | High | **Locally Verified** | Persisted stale-worker fencing & exhausted-lease source recovery green inside canonical suite. |
| **LC-11** | High | **Locally Verified** | Persisted cancellation rollback, `config_revision` patching, and `403` on disconnected source sync (also verified live in browser E2E). |
| **LC-12** | High | **Locally Verified** | Inline, retry, and paginated bulk sync routed through `DurableConnectorJobQueue`. |
| **LC-13** | Critical | **Locally Verified (Strengthened)** | Fail-closed `inventory_complete=False` default; incremental & non-authoritative sampling never authorize deletion; resumable continuation preserves `last_synced_at`; oversized failures preserve checkpoint. |
| **LC-14** | High | **Locally Verified** | Distinct external IDs never merge on content hash/title. |
| **LC-15** | High | **Locally Verified (Strengthened)** | Unset vs explicit empty selection fixed across GitHub, Jira, Slack, Confluence, MongoDB, and PostgreSQL; registry capabilities aligned with actual drivers. |
| **LC-16** | High | **Locally Verified** | Composite tenant FKs & `ON DELETE RESTRICT`; Alembic `i6d2e3f4a5b7 (head)` + `alembic check` clean; retained populated upgrade/restore evidence unchanged (zero schema changes in this batch). |
| **LC-17** | Critical | **Locally Verified** | Silent extraction fallback removed; persisted failure test confirms zero claims published. |
| **LC-18** | High | **Locally Verified (Strengthened)** | Strict boolean parsing + distinct `skip`, `flag_for_review`, `quarantine`, and fail-closed `supersede` handling (`ClaimStatus.CONFLICTED`, events logged, zero auto-supersession of `VERIFIED` claims). |
| **LC-19** | High | **Locally Verified** | Kafka/Salesforce anti-fabrication and GitHub fail-loud checks green inside canonical suite. |
| **LC-20** | High | **Locally Verified (Strengthened)** | Verified via **real Chrome browser-to-disposable-backend E2E** (connect wizard, test-connection, discover, secret non-leak, reload persistence, durable sync run, Runs UI panel, key rotation, disconnect blocking sync with `403`, empty-source deletion). |
| **LC-21** | High | **Locally Verified** | Hermetic canonical Docker verifier passes `1,653 / 0 failed / 10 skipped` cleanly. |
| **LC-22** | Medium | **Documented (Partial)** | Catalog/live provider registry alignment updated; legacy deprecated files retained untouched to avoid unrelated churn. |

---

## 4. Verification Results & Artifacts

### 4.1 Canonical Docker Backend Verifier (Fresh, Final)
Command:
```powershell
.\scripts\verify_backend.ps1 -ProjectName "trulin-verify-lccomp2-20261228" -DisposableDb "trulin_test_fresh_2612281340" -OutputDir "verify-artifacts\lc-completion-20261228\backend-verify-final"
```
- **Exit code:** `0`
- **Migrations (`migrations.log`):** `i6d2e3f4a5b7 (head)`, `No new upgrade operations detected.` (`MIGRATIONS_EXIT=0`)
- **Collection (`pytest_collect.log`):** **`1,663` tests collected** (`COLLECT_EXIT=0`, `TEST_INVENTORY_SHA256=60AD4104E762BB52E2C1CE4B9A04A0C31C8AD3CC2A8ACC0AB11A81AEE5F75ABF`) — includes all `1,652` prior nodes + **`11` new** tests in [test_live_connector_completion.py](file:///b:/Trulin/backend/tests/unit/test_live_connector_completion.py)
- **Execution (`pytest_run.log`):** **`1,653 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests passed in 161.80s`** (`PYTEST_EXIT=0`)
- **10 documented skips (unchanged):** 2 pre-seeded `DOC-057`, 7 absent external corpora (Microsoft PDF 1, EPCS PDF 3, Northbridge DOCX 3), 1 optional `browserstack.local`.
- **Fingerprints:**
  - `GIT_STATUS_SHA256`: `6951C3BFC2AFEE3CF759E115730CD645F34765B5C0EBA0DAD0970CFDBB0FAA97`
  - `EXEC_SOURCE_SHA256`: `9BB7B14BE168A6D459877437B580E0ED9EA5C439111DC46AFE375A73AC76E180` (`412` files)
  - `TEST_FIXTURE_SHA256`: `495F1D03AB0AC14172C28C084F7134BFA7112A0E72EA734A577A370B5A1BF6B1` (`976` files)
  - `TEST_DOCS_SHA256`: `A22F422E767826009CCE706D4EA42D5D428E8ECA485197ACC0610430B07E7516` (`59` files)
  - `DEPENDENCY_SHA256`: `7F94451FA384C96BF553397813279D36FCCC941904B5059077AF1BCAECC32241` (`13` files)
  - `SOURCE_CONTENT_SHA256`: `C1FE6F8B9AFF42B205AEFE039D6141F36A6CD0349A248B3CDCB71548D54C0537` (`1,460` files)
- **Artifact SHA-256 (`verify-artifacts/lc-completion-20261228/backend-verify-final/`):**
  - `fingerprint.txt`: `C58770706ED3D7B919A819C6D9A8499992C687F2569B7E63F67DF1AD6E279CDA`
  - `migrations.log`: `C73DAB65C99C4E98930B38885B7401353928D24AAA656794420EC6434A8C9E60`
  - `pytest_collect.log`: `5AC579E98587D3C3346CABEE4DFDD58218416B192BD48415B96AF02DF4E54DA`
  - `pytest_run.log`: `4B27461FF234C896409F92E91C854C4EFBB18835F92F4777A0B6BCE361121A8E`
  - `source_manifest.sha256`: `D362160A2C13238DD3198FB6A076010CD93A29DCFFBBF949B3F175061C8FDC5D`

*(Note: Intermediate run `trulin-verify-lccomp-20261228` failed 4 tests due to `fetch_native_assets` calling `list_collection_names()` on explicit Mongo collections, `test_nlc01` counting only `create_pinned_http_client` instead of including `safe_http_request`, and missing `ClaimConflict.confidence` in the new LC-18 fixture; all 3 root causes were fixed cleanly before the green final run above.)*

### 4.2 Frontend Tests & Production Build (Fresh)
- `npm.cmd test`: **`20/20` passed** (`FRONTEND_EXIT=0`)
- `npm.cmd run build`: **`1,908` modules transformed in `22.96s`** (`BUILD_EXIT=0`; `LiveConnectorsHub` `21.24 kB` / `5.74 kB` gzip; `ConnectDataSourceWizard` `52.73 kB` / `10.77 kB` gzip; `index` `451.61 kB` / `101.09 kB` gzip; existing `pdf-vendor` `500.16 kB` warning).

### 4.3 Real Browser-to-Disposable-Backend Connector Workflow (Intercepted Provider)
- Harness: `verify-artifacts/lc-completion-20261228/e2e/run_api_with_mock_providers.py` + `connector_browser_e2e.mjs` (disposable PostgreSQL `trulin_test_fresh_2612281410`, real FastAPI container + real `vite preview` serving `dist/`, `api.github.com` intercepted inside backend container).
- Report: `verify-artifacts/lc-completion-20261228/e2e/connector-browser-report.json` (SHA-256 `F0E49390FD77F2EF808C4E840B0862E14A70061A1636410D15D3320DE14E3214`)
- **Result:** **`CONNECTOR_BROWSER_E2E_EXIT=0`**, `passed: true`
  - `hub_loaded: true`, `wizard_test_connection: true`, `wizard_discover: true`, `secret_not_in_storage: true`, `source_persisted_and_redacted: true`, `persisted_after_reload: true`, `real_sync_persisted: {status: "success", documents_synced: 3, claims_extracted: 0}`, `runs_history_persisted: true`, `ui_runs_panel_verified: true`, `credential_rotated: true`, `disconnect_blocks_sync: true`, `empty_source_deleted: true`
  - `page_errors: []`, `http_5xx: []`, `secret_leaked: false`
  - Note: 10 external Iconify SVG logo `404` console entries were observed (pre-existing third-party icon CDN requests outside this scope).

---

## 5. Changed Files

### Modified Tracked Files (10)
- `backend/app/core/outbound_security.py`
- `backend/app/ingestion/connector_registry.py`
- `backend/app/ingestion/sync_engine.py`
- `backend/app/ingestion/connectors/github_connector.py`
- `backend/app/ingestion/connectors/jira_connector.py`
- `backend/app/ingestion/connectors/slack_connector.py`
- `backend/app/ingestion/connectors/confluence_connector.py`
- `backend/app/ingestion/connectors/mongodb_connector.py`
- `backend/tests/test_layer1_data_sources.py`
- `backend/tests/unit/test_lc_audit_regressions.py`

### Added Untracked Files (2)
- `backend/tests/unit/test_live_connector_completion.py`
- `docs/LIVE_CONNECTORS_QUALIFICATION_IMPLEMENTATION.md`

### Documentation Updated (1)
- `docs/DEVELOPMENT_STATUS.md`

### Protected Frontend Components (Byte-for-Byte Unchanged)
- `frontend/src/components/CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`
- `frontend/src/components/PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`

---

## 6. Remaining Real-Provider Qualification Requirements & External Blockers

1. **Authorized sandbox qualification (not performed):** All six live providers (`GitHub`, `Jira`, `Slack`, `Confluence`, `PostgreSQL`, `MongoDB`) still require founder-authorized staging/sandbox accounts, real OAuth/API credentials, and network egress before production qualification can be claimed. Mocks and intercepted E2E do **not** constitute real-provider qualification.
2. **MongoDB replica topology & controlled egress:** Production qualification for MongoDB remains explicitly blocked until network-level egress controls (VPC/firewall/egress proxy) enforce peer restrictions across Motor/PyMongo replica-set topology changes and live Atlas/replica TLS tests complete.
3. **External corpus / pre-seeded DB / BrowserStack skips:** 10 pytest skips remain unchanged due to absent local artifacts (`DOC-057`, Microsoft Store PDF, EPCS PDF, Northbridge DOCX, `browserstack.local`).
4. **External Iconify SVG 404s:** Pre-existing frontend console 404s for missing connector icons on `api.iconify.design`.
5. **Populated migration recovery & independent acceptance:** No schema migrations were modified in this batch; retained `h5c1d2e3f4a6` → `i6d2e3f4a5b7` recovery evidence stands unchanged and ready for independent acceptance review.

---

## 7. GitHub Multi-Batch Continuation Fix (2026-12-28)

Resolved the material finding in [LIVE_CONNECTORS_QUALIFICATION_INDEPENDENT_ACCEPTANCE.md](LIVE_CONNECTORS_QUALIFICATION_INDEPENDENT_ACCEPTANCE.md) without reopening the other five connectors, changing migrations, or altering accepted batches.

### 7.1 Pre-Fix Reproduction (Disposable PostgreSQL)
Artifact: `verify-artifacts/lc-github-fix-20261228/pre_fix_repro.log` (SHA-256 `5662D3961DE6A868073B8A53A0DB08A3B570A696317E5991D45BF5F2B70CEC09`, `PRE_FIX_REPRO_EXIT=0`):
- `RUN_1`: `status=partial docs=50 deleted=0 first=sha_000 last=sha_049 continuation={'last_path': 'docs/policy_049.md', 'processed': 50, 'total': 65} stale_status=active`
- `RUN_2`: `status=partial docs=15 deleted=0 first=sha_050 last=sha_064 continuation={'last_path': 'docs/policy_049.md', 'processed': 50, 'total': 65} stale_status=active` *(stale cursor retained!)*
- `RUN_3`: `status=partial docs=15 deleted=0 first=sha_050 last=sha_064 continuation={'last_path': 'docs/policy_049.md', 'processed': 50, 'total': 65} stale_status=active` *(infinite repeat loop!)*

### 7.2 Snapshot-Bound Inventory Lifecycle Implemented
- **[github_connector.py](file:///b:/Trulin/backend/app/ingestion/connectors/github_connector.py):**
  - Computes a stable `snapshot_id = f"{active_branch}:{tree_sha}:{selection_digest}"` using GitHub's tree `sha` (deterministic SHA-256 fallback across sorted `path:blob_sha` pairs) and a SHA-256 digest of normalized `selected_assets`.
  - Deduplicates `doc_items` by `path`, enforces deterministic sorting, and records `expected_snapshot_count = len(doc_items)`.
  - Resumes ONLY when `branch`, `snapshot_id`, and a valid resumable `last_path` match; otherwise safely restarts from index `0` with explicit warning.
  - Tracks cumulative `had_errors` across batches inside `continuation` (including tree truncation and blob HTTP errors).
  - On non-terminal batches (`has_more`), sets `inventory_complete=False`, `clear_continuation=False`, and emits snapshot-bound `next_cursor`.
  - On terminal batches (`not has_more`), ALWAYS sets `clear_continuation=True` and `next_cursor=None`; sets `inventory_complete=True` only when `cumulative_had_errors` is `False`.
- **[sync_engine.py](file:///b:/Trulin/backend/app/ingestion/sync_engine.py):**
  - Persists `asset_metadata["last_snapshot_id"] = snapshot_id` (fresh dict copy) in PostgreSQL `connector_assets` inside `_upsert_connector_asset()`, even for unchanged documents (`is_changed=False`). Zero DB migration required.
  - On clean terminal completion with `snapshot_id`, unions current batch `seen_asset_ids` with all active org/source-scoped `ConnectorAsset` rows tagged with `last_snapshot_id == snapshot_id` (failing closed with `PARTIAL` + `clear_continuation=True` if accumulated count `< expected_snapshot_count`), reconciles stale assets against the complete accumulated inventory, atomically drops `continuation` from `sync_checkpoint`, advances `last_synced_at`, and records `last_snapshot_id`.
  - On incomplete terminal batches (`clear_continuation=True, inventory_complete=False`), atomically removes stale `continuation` while preserving `last_synced_at` and refusing authoritative deletion so the next run starts cleanly from index `0`.

### 7.3 Fresh Verification Evidence (Zero Edits After Run)
- **Canonical Docker backend verifier** (`trulin-verify-ghfix-20261228`, DB `trulin_test_fresh_2612281430`, `verify-artifacts/lc-github-fix-20261228/backend-verify-final/`):
  - `MIGRATIONS_EXIT=0` (`i6d2e3f4a5b7 (head)`, `No new upgrade operations detected.`)
  - `COLLECT_EXIT=0` (**`1,667` nodes collected**, `TEST_INVENTORY_SHA256=D2D5FF211402BA3898D40675E51D6C9E37BEC90F9D14D4D235DCD9A6ECB18D40`) — includes **4 new persisted DB regressions** in [test_live_connector_completion.py](file:///b:/Trulin/backend/tests/unit/test_live_connector_completion.py):
    - `test_github_multibatch_persisted_completion_reconciliation_and_subsequent_sync`
    - `test_github_snapshot_change_mid_scan_restarts_safely_and_reconciles`
    - `test_github_interrupted_sync_and_earlier_blob_error_recover_safely`
    - `test_github_accumulated_count_mismatch_fails_closed`
  - `PYTEST_EXIT=0` (**`1,657 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests passed in 163.54s`**)
  - Fingerprints: `GIT_STATUS_SHA256=DFD98D6FBFA208B7D0295560105CDA2719CB110980C26F75339C94307A6E64C8`, `EXEC_SOURCE_SHA256=F8126151D3C6C798A19C6D7A0F2C8FDB1ED65C060CC268CFBF22DAEF05B2AC8A` (`412` files), `TEST_FIXTURE_SHA256=085E62D8305CFC89F7B779226D1623B20ACDA32F20F63B9FE91E81CF73F8DF96` (`976` files), `SOURCE_CONTENT_SHA256=6AD8ED4876153146A4021CB6654735E84012D103F53EC6C7FA6540D2F21FC20E` (`1,462` files)
  - Artifact SHA-256: `fingerprint.txt` `5FDDB4FC...3FDE`, `migrations.log` `95EE825E...22C2`, `pytest_collect.log` `2BD2DF11...150E`, `pytest_run.log` `E7E52D8D...8DA4`, `source_manifest.sha256` `71D1500D...93E0`.
- **Cleanup & integrity:** Zero lingering `ghfix*`/`ghrepro*` Docker containers, networks, volumes, or images; `0` `.token` files; `git diff --check` exit `0`; `STAGED=0`; protected frontend hashes unchanged.
- **Unchanged boundaries:** Frontend tests/build and browser E2E were not rerun (zero frontend/E2E files modified). Other five connectors (`Jira`, `Slack`, `Confluence`, `PostgreSQL`, `MongoDB`) were not reopened. Real-provider qualification remains unperformed; MongoDB production qualification remains blocked on replica-topology-aware controlled egress and live TLS qualification.
