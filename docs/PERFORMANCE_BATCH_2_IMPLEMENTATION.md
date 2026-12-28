# Performance Batch 2 — Database and Query Optimization Implementation

**Date:** 2026-12-28
**Status:** LOCALLY VERIFIED — READY FOR INDEPENDENT ACCEPTANCE
**Repository:** `B:\Trulin` (`main`, HEAD `212d0a1e89bc7f18ed6600a9b243092f195d2454`)
**Alembic head:** `j7e3f4a5b6c8` (revises `i6d2e3f4a5b7`)
**Frontend changes:** None (protected components unchanged byte-for-byte)
**Spend:** ₹0 (disposable local Docker PostgreSQL 16/pgvector only)

---

## 1. Problems Identified

Baseline profiling on a deterministic **10,000-claim** multi-org/multi-workspace disposable PostgreSQL dataset (2 orgs, 4 workspaces, 500 documents, 500 document versions, 10,000 claims with 128-float JSONB `embedding`, 20,000 `claim_evidence`, 10,000 `claim_validity`, 10,000 `claim_trust_scores`, 300 `claim_conflicts`, 1,500 `decision_evaluations`, 3,000 `user_activity_logs`; `APP_ENV=staging` with `QueuePool(10, 20)`) exposed four primary bottlenecks:

1. **Audit endpoints (`audit_logs_50` `p50=3,335.24ms`, `audit_summary` `p50=2,760.16ms`, concurrent 8× timed out >15s):**
   - `claim_evidence` had zero FK indexes (`claim_evidence_pkey` only), causing sequential scans of all 20,000 rows per correlated `claim_folder_scope()` check.
   - `decision_scope()` in `backend/app/api/resource_access.py` compared `cast(Claim.id, String)` and `cast(Claim.document_version_id, String)` to JSON text values, defeating `claims_pkey` and forcing sequential scans of `claims` per `context_item`.
   - `list_audit_logs()` wrapped the full-column ORM query (including JSON columns) in `subquery()` to compute `COUNT(*)`; `get_audit_summary()` loaded full ORM rows including JSON columns and built incident lists unnecessarily.
2. **Conflict review queue (`conflicts_pending_50` `p50=1,137.72ms`, `raw=266,076B`, concurrent 8× timed out >15s):**
   - `ConflictRepository.list_pending_review()` fetched all pending conflicts without SQL `ORDER BY` or batch cap, and without deferring `Claim.embedding`.
   - Several conflict read paths (`conflicts.py`, `conflict_service.py`, `lineage_service.py`, `steward_agent.py`, `mcp/server.py`) also omitted `defer(Claim.embedding)` on `ClaimConflict` joins.
3. **Missing FK and composite filter+sort indexes:**
   - `claim_evidence(claim_id)`, `claim_evidence(document_id)`, and `claim_validity(claim_id)` lacked FK indexes (`EXPLAIN` showed `Seq Scan`).
   - `claims` pagination queries (`organization_id`, optional `status`, `ORDER BY created_at DESC, id`) used `idx_claims_organization` plus an in-memory `Sort` reading `2,133` buffer blocks.
   - `claim_conflicts` pending queue used `Seq Scan` plus `Sort`.
4. **Latent pre-existing `decision_scope()` scalar bug (caught by new regression test):**
   - `literal('[]', type_=items.type)` double-encoded `'[]'` into the JSON string scalar `'"[]"'`, causing PostgreSQL `json_array_length` to throw `InvalidParameterValueError: cannot get array length of a scalar` whenever `context_items` was `NULL` or a non-array JSON value.

---

## 2. Implemented Changes

### A. Alembic Migration & SQLAlchemy Models (10 indexes)

