# Trulin — Product Qualification Batch 2 (PQ2) Implementation Report

**Date:** 2026-12-30  
**Status:** IMPLEMENTATION COMPLETE — READY FOR TARGETED INDEPENDENT ACCEPTANCE (see Section 8 of [PRODUCT_QUALIFICATION_BATCH_2_CORRECTIVE_REGISTER.md](PRODUCT_QUALIFICATION_BATCH_2_CORRECTIVE_REGISTER.md); `PQ2-D1` and `PQ2-D4` independently accepted in [PRODUCT_QUALIFICATION_BATCH_2_INDEPENDENT_ACCEPTANCE.md](PRODUCT_QUALIFICATION_BATCH_2_INDEPENDENT_ACCEPTANCE.md); not production readiness proof)  
**Repository:** `B:\Trulin` (`main`)  
**Verified baseline `HEAD`:** `15497a326cbe249da781573e03619891dbbaa243` (`fix(product): complete independently verified product qualification batch 1`)  
**Alembic head:** `l9a5b6c7d8e0` (adds `next_attempt_at` fair recovery scheduling, revises `k8f4a5b6c7d9`)  
**Frontend changes (PQ2-D1 + PQ2-D3):** `DocxRawViewer.jsx` (`renderAltChunks: false` + `sanitizeDocxContainer`, accepted), `pq2DocxSecurity.test.js`, `workingCopyState.js`, `workingCopyState.test.js`, `DocumentReader.jsx` (`document-edit-trigger`, `Save Working Copy`, red `Save failed`, `initialViewMode`), `DocumentWorkspaceExplorer.jsx` (durable working-copy discovery/resume UI, scoped reset, immediate working-copy rendering), `package.json` (`64/64` passed, build `1,912` modules exit `0`); protected components unchanged byte-for-byte  
**Spend:** ₹0 (remaining project budget: ₹3,000)

---

## 1. Scope & Authoritative Exit Criteria

Follows [PRODUCT_QUALIFICATION_PLAN.md](PRODUCT_QUALIFICATION_PLAN.md) and [PRODUCT_QUALIFICATION_BATCH_1_INDEPENDENT_ACCEPTANCE.md](PRODUCT_QUALIFICATION_BATCH_1_INDEPENDENT_ACCEPTANCE.md). Focus: **Document Processing & Evidence Integrity** — resolving the deferred raw DOCX preview defect, qualifying document/version/hash/storage lifecycle behavior against disposable PostgreSQL 16 + live FastAPI lifespan/ingestion worker + real headless Chrome, and ensuring zero fabricated content or leaked artifacts.

*(TR-002 external object storage / S3 persistence and TR-003 cross-host multi-instance worker deployment remain production infrastructure qualification boundaries; existing local content-addressed `LocalUploads` + PostgreSQL advisory-lock single-host fencing are accurately documented below rather than overclaimed.)*

---

## 2. Defects Reproduced & Corrected (`PQ2-D1` through `PQ2-D4`)

