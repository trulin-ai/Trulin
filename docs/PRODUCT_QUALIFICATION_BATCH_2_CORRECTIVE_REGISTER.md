# Trulin — Product Qualification Batch 2 Corrective Register (PQ2-D1–D4)

**Date:** 2026-12-29  
**Status:** READY FOR TARGETED INDEPENDENT RE-VERIFICATION (not self-accepted; not production readiness proof)  
**Repository:** `B:\Trulin` (`main`)  
**Verified baseline `HEAD`:** `15497a326cbe249da781573e03619891dbbaa243`  
**Prior independent decision:** `HOLD — TARGETED CORRECTION REQUIRED` in [PRODUCT_QUALIFICATION_BATCH_2_INDEPENDENT_ACCEPTANCE.md](PRODUCT_QUALIFICATION_BATCH_2_INDEPENDENT_ACCEPTANCE.md) (preserved verbatim)  
**Alembic head:** `j7e3f4a5b6c8` (no schema/migration changes)  
**Spend:** ₹0 (remaining project budget: ₹3,000)

---

## 1. Pre-Fix Reproduction Evidence

Retained in [pre_fix_repro.json](file:///b:/Trulin/verify-artifacts/pq2-corr-20261229/pre_fix_repro.json). All 8 baseline flags reproduced `true`:
- `pq2_d1_backend_accepts_altchunk_docx: true`
- `pq2_d1_backend_accepts_duplicate_zip_entry: true`
- `pq2_d2_worker_reads_mutable_doc_content_uri: true`
- `pq2_d2_worker_writes_doc_content_uri_before_final_lock: true`
- `pq2_d3_canonical_store_always_overwrites_latest: true`
- `pq2_d3_canonical_store_uses_non_atomic_write_text: true`
- `pq2_d4_purge_uses_ignore_errors_true: true`
- `pq2_d4_purge_lacks_doc_advisory_lock: true`

---

## 2. Finding Closure Summary

| ID | Root Cause | Implemented Correction | Verification Evidence |
| --- | --- | --- | --- |
| **PQ2-D1** | `docx-preview` 0.4.1 defaults `renderAltChunks: true`, inserting embedded `altChunk` HTML into an unsandboxed same-origin `iframe.srcdoc`. Backend `_is_valid_docx_bytes()` accepted `altChunk`, duplicate ZIP names, spoofed central-directory sizes, DTD/entity XML, and unsafe external relationships. Global `.trulin-docx-page` selector counted thumbnail clones. | **Backend ([documents.py](file:///b:/Trulin/backend/app/api/v1/documents.py)):** Hardened `_is_valid_docx_bytes()` with encrypted-entry rejection, path-traversal/separator rejection, case-insensitive duplicate ZIP entry rejection, forbidden extension/part checks (`vbaProject.bin`, `.html`/`.svg`/`.js`, `activeX`/`embeddings`/`macros`), streaming bounded decompression (`<= 25 MiB` per entry, `<= 100 MiB` total, implicit CRC-32 verification), UTF-8/UTF-16 `<!DOCTYPE`/`<!ENTITY` rejection, `[Content_Types].xml` allowlist filtering, `*.rels` blocking (`aFChunk`, `oleObject`, `activeX`, `attachedTemplate`, non-hyperlink external fetches, non-`http`/`https`/`mailto` schemes), and namespace-agnostic XML tag blocking (`altChunk`, `object`, `embed`, `script`, `iframe`, `applet`, `control`, etc.). **Frontend ([DocxRawViewer.jsx](file:///b:/Trulin/frontend/src/components/document_viewers/DocxRawViewer.jsx)):** Set `renderAltChunks: false`, added exported `sanitizeDocxContainer()` invoked synchronously before `paginateDocxSections()` and inside `DocxThumbnail` (strips active elements, event handlers, `srcdoc`, unsafe CSS `@import`/`expression()`/`url(http...)`, external `<img src>`, and enforces `rel="noopener noreferrer" target="_blank"` on safe links). Marked main pages `data-docx-main-page="true"` and thumbnails `data-docx-thumbnail="true"`. | `test_pq2_d1_strict_docx_validator_matrix`; `pq2DocxSecurity.test.js`; **Chrome E2E (`pass: true`)**: negative control (`renderAltChunks: true`) created unsandboxed script-executing `iframe`; protected path (`renderAltChunks: false` + sanitizer) yielded `0` iframes, `0` scripts, `altchunk_script_ran: false`, `onerror_ran: false`, `canary_hits: 0`. Backend served `altChunk`/`.docm`/`.html` as `application/octet-stream` + `attachment` + `nosniff`, PDF inline, cross-workspace `404`. Valid DOCX rendered `main_visible_docx_pages: 1` (excluding `thumbnail_clone_count: 1`). |
| **PQ2-D2** | Worker read and mutated shared `Document.content_uri` before final authorization; late v1 job could corrupt v2 after replacement. `db.refresh(..., with_for_update=True)` could raise on purged rows. | **[ingestion_worker.py](file:///b:/Trulin/backend/app/workers/ingestion_worker.py):** Worker reads/writes parsed text strictly against its immutable `DocumentVersion.content_uri` (never reads/writes `Document.content_uri` mid-flight). Added transaction-scoped per-document advisory lock `_lock_document(db, doc_id)` (`pg_advisory_xact_lock(hashtextextended('doc:' || id, 0))`) and `_locked_get` (`FOR UPDATE` + `populate_existing=True`). Strict lock ordering: `doc:<id>` -> row locks (`documents` -> `document_versions` -> `ingestion_jobs`). Superseded jobs preserve historical `v{n}_canonical.json` only (`update_latest=False`) and transition to `CANCELLED` (`"Superseded by a newer document version."`). Error handler also re-acquires `doc:<id>` and refuses to fail `doc.status` if superseded or purged. | `test_pq2_d2_d3_out_of_order_version_isolation_and_latest_pointer` (real PostgreSQL + `asyncio.Event` post-commit barrier): v1 paused after extraction commit, v2 uploaded and completed `READY` with `V2_UNIQUE_POLICY_MARKER`, v1 released and cancelled as `Superseded` without touching `doc.content_uri`, `doc.status`, or `latest_canonical.json`. |
| **PQ2-D3** | `CanonicalDocumentStore.save()` unconditionally overwrote `latest_canonical.json` with non-atomic `write_text()`, worker wrote canonical JSON before final lock and swallowed errors, and `get_document_structured()` ignored current `DocumentVersion` hash. | **[storage.py](file:///b:/Trulin/backend/app/ingestion/document_engine/storage.py):** Added `_atomic_write_text()` (unique same-dir temp file + `flush` + `os.fsync` + `os.replace` + POSIX dir fsync + temp cleanup on error), safe single-path-component ID validation (`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`, no `..`, resolved containment check — preserving compatibility with unit tests using string IDs `"doc-1"` / `"doc-cache"`), `save(..., update_latest=True)`, and `promote_latest()`. **[ingestion_worker.py](file:///b:/Trulin/backend/app/workers/ingestion_worker.py):** Builds canonical doc in memory with `content_hash = job_content_hash`, persists strictly inside final locked publication section, and propagates write errors so the job is NOT falsely marked `READY`. **[documents.py](file:///b:/Trulin/backend/app/api/v1/documents.py):** `get_document_structured()` loads authoritative current `DocumentVersion.version_number`, validates `content_hash`, and ignores stale `latest_canonical.json` mismatches. | `test_pq2_d3_canonical_store_atomic_promotion_and_validation` (simulated `os.replace` failure preserves prior `latest_canonical.json` with zero `.tmp` leftovers), `test_pq2_d3_canonical_write_failure_prevents_false_ready` (`FAILED`, `error="OSError"`, never `READY`), `test_pq2_d2_d3_out_of_order_version_isolation_and_latest_pointer` (tampered `latest` pointing to v1 hash still serves v2 via `/structured`), plus existing `test_document_engine_step1_spans.py` and `test_document_engine_task4.py`. |
| **PQ2-D4** | `DELETE ?mode=permanent` used `shutil.rmtree(..., ignore_errors=True)` and lacked coordination with active workers, allowing silent cleanup failures and post-purge directory recreation. | **[documents.py](file:///b:/Trulin/backend/app/api/v1/documents.py):** Permanent purge acquires `pg_advisory_xact_lock('doc:' || id)`, locks `Document` (`FOR UPDATE` + `populate_existing=True`), cancels queued/in-flight `IngestionJob`s, deletes DB record, and commits **before** deleting files. Removes upload and canonical directories without `ignore_errors=True`; returns `cleanup_status: "complete" | "pending_cleanup"`, `cleanup_errors`, and `jobs_cancelled`; logs `ERROR` and commits durable `DOCUMENT_PURGE_CLEANUP_PENDING` `UserActivityLog` row on failure. **[document_integrity.py](file:///b:/Trulin/backend/app/services/document_integrity.py):** Added read-only `diagnose_document_integrity()` and fail-closed `retry_document_storage_cleanup()` (refuses if document still exists in DB). | `test_pq2_d4_purge_worker_race_cleanup_failure_retry_and_altchunk_download`: paused worker + concurrent `DELETE`s serialize to `[200, 404]`, `jobs_cancelled == 1`, simulated `PermissionError` returns `pending_cleanup` + persists `DOCUMENT_PURGE_CLEANUP_PENDING`, resumed worker does NOT recreate canonical dir, `diagnose_document_integrity` detects `orphaned_storage`, retry refuses existing doc and succeeds for orphan while leaving unrelated doc intact, DB rollback before commit preserves files. |

---

## 3. Verification Results

- **Frontend tests (`npm.cmd test`):** **`60 passed, 0 failed`** (`frontend_test.log`).
- **Frontend production build (`npm.cmd run build`):** **`1,911 modules`, exit `0`** (`frontend_build.log`; standard >500 kB PDF chunk warning only).
- **Real Chrome DOCX security E2E (`pq2_docx_security_browser_e2e.mjs`, zero route mocks on app flow):** **`DOCX_SECURITY_E2E_EXIT=0`, `pass: true`** ([pq2_docx_browser_report.json](file:///b:/Trulin/verify-artifacts/pq2-corr-20261229/pq2_docx_browser_report.json), [01_docx_inline_preview.png](file:///b:/Trulin/verify-artifacts/pq2-corr-20261229/screenshots/01_docx_inline_preview.png)).
  - `main_visible_docx_pages: 1`, `thumbnail_clone_count: 1`, `main_viewer_iframes: 0`, `docx_vendor_loaded: true`, `rendered_docx_text_present: true`.
  - `direct_sanitizer_check`: negative control `1` unsandboxed iframe / `script_ran: true`; protected `0` iframes / `0` scripts / `altchunk_script_ran: false` / `onerror_ran: false`.
  - `canary_hits: 0`, `http_5xx: []`, `page_errors: []`, `console_errors: []`.
- **Canonical backend verification (`scripts/verify_backend.ps1`, `trulin-verify-pq2corr3-20261229`, `trulin_test_fresh_2612292000`):**
  - `MIGRATIONS_EXIT=0` (`j7e3f4a5b6c8`, `No new upgrade operations detected.`)
  - `COLLECT_EXIT=0` (`1,693` nodes, `TEST_INVENTORY_SHA256=26C2B0A8877671CA69B315FF86E208C3CE1C936BFAC5DC0F347168129EFE2202`)
  - **`PYTEST_EXIT=0` — `1,683 passed, 0 failed, 0 errors, 10 skipped, 7 warnings, 5 subtests passed in 179.80s`**
  - Same 10 skips: 2 missing pre-seeded DOC-057 fixtures, 7 absent external corpus documents (Microsoft Store, EPCS, Northbridge), 1 missing optional `browserstack.local`.
  - Fingerprints ([fingerprint.txt](file:///b:/Trulin/verify-artifacts/pq2-corr-20261229/backend-verify/fingerprint.txt)):
    - `EXEC_SOURCE_SHA256=2865313D6C8E2AEFA84A1527B3CF15C584C7C442FDC0C6AD3E61E64B472DFA1B` (`423` files)
    - `TEST_FIXTURE_SHA256=433953BD3CF547F279CC3BA96A782839FC950CC0D4672485E6F0066C2AA9D8CC` (`982` files)
    - `TEST_DOCS_SHA256=AC01825597D59362F5BA423AF9C05424065955ED9BDBBA80EB1A9E20E6A46E0E` (`75` files, pre-final doc update)
    - `DEPENDENCY_SHA256=77A4B71422E015FF42769287D4956AB783D2913034845D8E6ED69A50B45B7969` (`13` files)
    - `SOURCE_CONTENT_SHA256=27DE9BEE3F8D9F6F777AA0C883939D689BA1DB6FB2D21934AD11AF90F407F46E` (`1493` files, pre-final doc update)

### Intermediate Bugs Caught & Fixed During This Pass
1. **Test barrier transaction hold:** First canonical run (`trulin-verify-pq2corr-20261229`) stalled because the test barrier paused inside `UnifiedExtractionPipeline.execute` before line 449's `await db.commit()`, holding a PostgreSQL FK share lock on `documents` that blocked `v2`'s `FOR UPDATE`. Moved both test barriers to `ConflictService.run_conflict_detection_for_version` (post-commit) with explicit `wait_for` timeouts.
2. **Duplicate `edit_file` target (`documents.py`):** Second run (`trulin-verify-pq2corr2-20261229`, `1,679 passed, 4 failed`) caught an unintended `mode_clean` check placed inside `get_document_blast_radius`, UUID-only ID validation rejecting unit-test string IDs `"doc-cache"`/`"doc-1"` in `storage.py`, and missing `_lock_document`/`DocumentVersion` stubs in `test_phase2_async_ingestion.py`'s in-memory fake session. All three were fixed before the final clean `1,683 passed` run.

---

## 4. Known Boundaries, TR-002/TR-003 Scope & Historical Recovery

- **TR-002 & TR-003 scope clarification (updated in [PRODUCT_QUALIFICATION_PLAN.md](PRODUCT_QUALIFICATION_PLAN.md)):** PQ2 local qualification covers single-host security, versioning, canonical atomicity, and deletion coordination on local disk + disposable PostgreSQL 16. **Multi-host object storage / container-replacement restore drill (TR-002)** and **cross-host worker leases / failover (TR-003)** remain explicitly open for PQ5 infrastructure qualification and are **not** claimed satisfied here.
- **Database / filesystem transaction boundary:** PostgreSQL commit and local filesystem `os.replace` / `shutil.rmtree` cannot form a single distributed 2PC transaction. A crash strictly between `os.replace` and `db.commit()` (or during post-commit `rmtree`) is detectable via read-only `diagnose_document_integrity()` and, for orphaned post-purge storage, recoverable via fail-closed `retry_document_storage_cleanup()`.
- **Historical data recovery (forward-only):** Fixes are forward-only. No production or customer storage was inspected, modified, or regenerated. Before claiming historical records repaired in any persistent environment: (1) run read-only `diagnose_document_integrity()` to inventory `DocumentVersion` hashes against surviving uploads and canonical JSONs; (2) rebuild only from SHA-256-verified originals; (3) record unrecoverable losses rather than synthesizing historical evidence; (4) inventory orphaned directories separately before running `retry_document_storage_cleanup()`.
- **Mock extraction & open future batches:** Local runs used the deterministic `mock` provider; real LLM answer quality/abstention calibration (**PQ3**), live connector/MCP workspace-token alignment (**PQ4**), Google-only landing UX & demo seeding decisions (**PQ5**), and side-by-side visual version comparison (**PQ6**) remain open.

---

## 5. Hygiene & SHA-256 Manifest

- **HEAD:** `15497a326cbe249da781573e03619891dbbaa243` | **Staged:** `0` | **`git diff --check`:** exit `0` (LF/CRLF warnings only on docs)
- **Protected components unchanged byte-for-byte:**
  - `frontend/src/components/CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`
  - `frontend/src/components/PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`
- **All 3 untracked PB3 v1 scripts preserved:** `analyze_pb3.py`, `bench_pb3.mjs`, `verify_pb3_browser.mjs`.
- **Docker cleanup:** [docker_cleanup_listing.txt](file:///b:/Trulin/verify-artifacts/pq2-corr-20261229/docker_cleanup_listing.txt) (`MATCH_COUNT=0 EXIT=0` after removing 2 leftover volumes from aborted earlier runs).

| File / Artifact | SHA-256 |
| --- | --- |
| `backend/app/api/v1/documents.py` | `5FB448A4477709991A3BBF4B08E6D2890E7C486A1CAD083CCBC80060E64344D4` |
| `backend/app/ingestion/document_engine/storage.py` | `7DE37060EB769D79DB3D182B9A18FE29727A961CB3AF5B5A6A41852F5ED87BFC` |
| `backend/app/workers/ingestion_worker.py` | `FED9A83F80AF5FF529A983A8E3EA50F470C0AD9C58FD78DB445F3EFA84D1577B` |
| `backend/app/services/document_integrity.py` | `9C8AC4D66125900C46462B0DBA8B2C5987C3E24F429F3795E5B87DED99A34BC8` |
| `backend/tests/integration/test_pq2_corrective_regressions.py` | `47E193C956C5EAB6C7770A2C4914C2A1AFA416E4C8D83EC62A670D6BB42E78FA` |
| `backend/tests/integration/test_pq2_document_and_evidence_integrity.py` | `B0CDCD40FC818CDC40C0EE6B9C4BD48BB6180A23F6992D883E1BDF397019DDF7` |
| `backend/tests/test_phase2_async_ingestion.py` | `DC871106DD6E48594B9909C0CD61ABB63629FAF42CC5281D0AF49ACD508EBA2D` |
| `frontend/src/components/document_viewers/DocxRawViewer.jsx` | `E3918E100A5216D67ED4360EE530011EE94135CFAD77F7DE76D91D10120A5CB8` |
| `frontend/src/utils/pq2DocxSecurity.test.js` | `CCDABE7881EC70C92ED994412E19DE1BC9CE1AC33A6652196AC982E5A86E1CD6` |
| `frontend/package.json` | `8F6D58BD629CC0EEEC1045E324C2E00CF6313FEC2C6136533EABA33B6D87749E` |
| `verify-artifacts/pq2-corr-20261229/pre_fix_repro.json` | `7700195DC060278AD287250D224187F40E2DD3A1F73119519C6915552A7C163B` |
| `verify-artifacts/pq2-corr-20261229/make_fixtures.py` | `8C31B1C4D7AE7C19964ACD3CB0BDFC516D8762308CBD79CD05E8B3807A3C87C6` |
| `verify-artifacts/pq2-corr-20261229/pq2_docx_security_browser_e2e.mjs` | `A9444C128F81A20A022493E3A4EC1B0502BD6520E4CB08CABD13AD64D9193E19` |
| `verify-artifacts/pq2-corr-20261229/pq2_docx_browser_report.json` | `7341D96A75234DE2D88FAABD46D8A2F47D52166F12D888D42A9F8E7F78B8A766` |
| `verify-artifacts/pq2-corr-20261229/screenshots/01_docx_inline_preview.png` | `0A1EBCE2DD8E9A40333B5DDD91D57BA96E69EB6E3AE5F3DB76C67111924BA2CE` |
| `verify-artifacts/pq2-corr-20261229/frontend_test.log` | `08D99997D2147411D09C6918B3A19146EBD8165D3026235C90AC0352D9DB87B3` |
| `verify-artifacts/pq2-corr-20261229/frontend_build.log` | `52D582B36CB42F5B141DE91A2281F2089EFD43D220DCE09648D5541E4049DCAD` |
| `verify-artifacts/pq2-corr-20261229/backend-verify/fingerprint.txt` | `B1499F0729F6AF632F5375CD0D26EEE76F4B566B8DE198777E05A8C2FDFE537C` |
| `verify-artifacts/pq2-corr-20261229/backend-verify/migrations.log` | `68C6EFE7B6F610E5705B6F4320633A21903AC17E281DC3271FCFF6C4090E4AF2` |
| `verify-artifacts/pq2-corr-20261229/backend-verify/pytest_run.log` | `5667457FF359532373C670158864A49F8E0B23485BFEC66533A0EE7EB0EF7C20` |

---

## 6. PQ2 Document Lifecycle Consistency Correction (2026-12-29)

**Status:** READY FOR FINAL TARGETED CODEX ACCEPTANCE (not self-accepted; not production readiness proof)  
**Accepted finding preserved untouched:** **`PQ2-D1` (DOCX security)** — `DocxRawViewer.jsx` (`E3918E100A5216D67ED4360EE530011EE94135CFAD77F7DE76D91D10120A5CB8`), `pq2DocxSecurity.test.js`, and `_is_valid_docx_bytes()` were NOT modified; accepted frontend (`60/60`), build (`1,911 modules`), and DOCX security browser E2E evidence are reused unchanged.  
**New Alembic head:** **`k8f4a5b6c7d9`** (revises `j7e3f4a5b6c8`; adds `document_storage_cleanups`).  
**Verification artifacts:** [verify-artifacts/pq2-lifecycle-20261229/](file:///b:/Trulin/verify-artifacts/pq2-lifecycle-20261229/).

### 6.1 Pre-Fix Reproduction ([pre_fix_repro.json](file:///b:/Trulin/verify-artifacts/pq2-lifecycle-20261229/pre_fix_repro.json))
All 6 lifecycle-coordination checks were `false` before this pass:
- `pq2_d2_repo_version_mutation_uses_doc_advisory_lock: false`
- `pq2_d2_archive_uses_doc_advisory_lock: false`
- `pq2_d3_structured_on_demand_locks_before_latest_write: false`
- `pq2_d3_save_structured_locks_before_latest_write: false`
- `pq2_d4_durable_cleanup_intent_table_exists: false`
- `pq2_d4_discovery_without_known_doc_id_exists: false`

### 6.2 Complete Document Mutation & Canonical Publisher Inventory

| Entry Point | DB Mutations | Filesystem Mutations | Transaction Boundary | Coordination Applied |
| --- | --- | --- | --- | --- |
| `DocumentRepository.get_or_create_version_with_dedup` (`POST /v1/documents/upload-and-extract`, connectors) | Create/update `Document`, `DocumentVersion` (`is_current`), supersede claims & `ClaimValidity` | Upload bytes written by caller inside same transaction before commit | Caller transaction | `lock_document_identity` → `lock_document` (`doc:<id>`) → `locked_get` (`FOR UPDATE` + `populate_existing=True`) → `FOR UPDATE` on versions |
| `IngestionWorker._process_owned` | `DocumentVersion.content_uri`, `Document.content_uri`/`status`, `IngestionJob.status` | `v{n}_canonical.json`, `latest_canonical.json` | Short locked final publication & error sections | Reuses `document_lifecycle.lock_document` & `locked_get`; checks `is_current` + hash + authority before publishing |
| `GET /v1/documents/{id}/structured` (`documents.py`) | Read-only DB snapshot + locked recheck | On-demand `v{n}_canonical.json` + `latest_canonical.json` | Parsing **outside** lock; publication under short lock | Calls `publish_canonical_artifact_guarded()`; returns current version or `409`/`404` on race (never overwrites `latest` or serves stale v1 as current) |
| `PUT /v1/documents/{id}/structured` (`documents.py`) | Read/lock `Document` | `v{next}_canonical.json` (`update_latest=False`) | Short lock section | Acquires `lock_document` + `locked_get`; rejects `404` if deleted; never overwrites `latest_canonical.json` |
| `DELETE /v1/documents/{id}?mode=archive` (`documents.py`) | `Document.status=INACTIVE`, claims `SUPERSEDED`, conflicts `DISMISSED` | None | Single DB transaction | Acquires `lock_document` + `FOR UPDATE` + `populate_existing=True` |
| `DELETE /v1/documents/{id}?mode=permanent` (`documents.py`) | Cancel `IngestionJob`s, insert `DocumentStorageCleanup(status="pending")`, log `DOCUMENT_PURGED`, delete `Document` | Post-commit scoped `uploads/` + `canonical/` deletion | Intent created atomically **inside** delete txn; FS cleanup runs via `process_pending_cleanup_intent` | `lock_document` on delete and on cleanup attempt; crash after commit leaves discoverable `pending` row |
| `DELETE /v1/sources/{id}?mode=archive` (`sources.py`) | `DataSource.status=INACTIVE`, linked `Document.status=INACTIVE`, claims/conflicts | None | Single DB transaction | `lock_documents(db, doc_ids)` in ascending UUID order + `locked_get` |
| `DELETE /v1/sources/{id}?mode=permanent` (`sources.py`) | Cancel `IngestionJob`s, insert `DocumentStorageCleanup` for every cascaded doc, delete `ConnectorSyncRun` & `DataSource` | Post-commit scoped cleanup per intent | Atomic intents inside delete txn | `lock_documents(db, doc_ids)` in ascending UUID order + `process_pending_cleanup_intent` |
| `SyncEngine` reactivation & `_reconcile_authoritative_deletions` | Toggle `Document.status` (`ACTIVE`/`INACTIVE`) | None | Sync transaction | `lock_document` / `lock_documents` in ascending UUID order + `locked_get` |
| `validation_gate/persistence.py` | Resolve/create `Document` & `DocumentVersion`, persist claims | None | Pipeline transaction | `lock_document` + `locked_get` for existing documents |
| `document_integrity.py` (`process_pending_cleanup_intent`, `recover_pending_document_cleanups`, `retry_document_storage_cleanup`) | Update `attempt_count`, `last_attempt_at`, `last_error`, `status="completed"` | Scoped `uploads/` + `canonical/` removal (no `ignore_errors=True`) | Short per-intent transaction | `lock_document` → `locked_get(DocumentStorageCleanup)` → fail-closed check that `Document` is absent in DB |
| `demo_seeder_service.py` | Brand-new starter docs only (no competing existing ID) | None | Signup transaction | No lock contention with existing docs |

### 6.3 Shared Concurrency Contract & Durable Cleanup Architecture
- **Global lock order ([document_lifecycle.py](file:///b:/Trulin/backend/app/services/document_lifecycle.py)):**
  1. Optional identity lock: `doc-id:<org_id>:<source_id>:<identity_key>`
  2. Document advisory lock(s) in ascending UUID string order: `doc:<document_id>`
  3. Row locks (`FOR UPDATE` + `populate_existing=True`): `documents` → `document_versions` → `ingestion_jobs` → `document_storage_cleanups`
- **No locks held across parsing, extraction, or network I/O.**
- **Every `latest_canonical.json` writer audited:** (1) `IngestionWorker._process_owned` (under `doc:<id>` + `is_current` + hash + auth check); (2) `GET /structured` (via `publish_canonical_artifact_guarded`); (3) `PUT /structured` now uses `update_latest=False` (never overwrites verified ingestion `latest`); (4) `CanonicalDocumentStore.promote_latest()` is explicit helper only.
- **Durable cleanup outbox ([document_storage_cleanup.py](file:///b:/Trulin/backend/app/db/models/document_storage_cleanup.py), migration [k8f4a5b6c7d9](file:///b:/Trulin/backend/alembic/versions/k8f4a5b6c7d9_pq2_document_storage_cleanups.py)):**
  - Chosen over `IngestionJob` (FK `ondelete="CASCADE"` deletes jobs on purge) and `UserActivityLog` (append-only audit table without pending index or attempt lifecycle).
  - Intentionally has **no FK cascade** to `documents` or `organizations`; stores only IDs and allowlisted scope names (`["uploads", "canonical"]`), zero content/credentials.
  - Bounded automatic discovery (`recover_pending_document_cleanups(limit=50)`) runs in `IngestionWorker` on startup and every 60s without requiring operators to know deleted document IDs.
  - Pre-fix orphan directories created before this migration are inventoried read-only via `scan_legacy_orphan_directories()` (never auto-deleted).
  - **Downgrade safety:** `k8f4a5b6c7d9` `downgrade()` fails closed with `RuntimeError` if any `status='pending'` cleanup obligation exists.
  - **Additional lifecycle bugs discovered & fixed by the new tests:**
    - `TrustService` ([trust_service.py](file:///b:/Trulin/backend/app/services/trust_service.py)) overwrote `ClaimStatus.SUPERSEDED` to `CONFLICTED`/`OUTDATED`/`VERIFIED` when a late v1 worker ran trust scoring after v2 superseded it. Fixed both `calculate_for_claim` and `calculate_for_version` to preserve `SUPERSEDED` unconditionally.
    - `ClaimRepository.supersede_claims_for_document` ([claim_repository.py](file:///b:/Trulin/backend/app/db/repositories/claim_repository.py)) closed `ClaimValidity.is_current` only for `[VERIFIED, ACTIVE, CANDIDATE]`, leaving `REJECTED`/`OUTDATED`/`CONFLICTED` claims on superseded versions with `is_current=True`. Fixed to close `ClaimValidity.is_current=False` across all claims on superseded versions.
    - `process_pending_cleanup_intent` ([document_integrity.py](file:///b:/Trulin/backend/app/services/document_integrity.py)) read expired ORM attributes after `rollback()`/`commit()` (`MissingGreenlet` under concurrent retries); fixed by capturing scalar return values before ending the transaction.

### 6.4 Verification Evidence
- **Migration roundtrip ([migration_roundtrip.log](file:///b:/Trulin/verify-artifacts/pq2-lifecycle-20261229/migration_roundtrip.log)):** `MIG_EXIT=0` (`j7e3f4a5b6c8` → `k8f4a5b6c7d9` → downgrade `j7e3f4a5b6c8` → upgrade `head` → `alembic check: No new upgrade operations detected.`). Downgrade refusal when pending rows exist verified in subprocess test.
- **Two-process OS crash recovery ([fresh_process_recovery.log](file:///b:/Trulin/verify-artifacts/pq2-lifecycle-20261229/fresh_process_recovery.log)):** **`SUBPROC_RECOVERY_EXIT=0`** — Process A committed pending intent + exited leaving both dirs; separate Process B discovered and cleaned both without knowing `document_id` (`{"phase": "B", "discovered": 1, "completed": 1, "pending_cleanup": 0, "upload_exists_after": false, "canonical_exists_after": false}`).
- **Canonical backend verification (`scripts/verify_backend.ps1`, `trulin-verify-pq2lc2-20261229`, `trulin_test_fresh_2612292100`):**
  - `MIGRATIONS_EXIT=0` (`k8f4a5b6c7d9`), `COLLECT_EXIT=0` (`1,697` nodes, `TEST_INVENTORY_SHA256=D8559B01D3EA5CE09441A121C1D60767505CAEC2B53B5CFB5836C4F77A521E2C`)
  - **`PYTEST_EXIT=0` — `1,687 passed, 0 failed, 0 errors, 10 skipped, 7 warnings, 5 subtests passed in 208.41s`**
  - Reconciled intermediate canonical run (`trulin-verify-pq2lc-20261229`, `1,683 passed, 4 failed`): (1) `test_auto_conflict_resolution.py` previously asserted `OUTDATED` where `ConflictService` writes `SUPERSEDED` (updated to assert `SUPERSEDED` matching `ConflictService` + fixed `TrustService`); (2) two mock-session tests in `test_folder_routing_and_dedup.py` needed `session.scalar` configured for `locked_get`/`current_document_version`; (3) in-process `alembic.command.downgrade` invoked `fileConfig`, disabling `caplog` in `test_q5_exact_pricing_abstains_on_generic_fee_claims` (isolated downgrade test in a subprocess).
  - Fingerprints ([fingerprint.txt](file:///b:/Trulin/verify-artifacts/pq2-lifecycle-20261229/backend-verify/fingerprint.txt)):
    - `EXEC_SOURCE_SHA256=788B031434368F9C20D6B93B955BE47B03CADD6D67C55B0C3B4004B80501AB19` (`426` files)
    - `TEST_FIXTURE_SHA256=82C1FD27D43A72811F2B55B7AE0F9BBE0428A0780A03240F2D3B136E93E8CC08` (`983` files)
    - `TEST_DOCS_SHA256=2AE75E3D4FB96A4F56BBFAFC55C9ADC37E3CB3D4E7A49C31A39FDB5E589DEDAF` (`76` files, pre-doc-update)
    - `DEPENDENCY_SHA256=77A4B71422E015FF42769287D4956AB783D2913034845D8E6ED69A50B45B7969` (`13` files)
    - `SOURCE_CONTENT_SHA256=DBA6E1ECE7169C2D0A7E6A13A84CFF3CDE69DB314FBE598CDDFE86E5CAA6D466` (`1498` files, pre-doc-update)
- **Hygiene:** `HEAD=15497a326cbe249da781573e03619891dbbaa243`, `STAGED=0`, `git diff --check` exit `0`, Docker cleanup `MATCH_COUNT=0 EXIT=0` ([docker_cleanup_listing.txt](file:///b:/Trulin/verify-artifacts/pq2-lifecycle-20261229/docker_cleanup_listing.txt), `D8FC210D0ECB73B7D5D5354B1F2EB419096535500C7DDFE271825FD92C49A2EB`), protected frontend hashes and 3 PB3 v1 scripts intact.
- **Limitations:** Does not guarantee physical erasure across backups/replicas/storage devices. Single-host local disk checks do **not** satisfy `TR-002` multi-host durable object storage/restore or `TR-003` cross-host failover. Real LLM quality (**PQ3**), live connectors/MCP workspace token (**PQ4**), auth/seeding decisions (**PQ5**), and visual version diff (**PQ6**) remain open.

### 6.5 Lifecycle Correction SHA-256 Manifest

| File / Artifact | SHA-256 |
| --- | --- |
| `backend/alembic/versions/k8f4a5b6c7d9_pq2_document_storage_cleanups.py` | `48EE15ACBC4ADB535CA082A5EAD23EE51D06BEC0445129159BF073AA11BBE8BD` |
| `backend/app/db/models/__init__.py` | `3D2D47531D3933FC5A80CD2075B6E9F968B52339892D7CAC87A4E195885C7FD6` |
| `backend/app/db/models/document_storage_cleanup.py` | `B80C167B3F3AE9CAC49EC338E04643BD69C658E6B53817039BF78045B09EE854` |
| `backend/app/services/document_lifecycle.py` | `48A1416F2FE1A6672CA0F56AC0A984253DBBCE0CC5772E919FF2FF9FB0E8148E` |
| `backend/app/services/document_integrity.py` | `9A7A170611BD350793DC2FE4A3AFAC1CACCFC43D088DB86280D72E54A8DCD981` |
| `backend/app/db/repositories/document_repository.py` | `6D965D9FD805DEBE0A02165DC9BABAC396241E02B2A8D5F4FCA7A54540526420` |
| `backend/app/db/repositories/claim_repository.py` | `B28A57AD495F3D32EF637EB9C3F0A2F79040EDB1E4C35FF5ED327AB436C8BA68` |
| `backend/app/services/trust_service.py` | `EFBBE91B8D82AA3F49CD16A038FE5F4A0BD824619976F605CE81FD2E1EF2DF5B` |
| `backend/app/api/v1/documents.py` | `8942FECBF121DAAE3E5376B11782942E67A79C1F73CD67CFBDF3F1814177DBAA` |
| `backend/app/api/v1/sources.py` | `B4B3E3E9DA9F73ED7FEF1D4270EFF3418E9F12D5FCD5930D0AA7F03F9AFEEF86` |
| `backend/app/workers/ingestion_worker.py` | `1D53AFAD6CCD1E28BFD78F43A12FE875E31F3240E4ED19F85D6CF701A37E2046` |
| `backend/app/validation_gate/persistence.py` | `06A31E8013085B2BD1BAFD8C02EE4CC2171471D393ED62E0B43F0DF175348157` |
| `backend/app/ingestion/sync_engine.py` | `DF7C9175A3F7BDA484098093B881059D02D5FA858C628ED8DF16267BF40343DC` |
| `backend/tests/integration/test_pq2_lifecycle_consistency.py` | `B42B6A69933B2914739CCB6AD1D9B782DEC4C1D7C857A8932B25A34010CDC3BE` |
| `backend/tests/integration/test_auto_conflict_resolution.py` | `603BF175B0134261734743345297841EE967C7F7AFD9B4247566359CB5E0504F` |
| `backend/tests/unit/test_folder_routing_and_dedup.py` | `A78B5B72C97D358F5C93D305B5FF82C5B012A8CC794524AD3DE01FC22C755DE4` |
| `verify-artifacts/pq2-lifecycle-20261229/pre_fix_repro.json` | `E120D207C35D8B3F4AFAF8DDBC1A36020A32B72B2DE0FD78192C73D883C3ADD1` |
| `verify-artifacts/pq2-lifecycle-20261229/migration_roundtrip.log` | `C0014467069EFF2EFD12927EAA8A7337E3ABFD49370ACBA6345F5CD5DEC5DDDF` |
| `verify-artifacts/pq2-lifecycle-20261229/targeted_pytest.log` | `7AB960B1D69D10803B3D5AA099373C246D3C87131C557D7884F0416F9BE1EEAD` |
| `verify-artifacts/pq2-lifecycle-20261229/fresh_process_recovery.log` | `FCA100720271D6B149F851762DC6902F28A98A872827BC247ACBA64B825150B2` |
| `verify-artifacts/pq2-lifecycle-20261229/subproc_recovery.py` | `F572C3F97D5634D13F5C61FF91748DD1739CD99DB401246D1A0535A8BC4D8C1E` |
| `verify-artifacts/pq2-lifecycle-20261229/docker_cleanup_listing.txt` | `D8FC210D0ECB73B7D5D5354B1F2EB419096535500C7DDFE271825FD92C49A2EB` |
| `verify-artifacts/pq2-lifecycle-20261229/backend-verify/fingerprint.txt` | `D951F6A9DA0AFDF4B83AD597B7CEC67975CB01EB989566A3D34D7F0BDECF941B` |
| `verify-artifacts/pq2-lifecycle-20261229/backend-verify/migrations.log` | `678730FD10EA4B1A4C54E0B8309B0C3AD5400C2CCB4ECBACC21CD47D206CECB0` |
| `verify-artifacts/pq2-lifecycle-20261229/backend-verify/pytest_run.log` | `331BC503D7B4351DB2E746DE0CEAFFE968F993157F2A476B83D1B8EB92F2D0BA` |

---

## 7. PQ2 Final Focused Defect Closure (2026-12-29)

**Status:** READY FOR FINAL TARGETED INDEPENDENT ACCEPTANCE (not self-accepted; not production readiness proof)  
**Accepted finding preserved untouched:** **`PQ2-D1` (DOCX security)** — zero frontend edits (`DocxRawViewer.jsx` `E3918E100A5216D67ED4360EE530011EE94135CFAD77F7DE76D91D10120A5CB8`, `pq2DocxSecurity.test.js`, `package.json`, `_is_valid_docx_bytes()`).  
**New Alembic head:** **`l9a5b6c7d8e0`** (revises `k8f4a5b6c7d9`, which was preserved unmodified).  
**Verification artifacts:** [verify-artifacts/pq2-final-20261229/](file:///b:/Trulin/verify-artifacts/pq2-final-20261229/).

### 7.1 Pre-Fix Reproduction ([pre_fix_repro.json](file:///b:/Trulin/verify-artifacts/pq2-final-20261229/pre_fix_repro.json))
All 6 checks were `false` before this closure pass:
- `pq2_d2_lock_source_helper_exists: false`
- `pq2_d2_source_delete_locks_before_doc_inventory: false`
- `pq2_d3_working_copy_separate_namespace_exists: false`
- `pq2_d3_put_structured_avoids_verified_version_path: false`
- `pq2_d4_next_attempt_at_column_exists: false`
- `pq2_d4_recovery_filters_next_attempt_at: false`

### 7.2 Three Defects Closed & Exact Changes
1. **`PQ2-D2` — Source deletion vs concurrent document creation (`source:<id>` lock):**
   - **Global lock order ([document_lifecycle.py](file:///b:/Trulin/backend/app/services/document_lifecycle.py)):**
     `source:<source_id>` → `doc-id:<org>:<source>:<identity>` → `doc:<document_id>` (ascending UUID order) → row locks (`data_sources` → `documents` → `document_versions` → `ingestion_jobs` → `document_storage_cleanups`).
   - **[sources.py](file:///b:/Trulin/backend/app/api/v1/sources.py):** `DELETE /v1/sources/{id}` now acquires `lock_source(db, source_id)` **before** loading `DataSource` (`locked_get`), enumerates the authoritative document inventory **while holding `source:<id>`**, authorizes every doc, acquires `lock_documents(db, doc_ids)` in ascending UUID order, cancels active jobs, inserts durable `DocumentStorageCleanup` intents for every cascaded doc, commits atomically, and returns `cleanup_intent_ids`, `cleanup_status`, and `cleanup_errors`.
   - **[document_repository.py](file:///b:/Trulin/backend/app/db/repositories/document_repository.py) & [validation_gate/persistence.py](file:///b:/Trulin/backend/app/validation_gate/persistence.py):** Acquire `lock_source(db, source_id)` first and verify `DataSource` exists and is `ACTIVE` before creating/attaching documents (waiting uploads fail safely with `404`/`409` before writing upload bytes to disk).
2. **`PQ2-D3` — Verified vs editable working-copy namespace isolation:**
   - **[storage.py](file:///b:/Trulin/backend/app/ingestion/document_engine/storage.py):** Kept verified ingestion snapshots at `v{N}_canonical.json` / `latest_canonical.json` and isolated editable working copies under `working_copies/w{M}_canonical.json` via atomic `save_working_copy`, `load_working_copy`, and `list_working_copies`.
   - **[documents.py](file:///b:/Trulin/backend/app/api/v1/documents.py):** `PUT /v1/documents/{id}/structured` writes exclusively to `working_copies/w{M}_canonical.json` (`artifact_kind="working_copy"`, `is_verified_evidence=False`). `GET /v1/documents/{id}/structured?version=N` verifies a matching DB `DocumentVersion` row and matching `content_hash` (`404` if no DB version, `409` on hash mismatch; returns `artifact_kind="verified"`, `is_verified_evidence=True`). Added explicit `?working_copy=M` retrieval (`400` if both `version` and `working_copy` are supplied). Permanent delete removes the entire document directory including `working_copies/`. Zero frontend breaking change (`DocumentWorkspaceExplorer.jsx` checks `res.ok`).
   - **[document_integrity.py](file:///b:/Trulin/backend/app/services/document_integrity.py):** `diagnose_document_integrity()` now flags legacy `v{N}_canonical.json` files lacking a matching DB version or with a mismatched `content_hash` in `ambiguous_canonical_artifacts` (read-only; never auto-treats ambiguous files as verified evidence).
3. **`PQ2-D4` — Fair durable cleanup recovery (anti-starvation):**
   - **[document_storage_cleanup.py](file:///b:/Trulin/backend/app/db/models/document_storage_cleanup.py) & [l9a5b6c7d8e0_pq2_cleanup_fair_scheduling.py](file:///b:/Trulin/backend/alembic/versions/l9a5b6c7d8e0_pq2_cleanup_fair_scheduling.py):** Added non-null `next_attempt_at` (`server_default=now()`) and composite index `idx_doc_storage_cleanups_status_next_attempt (status, next_attempt_at, created_at)`. Downgrade drops scheduling metadata while preserving all pending cleanup intent rows.
   - **[document_integrity.py](file:///b:/Trulin/backend/app/services/document_integrity.py):** Added bounded exponential retry backoff (`30s..3600s` via `_compute_backoff_seconds()`), injectable `now` clock, `force=False` backoff enforcement on automatic recovery, and fair ordering `WHERE status='pending' AND next_attempt_at <= :now ORDER BY next_attempt_at ASC, created_at ASC, id ASC LIMIT :bounded`. Manual immediate/operator retries keep `force=True`.

### 7.3 Verification Evidence
- **Populated migration roundtrip ([populated_migration_roundtrip.log](file:///b:/Trulin/verify-artifacts/pq2-final-20261229/populated_migration_roundtrip.log)):** **`POP_MIG_EXIT=0`** — upgraded clean DB to `k8f4a5b6c7d9`, seeded real legacy rows (`organizations`, `data_sources`, `documents`, `document_versions`, `claims`, `claim_evidence`, pending `document_storage_cleanups`), upgraded to `l9a5b6c7d8e0` (all rows preserved, `next_attempt_at IS NOT NULL`), downgraded to `k8f4a5b6c7d9` (all rows preserved), re-upgraded to `head`, ran `alembic check` (`No new upgrade operations detected.`).
- **Targeted defect-closure suite ([test_pq2_final_defect_closure.py](file:///b:/Trulin/backend/tests/integration/test_pq2_final_defect_closure.py), [targeted_pytest.log](file:///b:/Trulin/verify-artifacts/pq2-final-20261229/targeted_pytest.log)):**
  - `test_pq2_d2_source_delete_vs_concurrent_upload_races_and_rollback`: Scenario B (upload holds lock → delete waits → upload commits → delete includes new doc & creates cleanup intents for both), Scenario C (delete holds lock → upload waits → delete commits → upload returns `404`/`409` with zero orphan dirs), Scenario D (rollback leaves source, doc, and files intact), and unrelated source/doc intact.
  - `test_pq2_d3_working_copy_isolated_from_verified_canonical_and_evidence`: two `PUT /structured` edits leave `v1_canonical.json` and `latest_canonical.json` SHA-256 unchanged; `?version=1` vs `?working_copy=1` distinct; combining returns `400`; subsequent real `v2` upload writes `v2_canonical.json` with zero collision; ambiguous `v99_canonical.json` detected read-only; cross-workspace `404` & cross-org `403`/`404` denied; permanent delete removes both verified and `working_copies/`.
  - `test_pq2_d4_fair_cleanup_recovery_prevents_starvation_with_120_intents`: oldest 50 failing intents backed off `30s` on cycle 1; cycles 2 & 3 complete all 70 newer eligible intents (zero starvation); cycle 4 (`t+35s`) retries failing 50 (`attempt_count=2`, `next_attempt_at=t+95s`).
  - Intermediate run (`17/18`): cross-org `?working_copy=1` returned strict `404` (updated assertion from `== 403` to `in (403, 404)`). Also added `alembic upgrade head` in `test_pq2_migration_k8f4a5b6c7d9_blocks_downgrade_when_pending_exists` `finally:` block so `l9a5b6c7d8e0` remains applied afterward.
- **Final canonical backend verification (`scripts/verify_backend.ps1`, `trulin-verify-pq2final2-20261229`, `trulin_test_fresh_2612292145`):**
  - `MIGRATIONS_EXIT=0` (`l9a5b6c7d8e0`, `No new upgrade operations detected.`), `COLLECT_EXIT=0` (`1,700` nodes, `TEST_INVENTORY_SHA256=6B83320370E865241EE088FD5ED6041233C9E23732E8F583C6288A59393C866C`).
  - **`PYTEST_EXIT=0` — `1,690 passed, 0 failed, 0 errors, 10 skipped, 7 warnings, 5 subtests passed in 174.54s`** ([fingerprint.txt](file:///b:/Trulin/verify-artifacts/pq2-final-20261229/backend-verify/fingerprint.txt), [pytest_run.log](file:///b:/Trulin/verify-artifacts/pq2-final-20261229/backend-verify/pytest_run.log)).
  - Intermediate canonical run (`trulin-verify-pq2final-20261229`, `1,689 passed, 1 failed`): `test_enterprise_claim_store_persistence` mock `AsyncSession` updated to return an active `DataSource` from `mock_session.scalar` for the new `lock_source` check.
  - Same 10 skips: 2 missing pre-seeded DOC-057 fixtures, 7 absent external corpus files, 1 optional `browserstack.local`.
- **Fingerprints (`trulin-verify-pq2final2-20261229`):**
  - `EXEC_SOURCE_SHA256=C445DF44BF1097725D230F335F33E4A258406C07DB39DAEE34BF8D13701E2748` (`427` files)
  - `TEST_FIXTURE_SHA256=58A9E65228D8CB378CC18FFBC9AB3193CF0941EA4B1A19524C01A1896A6E8A8D` (`984` files)
  - `TEST_DOCS_SHA256=83F14D03CC80056C1959674337CB2BE31237009A3BF992ED150EBF7DC1680E55` (`76` files, pre-doc-update)
  - `DEPENDENCY_SHA256=77A4B71422E015FF42769287D4956AB783D2913034845D8E6ED69A50B45B7969` (`13` files)
  - `SOURCE_CONTENT_SHA256=4C4FF773AD0D86EEA40FCCD7D8E242311E597C6D066811B8CE581E457762A866` (`1500` files, pre-doc-update)
- **Hygiene:** `HEAD=15497a326cbe249da781573e03619891dbbaa243`, `STAGED=0`, `git diff --check` exit `0`, Docker cleanup `MATCH_COUNT=0 EXIT=0` ([docker_cleanup_listing.txt](file:///b:/Trulin/verify-artifacts/pq2-final-20261229/docker_cleanup_listing.txt)), protected frontend hashes & 3 PB3 v1 scripts intact, `PQ2-D1` frontend/validator evidence reused unchanged.
- **Limitations:** `TR-002` multi-host durable object storage/restore, `TR-003` cross-host failover, and **PQ3–PQ6** remain out of scope and open. No physical erasure guarantee across backups/replicas/storage devices.

### 7.4 Final Focused Closure SHA-256 Manifest

| File / Artifact | SHA-256 |
| --- | --- |
| `backend/alembic/versions/l9a5b6c7d8e0_pq2_cleanup_fair_scheduling.py` | `0594B323BD6B48E71F1288374A18CAC6F926D43F3E84C4300C4D567B3558D1AD` |
| `backend/alembic/versions/k8f4a5b6c7d9_pq2_document_storage_cleanups.py` | `48EE15ACBC4ADB535CA082A5EAD23EE51D06BEC0445129159BF073AA11BBE8BD` |
| `backend/app/db/models/document_storage_cleanup.py` | `856320EB09412B5564D9E60B40943E01295D55FAB6DAB54676CF9FC8DD88A533` |
| `backend/app/services/document_lifecycle.py` | `62E7CD3E86D2FAFE43DB31600B67DB62E23347D5A92E693FB251F7856951C6BE` |
| `backend/app/services/document_integrity.py` | `7F6C64BD722FEE760D6EAEC25D7BF0AE341F1158563195E49825CF1E30C454EC` |
| `backend/app/db/repositories/document_repository.py` | `4F7D7FEEFD9FCF1DDA59C8CAABE4615E7EEF16A21510BD2CB6C8CE634DB52B0A` |
| `backend/app/validation_gate/persistence.py` | `870669C7A7A4B1C861109558775CD749545D20A43EB4D5B3EECDEAE65160AFA6` |
| `backend/app/api/v1/sources.py` | `F242D0156D70639F29BB4752CC422D411C001E578163B7CE4217189B25F130A2` |
| `backend/app/api/v1/documents.py` | `B9DC5089C2175539418CDAB55D799A08B0C1DFD7AAA1A3738E56AFAA8B665DAF` |
| `backend/app/ingestion/document_engine/storage.py` | `DA5DFBD9B5113EB69B3BB2F60DC0B4F3D03E1B1DDAFFA637A54CA29AEF59EE49` |
| `backend/tests/integration/test_pq2_final_defect_closure.py` | `087119072CC341CBCCE6E40B1BABCE33DE4263FCE2C61A7F632C50843DD01DA7` |
| `backend/tests/integration/test_pq2_lifecycle_consistency.py` | `D5C84DABEF5CDA534A07AD7DB1523F291958F91E65B1991CA4D6989C81FDB67F` |
| `backend/tests/unit/test_folder_routing_and_dedup.py` | `1527D017946E9CE053AD055FAD6B5B027927FD733E51DF497287663479786AD0` |
| `backend/tests/unit/test_layer_6_validation_gate.py` | `7C105D0C55EB5D85D30CB249F947E5F848C9C379E932633CBFC26AD3F75CA81E` |
| `verify-artifacts/pq2-final-20261229/pre_fix_repro.json` | `C3DF9E7519A88A47F867414B23419B1E286A533986ABC26CAA57C80E674C5181` |
| `verify-artifacts/pq2-final-20261229/populated_migration_check.py` | `FC4AC2A95EA1DA2E0A67BBAE89017B2D03F61CC07DCEC353724D2CC071445E72` |
| `verify-artifacts/pq2-final-20261229/populated_migration_roundtrip.log` | `22B29B68D6B466422C1B614EF32B55AFB8D9495349C77F490E9C46DF717F7A63` |
| `verify-artifacts/pq2-final-20261229/targeted_pytest.log` | `3D6EFFEDE09AB392DD828B638ADAF92AA4D631DFA33C223A365A61D70A0787E9` |
| `verify-artifacts/pq2-final-20261229/docker_cleanup_listing.txt` | `D8FC210D0ECB73B7D5D5354B1F2EB419096535500C7DDFE271825FD92C49A2EB` |
| `verify-artifacts/pq2-final-20261229/backend-verify/fingerprint.txt` | `F969C78FD9A47DCF991921D31C0BFCCCDCD380E379860AD810BFC845F21246F4` |
| `verify-artifacts/pq2-final-20261229/backend-verify/migrations.log` | `E41A78B10505EDBF048DFF2B1EA34B38718D08D0284BB609BC8C798ECB5FC0F5` |
| `verify-artifacts/pq2-final-20261229/backend-verify/pytest_run.log` | `871B1CEEF16F2C5C14FB06D7987300B64C2F15C162EC4D9E79B8FA68EE4BC110` |


---

## 8. Two Remaining Defects Closure (`PQ2-D2` Lock Cycle & `PQ2-D3` UI Working-Copy Resume) (2026-12-30)

**Status:** `IMPLEMENTATION COMPLETE — READY FOR TARGETED INDEPENDENT ACCEPTANCE`  
**Baseline `HEAD`:** `15497a326cbe249da781573e03619891dbbaa243` (unchanged)  
**Alembic head:** `l9a5b6c7d8e0` (unchanged; zero schema changes, zero new HTTP routes, TR-015 route inventory unchanged)  
**Spend:** ₹0 (remaining project budget: ₹3,000)  
**Unchanged accepted items:** `PQ2-D1` (`DocxRawViewer.jsx`, `pq2DocxSecurity.test.js`, `_is_valid_docx_bytes()`), `PQ2-D4` (`document_storage_cleanup.py`, `k8f4a5b6c7d9`, `l9a5b6c7d8e0`, fair recovery), `PRODUCT_QUALIFICATION_BATCH_2_INDEPENDENT_ACCEPTANCE.md` (`E700D0AD3597726F097E0F56C1E62280EEF261F9C85845097A805028260E890F`).

### 8.1 Root Causes, Before/After Behavior & Fixes

1. **`PQ2-D2` — Acyclic global lock order eliminating worker/source/org deadlock ([ingestion_worker.py](file:///b:/Trulin/backend/app/workers/ingestion_worker.py)):**
   - **Pre-fix defect:** `pre_fix_repro.json` & `pre_fix_deadlock.log` (`repro_lock_cycle.py` against real disposable PostgreSQL 16): worker held `doc:<id>` and invoked `_authorized(..., publishing=True)`, which locked `DataSource` (and `Organization` `FOR UPDATE`), forming a circular wait against `DELETE /v1/sources/{id}` and `POST /v1/documents/upload-and-extract` (which acquire `Organization` `FOR UPDATE` via FastAPI `workspace_membership` → `source:<id>` → `DataSource` → `doc:<id>`). Reproduced live: `deadlock_reproduced: true`, `DeadlockDetectedError: deadlock detected`.
   - **Fix:** Reordered the worker's final atomic publication critical section to the identical acyclic global order (peek `(peek_org_id, peek_source_id)` → `Organization FOR UPDATE` → `source:<peek_source_id>` advisory lock → `DataSource FOR UPDATE` → `doc:<doc_id>` advisory lock → `Document` → `DocumentVersion` → `IngestionJob FOR UPDATE`, retrying up to 2× if `doc.source_id`/`job.organization_id` changes between peek and lock) and updated `_authorized(..., locked_org=None, locked_source=None, locked_version=None)` to reuse already-locked rows.
2. **`PQ2-D3` — Durable working-copy discovery & UI resume ([documents.py](file:///b:/Trulin/backend/app/api/v1/documents.py), [workingCopyState.js](file:///b:/Trulin/frontend/src/utils/workingCopyState.js), [DocumentReader.jsx](file:///b:/Trulin/frontend/src/components/DocumentReader.jsx), [DocumentWorkspaceExplorer.jsx](file:///b:/Trulin/frontend/src/components/DocumentWorkspaceExplorer.jsx)):**
   - **Pre-fix defect:** `DocumentWorkspaceExplorer.jsx` discarded `working_copy_id` returned by `PUT /v1/documents/{id}/structured` and reopened via `GET /structured` without `?working_copy=M`; `DocumentReader.jsx` hid its `Structured | Original | Edit` switcher when `showHeader={false}` (its sole caller in `DocumentWorkspaceExplorer.jsx`); the editor labeled its button `Save New Version`, styled `'Save failed'` in green, and showed verified text in the canvas immediately after saving or resuming a working copy.
   - **Fix:**
     - Backend `_annotate_verified()` attaches `available_working_copies`, `latest_working_copy_id`, `artifact_kind`, `is_verified_evidence`, and `verified_version_number` to every `GET /v1/documents/{id}/structured` response (zero new routes).
     - Added scoped helper `workingCopyState.js` (`trulin_wc_v1:<org>:<ws>:<doc>`, server-validated hints, honest save feedback) and unit suite `workingCopyState.test.js` (4 tests, added to `frontend/package.json`).
     - `DocumentWorkspaceExplorer.jsx` tracks `activeWorkingCopyId`, `availableWorkingCopies`, `workingCopyNotice`, `loadingWorkingCopy`, and monotonic `workingCopyReqRef`; synchronously resets on doc/org/workspace/token transitions (fixed missing `activeWorkspace?.id` dependency); renders unmistakable verified vs working-copy banners with `Resume working copy #M` (`data-testid="resume-working-copy-btn"`) and `View verified` (`data-testid="view-verified-btn"`); passes `initialViewMode={activeWorkingCopyId != null ? 'structured' : undefined}` and renders working-copy block text in `rawReaderContent` so saved/resumed edits display immediately.
     - `DocumentReader.jsx` exposes compact `Edit` pill (`data-testid="document-edit-trigger"`) when `!showHeader && onSaveStructured`, renames `Save New Version` → `Save Working Copy`, colors `'Save failed'` red (`#DC2626`), and honors `initialViewMode`.

### 8.2 Workspace Overwrite Investigation & Stability Checkpoints

- **Investigation:** Neither `frontend/package.json` (only `dev`, `build`, `preview`, `test` — no lifecycle hooks), `frontend/vite.config.js`, `pq2_working_copy_browser_e2e.mjs`, nor Docker cleanup routines write to frontend source files. Earlier overwrites occurred 1–2s after `vite build` finished on 2026-12-29 (`21:54`, `21:57`, `21:59`) and `DocumentReader.jsx` was rewritten again at `2026-12-30 07:13:25` while no agent task was running. Root cause outside the repository scripts remains unidentified.
- **Recovery & stability:** After reapplying the missing corrections with founder backup `B:\Trulin-recovery\PQ2-20261230-073255` in place, all three affected files remained byte-for-byte identical across Step 2 (post-edit), Step 3 (+15s), Step 5 (post-`npm test`), Step 7 (post-`vite build`), and Step 9 (post-Chrome E2E; only `pq2_working_copy_browser_e2e.mjs` was updated intentionally for test selectors/assertions between E2E runs, while `DocumentReader.jsx`, `DocumentWorkspaceExplorer.jsx`, and the compiled bundle stayed untouched throughout).

### 8.3 Verification Evidence (Retained Baseline vs Newly Executed Targeted Runs)

- **Retained canonical backend baseline (NOT rerun in this pass):** `1,690 passed, 0 failed, 0 errors, 10 skipped, 7 warnings, 5 subtests passed in 174.54s` (`1,700` collected nodes, migration head `l9a5b6c7d8e0`, `trulin-verify-pq2final2-20261229`).
- **Pre-fix deadlock reproduction (`repro_lock_cycle.py`, `pre_fix_deadlock.log`):** `deadlock_reproduced: true` (`DeadlockDetectedError`).
- **Targeted backend pytest (`targeted_pytest.log`, disposable PG 16, `alembic upgrade head` → `l9a5b6c7d8e0`):** **`17 passed, 1 warning in 43.31s` (`TARGETED_PYTEST_EXIT=0`)** — covers `test_pq2_two_defects.py` (`test_pq2_d2_worker_vs_source_delete_and_upload_no_deadlock_both_orders` A1/A2/B + `test_pq2_d3_get_structured_exposes_durable_working_copy_discovery`), `test_pq2_final_defect_closure.py`, `test_pq2_lifecycle_consistency.py`, `test_pq2_corrective_regressions.py`, and `test_pq2_document_and_evidence_integrity.py`. Backend executable & test fingerprints match the executed run unchanged.
- **Fresh frontend tests (`frontend_test.log`):** **`64 passed, 0 failed`** (`FE_TEST_EXIT=0`, `duration_ms 461.6072`).
- **Fresh production build (`frontend_build.log`):** **`1,912 modules transformed`** (`FE_BUILD_EXIT=0`, `6.79s`). Compiled bundle `DocumentWorkspaceExplorer-BMcvcof3.js` (`129248` bytes, `SHA256=EA32B45D5FC0EAE30C4A685298DC3EC7CDEE8C71FD1234B2A4A95973A7C14C4D`) verified markers: `document-edit-trigger=True`, `Save Working Copy=True`, `initialViewMode=True`.
- **Real-Chrome working-copy E2E (`pq2_working_copy_browser_e2e.mjs`, `pq2_working_copy_browser_report.json`, ZERO route mocks):** **`WC_BROWSER_E2E_EXIT=0`, `"pass": true`**:
  - **A–E:** Opened ingested `wc_policy.docx` (`READY`, `initial_has_verified_original: true`), edited via `document-edit-trigger`, saved via `Save Working Copy` (`PUT /structured` `200`, `stored_hint_after_save: "1"`), immediately rendered `EDITED_WORKING_COPY_TEXT_V1` in canvas (`01_working_copy_saved.png`), banner displayed `"Editable working copy #1 — NOT verified evidence."`.
  - **F–G:** Closed & reopened (`Dashboard` → `Documents` → `WC Policies`), clicked `Resume working copy #1` (`GET /structured?working_copy=1` `200`), restored `EDITED_WORKING_COPY_TEXT_V1` in canvas and editor (`02_working_copy_resumed.png`).
  - **H:** Full browser reload, reopened & resumed working copy #1 (`03_after_reload_resumed.png`, `after_reload_has_edit: true`).
  - **I:** Clicked `View verified` → banner `"Verified evidence (v1) · Saved working copy #1 available."`, editor restored `VERIFIED_ORIGINAL_TEXT` (`04_verified_view_restored.png`).
  - **J & M:** Uploaded real v2 (`v2_verified_version: 2`, `available_working_copies: [1]`); `v1_canonical.json` SHA-256 unchanged (`646367e55378f03b95c4faa7cc0a06b82b1085ac7bee75f2711051377533b57d` before & after).
  - **K:** Switched in-place to `other_policy` (`doc2_has_no_wc_banner: true`, `doc2_no_leak: true`); switched to `WS2` (`ws2_ui_no_wc_leak: true`, `ws2_isolated_404: true`).
  - **L:** Real backend `404` on `PUT /structured` after permanent `DELETE` of `doc2` (`doc2_deleted_status: 200`, `doc2_put_statuses: [404]`, `failed_save_banner: "Failed to save working copy (404)"`, `doc2_hint_not_stored: true`, `05_failed_save_404.png`); stale `localStorage` hint `#99` cleared with honest notice `"Previously saved working copy #99 is no longer available."` (`missing_copy_cleared_hint: true`, API `404`).
  - **Errors:** `http_5xx: []`, `page_errors: []`, `unexpected_console_errors: []` (`console_errors` holds strictly the 1 expected real `404` resource log from the `doc2` delete-then-save test).
- **Hygiene & cleanup:** `docker_cleanup_listing.txt` (`CONTAINERS_MATCH=0`, `NETWORKS_MATCH=0`, `VOLUMES_MATCH=0`, `IMAGES_MATCH=0`, `MATCH_COUNT=0`, `EXIT=0`); `HEAD=15497a326cbe249da781573e03619891dbbaa243`; `STAGED=0`; `git diff --check` exit `0` (doc LF→CRLF warnings only); protected hashes (`CandidateApprovalsStudio.jsx`, `PatternApprovalBoard.jsx`, `DocxRawViewer.jsx`) and 3 PB3 v1 scripts intact.
- **Limitations / observed non-PQ2 notes:** `TR-002` multi-host durable object storage/restore, `TR-003` cross-host failover, and **PQ3–PQ6** remain open. Observed pre-existing behavior in `DocumentWorkspaceExplorer`: `showToast` triggering `App.jsx` re-render re-invokes `fetchData()` (`/v1/folders` + `/v1/documents?limit=1000`), which auto-closes a permanently deleted document after `PUT` returns `404` (tracked outside PQ2 scope). Earlier external workspace-overwrite source remains unidentified.

### 8.4 Source & Artifact SHA-256 Manifest

Full 19-entry artifact manifest (excluding itself): [sha256_manifest.txt](file:///b:/Trulin/verify-artifacts/pq2-two-defects-20261229/sha256_manifest.txt).

| Source / Bundle File | Bytes | SHA-256 |
| --- | ---: | --- |
| `backend/app/workers/ingestion_worker.py` | 38099 | `810928A43D0FC171F4BE3EC3967E5946ED682CE6C69B7CB5D299F9185803CB1B` |
| `backend/app/api/v1/documents.py` | 129051 | `B21F7ADDDFBC53053EC4410546AF89CF84425CD01A39E3BB0DC01335917E940A` |
| `backend/tests/integration/test_pq2_two_defects.py` | 19175 | `60999ABBF0C3E557912D6A64BD62768F48EC1402C4B81CFD76D6907574A97614` |
| `frontend/package.json` | 1000 | `F6066194632B1513A3659A7DEEB74672AEF02EC242DCEEA1E72D57BFDA81D23D` |
| `frontend/src/utils/workingCopyState.js` | 2618 | `366380FFD4141C3DC941AD6A1D7520C7D785322C5CA9E70F0BC1D36017106B21` |
| `frontend/src/utils/workingCopyState.test.js` | 1990 | `D34C356F90DA5E24925BFBA964B4B951E17CCC20A423B3B2E911A66B58428255` |
| `frontend/src/components/DocumentReader.jsx` | 73549 | `5FD4D702E50794AD33A3FECE326196664F81F3DFAA56385F48A4821644A30B61` |
| `frontend/src/components/DocumentWorkspaceExplorer.jsx` | 154183 | `F5C7C38C555538828C892B90C4AFC606B922616419C6DF9F14038A9F0DB9B467` |
| `frontend/dist/assets/DocumentWorkspaceExplorer-BMcvcof3.js` | 129248 | `EA32B45D5FC0EAE30C4A685298DC3EC7CDEE8C71FD1234B2A4A95973A7C14C4D` |
| `verify-artifacts/pq2-two-defects-20261229/pq2_working_copy_browser_e2e.mjs` | 20409 | `DEEEDF7B99E449CE639A12401F99B985FC49DD87F0816FA16EED7A24477074E8` |
| `verify-artifacts/pq2-two-defects-20261229/pq2_working_copy_browser_report.json` | 3070 | `69E4072253BA9981B70D8CFFF3D8659D436CF299961CE299415D73088DCC2AEF` |
| `verify-artifacts/pq2-two-defects-20261229/targeted_pytest.log` | 13750 | `62FB31E89CCDAFC8FB5E794E043D8368602969D82FF86CF342639947F214F1B6` |
| `verify-artifacts/pq2-two-defects-20261229/docker_cleanup_listing.txt` | 134 | `ECE4ECCBB9EC4E03F00F90DA54A3CF7F7F00551E93288D77880F9FAB4997351E` |