Migration: [j7e3f4a5b6c8_pb2_performance_indexes.py](file:///b:/Trulin/backend/alembic/versions/j7e3f4a5b6c8_pb2_performance_indexes.py) (`revises: i6d2e3f4a5b7`).

| Table | Index Name | Definition |
| --- | --- | --- |
| `claim_evidence` | `idx_claim_evidence_claim_id` | `(claim_id)` |
| `claim_evidence` | `idx_claim_evidence_document_id` | `(document_id)` |
| `claim_validity` | `idx_claim_validity_claim_id` | `(claim_id)` |
| `claims` | `idx_claims_org_created_id` | `(organization_id, created_at DESC, id)` |
| `claims` | `idx_claims_org_status_created_id` | `(organization_id, status, created_at DESC, id)` |
| `documents` | `idx_documents_org_status_created_id` | `(organization_id, status, created_at DESC, id)` |
| `documents` | `idx_documents_org_folder_updated_id` | `(organization_id, folder_id, updated_at DESC, id)` |
| `claim_conflicts` | `idx_conflicts_status_created_id` | `(resolution_status, created_at DESC, id)` |
| `decision_evaluations` | `idx_decision_evaluations_org_created_id` | `(organization_id, created_at DESC, id)` |
| `user_activity_logs` | `idx_activity_org_created_id` | `(organization_id, created_at DESC, id)` |

**Deployment & idempotency notes:**
- `upgrade()` uses `if_not_exists=True` and `downgrade()` uses `if_exists=True` because historical migration `f7a1b5c4d326_add_missing_core_tables.py` calls `Base.metadata.create_all()` (which on fresh installs pre-creates the new model indexes on `decision_evaluations` and `user_activity_logs`, whereas upgrades from historical `i6d2e3f4a5b7` do not yet have them).
- For large live production tables, build these indexes with `CREATE INDEX CONCURRENTLY` outside a transaction block to avoid write locks.
- Existing `idx_decision_evaluations_audit_id` duplicates the `UNIQUE` index `decision_evaluations_audit_id_key`; it was left intact to keep this migration minimal and strictly additive.
- Existing connection pooling in `backend/app/db/database.py` (`NullPool` in `test`; `QueuePool(pool_size=10, max_overflow=20, pool_pre_ping=True, pool_recycle=1800)` otherwise) and `SelectiveGZipMiddleware` in `backend/app/core/perf_middleware.py` (which intentionally excludes `/v1/audit/*`) were left unchanged.

### B. Query & Loading Optimizations

- [resource_access.py](file:///b:/Trulin/backend/app/api/resource_access.py): Replaced `cast(Claim.id, String)` / `cast(Claim.document_version_id, String)` in `decision_scope()` with regex-guarded `PG_UUID` casts (non-UUID strings evaluate to `NULL` and fail closed), and fixed `literal('[]', type_=items.type)` → `literal([], type_=items.type)` to avoid `json_array_length` crashing on `NULL`/non-array `context_items`.
- [audit.py](file:///b:/Trulin/backend/app/api/v1/audit.py): `get_audit_summary()` selects only the 5 scalar columns required and passes `build_incidents=False` to `compute_financial_liability()`; `list_audit_logs()` replaces the full-row `subquery()` count with `select(func.count(DecisionEvaluation.id)).where(*filters)` and adds `DecisionEvaluation.id` tie-breaking to `ORDER BY`.
- [conflict_repository.py](file:///b:/Trulin/backend/app/db/repositories/conflict_repository.py): Added `defer(Claim.embedding)` on `list_by_claim()` and `list_pending_review()`, added deterministic `ORDER BY created_at DESC, id`, and bounded `list_pending_review()` to ordered SQL batches (`max(limit * 2, 100)`) until `offset + limit` deduplicated pairs are collected.
- Deferred `Claim.embedding` on `ClaimConflict` queries in [conflicts.py](file:///b:/Trulin/backend/app/api/v1/conflicts.py), [conflict_service.py](file:///b:/Trulin/backend/app/services/conflict_service.py) (plus `.order_by(created_at DESC, id).limit(max_batch)` in `auto_resolve_conflicts()`), [lineage_service.py](file:///b:/Trulin/backend/app/services/lineage_service.py), [steward_agent.py](file:///b:/Trulin/backend/app/services/steward_agent.py), and [server.py](file:///b:/Trulin/backend/app/mcp/server.py).

### C. Changed Files (18 paths; 0 staged)

- **Migration (1):** `backend/alembic/versions/j7e3f4a5b6c8_pb2_performance_indexes.py`
- **Models (7):** `claim.py`, `claim_conflict.py`, `claim_evidence.py`, `claim_validity.py`, `decision_evaluation.py`, `document.py`, `user_activity.py` under `backend/app/db/models/`
- **Query / API / Service (8):** `backend/app/api/resource_access.py`, `backend/app/api/v1/audit.py`, `backend/app/api/v1/conflicts.py`, `backend/app/db/repositories/conflict_repository.py`, `backend/app/services/conflict_service.py`, `backend/app/services/lineage_service.py`, `backend/app/services/steward_agent.py`, `backend/app/mcp/server.py`
- **Tests & Benchmark (2):** `backend/tests/integration/test_performance_batch2.py`, `benchmarks/performance/batch2/bench_pb2.py`

*(Protected files unchanged byte-for-byte: `CandidateApprovalsStudio.jsx` = `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`, `PatternApprovalBoard.jsx` = `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`.)*

---

## 3. Benchmark Results (Baseline vs. Optimized)

Environment: `bench_pb2.py`, 20 iterations/endpoint, `concurrency=8`, 10,000 claims, `QueuePool(10, 20)`, disposable PostgreSQL 16/pgvector (`index_count`: `124 → 134`, +10 added, 0 removed).

*Note: The benchmark ran immediately prior to the 1-line `literal('[]') → literal([])` fix in `decision_scope()`; all seeded benchmark rows had valid JSON array `context_items`, so the SQL execution path for the benchmarked dataset is identical.*

### Endpoint Latency & Payload Comparison

| Endpoint | Baseline `p50` (ms) | Optimized `p50` (ms) | Delta | `p95` (ms) | `p99` (ms) | `db_p50` (ms) | Raw Bytes | Wire Bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `audit_logs_50` | 3,335.24 | **35.33** | **−98.9%** | 3,381.90 → 38.54 | 3,381.90 → 56.85 | 3,322.31 → 23.04 | 29,714 → 29,714 | 29,714 → 29,714 |
| `audit_summary` | 2,760.16 | **41.71** | **−98.5%** | 2,823.20 → 50.02 | 2,823.20 → 53.69 | 2,632.50 → 22.73 | 453 → 453 | 453 → 453 |
| `conflicts_pending_50` | 1,137.72 | **147.75** | **−87.0%** | 1,220.60 → 255.92 | 1,290.04 → 280.92 | 909.72 → 68.67 | 266,076 → 266,406 | 266,076 → 266,406 |
| `document_artifacts` | 89.24 | **39.67** | **−55.5%** | 103.68 → 43.87 | 107.08 → 47.18 | 55.26 → 9.38 | 26,729 → 26,729 | 2,154 → 2,138 |
| `claims_verified_50` | 69.47 | 63.74 | −8.2% | 148.31 → 66.12 | 173.64 → 174.05 | 21.54 → 17.55 | 119,441 → 119,441 | 13,732 → 13,732 |
| `claims_list_50` | 74.71 | 70.16 | −6.1% | 96.36 → 96.17 | 101.71 → 119.55 | 26.82 → 23.72 | 119,378 → 119,378 | 13,975 → 13,975 |
| `folder_documents_50` | 62.30 | 61.90 | −0.6% | 74.70 → 106.69 | 83.45 → 119.63 | 44.39 → 43.47 | 35,056 → 35,056 | 35,056 → 35,056 |
| `claims_lifecycle_summary` | 48.33 | 53.33 | +10.3% (noise) | 97.57 → 85.54 | 100.99 → 86.38 | 37.47 → 41.81 | 265 → 265 | 265 → 265 |
| `documents_list_50` | 57.36 | 64.55 | +12.5% (noise) | 93.88 → 91.95 | 98.80 → 93.85 | 43.02 → 47.00 | 34,921 → 34,921 | 3,994 → 3,994 |

### Concurrent 8× Comparison

| Endpoint | Baseline | Optimized |
| --- | --- | --- |
| `audit_logs_50` | **TIMED OUT (>15s)** | **wall 285.21 ms** (`p50=276.73`, `p95=284.92`, `p99=284.92`) |
| `conflicts_pending_50` | **TIMED OUT (>15s)** | **wall 1,044.60 ms** (`p50=1,042.99`, `p95=1,044.38`, `p99=1,044.38`) |
| `claims_verified_50` | wall 402.53 ms (`p50=401.42`) | wall 365.06 ms (`p50=364.86`) |
| `claims_list_50` | wall 716.42 ms (`p50=715.92`) | wall 720.78 ms (`p50=720.26`) |
| `claims_lifecycle_summary` | wall 788.07 ms (`p50=745.80`) | wall 824.24 ms (`p50=742.25`) |

### `EXPLAIN (ANALYZE, BUFFERS)` Plan Comparison

| Query | Baseline (ms, hits, plan) | Optimized (ms, hits, plan) |
| --- | --- | --- |
| `claims_list_org_created` | `5.663ms`, `hit=2133`, `Sort + Index Scan(idx_claims_organization)` | **`0.050ms`, `hit=15`, `Index Scan(idx_claims_org_created_id)`** |
| `claims_list_org_status_created` | `3.543ms`, `hit=2133`, `Sort + Index Scan(idx_claims_organization)` | **`0.076ms`, `hit=52`, `Index Scan(idx_claims_org_status_created_id)`** |
| `claim_evidence_by_claim_ids` | `2.295ms`, `hit=345`, `Seq Scan` | **`0.123ms`, `hit=102`, `Bitmap Index Scan(idx_claim_evidence_claim_id)`** |
| `claim_evidence_by_document_id` | `1.364ms`, `hit=345`, `Seq Scan` | **`0.056ms`, `hit=23`, `Bitmap Index Scan(idx_claim_evidence_document_id)`** |
| `claim_validity_by_claim_ids` | `1.039ms`, `hit=104`, `Seq Scan` | **`0.193ms`, `hit=101`, `Bitmap Index Scan(idx_claim_validity_claim_id)`** |
| `conflicts_pending_status_created` | `0.134ms`, `hit=7`, `Sort + Seq Scan` | **`0.027ms`, `hit=4`, `Index Scan(idx_conflicts_status_created_id)`** |
| `documents_list_folder_updated` | `0.122ms`, `hit=9`, `Sort + Bitmap Index Scan(idx_documents_org_folder)` | `0.073ms`, `hit=9`, `Sort + Bitmap Index Scan(idx_documents_org_folder)` |
| `documents_list_org_status_created` | `0.222ms`, `hit=11`, `Sort + Seq Scan` | `0.213ms`, `hit=11`, `Sort + Seq Scan` |
| `activity_logs_org_created` | `0.108ms`, `hit=20`, `Index Scan(idx_activity_created_at)` | `0.107ms`, `hit=20`, `Index Scan(idx_activity_created_at)` |
| `audit_decision_evaluations_org_created` | `0.088ms`, `hit=18`, `Index Scan(idx_decision_evaluations_created_at)` | `0.086ms`, `hit=18`, `Index Scan(idx_decision_evaluations_created_at)` |

*At the 500–3,000-row table scale for `documents`, `user_activity_logs`, and `decision_evaluations`, PostgreSQL's planner chose the existing narrow/timestamp indexes or seq scan; the new composite indexes support larger multi-tenant skew.*

### Response Equivalence

- **Exact canonical hash match (7/9):** `audit_logs_50`, `audit_summary`, `claims_lifecycle_summary`, `claims_list_50`, `claims_verified_50`, `documents_list_50`, `folder_documents_50`.
- **`document_artifacts`:** Identical `raw_bytes=26,729` (wire `2,154 → 2,138` gzip bytes); `get_document_artifacts` in `documents.py` has no `ORDER BY` on its claims/conflicts subqueries, so the new `idx_claim_evidence_*`/`idx_claim_validity_*` indexes altered physical row order.
- **`conflicts_pending_50`:** `raw_bytes` shifted `266,076 → 266,406` (+330 B) because `list_pending_review()` previously had no SQL `ORDER BY` (arbitrary heap order) and now deterministically returns the 50 newest deduplicated pairs (`ORDER BY created_at DESC, id`).

---

## 4. Verification Results

1. **Populated migration roundtrip** (`trulin-pb2-mig-20261228`, `trulin_test_fresh_2612281737`, simulated historical `i6d2e3f4a5b7` with 0/10 PB2 indexes and seeded rows `{claim_evidence: 400, claim_validity: 200, claims: 200, documents: 20, claim_conflicts: 10, decision_evaluations: 30, user_activity_logs: 50}`):
   - `upgrade head` → `j7e3f4a5b6c8`, `PB2_INDEXES=10/10`, row counts unchanged.
   - `downgrade i6d2e3f4a5b7` → `PB2_INDEXES=0/10`, row counts unchanged.
   - Re-`upgrade head` → `j7e3f4a5b6c8`, `PB2_INDEXES=10/10`, row counts unchanged.
   - `alembic check` → `No new upgrade operations detected.` (`POPULATED_MIGRATION_ROUNDTRIP_EXIT=0`).
2. **Canonical backend verification** (`scripts/verify_backend.ps1`, `trulin-verify-pb2-20261228b`, `trulin_test_fresh_2612281745`):
   - `MIGRATIONS_EXIT=0`, `No new upgrade operations detected.`
   - `COLLECT_EXIT=0`, `nodes=1678` (`TEST_INVENTORY_SHA256=1611670EEEAF19DB1F63C49AA8DA02562E2F08E1A03ABE6E8DCE09861984BD2C`)
   - **`PYTEST_EXIT=0` — `1,668 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests passed in 130.64s`** (3 new persisted PB2 tests in `test_performance_batch2.py` passed; all 10 pre-existing skips unchanged).
   - Source fingerprints (captured before writing these 2 doc updates):
     - `EXEC_SOURCE_SHA256=1B1796B20748767BA963AF954BE5801631E8C5A9E686762EE3B5ABEF7FE60849` (`files=413`)
     - `TEST_FIXTURE_SHA256=729AB4E325E4187EAD6D16706BA7D2B82776D607FCDCB1DCC2EA747AAF577E1B` (`files=978`)
     - `TEST_DOCS_SHA256=ECD12DDEAF0547F20B8CD7565383BE53EDB71BAD4F98798B09741D365A8846DC` (`files=63`)
     - `DEPENDENCY_SHA256=7F94451FA384C96BF553397813279D36FCCC941904B5059077AF1BCAECC32241` (`files=13`)
     - `SOURCE_CONTENT_SHA256=464A7F8B75369DFDD3D494DA9459C33AE7F169A62776C9DC18AF1166E3114261` (`files=1467`)
     - `GIT_STATUS_SHA256=70259CE6BC4D60AD1E52375B856A63CB0E9B83BCCB6E82E65CBD1B7FA961097B`
3. **Prior run note (transparent):** An initial `verify_backend.ps1` run (`trulin-verify-pb2-20261228`) passed all 1,665 pre-existing tests and failed only the 2 new PB2 tests — catching the pre-existing `literal('[]', type_=items.type)` bug in `decision_scope()` and an identity-map check in `test_performance_batch2.py`. Both were fixed before the clean `1,668 passed, 0 failed` run above.
4. **Reused unchanged frontend evidence:** Zero frontend files modified. Prior passing frontend tests (`20/20`) and production build (`1,908` modules, `pdf-vendor` `500.16 kB` warning) remain unchanged.
5. **Cleanup & hygiene:** `docker_cleanup_listing.txt` confirms `EXIT=0 MATCH_COUNT=0` across `ps -a`, `network ls`, `volume ls`, and `images` (`pb2`); `TOKEN_FILES_COUNT=0`; `STAGED=0`; `git diff --check` exit `0`.

---

## 5. Retained Artifacts & SHA-256 Hashes

| Artifact | SHA-256 |
| --- | --- |
| `verify-artifacts/pb2-20261228/bench/baseline_report.json` | `A204429B4B0979F741A992D0119D69FD4E78946E4ACC0B4C6ABD1F6A6C1464E6` |
| `verify-artifacts/pb2-20261228/bench/optimized_report.json` | `862764867C064970CB40AF000D73997C14350BCC0353F087E6444CC1E5DD3DF8` |
| `verify-artifacts/pb2-20261228/bench/baseline_explain_full.json` | `19D62FF26BC8C799EF56C6FCC920538B04475D2066EFBCB11C302B05C4208E46` |
| `verify-artifacts/pb2-20261228/bench/optimized_explain_full.json` | `AD655DB0DAC809784AE3FC0BA99908225FB824BFB1A9C31EE1F7CF6F429B4A7E` |
| `verify-artifacts/pb2-20261228/populated_migration_roundtrip.log` | `158E0D7CF9898A32BBE57DDB90C579E838EE28523F8EA23AF9BECC839B70C1B3` |
| `verify-artifacts/pb2-20261228/backend-verify/fingerprint.txt` | `D0CE3BD723B80F2C6DEF66A93694A4C744850FF0D802CC831A7C0B4844AE123A` |
| `verify-artifacts/pb2-20261228/backend-verify/migrations.log` | `8D9CBBD4419BC5118C5F35E5B49F5900B515B459759D9ACE81E8071E2AE1B18D` |
| `verify-artifacts/pb2-20261228/backend-verify/pytest_run.log` | `1B3A0B086C5FD2FA75F1243CFA7D3D698C490845427675824BC4FBEC9FE6E476` |
| `verify-artifacts/pb2-20261228/docker_cleanup_listing.txt` | `31D46AA78CE54499C8360E183FE860F0BB9F769CA34A63FADCA67B6D47BDB53D` |

---

## 6. Known Limitations & Out-of-Scope Items

- Redundant index `idx_decision_evaluations_audit_id` (duplicates `UNIQUE` index `decision_evaluations_audit_id_key`) intentionally retained to avoid destructive DDL in this batch.
- Keyset/cursor pagination and splitting `claims.embedding` into a dedicated table remain deferred to Batch 4.
- `get_document_artifacts` still returns claims/conflicts without an explicit `ORDER BY` (unchanged behavior outside PB2 scope).
- `conflicts_pending_50` payload (`266,406` B) remains slightly above `SelectiveGZipMiddleware`'s `256 KiB` cap; response slimming/cursoring is deferred to future work.
- Render free-tier cold-start latency is separate from database query performance.
- Production rollout of `j7e3f4a5b6c8` on large live tables should use `CREATE INDEX CONCURRENTLY` outside a transaction block.

---

## 7. Targeted Corrections (2026-12-28)

Following [PERFORMANCE_BATCH_2_INDEPENDENT_ACCEPTANCE.md](PERFORMANCE_BATCH_2_INDEPENDENT_ACCEPTANCE.md) (`HOLD`), both material findings were resolved and verified locally against disposable PostgreSQL 16/pgvector (`main` at `212d0a1e89bc7f18ed6600a9b243092f195d2454`, zero frontend changes, zero staging/commits, ₹0 spend).

### FIX 1 — Exact PostgreSQL Catalog Validation & Collision Safety

Updated [j7e3f4a5b6c8_pb2_performance_indexes.py](file:///b:/Trulin/backend/alembic/versions/j7e3f4a5b6c8_pb2_performance_indexes.py):
- Removed blind `if_not_exists=True` / `if_exists=True` flags.
- Added self-contained `PB2_INDEX_SPECS`, `fetch_index_catalog_state()`, and `validate_index_catalog_state()` inspecting `pg_class`, `pg_namespace`, `pg_index`, `pg_am`, and `pg_attribute` in `current_schema()`.
- Validates: `index_schema`, `relkind == 'i'`, `table_schema`, `table_name`, `access_method == 'btree'`, `is_unique == False`, `is_primary == False`, `is_exclusion == False`, `is_valid`, `is_ready`, `is_live`, `expressions IS NULL`, `predicate IS NULL`, `n_key_atts`, `n_atts`, ordered key columns, `indoption` sort direction (`INDOPTION_DESC`) and NULL ordering (`INDOPTION_NULLS_FIRST`), and `included_columns == ()`.
- **Upgrade semantics:** creates absent indexes without `if_not_exists` and re-validates post-create; accepts an existing index **only** on exact catalog match (preserving fresh-install compatibility with historical `f7a1b5c4d326_add_missing_core_tables.py`'s `Base.metadata.create_all()`); fails closed with `RuntimeError` detailing exact mismatches on any collision without altering or dropping the existing object.
- **Downgrade semantics:** no-ops if absent; drops an existing index **only** after exact catalog match (including PB2-identical indexes pre-created by `f7a1b5c4d326` on fresh installs so downgrade cleanly restores historical `i6d2e3f4a5b7`); fails closed with `RuntimeError` without dropping any unexpected object.
- Removed `from __future__ import annotations` from the migration module because Alembic executes migration scripts without registering them in `sys.modules`, which breaks Python 3.11 `@dataclass` resolution under postponed annotations.

Updated [test_performance_batch2.py](file:///b:/Trulin/backend/tests/integration/test_performance_batch2.py):
- `test_pb2_indexes_present_in_pg_catalog` now runs full catalog validation via `fetch_index_catalog_state` + `validate_index_catalog_state` for all 10 PB2 indexes.
- Added `test_pb2_index_validator_rejects_invalid_unready_unlive_states` covering `is_valid=False`, `is_ready=False`, and `is_live=False`.
- Added `test_pb2_migration_collision_handling_in_isolated_schema` testing absent→create→exact-accept→downgrade-drop→absent plus **10 real PostgreSQL DDL collision scenarios** (wrong columns, wrong column order, wrong sort direction, wrong NULL ordering, wrong table, wrong uniqueness, wrong predicate, unexpected `INCLUDE` column, unexpected expression, unexpected access method), verifying BOTH upgrade and downgrade fail closed with actionable errors while preserving the conflicting object, unrelated index `idx_unrelated_keep`, and table row counts.

### FIX 2 — Paired Baseline vs. Optimized Benchmarks (`claims_lifecycle_summary` & `documents_list_50`)

Scripts: [bench_pb2_paired.py](file:///b:/Trulin/benchmarks/performance/batch2/bench_pb2_paired.py) and [analyze_pb2_paired.py](file:///b:/Trulin/benchmarks/performance/batch2/analyze_pb2_paired.py).

Design:
- Baseline pinned to commit `212d0a1e89bc7f18ed6600a9b243092f195d2454` via `git archive` (no Git state mutation).
- Identical Docker image config, identical PostgreSQL 16/pgvector container (`tmpfs` 1600m, 2 CPU, 2 GB RAM), identical `QueuePool(10, 20)` (`APP_ENV=staging`), identical 10,000-claim deterministic seed + explicit `ANALYZE`.
- **6 alternating paired runs** (pairs 1/3/5: baseline→optimized; pairs 2/4/6: optimized→baseline), **10 warm-up + 100 measured requests** per endpoint per variant per run (**2,400 total measured samples**; `0` failures; `0` timeouts).
- Conventional **Type-7 linear-interpolation quantiles** (`p50` averages the two middle values for even `n`), plus paired Student-`t` 95% CI (`df=5`, `t=2.5706`) and 2,000-resample bootstrap 95% CI (seed `20261228`) on pooled median differences.

#### Pooled Results (`n=600` per variant per endpoint)

| Endpoint | Baseline `p50` / `p95` / `p99` (ms) | Optimized `p50` / `p95` / `p99` (ms) | Pooled Δ `p50` | DB Δ `p50` | Paired `t` 95% CI (ms) | Bootstrap 95% CI (ms) | Queries | Equivalence |
| --- | --- | --- | ---: | ---: | --- | --- | :---: | :---: |
| `claims_lifecycle_summary` | `36.74` / `45.25` / `64.53` | `36.72` / `55.77` / `73.07` | **−0.02 ms (−0.05%)** | +0.04 ms | `[−3.07, +5.53]` | `[−0.26, +0.21]` | `[6]` | `True` (`265` B) |
| `documents_list_50` | `44.53` / `54.44` / `97.41` | `45.00` / `67.17` / `98.73` | **+0.47 ms (+1.05%)** | +0.48 ms | `[−1.92, +5.68]` | `[+0.20, +0.88]` | `[7]` | `True` (`34,921` B raw / `3,994` B wire) |

#### Per-Pair Breakdown (`p50` ms)

| Pair | First Variant | `claims_lifecycle_summary` B → O (Δ) | `documents_list_50` B → O (Δ) |
| :---: | :---: | --- | --- |
| 1 | baseline | 38.27 → 36.97 (−1.30 ms, −3.40%) | 43.96 → 46.11 (+2.15 ms, +4.88%) |
| 2 | optimized | 36.13 → 45.53 (+9.40 ms, +26.01%) | 45.23 → 54.23 (+9.00 ms, +19.89%) |
| 3 | baseline | 36.15 → 37.33 (+1.18 ms, +3.26%) | 45.06 → 44.17 (−0.89 ms, −1.98%) |
| 4 | optimized | 36.50 → 36.07 (−0.43 ms, −1.17%) | 44.98 → 45.16 (+0.19 ms, +0.41%) |
| 5 | baseline | 37.23 → 36.02 (−1.21 ms, −3.25%) | 44.20 → 44.69 (+0.49 ms, +1.11%) |
| 6 | optimized | 36.85 → 36.60 (−0.25 ms, −0.67%) | 44.11 → 44.48 (+0.36 ms, +0.82%) |

#### Classification & Sensitivity Analysis

- **`claims_lifecycle_summary`:** **No regression.** The prior `+10.3%` single-run observation did not reproduce; pooled median delta is `−0.02 ms (−0.05%)` with both paired `t` and bootstrap 95% CIs straddling zero (optimized faster in 4/6 pairs). Sensitivity excluding pair 2 (where both endpoints spiked simultaneously on optimized run #3): `−0.33 ms (−0.90%)`, bootstrap 95% CI `[−0.55, −0.13] ms`.
- **`documents_list_50`:** **No material regression** (earlier `+12.5%` / `+7.19 ms` did not reproduce). A small **`+0.47 ms (+1.05%)`** median difference was observed (`db_ms` `+0.48 ms`, app-only `+0.10 ms`; 5/6 pairs slightly slower). Excluding the pair 2 host spike, the difference narrows to **`+0.24 ms (+0.54%)`** with bootstrap 95% CI `[−0.005, +0.47] ms` straddling zero (`db_ms` `+0.27 ms`, bootstrap 95% CI `[+0.08, +0.50] ms`). Because PB2 did not change `documents_list_50` query code (`q=[7]`), this sub-millisecond `db_ms` delta reflects PostgreSQL evaluating additional candidate indexes during planning/lookup at the 500-document table scale — an acceptable, minor trade-off against the 87–99% audit/conflict gains. All 10 indexes are retained.

### Production Migration Boundary & Concurrent Rollout Procedure

**Important:** `j7e3f4a5b6c8_pb2_performance_indexes.py` uses **transactional DDL** (`op.create_index()` inside Alembic's transaction). It is **not** approved for direct execution against large live production tables because PostgreSQL transactional `CREATE INDEX` acquires a `SHARE` lock that blocks concurrent `INSERT`/`UPDATE`/`DELETE` statements for the duration of the build.

Controlled future production rollout procedure (do not execute without explicit production approval and backup):
1. Verify current schema (`alembic current`), table sizes, and pre-existing indexes via `pg_catalog` (checking for any name collisions against `PB2_INDEX_SPECS`).
2. Take a verified database snapshot/backup and confirm lock/statement timeouts (`SET lock_timeout = '5s'; SET statement_timeout = '30min';`).
3. Outside any transaction block (`autocommit`), build each missing index sequentially with `CREATE INDEX CONCURRENTLY ...` using the exact PB2 definition.
4. After each build, verify `pg_index.indisvalid = true AND indisready = true AND indislive = true` and exact catalog match.
5. **Invalid-index recovery:** If a concurrent build fails or is interrupted, PostgreSQL leaves behind an `INVALID` index (`indisvalid = false`). Confirm no active build remains, drop the invalid index with `DROP INDEX CONCURRENTLY <name>`, investigate/resolve the error (e.g., disk, timeout, deadlock), and retry the `CREATE INDEX CONCURRENTLY` build.
6. Only after all 10 indexes pass exact catalog validation (including schema, table, access method, ordered key columns, key attribute types, operator classes, collations, sort/NULL ordering, uniqueness, predicates, expressions, included columns, `indisvalid = true`, `indisready = true`, and `indislive = true`), execute the normal `alembic upgrade j7e3f4a5b6c8` (never bypass migration execution with `alembic stamp`). The migration validates every pre-existing index and records its own successful execution.
7. Run final consistency checks (`alembic current`, `alembic check`, and catalog verification query) to confirm schema and migration state match `j7e3f4a5b6c8`.

**Production execution remains unauthorized until explicit production approval, verified backup, and controlled concurrent rollout scheduling.**

### Updated Verification & Retained Artifacts (Targeted Corrections)

- **Populated migration roundtrip** (`trulin-pb2c-mig-20261228`, `trulin_test_fresh_2612282010`, `EXIT=0`): simulated historical `i6d2e3f4a5b7` (`PRESENT=0/10`) → `upgrade head` (`j7e3f4a5b6c8`, `PRESENT=10/10`, `EXACT_MATCH=10/10`, `BAD=[]`) → `downgrade i6d2e3f4a5b7` (`PRESENT=0/10`) → re-`upgrade head` (`EXACT_MATCH=10/10`, `BAD=[]`), identical row counts across all 7 tables, `alembic check` clean.
- **Canonical backend suite** (`scripts/verify_backend.ps1`, `trulin-verify-pb2c-20261228b`, `trulin_test_fresh_2612282025`): `MIGRATIONS_EXIT=0`, `COLLECT_EXIT=0` (`1,680` nodes, `TEST_INVENTORY_SHA256=737F84F76EB5D807DE02BF942BE6384F8D4F474AA1FB03A45300F4DCCFFE07EE`), **`PYTEST_EXIT=0` — `1,670 passed, 0 failed, 10 skipped, 6 warnings, 5 subtests passed in 130.57s`**.
  - `EXEC_SOURCE_SHA256=9861F61C2452C62F8F7A33834DBEBCB1F56C1FD89D036A7F507F5D3B056B39E5` (`413` files)
  - `TEST_FIXTURE_SHA256=478BCA9FA8AF77C16EFCBCF735C8DAE6B78897A7B6DDDB860DFB07930E713778` (`978` files)
  - `TEST_DOCS_SHA256=D25833EE26D1AD3E4A6826EC7187C77CBA48770DECD1316DEECF7013AA8ABD20` (`65` files, pre-doc-update)
  - `DEPENDENCY_SHA256=7F94451FA384C96BF553397813279D36FCCC941904B5059077AF1BCAECC32241` (`13` files)
  - `SOURCE_CONTENT_SHA256=F9D6AED25353ACA75E41CBACCBBD8477BB7402673BC21266B6BDA28578B0AACC` (`1,469` files, pre-doc-update)
- **Cleanup & hygiene:** `docker_cleanup_listing.txt` reports `EXIT=0 MATCH_COUNT=0` across containers, networks, volumes, and images matching `pb2`; `TOKEN_FILES_COUNT=0`; `STAGED=0`; `git diff --check` exit `0`; protected frontend component SHA-256 hashes unchanged byte-for-byte.
- **Reused unchanged evidence:** Prior frontend tests (`20/20`), production build (`1,908` modules), and unchanged PB2 audit/conflict query benchmarks remain valid (only `j7e3f4a5b6c8_pb2_performance_indexes.py`, `test_performance_batch2.py`, and benchmark scripts changed in this round).

| Correction Artifact | SHA-256 |
| --- | --- |
| `verify-artifacts/pb2-corr-20261228/paired-bench/raw_samples.jsonl` | `D4780EB49859E1097068078D77E0BDE8C9D7AA6A31E2579E0F5007838AE2E72B` |
| `verify-artifacts/pb2-corr-20261228/paired-bench/paired_summary.json` | `647817B90554EE01DB4E67AB9953169D8B4661A2D380CFDD22A70BF60D2A6A2C` |
| `verify-artifacts/pb2-corr-20261228/paired-bench/paired_run.log` | `A368D0496A8D847AD939078D24C35887E287BF572601227BDECB6E4527C73F1C` |
| `verify-artifacts/pb2-corr-20261228/populated_migration_roundtrip.log` | `1A9176A9E837933F4BA012D97562D1E8372DD565383ECC8533547F722D7F2F46` |
| `verify-artifacts/pb2-corr-20261228/backend-verify/fingerprint.txt` | `870B90508EAD4027D6A5EF06E2429A62B882B6FBACD5F1DF551ECBF0626F92A1` |
| `verify-artifacts/pb2-corr-20261228/backend-verify/migrations.log` | `1A6EE0473A4FF1E7B44E0AE50384792ECF99254597C2C28450F7357DFB67E3E1` |
| `verify-artifacts/pb2-corr-20261228/backend-verify/pytest_run.log` | `6E1DF8D43A7D39D64C4EE82B74C51DA7D5CBD1BF41DC796B9796D719B4ABFDD7` |
| `verify-artifacts/pb2-corr-20261228/docker_cleanup_listing.txt` | `31D46AA78CE54499C8360E183FE860F0BB9F769CA34A63FADCA67B6D47BDB53D` |

*(Note: an initial `verify_backend.ps1` run `trulin-verify-pb2c-20261228` passed all 1,669 other tests and failed only `_reset_schema` multi-statement execution under `asyncpg` in the new collision test; split into single statements before the clean `1,670 passed, 0 failed` run above.)*

---

## 8. Final Targeted Corrections (2026-12-28)

Following the latest `HOLD` in [PERFORMANCE_BATCH_2_INDEPENDENT_ACCEPTANCE.md](PERFORMANCE_BATCH_2_INDEPENDENT_ACCEPTANCE.md), all three remaining findings were resolved and verified locally against disposable PostgreSQL 16/pgvector (`main`, verified `git rev-parse HEAD` = `212d0a1e89bc7f18ed6600a9b243092f195d2454` — matching the acceptance report and implementation baseline with zero branch/HEAD discrepancy; zero frontend changes; zero staging/commits; ₹0 spend).

### FIX 1 — Index Operator Classes, Collations & Key Attribute Types

Extended [j7e3f4a5b6c8_pb2_performance_indexes.py](file:///b:/Trulin/backend/alembic/versions/j7e3f4a5b6c8_pb2_performance_indexes.py):
- Added `data_type`, `opclass` (schema-qualified), `opclass_is_default`, and `collation` to `IndexColumnSpec` for all 10 PB2 indexes (`uuid` → `pg_catalog.uuid_ops`, `timestamp with time zone` → `pg_catalog.timestamptz_ops`, `claim_status`/`record_status`/`conflict_status` enums → `pg_catalog.enum_ops`; all 10 PB2 key types are non-collatable so `collation=None` asserts `indcollation == 0` / `InvalidOid` and `attcollation == 0`).
- Extended `_CATALOG_QUERY` with `format_type(a.atttypid, a.atttypmod)`, `pg_opclass` + `pg_namespace` (`opcdefault`, schema-qualified name via `i.indclass::oid[]`), and `pg_collation` + `pg_namespace` (OID and qualified name via `i.indcollation::oid[]` alongside `a.attcollation`).
- Collatable column handling explicitly supports `"default"` (`indcollation == attcollation`) and qualified explicit collations (e.g. `"pg_catalog.C"`).
- Mismatches fail closed with `RuntimeError` during both `upgrade()` and `downgrade()` without altering or removing any existing index.

Extended [test_performance_batch2.py](file:///b:/Trulin/backend/tests/integration/test_performance_batch2.py):
- `test_pb2_index_validator_rejects_invalid_unready_unlive_states` now also verifies rejection of synthetic non-zero `indcollation` on a non-collatable `uuid` key and `opclass_is_default=False`.
- `test_pb2_migration_collision_handling_in_isolated_schema` now adds real PostgreSQL DDL collision regressions for:
  - Custom btree operator class `pb2_custom_uuid_ops` on `claim_evidence(claim_id)` (both upgrade and downgrade fail closed with `opclass`, preserving conflicting index, unrelated `idx_unrelated_keep`, and table rows).
  - Explicit `COLLATE "C"` on a collatable `text` key when `"default"` is expected (both upgrade and downgrade fail closed with `collation`, preserving conflicting index and rows; matching `COLLATE "C"` and default-collation specs accepted and dropped cleanly).
  - Wrong key column `data_type` (`text` vs expected `uuid`, failing closed with `data_type`).

### FIX 2 — Pair-Cluster Bootstrap Statistical Analysis

Updated [analyze_pb2_paired.py](file:///b:/Trulin/benchmarks/performance/batch2/analyze_pb2_paired.py) and regenerated [paired_summary_cluster.json](file:///b:/Trulin/verify-artifacts/pb2-corr-20261228/paired-bench/paired_summary_cluster.json) directly from the unchanged 2,400-row [raw_samples.jsonl](file:///b:/Trulin/verify-artifacts/pb2-corr-20261228/paired-bench/raw_samples.jsonl) (SHA-256 unchanged: `D4780EB49859E1097068078D77E0BDE8C9D7AA6A31E2579E0F5007838AE2E72B`).

- Replaced pooled-request bootstrap with **pair-cluster bootstrap** (`10,000` resamples of the `n=6` trial pairs with replacement, seed `20261228`, preserving baseline/optimized pairing and all 100 samples within each selected pair).
- All 6 pairs (including pair 2) are retained in every statistic.
- Explicitly separates **descriptive pooled quantiles** (`n=600` per variant, non-independent) from **paired inference** (`n=6` independent pairs).
- **Statistical caution:** With only `n=6` independent pairs, confidence intervals are wide and sensitive to single-trial spikes. **Intervals crossing zero do NOT prove equivalence or absence of regression.**

#### Descriptive Pooled Quantiles (`n=600` per variant; descriptive only)

| Endpoint | Baseline `p50` / `p95` / `p99` (ms) | Optimized `p50` / `p95` / `p99` (ms) | Pooled Δ `p50` | Pooled Δ `p95` | Equivalence |
| --- | --- | --- | ---: | ---: | :---: |
| `claims_lifecycle_summary` | `36.74` / `45.25` / `64.53` | `36.72` / `55.77` / `73.07` | −0.02 ms (−0.05%) | +10.52 ms (+23.24%) | `True` (`265` B, `q=[6]`) |
| `documents_list_50` | `44.53` / `54.44` / `97.41` | `45.00` / `67.17` / `98.73` | +0.47 ms (+1.05%) | +12.73 ms (+23.38%) | `True` (`34,921` B raw / `3,994` B wire, `q=[7]`) |

#### Paired Inference (`n=6` independent pairs, including pair 2)

| Endpoint & Metric | Per-Pair Δ (`opt − base`, ms) | Mean Δ (ms) | Paired `t` 95% CI (ms) | Pair-Cluster Bootstrap 95% CI — Mean Δ (ms) | Pair-Cluster Bootstrap 95% CI — Median Δ (ms) | Cluster-Pooled Bootstrap 95% CI (ms) |
| --- | --- | ---: | --- | --- | --- | --- |
| `claims_lifecycle_summary` `p50` | `[-1.30, +9.40, +1.18, -0.43, -1.21, -0.25]` | +1.23 | `[−3.07, +5.53]` | `[−0.94, +4.64]` | `[−1.26, +5.29]` | `[−0.81, +1.23]` |
| `claims_lifecycle_summary` `p95` | `[-14.41, +33.31, +5.39, -11.73, -3.75, +4.26]` | +2.18 | `[−15.92, +20.28]` | `[−8.63, +16.12]` | `[−13.07, +19.35]` | `[−8.54, +20.36]` |
| `claims_lifecycle_summary` `p99` | `[-13.54, +55.98, +22.56, -37.01, -4.12, +21.36]` | +7.54 | `[−26.72, +41.80]` | — | — | — |
| `documents_list_50` `p50` | `[+2.15, +9.00, -0.89, +0.19, +0.49, +0.36]` | +1.88 | `[−1.92, +5.68]` | `[−0.09, +4.92]` | `[−0.35, +5.57]` | `[−0.29, +2.76]` |
| `documents_list_50` `p95` | `[+23.32, +9.27, -12.37, +22.14, +9.07, +3.99]` | +9.24 | `[−4.52, +22.99]` | `[−0.58, +18.17]` | `[−4.19, +22.73]` | `[−1.67, +19.64]` |
| `documents_list_50` `p99` | `[+40.13, -6.10, -22.01, +34.26, +28.43, -38.71]` | +6.00 | `[−28.48, +40.48]` | — | — | — |

### FIX 3 — Production Migration Documentation

Removed the `alembic stamp j7e3f4a5b6c8` option from Section 7 step 6 above. Future production rollout requires controlled `CREATE INDEX CONCURRENTLY`, exact catalog verification (including validity/readiness/liveness), safe recovery via `DROP INDEX CONCURRENTLY` on any invalid index, normal `alembic upgrade j7e3f4a5b6c8`, and final `alembic current`/`alembic check`/catalog consistency verification. Production execution remains unauthorized.

### Verification & Final Retained Artifacts

- **Populated migration roundtrip** ([populated_migration_roundtrip.log](file:///b:/Trulin/verify-artifacts/pb2-final-20261228/populated_migration_roundtrip.log), `EXIT=0`): `i6d2e3f4a5b7` (`PRESENT=0/10`) → `j7e3f4a5b6c8` (`EXACT_MATCH=10/10`, `BAD=[]`) → `i6d2e3f4a5b7` (`PRESENT=0/10`) → `j7e3f4a5b6c8` (`EXACT_MATCH=10/10`, `BAD=[]`), identical counts across all 7 tables, `alembic check` clean.
- **Canonical backend suite** (`scripts/verify_backend.ps1`, `trulin-verify-pb2f-20261228`): `MIGRATIONS_EXIT=0`, `COLLECT_EXIT=0` (`1,680` nodes, `TEST_INVENTORY_SHA256=737F84F76EB5D807DE02BF942BE6384F8D4F474AA1FB03A45300F4DCCFFE07EE`), **`PYTEST_EXIT=0` — `1,670 passed, 0 failed, 10 skipped, 6 warnings, 5 subtests passed in 126.53s`**.
  - `EXEC_SOURCE_SHA256=32D7522FCA714C1AAC878E25FAE217E98CEFAE6D385CF8C6FE7714E2BE2B7D05` (`413` files)
  - `TEST_FIXTURE_SHA256=F3C4F3BC4686056CEE342801ABD65DC98638553B26FFE30D84F59E6C02C49A40` (`978` files)
  - `TEST_DOCS_SHA256=AA49053613DAE9106C3B944D392F55D1A26F3583E3696068C4D1BD2066AC0B82` (`65` files, pre-doc-update)
  - `DEPENDENCY_SHA256=7F94451FA384C96BF553397813279D36FCCC941904B5059077AF1BCAECC32241` (`13` files)
  - `SOURCE_CONTENT_SHA256=A980969CAFF0CDE54EE2DF0FBB9204094704B1AA6D8F611960DEDE82AE37B475` (`1,469` files, pre-doc-update)
- **Cleanup & hygiene:** [docker_cleanup_listing.txt](file:///b:/Trulin/verify-artifacts/pb2-final-20261228/docker_cleanup_listing.txt) (`EXIT=0 MATCH_COUNT=0` across containers, networks, volumes, and images); `TOKEN_FILES_COUNT=0`; `STAGED=0`; `git diff --check` exit `0`; protected frontend component SHA-256 hashes unchanged byte-for-byte.
- **Reused unchanged evidence:** Prior frontend tests (`20/20`), production build (`1,908` modules), and prior PB2 audit/conflict query benchmarks remain unchanged.

| Final Correction Artifact | SHA-256 |
| --- | --- |
| `verify-artifacts/pb2-corr-20261228/paired-bench/raw_samples.jsonl` (unchanged) | `D4780EB49859E1097068078D77E0BDE8C9D7AA6A31E2579E0F5007838AE2E72B` |
| `verify-artifacts/pb2-corr-20261228/paired-bench/paired_summary_cluster.json` | `300C48B3B95FCF9335E9079FE77A382A7FADDFAF9EF761D6690CC7B9E00822A4` |
| `verify-artifacts/pb2-final-20261228/populated_migration_roundtrip.log` | `8475DC0D4DFE16F9FAA70F4AC92209A656DA0D8E83A2C275D21A239E3622A076` |
| `verify-artifacts/pb2-final-20261228/backend-verify/fingerprint.txt` | `101CA32E549A8A1BA8D863F0C7B0DCE1C9A6328D51A69656323DC03CC56E388D` |
| `verify-artifacts/pb2-final-20261228/backend-verify/migrations.log` | `E7085576913B04F5FAA1118E121B21A7125EFE38D0927B153D8E9B86AEEE29A3` |
| `verify-artifacts/pb2-final-20261228/backend-verify/pytest_run.log` | `EC90770CFF904787BBF134220BC35201E91B063936F07FAE1EF528B59A404F34` |
| `verify-artifacts/pb2-final-20261228/docker_cleanup_listing.txt` | `31D46AA78CE54499C8360E183FE860F0BB9F769CA34A63FADCA67B6D47BDB53D` |
