# Trulin — Live Connectors Production Engineering Remediation Report

**Date:** 2026-12-22  
**Branch / HEAD:** `main` at `d3a50fa9f58721d27a0e00b6698509e5740f5aef` (zero Git state changes; all edits uncommitted)  
**Alembic head:** `h5c1d2e3f4a6` (`down_revision = g4b9d2e3f0c5`)  
**Verdict:** **IMPLEMENTED & LOCALLY VERIFIED — PENDING INDEPENDENT CODEX AUDIT** (Not self-certified production-ready; real external provider integration tests not yet executed.)

---

## 1. Executive Summary

This consolidated initiative hardens Trulin's Live Connectors subsystem across credential security, centralized outbound SSRF/network protection, database-backed durable sync orchestration, truthful provider capability reporting, and frontend observability—while preserving all pre-existing uncommitted Google OIDC edits, protected frontend components, and build artifacts.

### Verification Boundary Summary
| Category | Status |
|---|---|
| Source implementation (Workstreams A, B, C) | **Complete** |
| Local unit + disposable PostgreSQL + migration + frontend verification | **Passed** (`94/94` backend, `19/19` frontend, build `0`, fresh & populated migration `0`) |
| Real external provider E2E (GitHub / Postgres / Mongo / Jira / Confluence / Slack) | **Not executed** (requires authorized test credentials) |
| Independent Codex acceptance audit | **Pending** |
| Production readiness | **NOT READY** (do not self-certify) |

---

## 2. Key Architecture & Security Changes

### 2.1 Credential Security (`backend/app/core/encryption.py`, `backend/app/core/config.py`)
- Versioned `MultiFernet` envelope keyring (`trulin:v2:<kid>:<token>`) supporting zero-downtime key rotation (`credential_encryption_keys`, `credential_encryption_active_kid`).
- Legacy unprefixed SHA-256 Fernet token decryption compatibility preserved for existing rows.
- Outside dev/test environments, missing explicit encryption keys **fail closed** (`CredentialEncryptionError`).
- Corrupt or undecryptable ciphertext **fails closed** (`CredentialDecryptionError`) rather than silently returning `{}`.
- `is_masked_secret()` blocks `"••••••••"` / `"***"` placeholders from ever overwriting stored secrets.
- `PUT /v1/sources/{id}` supports explicit `credential_action`: `preserve` (default), `replace`, `clear`.
- Added `POST /v1/sources/{id}/rotate-credentials` (re-encrypts under active key without exposing plaintext or ciphertext).

### 2.2 Centralized Outbound Network / SSRF Policy (`backend/app/core/outbound_security.py`)
- Enforces scheme allowlist (`http`, `https`), rejects embedded URL userinfo, blocks unsafe DB/internal ports over HTTP, blocks cloud metadata IPs (`169.254.169.254`, `169.254.170.2`, `fd00:ec2::254`), blocks loopback, RFC 1918 private ranges, link-local, multicast, reserved, unspecified, and IPv4-mapped IPv6 (`::ffff:127.0.0.1`).
- Explicit admin opt-in via `connector_allow_private_hosts` (hostname or CIDR) never overrides metadata IP blocks.
- `safe_http_request()` sets `follow_redirects=False`, `verify=True`, re-validates up to 3 redirect hops against SSRF policy, and enforces streaming byte cap (`connector_max_response_bytes`, default 10 MiB).
- **Critical defect caught & fixed during verification:** `except ValueError:` in `validate_outbound_url()` and `validate_db_target()` previously swallowed `OutboundNetworkError` (a `ValueError` subclass) when `resolve_dns=False`. Fixed by evaluating `validate_ip_addresses()` outside the `try/except ValueError` block.

### 2.3 Durable PostgreSQL Sync Orchestration
- **Models:** `backend/app/db/models/connector_sync_run.py` (`ConnectorSyncRun`, `ConnectorSyncEvent`, `ConnectorAsset`), exported in `backend/app/db/models/__init__.py`.
- **Migration:** `backend/alembic/versions/h5c1d2e3f4a6_connector_sync_runs.py` (`down_revision = g4b9d2e3f0c5`).
  - Partial UNIQUE index `uq_connector_sync_active_source` prevents duplicate active (`QUEUED`/`RUNNING`) runs per source.
  - Partial UNIQUE index `uq_connector_sync_org_idempotency` enforces per-org idempotency keys.
  - `connector_assets` unique constraint `uq_connector_assets_source_external` tracks external asset lineage and soft deletion.
- **Locking & Recovery:**
  - Replaced in-process `_SYNC_LOCKS` dict in `sync_engine.py` with PostgreSQL `pg_try_advisory_xact_lock(hashtextextended('sync:<source_id>', 0))`.
  - Replaced in-memory `active_jobs` dict in `scheduler.py` with `DurableConnectorJobQueue`: `FOR UPDATE SKIP LOCKED` claiming, heartbeat/lease expiration recovery (`recover_expired_leases()`), cancel requests (`cancel_run()`), retry lineage (`retry_of_run_id`).
  - **Self-deadlock defect caught & fixed during verification:** `sources.py` (`sync_single_source`, `cancel_source_sync_run`, `retry_source_sync_run`) previously held an open read transaction on `data_sources` while `job_queue` opened a separate session to insert into `connector_sync_runs` (FK lock wait confirmed via `pg_stat_activity` / `pg_blocking_pids`). Fixed by committing/releasing the caller session before invoking `job_queue`.
