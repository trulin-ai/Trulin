# Performance Batch 4 — Backend Scale, Slim Lists, Keyset Pagination & Pool Observability

**Date:** 2026-12-29
**Status:** LOCALLY VERIFIED — READY FOR INDEPENDENT ACCEPTANCE
**Repository:** `B:\Trulin` (`main`)
**Actual baseline `HEAD`:** `cdf489fe804589c6dfa96be41affa581bf12a721` (`fix(infra): harden Docker Compose, shell EOL, Vite proxy, and NAT64 SSRF checks`; direct child of `194cd0909cdabe554a414b2fa155da73fa31a8bb`, pushed on user request prior to starting PB4 — reported explicitly without resetting)
**Alembic head:** `j7e3f4a5b6c8` (no schema changes required)
**Frontend changes:** None (`git diff --name-only -- frontend/` empty; protected components unchanged byte-for-byte)
**Spend:** ₹0 (disposable local Docker PostgreSQL 16/pgvector only)

---

## 1. Baseline Reconciliation & Roadmap Evaluation

From [PERFORMANCE_OPTIMIZATION_PLAN.md](PERFORMANCE_OPTIMIZATION_PLAN.md), PB4 targeted four areas: (1) **slim `Document` list version join**, (2) **keyset cursor pagination**, (3) **workspace bootstrap endpoint**, and (4) **evaluating `claims.embedding` hot-table extraction**, alongside concurrent workload behavior, DB connection utilization, timeouts, and observability.

Actual measurements on a deterministic **10,000-claim / 500-document (3 versions × 8 KB `content_uri` each = ~12 MB total bodies) / 300-conflict** disposable PostgreSQL 16 database (`APP_ENV=staging`, `QueuePool(10, 20)`, 2 CPU / 2 GB RAM cap for 16 GB host safety) established:

