# Trulin — PQ5 Local Foundation Hardening (TR-010, TR-013, TR-011)

**Date:** 2027-01-01\
**Repository:** `B:\Trulin` (`main`, baseline `HEAD=38abdd0a15a40e6f59e751c3137077b906a19eb7`)\
**Alembic Head:** `n2b3c4d5e6f7` (unchanged)\
**Authorized Spend:** ₹0 (remaining project budget: ₹3,000)\
**Evidence Directory:** `verify-artifacts/pq5-local-foundation-20270101/`\
**Status:** **`PQ5 LOCAL FOUNDATION HARDENING COMPLETE — READY FOR INDEPENDENT ACCEPTANCE`** *(Not independently accepted; PQ5 staging/infra and production readiness remain open.)*

---

## 1. Individual Dispositions

| ID | Requirement | Disposition | Notes |
| --- | --- | --- | --- |
| **TR-013** | Decouple historical migrations from live ORM metadata | **Implemented & locally verified (offline)** | `f7a1b5c4d326_add_missing_core_tables.py` rewritten with frozen explicit SQLAlchemy Core DDL (zero `app.*` imports, zero `Base.metadata`). Semantic equivalence across all 35 tables verified. |
| **TR-011** | Eliminate inappropriate migration-failure masking | **Implemented & locally verified (offline)** | `backend/start.sh` fails closed on migration error and verifies exact Alembic head when `SKIP_MIGRATIONS_ON_START=true`; `init_db_schema()` disabled by default with `RuntimeError`; redundant `init_db_schema()` step removed from `.github/workflows/ci.yml`. |
| **TR-010** | Production dependency reproducibility | **Partially implemented & locally verified offline (hash-lock pending online PyPI approval)** | Separated `requirements.txt` (prod) vs `requirements-test.txt` (test); captured exact 72-package `constraints-prod.txt` + 15-package `constraints-test.txt` from the accepted PQ4-D Python 3.11.18 Linux image; updated Dockerfiles and CI with `-c` + `pip check`. **Fresh online rebuild & `--require-hashes` lockfile require authorized PyPI network access.** |

---

## 2. Root Causes & Exact Changes

### TR-013 (`backend/alembic/versions/f7a1b5c4d326_add_missing_core_tables.py`)
- **Root cause:** `f7a1b5c4d326` was the sole migration importing `app.db.models` and calling `Base.metadata.create_all()` / `Base.metadata.drop_all()`. On fresh installs, it silently pre-created future columns/types/constraints/indexes belonging to `j7e3f4a5b6c8`, `m1a2b3c4d5e6`, and `n2b3c4d5e6f7`, coupling historical replay to future ORM changes.
- **Change:** Replaced live metadata calls with explicit, idempotent frozen DDL matching revision `f7a1b5c4d326`:
  - `user_activity_logs` excludes PB2 `idx_activity_org_created_id` (`j7e3f4a5b6c8`).
  - `decision_evaluations` excludes PB2 `idx_decision_evaluations_org_created_id` (`j7e3f4a5b6c8`).
  - `webhook_subscriptions.secret_token` created as `VARCHAR(255)` (`m1a2b3c4d5e6` expands to `TEXT` and encrypts).
  - `webhook_dispatch_logs` excludes `event_id`, `attempt_number`, `delivery_status`, `idx_dispatch_event_id` (`m1a2b3c4d5e6`).
  - `hitl_escalations` excludes all 17 PQ4-C columns, `fk_hitl_requesting_token`, `chk_hitl_status`, and 3 indexes (`n2b3c4d5e6f7`).
  - `downgrade()` drops the 9 tables in explicit reverse FK order via `DROP TABLE IF EXISTS`.
- **Compatibility assessment:**
  - Existing databases already past `f7a1b5c4d326` (including `n2b3c4d5e6f7`) are **unaffected** (no revision ID or ancestry changes).
  - Fresh installs now produce identical table/column/type/constraint/index semantics as populated historical upgrades (`TABLE_COUNT=35`, `SEMANTIC_TABLE_DIFFS=0`, `OTHER_DDL_DIFFS=0`).
  - Physical column order on `hitl_escalations` and `webhook_dispatch_logs` now matches real `ALTER TABLE ... ADD COLUMN` upgrade history rather than live ORM field order (66 unified-diff lines of column ordering only; zero semantic difference).
  - `m1a2b3c4d5e6_pq4b_webhook_security.py` retains its import of `app.core.encryption` (cryptographic envelope helper, **not** ORM metadata) and was left untouched to preserve accepted PQ4-B D03 behavior.