- **Safe Deletion:** `_reconcile_authoritative_deletions()` marks removed external assets `deleted` and linked documents `INACTIVE` / claims `SUPERSEDED` **only** on complete, non-cancelled authoritative runs (`scope_config.governance.authoritative_deletion=true`). Partial/failed/cancelled runs preserve existing documents and assets.

### 2.4 API, Authorization & LLM Policy (`backend/app/api/v1/sources.py`, `backend/app/ingestion/sync_engine.py`)
- `GET/POST /v1/sources/{id}/test-connection` tightened from `SOURCES_READ` → `SOURCES_MANAGE`, fails closed (`success=False`, `status="unverified"` when connector lacks `test_connection`), and redacts `details`.
- `POST /v1/sources/discover` catches `OutboundNetworkError` and returns HTTP `400`.
- `POST /v1/sources/{id}/sync` and `POST /v1/sources/sync-all` enforce `resolve_connector_llm_policy()` — rejecting `use_mock_llm=True` outside dev/test with HTTP `403`.
- New durable endpoints: `GET /{id}/runs`, `GET /{id}/runs/{run_id}`, `POST /{id}/runs/{run_id}/cancel`, `POST /{id}/runs/{run_id}/retry`, `GET /{id}/assets`, `POST /{id}/rotate-credentials`.
- Added Slack branch to `GET /{id}/inventory`.
- `GET /catalog` exposes truthful `capability_manifest`.

### 2.5 Connector Driver Hardening
- **`github_connector.py`:** Fixed missing `return synced` in `_probe_raw_candidates()`, removed duplicate shadowing `discover_assets()`, preserved `SourceFamily.STRUCTURED` classification for `.json`/`.yaml`/`.yml`, set explicit `follow_redirects=False, verify=True` on all `httpx.AsyncClient` instances.
- **`postgres_connector.py`:** Enforced `validate_db_target()` in `test_connection()`, `discover_schemas()`, and `discover_tables()`; returns `status="blocked"` on `OutboundNetworkError`.
- **`mongodb_connector.py`:** Enforced `validate_db_target()` in `test_connection()`, `discover_databases()`, and `discover_collections()` (skipping DNS only for `mongodb+srv://`); returns `status="blocked"` on `OutboundNetworkError`.
- **`jira_connector.py` / `confluence_connector.py` / `slack_connector.py`:** Explicit `follow_redirects=False, verify=True` on all `httpx.AsyncClient` instances; Jira/Confluence validate caller base URLs via `EncryptionService.validate_external_url()`.
- **`universal_driver.py`:** Uses `safe_http_request()` and `validate_db_target()`. Never fabricates `success=True` on HTTP `>=400` or non-HTTP host/port targets (`status="unverified"`). Stops silently falling back from failed HTTP syncs into `_sync_configured_target()`. Strips secrets from `DocumentCreate.metadata` (no longer spreads `**self.config`).
- **Deprecated legacy files (zero active imports, not deleted):** `github.py`, `jira.py`, `confluence.py`, `slack.py`, `file.py`.

### 2.6 Frontend Integration (`LiveConnectorsHub.jsx`, `ConnectDataSourceWizard.jsx`, `App.jsx`)
- Replaced ~580-line stale inline `docExplorerView === 'connectors'` markup in `App.jsx` with lazy-loaded `<LiveConnectorsHub />` (code-split chunk: `20.57 kB` / `5.59 kB` gzip; `index.js` reduced to `422.79 kB` / `93.87 kB` gzip).
- Preserved all Google OIDC edits in `App.jsx` (lines 1261–1269), `AuthContext.jsx`, `AuthLandingView.jsx`, `auth.py`, `sso_service.py`.
- Separated **Connection health**, **Sync status**, and **Knowledge freshness** badges per connection card.
- Added expandable **Durable sync runs** history panel (`GET /runs`) with **Cancel**, **Retry**, stage, attempt, docs/deleted/claims/conflicts/duration/error_summary, and honest loading/empty/error states.
- Added **Rotate key** action (`POST /rotate-credentials`) displaying active `credential_key_id`.
- Wired `ConnectDataSourceWizard.jsx` Stage 3 governance controls (`auto_content_detection`, `evidence_claim_extraction`, `extraction_mode`, `conflict_handling`, `policy_evaluation`) into `POST /v1/sources` `scope_config.governance`.
- Removed hardcoded `use_mock_llm=true` and legacy `user_name`/`user_role`/`user_id` query params from `/v1/sources` requests in `App.jsx`.

---

## 3. Truthful Provider Capability Matrix