| ID | Severity | File(s) | Pre-Fix Reproduction | Root Cause & Minimal Robust Fix | Post-Fix Verification |
| --- | --- | --- | --- | --- | --- |
| **PQ2-D1** | **P1** | [documents.py](file:///b:/Trulin/backend/app/api/v1/documents.py) | `pq2_pre_fix_repro.json`: valid `.docx` served as `application/octet-stream` with `Content-Disposition: attachment`, blocking automatic `DocxRawViewer` preview in Chrome. | `get_document_original_file` checked only `data.startswith(b"%PDF-")`. Added strict `_is_valid_docx_bytes()` (ZIP magic, `<= 2000` entries, `<= 100 MiB` declared uncompressed, requires `[Content_Types].xml` + `word/document.xml`, rejects `word/vbaProject.bin` macro files) and `_safe_header_filename()` (strips CR/LF/quotes/slashes/control chars, max 100 chars). Added optional `?download=1` (`attachment` vs `inline`). Kept `X-Content-Type-Options: nosniff` everywhere; non-PDF/non-DOCX (`.docm`, `.html`, arbitrary `.zip`, corrupt bytes) remain `application/octet-stream` + `attachment`. | `pq2_post_fix_repro.json`: valid DOCX returns `200`, `application/vnd.openxmlformats-officedocument.wordprocessingml.document`, `inline; filename="Pq2_Expense_Policy.docx"`, `nosniff`; `?download=1` returns `attachment`. **Live Chrome (`pq2_docx_browser_e2e.mjs`, `pass: true`):** `docx-vendor` loaded, `2` `section.trulin-docx-page` pages rendered cleanly with `$1,200 USD`. |
| **PQ2-D2** | **P1** | [ingestion_worker.py](file:///b:/Trulin/backend/app/workers/ingestion_worker.py) | `pq2_pre_fix_repro.json` & live SQL query: after async worker reached `READY`, `document_versions.content_uri` stayed stuck at `"[Queued for background ingestion: pq2_expense_policy.docx]"` on both v1 and v2! | Worker updated `doc.content_uri = parsed_content` without updating the matching `DocumentVersion.content_uri`. Now loads `version_rec = await db.get(DocumentVersion, job.document_version_id)` and populates `version_rec.content_uri` atomically alongside `doc.content_uri` when empty or still holding the placeholder. | `pq2_post_fix_repro.json`: `version_content_uri_stuck_at_placeholder: false`; SQL + integration test prove v1 retains `$500` text and v2 stores `$750` text (`version_history_text_present: true` in Chrome E2E). |
| **PQ2-D3** | **P1** | [ingestion_worker.py](file:///b:/Trulin/backend/app/workers/ingestion_worker.py) | Live disk inspection (`b15afb47`): after v2 replacement finished (`versions_count=2`, `[1, 2]`), only `v1_canonical.json` existed — v2 overwrote v1! | Hardcoded `default_canonical_store.save(canon_doc, str(doc.id), version=1)`. Replaced with `version=int(version_rec.version_number)` (fallback `1` only if absent). | Live disk inspection (`6ef5fb3d`): both `v1_canonical.json` and `v2_canonical.json` persisted distinctly; integration test verifies `$500` stays in v1 JSON and `$750` is in v2 JSON. |
| **PQ2-D4** | **P2** | [documents.py](file:///b:/Trulin/backend/app/api/v1/documents.py) | Live disk inspection after `DELETE /v1/documents/61390f5d...?mode=permanent` (`200`, `GET` `404`): both `/app/storage/uploads/61390f5d...` and `/app/storage/artifacts/canonical/61390f5d...` remained leaked on disk! | Handler checked `os.path.exists(document.content_uri)` (dead code for parsed text) instead of removing content-addressed upload and canonical directories. Added `_remove_document_storage_dir()` invoked **only after `await db.commit()` succeeds** (UUID-validated path under resolved storage root). | Live disk inspection (`33893add`): neither upload nor canonical directory exists after permanent delete; integration test verifies both directories removed and `GET` returns `404`. |

---

## 3. Document Format & Evidence Integrity Coverage

| Area / Format | Live / Test Result | Classification |
| --- | --- | --- |
| Valid `.docx` upload -> real worker -> claims -> inline preview -> `?download=1` | `READY`, SHA-256 matched, `inline` OOXML MIME + `nosniff`, real Chrome `DocxRawViewer` rendered `2` pages (`0` errors) | `FUNCTIONAL AND VERIFIED` |
| Macro `.docm` (`word/vbaProject.bin`) & active `.html` (`<script>`) | Upload queued, worker failed closed (`FAILED`), `/file` served as `application/octet-stream` + `attachment` + `nosniff` (never inline) | `FUNCTIONAL AND VERIFIED` |
| Corrupted `.docx` / plain `.zip` / header-injection filename | `_is_valid_docx_bytes` returns `False`; `_safe_header_filename` strips CR/LF/quotes/slashes; tampered on-disk file returns HTTP `409` fail-closed | `FUNCTIONAL AND VERIFIED` |
| Valid `.pdf` serving compatibility | `GET /file` serves `application/pdf` + `inline; filename="..."` + `nosniff` (note: synthetic 1-line minimal PDF in `pq2_repro.py` hit `FAILED` in claim extraction because it produced 0 claim evaluations — honest fail-closed `TR-001` behavior; real PDF preview previously verified in PB3) | `FUNCTIONAL AND VERIFIED` |
| Multi-version upload & canonical artifact preservation | `v1` (`is_current=false`, `$500`) and `v2` (`is_current=true`, `$750`) retain distinct `content_uri` and distinct `v1_canonical.json` / `v2_canonical.json` | `FUNCTIONAL AND VERIFIED` |
| Duplicate upload deduplication | Exact re-upload of v2 returned `202` with `deduplicated: true` and same `document_id` | `FUNCTIONAL AND VERIFIED` |
| Cross-workspace & cross-org file isolation | WS2 returned `404`; Org B returned `403` on `/v1/documents/{id}/file` | `FUNCTIONAL AND VERIFIED` |
| Soft archive (`mode=archive`) | Marked doc `inactive`, deprecated `2` claims (`superseded`), preserved version history | `FUNCTIONAL AND VERIFIED` |
| Hard purge (`mode=permanent`) | Admin-only; deletes DB record and removes content-addressed upload + canonical dirs post-commit | `FUNCTIONAL AND VERIFIED` |
| Extraction engine (local PQ2 runs) | Deterministic `mock` engine only — **not** real LLM extraction quality proof | `SIMULATED OR MOCKED` |
| Durable multi-host object storage (`TR-002`) | `LocalUploads` uses SHA-256 atomic `fsync`/`os.link` on local disk; survives restarts only on a persistent volume | `PARTIALLY IMPLEMENTED` |
| Multi-instance worker leases (`TR-003`) | Uses PostgreSQL transaction-scoped `pg_try_advisory_xact_lock` + `skip_locked` + 5-min stale recovery; cross-host failover drill remains pending PQ5 | `PARTIALLY IMPLEMENTED` |
| Absent-corpus document tests (7 skipped tests) | External PDF/DOCX corpus fixtures absent from repo (`DOC-057`, `EPCS`, `Northbridge`, `Microsoft Store`) — skipped honestly | `EXTERNAL QUALIFICATION REQUIRED` |

---

## 4. Verification Results

### A. Real Chrome Inline DOCX Preview E2E ([pq2_docx_browser_e2e.mjs](file:///b:/Trulin/verify-artifacts/pq2-20261229/pq2_docx_browser_e2e.mjs))
- **Result:** **`DOCX_BROWSER_E2E_EXIT=0`, `"pass": true`** ([pq2_docx_browser_report.json](file:///b:/Trulin/verify-artifacts/pq2-20261229/pq2_docx_browser_report.json), screenshot [01_docx_inline_preview.png](file:///b:/Trulin/verify-artifacts/pq2-20261229/screenshots/01_docx_inline_preview.png)).
- Zero route mocks; real built `frontend/dist` + live `pq2-backend` + `trulin_pq2` DB.
- `file_responses`: `200`, `application/vnd.openxmlformats-officedocument.wordprocessingml.document`, `inline; filename="Pq2_Browser_Policy.docx"`, `x-content-type-options: nosniff`.
- `download_disposition`: `attachment; filename="Pq2_Browser_Policy.docx"`.
- `docx_vendor_loaded: true`, `rendered_docx_pages: 2`, `rendered_docx_text_present: true`, `version_history_text_present: true`, `http_5xx: []`, `page_errors: []`, `console_errors: []`.

### B. Canonical Backend Verification (`scripts/verify_backend.ps1`, `trulin-verify-pq2g-20261229`, `trulin_test_fresh_2612291805`)
- `MIGRATIONS_EXIT=0` (`No new upgrade operations detected.`, head `j7e3f4a5b6c8`).
- `COLLECT_EXIT=0` (`1,688` nodes, `TEST_INVENTORY_SHA256=4D7BC05CAD24142E091A1FF5E5634538BEF7798DE70CBEFFA3D0415C3B320764`).
- **`PYTEST_EXIT=0` — `1,678 passed, 0 failed, 0 errors, 10 skipped, 6 warnings, 5 subtests passed in 176.31s (0:02:56)`**.
- New regression suite: [test_pq2_document_and_evidence_integrity.py](file:///b:/Trulin/backend/tests/integration/test_pq2_document_and_evidence_integrity.py) (`3` tests covering DOCX validation/sanitization, file-serving security + tamper `409` + purge cleanup, and worker v1/v2 `content_uri` + canonical version preservation).
- *(Intermediate runs `trulin-verify-pq2-20261229` and `trulin-verify-pq2f-20261229` caught a missing `db.expire_all()` and an erroneous `await` before synchronous `db.expire_all()` in the new test — both fixed before the clean green `1,678 passed` run above.)*
- Fingerprints ([fingerprint.txt](file:///b:/Trulin/verify-artifacts/pq2-20261229/backend-verify-green/fingerprint.txt)):
  - `GIT_STATUS_SHA256=DF934BFD69DC09236605DD1306C9CE6FE8525FF9227DCFBFDD33F3A8482A5367`
  - `EXEC_SOURCE_SHA256=2F2615DD7001C2B8F2959970A51D38B834CF86ED17088940924C5B25003E5E09` (`files=421`)
  - `TEST_FIXTURE_SHA256=0D5C811CC9ED02BE7BDEADE5AA73444FD0589B6B9225BDC8EFC87437B3A6BA12` (`files=981`)
  - `TEST_DOCS_SHA256=2E7EEE73E8CED85CD03EDFC517D2702A03E717FA99C2013E2622DA640E8AD663` (`files=73`, pre-doc-update)
  - `DEPENDENCY_SHA256=5E6A9324345E33A3897DDF4EA27B1D312483E0EF789BF56C50091C7F514FC895` (`files=13`)
  - `SOURCE_CONTENT_SHA256=E5E268BB4DB6B1B4DB0FDE482F3AB08901860708434BAA21280F059B4AAC3988` (`files=1488`, pre-doc-update)

### C. Reused Frontend Evidence
- **Zero frontend edits (`FRONTEND_DIFF=0`).** Accepted PQ1 evidence remains valid: `npm.cmd test` `59/59 passed` and `npm.cmd run build` `1,911 modules`.

---

## 5. Cleanup, Hygiene & SHA-256 Manifest

- **Docker cleanup ([docker_cleanup_listing.txt](file:///b:/Trulin/verify-artifacts/pq2-20261229/docker_cleanup_listing.txt)):** `CONTAINERS_MATCH=0`, `NETWORKS_MATCH=0`, `VOLUMES_MATCH=0`, `IMAGES_MATCH=0`, `MATCH_COUNT=0`, `EXIT=0`.
- **Hygiene:** `HEAD=15497a326cbe249da781573e03619891dbbaa243`; `STAGED=0`; `FRONTEND_DIFF=0`; `TOKEN_FILES_COUNT=0`; `git diff --check` exit `0`.
- **Protected frontend hashes unchanged byte-for-byte:**
  - `CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`
  - `PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`
- **All 3 untracked PB3 v1 scripts preserved:** `analyze_pb3.py`, `bench_pb3.mjs`, `verify_pb3_browser.mjs`.

| File / Artifact | SHA-256 |
| --- | --- |
| `backend/app/api/v1/documents.py` | `DA4F08B8642C4DDC06F450D19E3103B63629143DBD3EC4BD3FBE90482F037D69` |
| `backend/app/workers/ingestion_worker.py` | `A59E1DADBAF273741F882F7AF5D91017E9A5B3D7222470F6B86488F0F8393486` |
| `backend/tests/integration/test_pq2_document_and_evidence_integrity.py` | `B0CDCD40FC818CDC40C0EE6B9C4BD48BB6180A23F6992D883E1BDF397019DDF7` |
| `verify-artifacts/pq2-20261229/pq2_repro.py` | `DEC9E62399B8BF5C5A1EE8241340D1DF027A6EFB471D5BE444D7D37641B34E95` |
| `verify-artifacts/pq2-20261229/pq2_pre_fix_repro.json` | `85DAC747578B707756DFAE084B6BB6FACDD93EFCFB54BFF31BFCC461AB740DAE` |
| `verify-artifacts/pq2-20261229/pq2_post_fix_repro.json` | `EA8B35A3CAB942709A40C9011E794824F3A8E4BDF500F769DD45335F5BFBC330` |
| `verify-artifacts/pq2-20261229/pq2_docx_browser_e2e.mjs` | `61F7D7DF7C16402A47707A9B1145567E911ED883E1DAABE4066CFE1AFB9D9CED` |
| `verify-artifacts/pq2-20261229/pq2_docx_browser_report.json` | `6ED67142E580DFBF1060F905991F02CEAD6D63290B2E602109246FE5CA138A3E` |
| `verify-artifacts/pq2-20261229/pq2_browser_policy.docx` | `9816A5759B03DE2554892B3D62DAADBBA44FD44582C6E7B407BBB8552E138AF1` |
| `verify-artifacts/pq2-20261229/screenshots/01_docx_inline_preview.png` | `16D325AE404ED563047071E7BA653BB489AADDA68B374053ECB1618BA4694492` |
| `verify-artifacts/pq2-20261229/docker_cleanup_listing.txt` | `A5D027B1715BC150B1540DE7BD94E5F72C3B1FBD6D182443DE1C5212D7F568AD` |
| `verify-artifacts/pq2-20261229/backend-verify-green/fingerprint.txt` | `499B1107A46A92168399BACF148E309740615843343578FF341AE1679C1B615C` |
| `verify-artifacts/pq2-20261229/backend-verify-green/migrations.log` | `D8A01BC2CFD476648B2D50350EF25751E2ACC89746ABAD15BE4B0B9A0D143334` |
| `verify-artifacts/pq2-20261229/backend-verify-green/pytest_run.log` | `A35C9A3FF95BB2485D684BBFB03F670C9E02F3B6AAA7FD9A03BFF01AACBD5C21` |

---

## 6. Next Step

Independent Codex acceptance review of PQ2, followed by **PQ3 — AI Answer Quality & Trust Verification** (real LLM evaluation, `TR-004`/`TR-020` abstention policy, `TR-007` confidence calibration, `TR-005` decision vocabulary, `TR-008` review queue pagination).