1. **Multi-version document list bloat (critical real bottleneck):** `GET /v1/documents?limit=50` and `GET /v1/folders/{id}/documents?limit=50` used `selectinload(Document.versions)` and returned **`1,710,451 B` / `1,710,567 B` raw**. Because both exceeded `SelectiveGZipMiddleware`'s `256 KiB` cap, responses shipped **completely uncompressed** (`encoding: none`) and drove process RSS up **`+57.33 MB`** (`118.32 → 175.65 MB`).
2. **Deep `OFFSET` pagination:** `EXPLAIN (ANALYZE, BUFFERS)` at `claims` row 5,000 showed `1.481 ms` (`OFFSET 5000`) vs. `0.682 ms` (keyset cursor on PB2's `idx_claims_org_created_id`).
3. **Initial summary waterfall:** Fetching lifecycle summary, docs list, pending conflicts, and sources serially took **`114.51 ms` (`4` requests, `1,710,719 B`)**.
4. **Evidence-based decision on `claims.embedding` extraction:** Measured PostgreSQL relation sizes for 10,000 claims with 1,536-float JSONB embeddings:
   - `claims` main heap: **`2,637,824 B` (`2.5 MiB`)**
   - `claims` indexes: **`2,899,968 B` (`2.8 MiB`)**
   - `claims` `pg_toast`: **`59,244,544 B` (`56.5 MiB`, `91.4%` of total `64.8 MiB`)**
   - **Decision:** PostgreSQL already stores the large JSONB `embedding` column out-of-line in `pg_toast`, and `defer(Claim.embedding)` (PB1/PB2) already prevents reading TOAST pages on all list/conflict/artifact paths. Physically migrating `claims.embedding` to a new `claim_embeddings` table would introduce a high-risk data migration and extra joins across extraction/remediation/retrieval with negligible heap benefit at this scale. **Deferred** (revisit only if native `pgvector` HNSW/IVFFlat approximate-NN indexing is added).

Untracked v1 PB3 benchmark scripts (`benchmarks/performance/batch3/analyze_pb3.py`, `bench_pb3.mjs`, `verify_pb3_browser.mjs`) were preserved untouched.

---

## 2. Implemented PB4 Changes

1. **Keyset cursor helper ([pagination.py](file:///b:/Trulin/backend/app/core/pagination.py)):**
   - `encode_keyset_cursor(created_at, row_id)` / `decode_keyset_cursor(cursor)` using URL-safe base64 JSON (`{"t", "i"}`), max length `256`, requiring timezone-aware ISO-8601 UTC timestamp and valid UUID.
   - Carries zero tenant/user/workspace claims; callers always combine cursor predicates with authenticated scope filters.
2. **Slim `Document` & `DocumentVersion` list loading ([document_repository.py](file:///b:/Trulin/backend/app/db/repositories/document_repository.py), [documents.py](file:///b:/Trulin/backend/app/api/v1/documents.py), [folders.py](file:///b:/Trulin/backend/app/api/v1/folders.py)):**
   - Added `load_version_content: bool = True` (default `True` preserves direct repo callers; `False` on HTTP list endpoints) and `list_slim_versions_for_documents()` issuing **1 SQL query** without `DocumentVersion.content_uri`.
   - When `load_version_content=False`, `Document` queries use `load_only(...)` omitting `Document.content_uri`; shared `serialize_documents_with_slim_versions()` preserves every `DocumentResponse` and `DocumentVersionResponse` field (`id`, `version_number`, `content_hash`, `is_current`, `claims_count`, etc.) with `content_uri=None` on list items.
   - Detail endpoint `GET /v1/documents/{id}` continues returning full `content_uri` and full version bodies.
3. **Backward-compatible keyset cursor pagination ([documents.py](file:///b:/Trulin/backend/app/api/v1/documents.py), [claims.py](file:///b:/Trulin/backend/app/api/v1/claims.py), [document_repository.py](file:///b:/Trulin/backend/app/db/repositories/document_repository.py), [claim_repository.py](file:///b:/Trulin/backend/app/db/repositories/claim_repository.py)):**
   - Added optional `cursor` query param on `GET /v1/documents` and `GET /v1/claims` matching `ORDER BY created_at DESC, id ASC` (`created_at < cursor_ts OR (created_at = cursor_ts AND id > cursor_id)`).
   - Fetches `limit + 1` rows to emit `X-Has-More` (`"true"`/`"false"`) and `X-Next-Cursor` headers while keeping the **exact existing flat JSON array response contract**.
   - Rejects malformed cursors and conflicting `cursor + offset > 0` with HTTP `400`.
4. **Workspace bootstrap endpoint ([context.py](file:///b:/Trulin/backend/app/api/v1/context.py)):**
   - Added strictly authenticated, workspace-scoped **`GET /v1/context/bootstrap`** (`Depends(folder_scope)`, `Cache-Control: private, no-store`), returning `organization_id`, `workspace_id`, `documents_count`, `sources_count`, `pending_conflicts_count`, `pending_hitl_count`, and `claims_lifecycle` in one round-trip.
   - Reuses existing `claim_folder_scope()` and `conflict_scope(visible_ids)`.
   - Updated pinned TR-015 route inventory in [test_tr014_015_018_019_security_closure.py](file:///b:/Trulin/backend/tests/integration/test_tr014_015_018_019_security_closure.py) (`197 → 198` `/v1` routes, `162 → 163` strict-authenticated, `35` allowlisted unchanged, `200 → 201` total).
5. **DB connection timeouts & `/ready` pool observability ([database.py](file:///b:/Trulin/backend/app/db/database.py), [main.py](file:///b:/Trulin/backend/app/main.py)):**
   - Set explicit `pool_timeout=10` and `connect_args["timeout"]=10` on pooled non-test engines (fail fast instead of stalling 30s on saturation).
   - Added privacy-safe aggregate `pool` stats (`type`, `pool_size`, `checked_in`, `checked_out`, `overflow`; `{"type": "NullPool"}` in test mode) to `GET /ready` — zero secrets, SQL, or tenant IDs.
6. **Regression tests ([test_performance_batch4.py](file:///b:/Trulin/backend/tests/integration/test_performance_batch4.py)):**
   - Cursor round-trip & strict rejection tests, slim list omission + full detail retention, zero-duplicate/zero-omission keyset walks for both `/v1/documents` and `/v1/claims`, workspace isolation in `/v1/context/bootstrap`, `401` unauthenticated check, `private, no-store` header check, `400` bad cursor/conflict checks, and `/ready` pool metadata check.

---

## 3. Baseline vs. Optimized Benchmarks (Identical 10k-Claim / 500-Doc Seeded DB)

Environment: [bench_pb4.py](file:///b:/Trulin/benchmarks/performance/batch4/bench_pb4.py), disposable PostgreSQL 16/pgvector (`2 CPU / 2 GB RAM`), `APP_ENV=staging`, `QueuePool(10, 20)`, `n=20` warm requests per endpoint.

| Metric | Baseline | Optimized | Delta |
| --- | ---: | ---: | ---: |
| `documents_list_50` raw bytes | 1,710,451 B | **70,501 B** | **−95.9%** |
| `documents_list_50` wire bytes | 1,710,451 B (`none`) | **3,405 B (`gzip`)** | **−99.8% (502×)** |
| `documents_list_50` `p50` / `p95` / `p99` | `42.99` / `76.48` / `142.97` ms | **`37.78` / `51.38` / `57.24` ms** | **−12.1% / −32.8% / −60.0%** |
| `folder_documents_50` raw bytes | 1,710,567 B | **70,617 B** | **−95.9%** |
| `folder_documents_50` `p50` / `p95` / `p99` | `60.33` / `111.90` / `127.64` ms | **`38.17` / `47.54` / `50.85` ms** | **−36.7% / −57.5% / −60.1%** |
| `documents` deep page `offset=400` → `cursor=400` `p50` / `p95` | `38.91` / `69.29` ms (`1,710,201 B`) | **`28.66` / `34.19` ms (`3,378 B` gzip)** | **−26.3% / −50.7% / −99.8%** |
| `claims` deep page `offset=5000` → `cursor=5000` `p50` / `db_p50` | `68.67` / `18.66` ms | **`59.23` / `13.32` ms** | **−13.7% / −28.6%** |
| `summary_waterfall_4req` → `context_bootstrap` | `114.51` ms (`4` reqs, `1,710,719 B`) | **`52.09` ms (`1` req, `405 B`)** | **−54.5% / −99.98%** |
| Process RSS after benchmark (`VmRSS`) | 175.65 MB (`+57.33 MB`) | **145.93 MB (`+27.63 MB`)** | **−29.72 MB** |
| `documents_list_50` concurrent `c=16` (`64` reqs) | `26.41 rps`, `p50=594.45 ms`, `0` err | **`30.49 rps`, `p50=446.81 ms`, `0` err** | **+15.4% rps / −24.8% p50** |
| `documents_list_50` concurrent `c=8` (`32` reqs) | `29.21 rps`, `p50=212.69 ms`, `0` err | `18.14 rps`, `p50=382.24 ms`, `0` err | Single-run host jitter\* |
| `context_bootstrap` concurrent `c=8` / `c=16` | N/A (new endpoint) | `28.14 rps` (`p50=258.59 ms`) / `17.67 rps` (`p50=790.33 ms`), `0` err | New endpoint |
| `EXPLAIN` `claims` `offset=5000` vs `keyset=5000` | `1.481 ms` vs `0.682 ms` (`hit=66`) | `1.022 ms` vs `0.725 ms` (`hit=66`) | Lower scan cost |

*\*Honest note: single-run `documents_list_50` `c=8` was slower on the optimized container despite `c=16` beating baseline (`30.49` vs `26.41 rps`), consistent with transient local Docker host jitter.*

---

## 4. Verification, Cleanup & Source Manifest

1. **Canonical backend verification (`scripts/verify_backend.ps1`, `trulin-verify-pb4f-20261229`, `trulin_test_fresh_2612291125`):**
   - `MIGRATIONS_EXIT=0` (`No new upgrade operations detected.`)
   - `COLLECT_EXIT=0` (`1,683` nodes, `TEST_INVENTORY_SHA256=0BE6C97EC49DDA5A1784DC1BFA909C8D629C48FF394F476423410B0AAC92BD5E`)
   - **`PYTEST_EXIT=0` — `1,673 passed, 0 failed, 0 errors, 10 skipped, 6 warnings, 5 subtests passed in 221.86s (0:03:41)`**
   - Source fingerprints (`fingerprint.txt`):
     - `EXEC_SOURCE_SHA256=05AF45E7160F5E4487B39168D1DA07914216A2BFE378B5DFE0C8BFD2A955E371` (`420` files)
     - `TEST_FIXTURE_SHA256=D5A64A3E6CC23160F00D2C555391CDEC32DC88F842E3A0BD5EE4D9549982B4AA` (`979` files)
     - `TEST_DOCS_SHA256=FBECBC41B1CEDA5D8FEA04B4435373BEBBEC09EFFBB2A4777BE80BBACC0A2B67` (`67` files, pre-doc-update)
     - `DEPENDENCY_SHA256=BB5F1D1CCABB49A6F055C9E22A15D8353F78BB5105E144F00258468F598B1555` (`13` files)
     - `SOURCE_CONTENT_SHA256=1C115CE840928F0AFE83E277AC6C2F5676BA740FC7AD851CAA5AAF9B59E7FCE6` (`1,479` files, pre-doc-update)
   - *(Prior run note: `trulin-verify-pb4-20261229` passed all 1,672 pre-existing tests and errored only on the missing `db_session` fixture name in the new `test_performance_batch4.py`; switched to `AsyncSessionLocal()` with `try/finally` cleanup before the clean `1,673 passed` run above.)*
2. **Reused unchanged frontend evidence:** Zero frontend files edited. Accepted PB3 `npm.cmd test` (`54/54 passed`) and `npm.cmd run build` (`1,911 modules`, entry `241.48 kB` raw / `61.59 kB` gzip) remain valid.
3. **Cleanup & hygiene:** [docker_cleanup_listing.txt](file:///b:/Trulin/verify-artifacts/pb4-20261229/docker_cleanup_listing.txt) (`EXIT=0 MATCH_COUNT=0` across `ps -a`, `network ls`, `volume ls`, and `images` matching `pb4`); `STAGED=0`; `FRONTEND_DIFF=0`; `git diff --check` exit `0`; `TOKEN_FILES_COUNT=0`; protected frontend hashes unchanged byte-for-byte.

### SHA-256 Manifest

| File / Artifact | SHA-256 |
| --- | --- |
| `backend/app/core/pagination.py` | `2B875B41712432930DA1B863644E60EFEC7FAA652F9290191910731BDCD8DFF3` |
| `backend/app/db/database.py` | `B44351AFBB31D8176F77242631C5739E49378589AD431691E4214C41AC279712` |
| `backend/app/db/repositories/document_repository.py` | `B4635F5C2437C23296E840C8F4C877111FF4C31F1B159F540D97439A9D6C9478` |
| `backend/app/db/repositories/claim_repository.py` | `8677FE7D3F03452B7CF837EC0168A5F3A6D0D69C762B3A343A5C956536006AEE` |
| `backend/app/api/v1/documents.py` | `BC3CE7DDD76B31755B3305FBEEAE7EA2BC6DE025323A385226E384F76F062E30` |
| `backend/app/api/v1/folders.py` | `267712580AF9A0BE1354EF74F5B4659910A1A5EFAB259644F7FD0F5CB49A13FC` |
| `backend/app/api/v1/claims.py` | `8FB619791031853615D5F19A101F638BFEB5A4DA5E718E898D2B55BAB4F17095` |
| `backend/app/api/v1/context.py` | `410B98CB42F60C06EB50BDD9171217901CF201696B082D31C5D75A7ED62A2599` |
| `backend/app/main.py` | `158132DF25E24B8A6010CBC1E256581C221DAE6CB75252B4BD98491874313D46` |
| `backend/tests/integration/test_performance_batch4.py` | `14F0209F9EEF7DBA00E47D6183DF70ACC404EE5E4B8E2F71DA80EC950C8BDED5` |
| `backend/tests/integration/test_tr014_015_018_019_security_closure.py` | `79669B311BB093C09024C84018F9568E84F2AE583C8EB31455A3E44E584253C7` |
| `benchmarks/performance/batch4/bench_pb4.py` | `2174F16DC88A149D9D536640871990A671445944F65B6DC6E698F33BF48AD247` |
| `verify-artifacts/pb4-20261229/baseline_report.json` | `D7F972DA9A6364F29403CF5AAEC63B70BF68E458B2F4BBDEEB70F02110398134` |
| `verify-artifacts/pb4-20261229/optimized_report.json` | `95C764D97B18093BF1219759FDE7C03CF38683B218B1A52961D97F4B355EF9AF` |
| `verify-artifacts/pb4-20261229/docker_cleanup_listing.txt` | `E2264D21F69D8C07CC781F18172E8B87105162CBE6525595DC93DC995B470E48` |
| `verify-artifacts/pb4-20261229/backend-verify-final/fingerprint.txt` | `861F573778EB6048686575C67DC524170DE3E6A963FC2D7CFB49058C538C1BD1` |
| `verify-artifacts/pb4-20261229/backend-verify-final/migrations.log` | `679B332EE6633BCF191AE8181910E45343BA5F23864EDB48897C7D1C7E62D189` |
| `verify-artifacts/pb4-20261229/backend-verify-final/pytest_run.log` | `FFD3721C3CD962104AF806D68EFFBB3023178A7F42C2E0EF7BAC796CD897E1BE` |

---

## 5. Known Limitations & Next Step

- **Local benchmarks are not production-readiness proof:** free-tier cold starts, cross-region latency, multi-worker memory headroom, and real-provider qualification remain separate qualification gates.
- `folder_documents_50` (`70,617 B`) is not currently in `SelectiveGZipMiddleware`'s allowlist (`encoding: none`); adding it requires security review of reflection/header rules.
- Frontend adoption of `GET /v1/context/bootstrap` and keyset cursor pagination is left to a clean optional follow-up (zero frontend edits in this backend-focused batch).
- Physical `claim_embeddings` extraction remains deferred (TOAST already isolates `91.4%` of `claims` size and `defer(Claim.embedding)` skips it on hot paths).
- Product qualification backlog unchanged: raw DOCX preview MIME/disposition headers in `backend/app/api/v1/documents.py:1675-1681`.
- **Next step:** Independent Codex acceptance review of PB4. No staging, commits, pushes, or deployment performed.

---

## 6. PB4 Final Targeted Corrections (2026-12-29)

Addressed both blocking findings from [PERFORMANCE_BATCH_4_INDEPENDENT_ACCEPTANCE.md](PERFORMANCE_BATCH_4_INDEPENDENT_ACCEPTANCE.md) (`HOLD`). This section **supersedes** the prior unsupported single-run `"Single-run host jitter"` remark in Section 3.

### 6.1 FIX 1 — Workspace bootstrap authorization & scope (`GET /v1/context/bootstrap`)

- **Pre-fix reproduction retained:** [repro_hitl_bypass.py](file:///b:/Trulin/verify-artifacts/pb4-corr-20261229/repro_hitl_bypass.py) → [pre_fix_repro.log](file:///b:/Trulin/verify-artifacts/pb4-corr-20261229/pre_fix_repro.log) confirmed `reproduced=true` (`viewer_hitl_summary_status=403`, `viewer_bootstrap_status=200`, `viewer_bootstrap_exposed_pending_hitl_count=true`, `viewer_bootstrap_pending_hitl_count_value=1`, `leaked_cross_workspace_lower_pending_row=true`).
- **Root cause & exact source correction ([context.py](file:///b:/Trulin/backend/app/api/v1/context.py)):**
  - Note on authoritative source: in `backend/app/core/permissions.py:92-97`, `auditor` **does** hold `Permission.DECISIONS_AUDIT`; `viewer` and `developer` do not.
  - Added `user: User = Depends(active_member)` alongside `scope: tuple = Depends(folder_scope)`, keeping `Cache-Control: private, no-store`.
  - **HITL queue count (`pending_hitl_count`):** gated on `has_permission(user.role, Permission.DECISIONS_AUDIT)` (omitted — never fabricated as `0` — when unauthorized). When authorized, directly reuses `app.api.v1.hitl._tickets(db, scope)` filtered by `HitlEscalation.status == "PENDING"`, eliminating both the org-wide scope bypass and the lowercase `"pending"` vs uppercase `"PENDING"` mismatch.
  - **Additional bootstrap aggregate audit catch:** `sources_count` now reuses authoritative `workspace_sources(db, scope)` (`resource_access.py:133-152`), excluding inactive/deleted and cross-workspace spanning connectors.
  - Gated `claims_lifecycle` on `Permission.CLAIMS_READ` and `pending_conflicts_count` on `Permission.CONFLICTS_READ`, returning explicit `available_sections`.
- **Persisted PostgreSQL regressions ([test_performance_batch4.py](file:///b:/Trulin/backend/tests/integration/test_performance_batch4.py)):**
  - Added `test_pb4_bootstrap_hitl_and_workspace_authorization_isolation` (2 orgs, `ws_a1`, restricted `ws_a2` with `member_ids`, `ws_empty`, spanning source, uppercase `PENDING` / `APPROVED` / lowercase `pending` / unbound decision / cross-org `org_b`). Verified `viewer`/`developer` omission, `auditor` exact parity with `/v1/hitl/summary` (`1 == 1`), restricted `ws_a2` `404`, `ws_empty` zeroes, cross-org `403`, missing/invalid/expired tokens `401`.
  - Updated `test_pb4_slim_lists_keyset_pagination_bootstrap_and_ready` fixture to give `other_did` in `ws2` its own `s2` source so `s1` is not treated as a cross-workspace spanning source (which `workspace_sources()` correctly excludes).

### 6.2 FIX 2 — Alternating paired `c=8` benchmark (`baseline` `cdf489f` vs current PB4)

Harness: [bench_pb4_c8_paired.py](file:///b:/Trulin/benchmarks/performance/batch4/bench_pb4_c8_paired.py) and [analyze_pb4_c8_paired.py](file:///b:/Trulin/benchmarks/performance/batch4/analyze_pb4_c8_paired.py). Shared seeded disposable PostgreSQL 16 (`trulin_pb4_c8`, head `j7e3f4a5b6c8`, 500 multi-version docs × 3 × 8 KB `content_uri`, 200 claims, 1 `PENDING` HITL escalation), `APP_ENV=staging`, `AsyncAdaptedQueuePool(pool_size=10, max_overflow=20)`, `2 CPU / 2 GB RAM` container limits, `Accept-Encoding: gzip`, warm-up `8` reqs + `64` measured reqs per trial (`768` total measured requests; `0` errors, `0` timeouts, `peak_pool_checked_out=7` on every trial). Alternating order: odd pairs `baseline → optimized`; even pairs `optimized → baseline`.

Pre-defined material-regression threshold: `rps` pair-cluster bootstrap 95% CI upper bound `< -10%` of baseline median (`-2.796 rps`) **OR** `p50_ms` pair-cluster bootstrap 95% CI lower bound `> +15%` of baseline median (`+42.388 ms`).

| Pair (Order) | Base RPS | Opt RPS | Δ RPS | Base `p50` ms | Opt `p50` ms | Δ `p50` ms | Base `db_p50` ms | Opt `db_p50` ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 (`B→O`) | 18.11 | 23.58 | +5.47 | 388.142 | 333.263 | −54.879 | 255.775 | 194.125 |
| 2 (`O→B`) | 16.58 | 21.06 | +4.48 | 458.004 | 335.498 | −122.506 | 253.760 | 204.170 |
| 3 (`B→O`) | 16.19 | 60.69 | +44.50 | 472.764 | 117.581 | −355.183 | 281.550 | 74.585 |
| 4 (`O→B`) | 39.53 | 54.14 | +14.61 | 169.518 | 127.536 | −41.982 | 111.705 | 81.455 |
| 5 (`B→O`) | 37.81 | 58.68 | +20.87 | 177.029 | 113.889 | −63.140 | 120.215 | 72.860 |
| 6 (`O→B`) | 39.82 | 55.71 | +15.89 | 173.702 | 127.730 | −45.972 | 119.320 | 79.185 |

- **Median of trial metrics & pair-cluster bootstrap (10,000 resamples, seed `20261229`; pooled descriptive stats kept separate in [paired_c8_summary.json](file:///b:/Trulin/verify-artifacts/pb4-corr-20261229/paired_c8_summary.json)):**
  - `rps`: `27.960 → 54.925` (**`+96.44%`**), cluster-bootstrap mean delta 95% CI **`[+8.400, +29.123]`**, `t95` CI `[+2.317, +32.956]` → **`rps_material_regression_detected: false`**
  - `p50_ms`: `282.586 → 127.633 ms` (**`−54.83%`**), cluster-bootstrap mean delta 95% CI **`[−214.169, −49.653]`**, `t95` CI `[−241.733, +13.846]` → **`p50_material_regression_detected: false`** *(the wider `t95` interval reflects variance from the run-order regime shift in pair 3)*
  - `p95_ms`: `472.051 → 249.802 ms` (`−47.08%`), cluster-bootstrap mean delta 95% CI `[−260.833, −68.153]`
  - `p99_ms`: `486.851 → 253.525 ms` (`−47.93%`), cluster-bootstrap mean delta 95% CI `[−267.704, −73.858]`
  - `db_p50_ms`: `186.988 → 80.320 ms` (`−57.05%`), cluster-bootstrap mean delta 95% CI `[−127.533, −39.619]`
  - `rss_after_mb`: `160.520 → 131.365 MB` (`−18.16%`, `−29.155 MB`), cluster-bootstrap mean delta 95% CI `[−30.437, −19.677]`
  - Wire bytes: `1,710,301 B` (`none`) → `70,351 B` raw / `3,401 B` `gzip` (**`−99.8%`**)
- **Observed run-order shift & caveat:** Run orders 1–5 operated at lower absolute throughput before orders 6–12 shifted ~2× faster (cause not isolated in this local host environment). Even within every single pair (including pairs 1–2 and steady-state pairs 4–6), optimized outperformed baseline on all measured metrics with `0` errors. With `n=6` independent pairs, confidence intervals spanning zero (as in `p50_ms` `t95`) do not prove equivalence.
- **Refreshed `GET /v1/context/bootstrap` (across 6 optimized trials):** `p50` median **`55.513 ms`** (range `46.544–98.340 ms`), `admin_pending_hitl_count=1 == hitl_summary_pending_count=1`, `viewer_has_pending_hitl_count=false`.

### 6.3 Corrective Verification, Cleanup & SHA-256 Manifest

- **Canonical backend verification (`scripts/verify_backend.ps1`, `trulin-verify-pb4corr-20261229`, `trulin_test_fresh_2612291230`):**
  - `MIGRATIONS_EXIT=0` (`No new upgrade operations detected.`, head `j7e3f4a5b6c8`)
  - `COLLECT_EXIT=0` (`1,684` nodes, `TEST_INVENTORY_SHA256=46B66803657E888E5156A7AC91A8AFA1AC681B25BF0E9C326A8C2922E2FC0BB1`)
  - **`PYTEST_EXIT=0` — `1,674 passed, 0 failed, 0 errors, 10 skipped, 6 warnings, 5 subtests passed in 186.66s (0:03:06)`**
  - `VERIFY_BACKEND_EXIT=0`
  - Source fingerprints ([fingerprint.txt](file:///b:/Trulin/verify-artifacts/pb4-corr-20261229/backend-verify/fingerprint.txt)):
    - `GIT_STATUS_SHA256=6FA648F67FEB8CC27EB112144D11C9766154C9E54CB9F5FF02B999CD3FF1823F`
    - `EXEC_SOURCE_SHA256=0F7CB3684180B89C4B5CA2852C706DA0A3F887D75C5443141FC3859FAE2F15C1` (`files=420`)
    - `TEST_FIXTURE_SHA256=D74C1B20CDEA73E054A92AAD292D09624520A8BF3E390CB96BE750ADEFD7C4D3` (`files=979`)
    - `TEST_DOCS_SHA256=AC76249458605F863343807DCDC49CFEFC7FAE06DDACE8DDA3770196AF3D9FAD` (`files=69`, pre-doc-update)
    - `DEPENDENCY_SHA256=BB5F1D1CCABB49A6F055C9E22A15D8353F78BB5105E144F00258468F598B1555` (`files=13`)
    - `SOURCE_CONTENT_SHA256=9109EC35E35E8742FF0F0C3AE08DF5433F2B089A6F171A0D594B4E803F98B00B` (`files=1481`, pre-doc-update)
- **Hygiene & cleanup:** [docker_cleanup_listing.txt](file:///b:/Trulin/verify-artifacts/pb4-corr-20261229/docker_cleanup_listing.txt) (`CONTAINERS_MATCH=0`, `NETWORKS_MATCH=0`, `VOLUMES_MATCH=0`, `IMAGES_MATCH=0`, `MATCH_COUNT=0`, `EXIT=0`); `HEAD=cdf489fe804589c6dfa96be41affa581bf12a721`; `STAGED=0`; `FRONTEND_DIFF=0`; `TOKEN_FILES_COUNT=0`; `git diff --check` exit `0`; protected frontend hashes unchanged (`CandidateApprovalsStudio.jsx=C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`, `PatternApprovalBoard.jsx=15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`); all 3 untracked PB3 v1 scripts preserved untouched.
- **Reused unchanged frontend evidence:** Zero frontend changes; accepted PB3 `54/54` tests and `1,911`-module production build remain valid.
- **Product qualification backlog (unchanged):** Raw DOCX preview MIME/disposition headers in `backend/app/api/v1/documents.py:1675-1681`.

| Corrective File / Artifact | SHA-256 |
| --- | --- |
| `backend/app/api/v1/context.py` | `BFDCD55C8F488B3DEE719DBDF8B6FCC7507DCA066C9A071D3E3FB3160A83ED89` |
| `backend/tests/integration/test_performance_batch4.py` | `BAC7C74E690C17FE66B84CD6413C7124F249084937988FE64CE156534E4F760B` |
| `benchmarks/performance/batch4/bench_pb4_c8_paired.py` | `B81789554DD7049C3450016EA2AEB5D9485481822696A519CB13FEB3E2046D79` |
| `benchmarks/performance/batch4/analyze_pb4_c8_paired.py` | `091612FE978187DB6AA7DFFBB0B229946A3345B1BD204AB2CCDD3717DA201F68` |
| `verify-artifacts/pb4-corr-20261229/repro_hitl_bypass.py` | `7AF3622472ED569778141001E82DEC922D7BDB88AFA0CA57A8BBC1FB731757E6` |
| `verify-artifacts/pb4-corr-20261229/pre_fix_repro.log` | `5D6468B1142606784538E578330CC946942D9D25CACBA68170F7B1D5998603D1` |
| `verify-artifacts/pb4-corr-20261229/raw_c8_samples.jsonl` | `BBD883E5B152B7E035346126C615DC66D30FD1963FCA19E4F5D4A14EF2B18B84` |
| `verify-artifacts/pb4-corr-20261229/trial_summaries.jsonl` | `2F84837AF2EC2B181B460580B48B68121C24B4A8F7CA2860EB670BBD12129ED0` |
| `verify-artifacts/pb4-corr-20261229/paired_c8_summary.json` | `590535C302C260D7AF241C43C99EAA5ACF6C0B4DA9C2EFD8B5865F2CAC6262C3` |
| `verify-artifacts/pb4-corr-20261229/docker_cleanup_listing.txt` | `C1F94493E2C5DB3EDD57FF68605F58B5CA15DD16395B5026C89FEEBFBBF1CF85` |
| `verify-artifacts/pb4-corr-20261229/backend-verify/fingerprint.txt` | `762BA60B56A4A073DDC1BC48C703F201A4A1C952B0227FE471B33EF733374CA2` |
| `verify-artifacts/pb4-corr-20261229/backend-verify/migrations.log` | `9326BFCE82B1C45F91D096387BF1E60525C8D57AC5071C7ECA84FDB80846E88D` |
| `verify-artifacts/pb4-corr-20261229/backend-verify/pytest_run.log` | `EEE4F730466EF4E596EE2640AA493675D9BD1F8AA13A0FDEFF9C3CB5A238CB7D` |

- **Next step:** Targeted independent Codex acceptance re-review of PB4. No staging, commits, pushes, or deployment performed.