| Provider | Tier | Live `test_connection` | Asset Discovery | Sync Engine | SSRF / TLS Guard | Real-Provider Verified |
|---|---|---|---|---|---|---|
| GitHub | Live | Yes | Yes (incl. `.json`/`.yaml`/`.yml` structured) | Yes (REST + raw fallback fixed) | Yes (`follow_redirects=False, verify=True`) | Pending creds |
| PostgreSQL | Live | Yes (`asyncpg`) | Yes (schemas/tables) | Yes | Yes (`validate_db_target`) | Pending creds |
| MongoDB | Live | Yes (`motor`) | Yes (dbs/collections) | Yes | Yes (`validate_db_target`) | Pending creds |
| Jira | Live | Yes (Cloud REST) | Yes (projects) | Yes | Yes (`validate_outbound_url`, no redirects) | Pending creds |
| Confluence | Live | Yes (Cloud REST) | Yes (spaces) | Yes | Yes (`validate_outbound_url`, no redirects) | Pending creds |
| Slack | Live | Yes (`auth.test`) | Yes (channels + inventory route fixed) | Yes | Yes (HTTPS `slack.com/api`, no redirects) | Pending creds |
| 102 other catalog entries | Universal | HTTP only; non-HTTP returns `unverified` | Generic placeholder | Contract/HTTP only | Yes (`safe_http_request` / `validate_db_target`) | N/A |

---

## 4. Verification Evidence (All Executed Locally)

| Check | Target | Result | Exit Code |
|---|---|---|---|
| `python -m py_compile` (17 modified/new backend files) | Local venv | Passed | `0` |
| Fresh Alembic migration (`upgrade head`, `current`, `check`) | Disposable `pgvector/pgvector:pg16` (`trulin_test_fresh_96594895`) | `h5c1d2e3f4a6 (head)`, `No new upgrade operations detected.` | `0/0/0` |
| Populated upgrade (`g4b9d2e3f0c5` → seed org + active `data_sources` → `h5c1d2e3f4a6`) | Disposable `trulin_test_cp_96594895` | `preserved_data_sources=1`, new tables created (`0` rows), downgrade & re-upgrade clean | `seed:0 upg:0` |
| Backend pytest (10 files: `test_live_connectors_production.py`, `test_connector_worker_isolation.py`, `test_connector_delta_sync.py`, `test_live_connectors_workflow.py`, `test_connectors_catalog.py`, `test_slack_connector.py`, `test_layer_2_connector_orchestration.py`, `test_google_oidc.py`, `test_remediation_boundaries.py`, `test_schema_enum_consistency.py`) | Disposable `trulin_test_fresh_62828624` (`127.0.0.1:5432`) | **`94 passed, 0 failed, 0 errors, 2 warnings in 55.09s`** | `0` |
| Frontend `npm test` | `frontend/` | **`19/19 passed` (`509.36ms`)** | `0` |
| Frontend `npm run build` | `frontend/` | **`1906 modules transformed, built in 20.60s`** | `0` |
| Disposable container cleanup | Docker | `trulin-conn-test-62828624` removed; 0 lingering test containers | `0` |

### Preserved Artifacts & Pre-Existing Work
- `frontend/src/components/CandidateApprovalsStudio.jsx`: SHA-256 `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8` (unchanged)
- `frontend/src/components/PatternApprovalBoard.jsx`: SHA-256 `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A` (unchanged)
- Google OIDC uncommitted edits preserved verbatim across `auth.py`, `sso_service.py`, `AuthLandingView.jsx`, `AuthContext.jsx`, `App.jsx`, `test_google_oidc.py`.
- Zero Git stage/commit/push/reset/stash/branch changes. Additional expenditure: ₹0.

---

## 5. Known Limitations & Remaining Work

1. **Real external provider verification:** All 6 live drivers have unit/mocked tests only; real sandbox credential runs remain pending.
2. **Legacy connector files:** `github.py`, `jira.py`, `confluence.py`, `slack.py`, `file.py` remain on disk as unimported deprecated files (not deleted to avoid destructive churn).
3. **DNS rebinding TOCTOU window:** `validate_outbound_url()` resolves DNS before `httpx` connects; pinning resolved IPs in a custom transport would further tighten against rapid DNS rebinding.
4. **Full backend & browser E2E suite:** Only the 10 targeted connector/auth/schema backend files and frontend unit tests/build were run for this initiative; full repository pytest and Playwright/Selenium UI mutation E2E remain for the independent acceptance audit.
5. **Independent Codex audit:** Required before any production-readiness promotion.

---

## 6. Operations & Recovery Quick Reference

- **Rotate connector encryption keys:** Set `CREDENTIAL_ENCRYPTION_KEYS="k2:<new>,k1:<old>"` and `CREDENTIAL_ENCRYPTION_ACTIVE_KID="k2"`, call `POST /v1/sources/{id}/rotate-credentials` per source, verify `credential_key_id == "k2"`, then retire `k1`.
- **Recover stuck runs:** Call `DurableConnectorJobQueue().recover_expired_leases()` (automatically invoked by scheduler tick) — requeues expired `RUNNING` runs up to `max_retries`, fails exhausted runs.
- **Allow private self-hosted connectors (admin only):** Set `CONNECTOR_ALLOW_PRIVATE_HOSTS="host1.internal,10.20.0.0/16"`. Cloud metadata IPs remain unconditionally blocked.