### TR-011 (`backend/start.sh`, `backend/app/db/init_db.py`, `.github/workflows/ci.yml`)
- **Root cause:** `start.sh` allowed `SKIP_MIGRATIONS_ON_START=true` in production without verifying that the database was at Alembic head; `init_db_schema()` could create an un-stamped/drifted schema and log success outside dev; `.github/workflows/ci.yml` (`e2e-gate`) still ran `init_db_schema()` after `alembic upgrade head`.
- **Change:**
  - `backend/start.sh` (LF endings): Dev and prod modes fail closed (`exit 1`) with explicit stderr messages when `alembic upgrade head` fails (zero fallback). Production `SKIP_MIGRATIONS_ON_START=true` executes `verify_alembic_at_head`, verifying exactly one Alembic head and exact DB revision match before launching `uvicorn`. Any value other than `true`/`false` fails closed.
  - `backend/app/db/init_db.py`: Guarded `init_db_schema(*, allow_legacy_dev_init: bool = False)` to raise `RuntimeError` unless `settings.is_dev_env()` AND `allow_legacy_dev_init=True`.
  - `.github/workflows/ci.yml`: Replaced `init_db_schema()` in `e2e-gate` with `alembic check`.

### TR-010 (`backend/requirements.txt`, `requirements-test.txt`, `constraints-prod.txt`, `constraints-test.txt`, `Dockerfile`, `Dockerfile.test`, `.github/workflows/ci.yml`)
- **Root cause:** Direct and transitive dependencies were unpinned in production `requirements.txt`, and test-only packages (`pytest`, `pytest-asyncio`) were mixed into production requirements. Real drift was observed locally between cached `trulin-backend:latest` (80 pkgs, e.g., `SQLAlchemy==2.0.59`, `alembic==1.19.2`, `fastapi==0.168.3`, `openai==3.73.0`, `starlette==1.10.0`) and the accepted PQ4-D Python 3.11.18 Linux test image `trulin-verify-pq4d-green-20270101-backend-tests:latest` (90 pkgs, e.g., `SQLAlchemy==2.0.52`, `alembic==1.19.1`, `fastapi==0.168.4`, `openai==3.74.1`, `starlette==1.11.2`).
- **Change:**
  - Removed `pytest` and `pytest-asyncio` from `backend/requirements.txt` (pure production direct manifest).
  - Created `backend/requirements-test.txt` (`-r requirements.txt`, `pytest`, `pytest-asyncio`).
  - Captured exact offline pins from the accepted PQ4-D Python 3.11.18 Linux image (`base python:3.11-slim digest: sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34`):
    - `backend/constraints-prod.txt`: **72** exact direct + transitive production packages (`==`).
    - `backend/constraints-test.txt`: **15** exact test-only packages (`==`), disjoint from prod pins (excludes base packaging tools `pip==24.0`, `setuptools==79.0.1`, `wheel==0.46.3`).
  - Updated `backend/Dockerfile`, `backend/Dockerfile.test`, and all 3 Python jobs in `.github/workflows/ci.yml` to install with `-c constraints-prod.txt` (plus `-r requirements-test.txt -c constraints-test.txt` where testing) and enforce `python -m pip check`.
- **Offline limitation & online prerequisite:** Because external network requests were prohibited in this batch (₹0), no fresh `docker build` from PyPI and no cryptographic wheel hash lockfile (`--require-hashes`) were generated. Once founder authorizes PyPI network access, run `pip-compile --generate-hashes` against Python 3.11 Linux for `requirements.txt` and `requirements-test.txt`, then rebuild and verify `backend/Dockerfile` and `backend/Dockerfile.test` cleanly from scratch.

---

## 3. Verification Results (100% Offline, Disposable PostgreSQL 16, Zero External Network)

1. **Offline PQ5 Matrix (`verify-artifacts/pq5-local-foundation-20270101/pq5_matrix.log`, `PQ5_MATRIX_EXIT=0`):**
   - `TR010_CONSTRAINTS_MATCH=PASS` (all 72 prod + 15 test pins verified against installed PQ4-D Python 3.11.18 image)
   - `TR010_PIP_CHECK=PASS` (`No broken requirements found.`)
   - `TR013_FROZEN_F7_ISOLATION=PASS` (at `f7a1b5c4d326`, PB2 indexes absent, `secret_token` is `character varying(255)`, PQ4-C/PQ4-B columns absent)
   - `TR013_POPULATED_F7_TO_HEAD_AND_CHECK=PASS` (populated rows across 5 legacy tables preserved; `hitl_escalations.binding_complete=FALSE`; plaintext webhook secret encrypted to `trulin:v2:`; `alembic check` clean)
   - `TR013_DOWNGRADE_E6_REUPGRADE_HEAD=PASS` (empty `f7a1b5c4d326 -> e6f0a4b3c215 -> f7a1b5c4d326 -> head` round-trip clean; full downgrade from head correctly stops at `d18a6c3f907b`'s intentional fail-closed workspace-ownership guard)
   - `TR011_TR013_FAILURE_ROLLBACK=PASS` (corrupt `trulin:v2:` envelope aborts `m1a2b3c4d5e6` atomically; `alembic_version` remains `l9a5b6c7d8e0`)
   - `TR011_START_SH_SYNTAX=PASS` (`bash -n /app/start.sh`)
   - `TR011_START_SH_RUNTIME_MATRIX=PASS` (`SKIP_MIGRATIONS_ON_START=maybe` rejected, `true` on behind-head rejected, `true` on uninitialized DB rejected, failing `alembic upgrade head` in prod exits non-zero without starting uvicorn, `verify_alembic_at_head` passes on `n2b3c4d5e6f7`)
2. **Schema Semantic Equivalence:**
   - `TABLE_COUNT=35 SEMANTIC_TABLE_DIFFS=0 OTHER_DDL_DIFFS=0 SCHEMA_SEMANTIC_EQUIVALENCE=EXACT_MATCH` (`schema_head_before_tr013.sql` vs `schema_head_after_tr013.sql`).
3. **Full Offline Canonical Backend Suite (`canonical-backend-offline/`, `--read-only`, `--internal` network, cached PQ4-D image + read-only repo mounts, DB `trulin_test_local_20270105`):**
   - `MIGRATIONS_EXIT=0` (`n2b3c4d5e6f7`, `No new upgrade operations detected.`)
   - `COLLECT_EXIT=0` (`2,176/2,185` collected, `9` e2e deselected)
   - Initial run: `2,165 passed, 1 failed, 10 skipped, 9 deselected, 14 warnings` (`222.54s`). The single failure was the new static test `test_tr013_f7a1b5c4d326_decoupled_from_live_orm_metadata` matching the literal phrase `"Base.metadata"` inside `f7a1b5c4d326`'s docstring/comment (zero pre-existing tests failed).
   - Fixed the test to inspect Python AST nodes (`ast.Import`/`ImportFrom`/`Attribute`/`Name`) rather than comment text; re-ran `tests/integration/test_pq5_foundation_hardening.py` offline (`targeted_pq5_tests.log`): **`4 passed, 1 warning in 0.70s` (`TARGETED_PQ5_EXIT=0`)**. Zero production or migration code changed between the two runs.

---

## 4. Remaining Concrete Blockers
- **Online `TR-010` completion:** Requires authorized PyPI access to generate a cryptographic `--require-hashes` lockfile and execute clean online `docker build` checks for `backend/Dockerfile` and `backend/Dockerfile.test`.
- **PQ5 Infrastructure Resilience (separate batch):** `TR-002` (durable object storage + restore drill), `TR-003` (multi-host job recovery), `TR-006` (distributed sync/SSE coordination; `WEB_CONCURRENCY=1`).
- **External / Gated:** `Q4-14` live external-provider qualification, `PQ4-D06` MongoDB production egress, `Q4-07` production `OperationalFactEvidence` producer, real external MCP execution, `PQ3 Category C` / `TR-007` real-LLM evaluation, staging deployment, and live Google OIDC.

---

## 5. Online TR-010 Hash-Lock Completion & Fresh Image Verification (2027-01-01)

Evidence directory (new, preserves `verify-artifacts/pq5-local-foundation-20270101/` untouched): `verify-artifacts/pq5-foundation-complete-20270101/`.\
Authorized zero-cost network access used strictly for official PyPI metadata/packages, official `python:3.11-slim` base image digest, and official Debian OS packages in Docker builds. Spend: **₹0** (remaining budget: **₹3,000**).

- **Hash-enforced lockfiles (`--require-hashes --no-deps`):**
  - `backend/requirements-prod.lock`: **72** exact production packages, **2,134** official PyPI SHA-256 hashes (zero arbitrary version bumps vs accepted PQ4-D Python 3.11.18 Linux environment).
  - `backend/requirements-test.lock`: **15** exact test-only packages, **31** official PyPI SHA-256 hashes (disjoint from production lock).
  - Both `backend/Dockerfile` and `backend/Dockerfile.test` pin `python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34`, install strictly with `--require-hashes --no-deps`, and enforce `python -m pip check`.
  - `.github/workflows/ci.yml` updated across all 3 Python jobs to cache and install strictly from `requirements-prod.lock` and `requirements-test.lock` with `--require-hashes --no-deps` + `python -m pip check`.
- **Clean `--no-cache` Docker builds:**
  - Production (`trulin-pq5-prod-fresh:20270101`, `backend/Dockerfile`): `PROD_BUILD_EXIT=0`, `sha256:a091673c4592d2f77ecca79d6b7f960be0b4207efceb0a336e2bf03a7fcd752a`, `75` total packages (`72` locked prod + `pip`, `setuptools`, `wheel`), `EXTRA=[]`, `MISSING=[]`, `MISMATCHED=[]`, `FORBIDDEN_TEST_PKGS=[]`, `PROD_PIP_CHECK_EXIT=0`.
  - Test (`trulin-pq5-test-fresh:20270101`, `backend/Dockerfile.test`): `TEST_BUILD_EXIT=0`, `sha256:3aac187618412af5b29a3b3a67a77c035f9cbef7c8216d8677f4397ce91d0a30`, `90` total packages (`87` locked prod+test + `pip`, `setuptools`, `wheel`), `EXTRA=[]`, `MISSING=[]`, `MISMATCHED=[]`, `TEST_PIP_CHECK_EXIT=0`.
- **Offline verification on freshly built test image (`--internal` zero-egress networks):**
  - TR-010/TR-011/TR-013 matrix (`pq5_matrix.log`): `PQ5_MATRIX_EXIT=0` (all 8 checks PASS), `TABLE_COUNT=35 SEMANTIC_TABLE_DIFFS=0 OTHER_DDL_DIFFS=0 SCHEMA_SEMANTIC_EQUIVALENCE=EXACT_MATCH`.
  - **Fresh complete canonical backend suite (`canonical-backend/`, DB `trulin_test_local_20270106`):** `MIGRATIONS_EXIT=0` (`n2b3c4d5e6f7`, `No new upgrade operations detected.`), `COLLECT_EXIT=0` (`2,176/2,185`, `9` e2e deselected), **`2,166 passed, 0 failed, 10 skipped, 9 deselected, 13 warnings in 251.99s (0:04:11)`** (`PYTEST_EXIT=0`).
- **Status:** **`PQ5 FOUNDATION HARDENING COMPLETE — READY FOR INDEPENDENT ACCEPTANCE`** *(not independently accepted; not production-ready).*

---

## 6. TR-013 Identity-Safe Ownership Correction (`v2`, 2027-01-02)

Evidence directory (new; all earlier directories preserved untouched): `verify-artifacts/pq5-tr013-identity-20270102/`.\
Baseline: `main` at `38abdd0a15a40e6f59e751c3137077b906a19eb7`; Alembic head `n2b3c4d5e6f7` (unchanged); spend: **₹0** (remaining budget: **₹3,000**).

- **Defect & root cause:** The `v1` ownership mechanism recorded only table and index names. Independent probes demonstrated that downgrade deleted: (a) a dropped and recreated same-name table with matching column/index names and marker row; and (b) a same-name replacement index created on `organizations(name)`.
- **Corrective mechanism (`trulin-migration-ownership:v2:` in `backend/alembic/versions/f7a1b5c4d326_add_missing_core_tables.py`):**
  - Binds `database_name`, `database_oid`, `system_identifier` (when readable via `pg_control_system()`), `schema`, and a 128-bit per-execution random `token`.
  - Records exact catalog identity for every **created** table (`oid`, `relfilenode`, `relkind`, `schema`, `name`, `def_sha256`, and PK index `pk_index_oid`/`pk_index_relfilenode`/`pk_index_name`/`pk_comment` stamped with `trulin-owned:v2:` — zero comments added to application tables so `alembic check` remains clean).
  - Records exact catalog identity (`oid`, `relfilenode`, `relkind`, `schema`, `name`) for every **preserved** table.
  - Records exact catalog identity (`index_oid`, `index_relfilenode`, `table_oid`, `table_schema`, `table_name`, `relkind`, `is_unique`, `access_method`, `indexdef_sha256`, and `trulin-owned:v2:` index comment) for every **created** index.
  - On `downgrade()`, locks `alembic_version` (`SHARE ROW EXCLUSIVE`) and all tables to be dropped or having owned indexes dropped (`ACCESS EXCLUSIVE`, deterministic sorted order), validates database/cluster/schema identity and every object identity **before** executing any `DROP`, and restores `prior_comment`.
  - **Supported recovery procedure when downgrade is refused:** Any database stamped by an older `f7` revision (missing or `v1` name-only marker), restored via `pg_dump`/`pg_restore` (new DB/object OIDs or cluster ID), or with replaced/renamed/altered/rebuilt objects (e.g. `VACUUM FULL`/`REINDEX`) refuses automated downgrade fail-closed. Restore the pre-`f7a1b5c4d326` backup instead. Forward upgrades to `head` remain unaffected.
- **Verification (offline `--internal`, `--pull=never`, image `trulin-verify-pq5-corr-20270101-002-backend-tests:latest` `383365639382`):**
  - **14/14 targeted PQ5 tests (`targeted_pq5_v2.log`, `TARGETED_PQ5_V2_EXIT=0`, `93.11s`):** 4 existing foundation + 4 existing ownership + 6 new identity-safety regressions (same-name replacement table, same-name replacement index on original table, same-name replacement index on different table, renamed table/index + malformed/legacy `v1`/tampered-digest metadata, non-null prior comment round-trip, and DB clone restore refusal + forward upgrade).
  - **Real `pg_dump`/`pg_restore` drill (`restore_drill.log`):** `PG_RESTORE_DOWNGRADE_EXIT=1 ROW=Survive pg_restore VER=f7a1b5c4d326 INVITES_EXISTS=t` (`PG_RESTORE_FAIL_CLOSED=PASS`).
  - **Schema semantic equivalence (`schema_semantic_comparison.txt`):** `TABLE_COUNT=35 RELATIONAL_STMTS_BASE=297 RELATIONAL_STMTS_CURR=297 TABLE_COMMENTS=1 INDEX_COMMENTS=37 SEMANTIC_DDL_SHA256=B9CFD6BAA09567458079A74D99BB422A1EA43D33A6347CFF168E3E3B7FA17C6E SCHEMA_SEMANTIC_EQUIVALENCE=EXACT_MATCH`.
  - **Full canonical backend suite (`canonical-backend/`, DB `trulin_test_local_20270110`):** `MIGRATIONS_EXIT=0` (`n2b3c4d5e6f7`, `No new upgrade operations detected.`), `COLLECT_EXIT=0` (`2,186/2,195`, `9` e2e deselected), **`2,176 passed, 0 failed, 10 skipped, 9 deselected, 13 warnings in 347.03s (0:05:47)`** (`PYTEST_EXIT=0`).
- **Status:** **`TR-013 IDENTITY-SAFE CORRECTION COMPLETE — READY FOR INDEPENDENT REQUALIFICATION`** *(TR-010, TR-011, and historical artifact integrity preserved untouched; not independently accepted; not production-ready).*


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

---

## 7. TR-013 Transactional Ownership Safety Correction (`v3`, 2027-01-02)

Evidence directory (new; all earlier directories preserved untouched): `verify-artifacts/pq5-tr013-txsafety-20270102/`.\
Baseline: `main` at `38abdd0a15a40e6f59e751c3137077b906a19eb7`; Alembic head `n2b3c4d5e6f7` (unchanged); spend: **₹0** (remaining budget: **₹3,000**).\
Scope: Only `backend/alembic/versions/f7a1b5c4d326_add_missing_core_tables.py` and `backend/tests/integration/test_pq5_migration_ownership.py` were modified. TR-010, TR-011, and historical artifact integrity remain untouched.

### Root Causes Reproduced Live (`pre_fix_boundary_probes.log`)
1. **Concurrent index validation race (TOCTOU):** While `LOCK TABLE chat_sessions IN ACCESS EXCLUSIVE MODE` blocks concurrent `DROP INDEX` (`DROP_INDEX_SUCCEEDED_WHILE_PARENT_ACCESS_EXCLUSIVE_HELD=false`), PostgreSQL 16 allows `ALTER INDEX <owned_idx> RENAME TO ...` followed by `CREATE INDEX <old_name> ON organizations(name)` (`RENAME_RECREATE_INDEX_UNDER_PARENT_LOCK=ALLOWED`, `PRECHECK_INDEX_OID=17289`, `REPLACEMENT_INDEX_OID=17417`). A subsequent name-based `DROP INDEX` deleted the replacement (`NAME_DROP_DELETED_REPLACEMENT=True`).
2. **Incomplete table definition fingerprint:** `_fetch_table_definition_sha256()` hashed `a.atthasdef` (boolean) instead of actual default expressions and full constraints (`TABLE_DEF_HASH_CHANGED_AFTER_DEFAULT_ALTER=False`, `DOWNGRADE_AFTER_DEFAULT_ONLY_CHANGE_EXIT=0`).

### Corrective Mechanism (`trulin-migration-ownership:v3:` / `trulin-owned:v3:`)
- **Ownership format bump:** Bumped prefixes to `v3`, so legacy `v1`/`v2` and unrecorded markers fail closed.
- **Atomic transactional drop (`_drop_table_verified` and `_drop_index_verified`):** Each destructive drop executes inside a single PL/pgSQL `DO $$ ... $$` block that:
  1. Re-reads exact catalog identity (`oid`, `relfilenode`, `relkind`, and for indexes `indrelid` + `obj_description` comment) immediately before `EXECUTE 'DROP ...'`.
  2. Executes the `DROP` inside the same transaction.
  3. Immediately verifies `NOT EXISTS (SELECT 1 FROM pg_class WHERE oid = <expected_oid>)`. If a raced `ALTER INDEX RENAME` + same-name replacement occurred, the original index OID still exists, `RAISE EXCEPTION` aborts and rolls back the entire downgrade transaction, and both the original and replacement indexes remain intact. (Parent-table `ACCESS EXCLUSIVE` lock blocks concurrent `DROP INDEX` / `DROP INDEX CONCURRENTLY` against the original index OID.)
- **Complete table definition fingerprint (`_fetch_table_definition_sha256`):** Hashes canonical JSON containing `meta` (`relkind`, `relpersistence`, sorted `reloptions`), `columns` (`attnum`, `attname`, `format_type(atttypid, atttypmod)`, `attnotnull`, `attidentity`, `attgenerated`, schema-qualified `collation`, and actual **`pg_get_expr(d.adbin, d.adrelid)`** default expression), and `constraints` (`pg_constraint` for `p`/`u`/`f`/`c`/`x`: `conname`, `contype`, `convalidated`, `condeferrable`, `condeferred`, `conkey`, schema-qualified `confrelid`, and `pg_get_constraintdef(con.oid, true)`).

### Verification Results (Offline `--internal`, `--pull=never`, Image `trulin-verify-pq5-corr-20270101-002-backend-tests:latest`)
- **Post-fix boundary probe (`post_fix_boundary_probes.log`):** `TABLE_DEF_HASH_CHANGED_AFTER_DEFAULT_ALTER=True`, `DOWNGRADE_AFTER_DEFAULT_ONLY_CHANGE_EXIT=1` (`def_sha256` mismatch on `organization_invites`, refuses downgrade). *(The unmodified independent probe script still executes a raw bare `DROP INDEX`, confirming PostgreSQL 16 allows `ALTER INDEX RENAME` under parent `ACCESS EXCLUSIVE` — motivating `_drop_index_verified()`'s atomic post-drop OID check.)*
- **Targeted PQ5 suite (`targeted_pq5_v3.log`):** **`16 passed, 1 warning in 103.18s (0:01:43)`** (exit `0`), covering all 14 existing tests plus `test_tr013_changed_column_default_and_constraint_and_v2_marker_refused` and `test_tr013_concurrent_index_rename_and_replacement_on_other_table_rolls_back` (reproducing the exact interleaving under `LOCK TABLE chat_sessions IN ACCESS EXCLUSIVE MODE`, validating both pre-drop rejection and post-drop OID rollback via actual `_drop_index_verified()`).
- **Fresh upgrade & `alembic check` (`fresh_upgrade.log`):** `alembic upgrade head`, `alembic current` (`n2b3c4d5e6f7`), `alembic check` (`No new upgrade operations detected.`) — exit `0`.
- **Schema semantic equivalence (`schema_semantic_comparison.txt`):** `TABLE_COUNT=35 RELATIONAL_STMTS_BASE=297 RELATIONAL_STMTS_CURR=297 TABLE_COMMENTS=1 INDEX_COMMENTS=37 SEMANTIC_DDL_SHA256=B9CFD6BAA09567458079A74D99BB422A1EA43D33A6347CFF168E3E3B7FA17C6E SCHEMA_SEMANTIC_EQUIVALENCE=EXACT_MATCH`.
- **Real `pg_dump`/`pg_restore` drill (`restore_drill.log`):** `PG_RESTORE_DOWNGRADE_EXIT=1 ROW=Survive pg_restore v3 VER=f7a1b5c4d326 INVITES_EXISTS=t` (fail-closed refusal on restored DB/cluster identity change).
- **Complete canonical backend suite (`canonical-backend/`, DB `trulin_test_local_20270116`, `--read-only`):** `MIGRATIONS_EXIT=0` (`n2b3c4d5e6f7`, `No new upgrade operations detected.`), `COLLECT_EXIT=0` (`2,188/2,197` collected, `9` e2e deselected in `26.69s`), **`2,178 passed, 10 skipped, 9 deselected, 13 warnings in 353.46s (0:05:53)`**, `PYTEST_EXIT=0`.

### Recovery Design Assessment
The `v3` mechanism closes both demonstrated defects within the existing downgrade contract (no contract change required or implemented). However, it carries genuine complexity (1,237-line migration file) and intentionally refuses automated downgrade after `pg_dump`/`pg_restore`, `REINDEX`/`VACUUM FULL`, legacy `v1`/`v2`/unrecorded DBs, or altered defaults/constraints. A future simplification option (requiring explicit founder approval; **not implemented**) is treating historical migrations as explicitly irreversible forward-only steps with verified pre-migration backup-and-restore recovery.

### Docker Cleanup Resolution (`cleanup.log`)
Verified exact Compose labels (`com.docker.compose.project: trulin-verify-pq5-idrequal-20270102`) and removed only the leftover container `trulin-verify-pq5-idrequal-20270102-postgres-1` and network `trulin-verify-pq5-idrequal-20270102_testnet` (no matching volumes). `IDREQUAL_RESIDUE_COUNT=0`, `TR013V3_RESIDUE_COUNT=0`, `PQ5_FILTER_RESIDUE_COUNT=0`. Unrelated volumes (`trulin-independent-historical-20261219_test_tmp`, `trulin-independent-r3-20261219_test_tmp`) preserved untouched.

- **Status:** **`TR-013 TRANSACTIONAL OWNERSHIP SAFETY CORRECTIONS COMPLETE — READY FOR INDEPENDENT REQUALIFICATION`** *(not independently accepted; not production-ready).*

---

## 8. Final Canonical Regression Correction (2027-01-02)

Evidence directory (new; all earlier directories preserved untouched): `verify-artifacts/pq5-foundation-canonreg-20270102/`.\
Baseline: `main` at `38abdd0a15a40e6f59e751c3137077b906a19eb7`; Alembic head `n2b3c4d5e6f7` (unchanged); spend: **₹0** (remaining budget: **₹3,000**).

### Exact Root Cause (Test Isolation Defect — NOT Obsolete Wording)
The independent TR-013 v3 requalification reused `trulin_test_fresh_2027010212` across two full suite runs (`canonical_runner_initial_env_mount_failure.log` followed by `independent_pytest.log`). Two unit tests leaked 3 rows into `mcp_issued_permits` for `DEMO_ORG_ID` (`11111111-1111-1111-1111-111111111111`):
- `backend/tests/unit/test_mcp_fourth_review.py::test_viewer_cannot_call_steward_audit_and_ui_permit_is_simulated`: `permits=0 -> 1` (simulated `ISSUED` row from `POST /v1/mcp/intercept-tool`).
- `backend/tests/unit/test_mcp_phase1_security.py::test_role_simulation_and_spoof_prevention` and `test_permit_verify_scope_and_atomic_replay_protection`: `permits=1 -> 3` (simulated `ISSUED` + real `CONSUMED` rows from `POST /v1/mcp/intercept-tool`).

During the second run, `test_pq2_migration_k8f4a5b6c7d9_blocks_downgrade_when_pending_exists` ran `command.downgrade(..., 'j7e3f4a5b6c8')`, and `n2b3c4d5e6f7_pq4c_durable_authz.py` (line 219) correctly refused downgrade ahead of `k8f4a5b6c7d9` because `mcp_issued_permits` was non-empty. `k8f4a5b6c7d9` itself was unchanged and still raises `"Refusing downgrade of k8f4a5b6c7d9: ... pending document_storage_cleanups obligation(s) exist."`.

### Strictly Test-Only Corrections (Zero Production or Migration Changes)
- `backend/tests/unit/test_mcp_fourth_review.py`: delete the persisted `McpIssuedPermit` row in `finally:`.
- `backend/tests/unit/test_mcp_phase1_security.py`: delete persisted `McpIssuedPermit` (and `McpConsumedPermit`) rows in `finally:` for both tests.
- `backend/tests/integration/test_pq2_lifecycle_consistency.py`: kept the exact `"Refusing downgrade of k8f4a5b6c7d9"` assertion and added post-refusal state assertions confirming `alembic_version` remains `n2b3c4d5e6f7`, `document_storage_cleanups` still exists, and the pending row remains `'pending'`.

### Verification (Offline `--internal`, `--pull=never`, Image `trulin-verify-pq5-corr-20270101-002-backend-tests:latest`)
- **Pre-fix live reproduction (`pre_fix_leak_reproduction.log`):** Reproduced `permits=0 -> 1 -> 3` and exact `REPRO_EXIT=1` refusal on `test_pq2_migration_k8f4a5b6c7d9_blocks_downgrade_when_pending_exists`.
- **Targeted leak check (`targeted_regression.log`):** `test_mcp_fourth_review.py` + `test_mcp_phase1_security.py` passed (`TARGETED_MCP_EXIT=0`), `POST_MCP_TESTS_PERMIT_COUNT=0`, and `test_pq2_migration_k8f4a5b6c7d9_blocks_downgrade_when_pending_exists` passed immediately afterward on the same DB (`TARGETED_PQ2_EXIT=0`).
- **Fresh migrations & `alembic check` (`canonical-backend/migrations.log`):** `MIGRATIONS_EXIT=0` (`n2b3c4d5e6f7 (head)`, `No new upgrade operations detected.`).
- **Complete canonical backend suite (`canonical-backend/`, DB `trulin_test_local_20270118`):** `2,188` collected in `23.45s` (`COLLECT_EXIT=0`), **`2178 passed, 10 skipped, 12 warnings, 5 subtests passed in 341.77s (0:05:41)`** (`PYTEST_EXIT=0`), all 16 PQ5 regressions preserved.
- **Post-suite reused-DB check (`post_suite_reused_db_check.log`):** `POST_FULL_SUITE_PERMIT_COUNT=0`, `POST_FULL_SUITE_BOUND_HITL_COUNT=0`, `REUSED_DB_PQ2_EXIT=0`, `POST_SUITE_ALEMBIC_CURRENT_EXIT=0`, `POST_SUITE_ALEMBIC_CHECK_EXIT=0`.
- **Docker cleanup (`cleanup.log`):** `CANONREG_RESIDUE_COUNT=0`, `PQ5_RESIDUE_COUNT=0`, `TR013_RESIDUE_COUNT=0`, `IDREQUAL_RESIDUE_COUNT=0`.
- **Status:** **`PQ5 FOUNDATION CANONICAL REGRESSION RESOLVED — READY FOR FINAL INDEPENDENT VERIFICATION`** *(not independently accepted; not production-ready).*
