# Trulin — Product Qualification 1 (PQ1) Implementation Report

**Date:** 2026-12-29
**Status:** LOCALLY VERIFIED — READY FOR INDEPENDENT ACCEPTANCE (not production readiness proof)
**Repository:** `B:\Trulin` (`main`)
**Baseline `HEAD`:** `3fb48d14cf1ed9d1db5e7e038a0083c039e6d3fe`
**Alembic head:** `j7e3f4a5b6c8` (no schema/migration changes)
**Spend:** ₹0 (remaining project budget: ₹3,000)

---

## 1. Deliverables & Companion Docs

- Qualification roadmap (PQ1–PQ6): [PRODUCT_QUALIFICATION_PLAN.md](PRODUCT_QUALIFICATION_PLAN.md)
- Feature qualification matrix: [PRODUCT_QUALIFICATION_MATRIX.md](PRODUCT_QUALIFICATION_MATRIX.md)
- Updated status tracker: [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md)

### Matrix Summary (22 capabilities)

| Classification | Count | Capabilities |
| --- | ---: | --- |
| `FUNCTIONAL AND VERIFIED` | 8 | Setup wizard & invites, multi-workspace RBAC, roles/viewer restrictions, folder navigation, PB4 slim list & full reader, Home Overview metrics, HITL & SoD, navigation/modals/logout/responsive landing |
| `PARTIALLY IMPLEMENTED` | 4 | Public registration/auth landing, document upload/worker ingestion (TR-001/002/003 open), raw DOCX inline preview (`documents.py:1675-1681`), MCP token workspace contract (`folders.id` UUID vs `ws_<hex>`) |
| `IMPLEMENTED BUT UNVERIFIED` | 4 | Document version comparison & deletion UI, conflict/review queue UI (TR-005/008 open), compliance dossier/audit export, webhooks live delivery |
| `SIMULATED OR MOCKED` | 3 | Claim extraction (mock engine), AI Copilot QA (mock LLM), external MCP 3rd-party proxy tools (badged `Simulated`) |
| `EXTERNAL QUALIFICATION REQUIRED` | 2 | Google OIDC live round-trip, Live Connectors (6 live-flagged providers; MongoDB production-blocked) |
| `NOT IMPLEMENTED` | 1 | Dedicated Agent CRUD lifecycle |
| `BROKEN` | 0 | All P1/P2 defects reproduced during PQ1 were resolved |

*(Count note: the matrix contains 22 feature rows: `8 + 4 + 4 + 3 + 2 + 1 = 22`; `0` remain `BROKEN`.)*

---

## 2. Defects Discovered & Corrected (PQ1-D1 through PQ1-D8)

| ID | Severity | File(s) | Reproduction & Root Cause | Fix & Regression Evidence |
| --- | --- | --- | --- | --- |
| **PQ1-D1** | **P1** | [AuthLandingView.jsx](file:///b:/Trulin/frontend/src/components/AuthLandingView.jsx) | Live Chrome `390×844` clipped the entire Sign-In button off-screen (`x: 465`, `in_viewport: false`; `02_landing_mobile.png`) due to fixed `gridTemplateColumns: '400px 1fr'` + `overflow: 'hidden'`. | Added `@media (max-width: 768px)` single-column stack placing the Sign-In card first (`order: 1`), `overflowY: 'auto'`. Verified live (`A1-MOB`: `x: 39, y: 159.8125, w: 312, h: 48, in_viewport: true`, `01_landing_mobile_fixed.png`) + `pq1ProductHonesty.test.js`. |
| **PQ1-D2** | **P1** | [SmartDocumentCanvas.jsx](file:///b:/Trulin/frontend/src/components/SmartDocumentCanvas.jsx) | Returned fabricated hardcoded `# AeroVelo Logistics Global — OP-204` SOP text whenever `rawOriginalText` and `documentNode.data.content_uri` were empty (lines 548–550). | Removed fabricated SOP fallback; displays honest message `"Document content is unavailable for preview..."`. Covered by `pq1ProductHonesty.test.js`. |
| **PQ1-D3** | **P2** | [VisualLineageGraph.jsx](file:///b:/Trulin/frontend/src/components/VisualLineageGraph.jsx) | Hardcoded default SHA-256 `'e8f7a912...'` (line 2683), fabricated `trustPercent = activeConflicts === 0 ? 98 : ...` (line 2686), hardcoded `Simulated Trust: 98% (+14%)` & `AI Grounding: 100% Safe` draft banner (lines 4359–4361), and narrow `doc?.versions?.[0]?.content_uri` fetch (line 2157). | Replaced fake hash with `'Unavailable'` (hiding copy button), computed trust from real numeric claim scores (`'—'` / `'No scores yet'` when absent), replaced draft numbers with `"Draft preview — trust and grounding recalculate after saving"`, and read `doc?.content_uri \|\| currentVer?.content_uri \|\| doc?.versions?.[0]?.content_uri`. Covered by `pq1ProductHonesty.test.js`. |
| **PQ1-D4** | **P2** | [HomeOverview.jsx](file:///b:/Trulin/frontend/src/components/HomeOverview.jsx) | Displayed `Decision Safety: 100%` (`9ms avg latency • 0 blocked`) on fresh empty orgs (`allowRatePct ?? citationAccuracyPct ?? 100`) plus identical decorative ascending `<MiniSparkline>` curves on all 4 KPI cards (`03_setup_gate_or_home.png`). | Gated `allowRatePct`/`avgLatencyMs` on `totalDecisions > 0`, defaulted `overallSafetyPct` to `null` (`'—'` / `'No audited decisions yet'`), removed `<MiniSparkline>` curves, and clarified empty attention text when `documentsCount === 0`. Verified live (`UI-HOME`: `02_home_overview_fixed.png`) + `pq1ProductHonesty.test.js`. |
| **PQ1-D5** | **P2** | [WebhookSettingsModal.jsx](file:///b:/Trulin/frontend/src/components/WebhookSettingsModal.jsx) | Hardcoded `< 50ms Async` latency SLA claim shown with `0` configured webhooks / `0` delivery logs. | Replaced with honest `Dispatch Mode: Async Queue`. Verified live (`UI-WH`: `07_webhooks_fixed.png`) + `pq1ProductHonesty.test.js`. |
| **PQ1-D6** | **P2** | [audit.py](file:///b:/Trulin/backend/app/api/v1/audit.py) | `GET /v1/audit/summary` returned hardcoded `allow_rate_pct=100.0` and `avg_latency_ms=8.5` when `total == 0`. | Changed to `allow_rate_pct=0.0` and `avg_latency_ms=0.0` while preserving existing contract `cryptographic_token_verified=True` (asserted by `test_audit_trail.py:20`). Covered by [test_pq1_audit_empty_summary.py](file:///b:/Trulin/backend/tests/integration/test_pq1_audit_empty_summary.py). |
| **PQ1-D7** | **P1** | [chat.py](file:///b:/Trulin/backend/app/api/v1/chat.py) | Reopening a chat containing a server-generated abstention (`mode="document_qa"`, `contract_status="ABSTAINED"`, `is_abstention=True`, 0 citations) mis-redacted it as `"[Content withheld: underlying workspace or evidence access has been revoked.]"` (`06_ai_copilot_ws1.png`). | Added narrow `is_scoped_abstention` exemption requiring `mode=="document_qa"`, `contract_status=="ABSTAINED"`, `is_abstention is True`, and `not has_evidence_refs` (still requiring valid `msg_ws` in `allowed_workspaces` & `visible`). Preserves `test_unreferenced_nonconversational_assistant_remains_fail_closed`! Verified live (`UI-CHAT`: `06_ai_copilot_ws1.png`) + `test_pq1_audit_empty_summary.py`. |
| **PQ1-D8** | **P2** | [quality_monitor.py](file:///b:/Trulin/backend/app/services/quality_monitor.py) | `QualityMonitorService.get_summary()` returned `citation_accuracy: 1.0` when `total == 0` or `cited_events == 0`, causing fresh orgs to still display `Decision Safety: 100%`. | Return `None` when `total == 0` or `cited_events == 0`. Covered by `test_pq1_audit_empty_summary.py` and live Chrome `UI-HOME`. |

---

## 3. Remaining Blockers & Backlog (Not Solved in PQ1)

- **PQ1 finding (recorded, not weakened):** `POST /v1/mcp/tokens` intentionally requires `workspace_id` to be a root `folders.id` UUID (`mcp.py:1013-1037`), while `GET /v1/organizations/{id}/workspaces` returns string IDs (`ws_<hex>`). Creating an org-scoped token (`workspace_id: null`) succeeded cleanly (`TOK_CREATE=OK`, `RAW_LEAKED=False`, `DEL_STATUS=200`). Align UI/contract in **PQ4**.
- **PQ2 backlog:** Raw DOCX preview MIME/disposition (`documents.py:1675-1681`), `TR-001` truthful ingestion stages, `TR-002` durable object storage, `TR-003` multi-instance job leases, full UI version comparison, absent-corpus skipped tests.
- **PQ3 backlog:** Real LLM answer quality & calibration (`TR-004`, `TR-007`, `TR-020`), canonical decision vocabulary (`TR-005`, P0-05), review queue pagination (`TR-008`).
- **PQ4 backlog:** Real provider qualification for all 6 live connectors (GitHub, Jira, Slack, Confluence, PostgreSQL, MongoDB Atlas), **MongoDB production blocker**, distributed sync locks (`TR-006`), real external MCP proxy execution, dedicated Agent CRUD.
- **PQ5/PQ6 / founder decisions:** `AuthLandingView` Google-only vs email/password toggle, `DemoSeederService` auto-seeding + swallowed exceptions on public signup (`auth.py:139-147`), `TR-010` full lockfile, `TR-011/013` migration discipline, `TR-012` `App.jsx` modularization, secondary-screen responsive audit.

---

## 4. Verification Evidence

### A. Live Chrome E2E (`pq1_browser_e2e_v3.mjs`, real `frontend/dist` + live `pq1-backend` + `trulin_pq1`, 0 route mocks)

- **Result:** **`10/11 PASS`**, `http_5xx=0`, `unexpected_4xx=0`, `page_errors=0`, `console_errors=0`.
  - `[PASS] A1-MOB`: Mobile `390×844` Sign-In button inside viewport (`x:39, y:159.81, w:312, h:48`).
  - `[PASS] A2`: Register, setup wizard, token rotation, 2 workspaces (`ws_25ba969ace1e`, `ws_32da63dfa523`).
  - `[PASS] A3`: Pending invite accepted; viewer HITL `403`, bootstrap omits `pending_hitl_count`, cross-org `403`.
  - `[PASS] UI-HOME`: Fresh org shows `—` & `No audited decisions yet` (zero fake `100%` or sparklines).
  - `[PASS] B1-C1`: Real worker upload → `READY`, PB4 slim list omits `content_uri`, detail has full body, WS2 sees `0` docs, `4` claims extracted.
  - `[PASS] D1`: Grounded chat + out-of-scope abstention (`mock` LLM).
  - `[FAIL] F1` *(expected contract mismatch documented above)*: `POST /v1/mcp/tokens` rejected `ws_<hex>` string with `400 Invalid workspace_id`; verified separately with `workspace_id=null`: `TOK_CREATE=OK RAW_LEAKED=False DEL_STATUS=200`.
  - `[PASS] UI-DOCS`: `DocumentReader` renders real policy text (zero `OP-204` fabrication).
  - `[PASS] UI-CHAT`: Shows both grounded refund answer AND honest abstention card (zero false revoked-access message).
  - `[PASS] UI-WH`: `WebhookSettingsModal` shows `Async Queue` (zero `< 50ms Async`).
  - `[PASS] UI-LOGOUT`: Real UI Sign Out clears `ctl_token` + `ctl_refresh_token`; `/v1/auth/me` returns `401`.
- Prior runs retained for before/after proof: [pq1_browser_report.json](file:///b:/Trulin/verify-artifacts/pq1-20261229/pq1_browser_report.json), [pq1_browser_report_v2.json](file:///b:/Trulin/verify-artifacts/pq1-20261229/pq1_browser_report_v2.json), [pq1_browser_report_v3.json](file:///b:/Trulin/verify-artifacts/pq1-20261229/pq1_browser_report_v3.json).

### B. Frontend Tests & Production Build

- **`npm.cmd test`:** **`59 passed, 0 failed`** (`942.52 ms`, `NPM_TEST_EXIT=0`, includes new `pq1ProductHonesty.test.js`).
- **`npm.cmd run build`:** **`1,911 modules transformed in 24.00s`**, `NPM_BUILD_EXIT=0` (`index-BTPjJ7ga.js` `241.86 kB` raw / `61.65 kB` gzip; `VisualLineageGraph` `274.41 kB` raw / `66.83 kB` gzip).

### C. Canonical Backend Verification (`scripts/verify_backend.ps1`, `trulin-verify-pq1f-20261229`, `trulin_test_fresh_2612291445`)

- `MIGRATIONS_EXIT=0` (`No new upgrade operations detected.`, head `j7e3f4a5b6c8`).
- `COLLECT_EXIT=0` (`1,685` nodes, `TEST_INVENTORY_SHA256=EB82CB9BA0164869FA22A6AF10AC3F33BAF0EDD4A7A281D0C9F67A8DD4EA5B3C`).
- **`PYTEST_EXIT=0` — `1,675 passed, 0 failed, 0 errors, 10 skipped, 6 warnings, 5 subtests passed in 145.20s (0:02:25)`**.
- *(Intermediate run `trulin-verify-pq1-20261229` caught `test_audit_trail.py:20` and `test_chat_workspace_scoped_serialization.py:168`, leading to the tightened PQ1-D6/D7 fixes above before the clean green `1,675 passed` run.)*
- Fingerprints ([fingerprint.txt](file:///b:/Trulin/verify-artifacts/pq1-20261229/backend-verify-final/fingerprint.txt)):
  - `GIT_STATUS_SHA256=D1FCE68DED4D18659E8C0838A243E1CCC2AA8912DB2110F00F68F98F8EE30B53`
  - `EXEC_SOURCE_SHA256=88EBDB09079D637921A53DB63E0B39F2A8981B5DCD7B1A74886623423123DB8D` (`files=421`)
  - `TEST_FIXTURE_SHA256=327FAFA03E6C61D23FAE17B28C974B19192F2359B27BF2126A6D1E62C89FF1DC` (`files=980`)
  - `TEST_DOCS_SHA256=C4950FBFDABA6DAEC47F185DFD8416DBC2DAF184CD3C951ACA104A277C1D7CA2` (`files=71`, pre-doc-update)
  - `DEPENDENCY_SHA256=5E6A9324345E33A3897DDF4EA27B1D312483E0EF789BF56C50091C7F514FC895` (`files=13`)
  - `SOURCE_CONTENT_SHA256=E2120CA4A10D8F484DFAE7B76CA07405CB5784B7BB0CA37D16AF85ED674E098D` (`files=1485`, pre-doc-update)

---

## 5. Cleanup, Hygiene & SHA-256 Manifest

- **Docker cleanup ([docker_cleanup_listing.txt](file:///b:/Trulin/verify-artifacts/pq1-20261229/docker_cleanup_listing.txt)):** `CONTAINERS_MATCH=0`, `NETWORKS_MATCH=0`, `VOLUMES_MATCH=0`, `IMAGES_MATCH=0`, `MATCH_COUNT=0`, `EXIT=0`.
- **Hygiene:** `HEAD=3fb48d14cf1ed9d1db5e7e038a0083c039e6d3fe`; `STAGED=0`; `TOKEN_FILES_COUNT=0`; `git diff --check` exit `0`.
- **Protected frontend hashes (unchanged byte-for-byte):**
  - `CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`
  - `PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`
- **Untracked PB3 v1 scripts preserved:** `analyze_pb3.py`, `bench_pb3.mjs`, `verify_pb3_browser.mjs`.

| File / Artifact | SHA-256 |
| --- | --- |
| `backend/app/api/v1/audit.py` | `5BB36882312B7A60B10496DADC1897B66DD54717828A9A8958EDD292B00D4F4B` |
| `backend/app/api/v1/chat.py` | `7C32A1E906DB8F5110719B63E3026933BB8D3B48A296BB3B75DEBAD43EB9BF46` |
| `backend/app/services/quality_monitor.py` | `A6CCCE38576ECB02B004AFAFF903365AA6B2047AD159C10FBEF7FF73DB494521` |
| `backend/tests/integration/test_pq1_audit_empty_summary.py` | `01831A28BD2AFD34A1E30F2D51FC4958FA6ABBF646C4A5B0AA89498A5177E0AD` |
| `frontend/src/components/AuthLandingView.jsx` | `ABF9F282E67ECC81FF3B19F99F3252B35D7B8E07C92D54FC60DE438DBF966ACE` |
| `frontend/src/components/HomeOverview.jsx` | `5013D0E005D21F96D39C5E6AC2BF57A85349E642F95A722D901FB0FB695FF9EC` |
| `frontend/src/components/SmartDocumentCanvas.jsx` | `F3A3BAAA3DC49F27A6670058910DD9E9FCB82D01400859D12EB562BFC82FC817` |
| `frontend/src/components/VisualLineageGraph.jsx` | `50385CA7AD1DC1955E34356C6B19793C97AAB171B1C567AE6AA7537831D40624` |
| `frontend/src/components/WebhookSettingsModal.jsx` | `6C50C8194137453E8E1B89CC07C426DE1DF3E954BB5B18D1D5E6A3F09A982E44` |
| `frontend/src/utils/pq1ProductHonesty.test.js` | `A1CDBAE40249C1A0872A7ECAEDAD2272A1C9E2FEE4815DC4C8A3179F9A6014C4` |
| `frontend/package.json` | `986DB5B49E9C8EEA596BE9D294EA50E4B360E3F72142930D5711B3EB782B17EF` |
| `verify-artifacts/pq1-20261229/pq1_browser_e2e_v3.mjs` | `4F5A322EF8A87C3DD4E2FC97C8F40DD5DF71E421972830E318A539AEC6D6057A` |
| `verify-artifacts/pq1-20261229/pq1_browser_report.json` | `CB73CB6AE3B50C090050AD86314CC8EC42D672B39823299F2067A69643DBF605` |
| `verify-artifacts/pq1-20261229/pq1_browser_report_v2.json` | `C979F37498D5A63CFCAE5F17257A809F28304948CD6D65C912F71FA3316051A4` |
| `verify-artifacts/pq1-20261229/pq1_browser_report_v3.json` | `0331436274F7ED8AADAF54CC232629D822573C3F2BD4F0B556DD83D774E8F5AF` |
| `verify-artifacts/pq1-20261229/docker_cleanup_listing.txt` | `7C1459D7653D96FF53F797B2874B3CA03A32E161D0A751532AB438DEA6F08D34` |
| `verify-artifacts/pq1-20261229/backend-verify-final/fingerprint.txt` | `C8381C6FCB19CB4AAD7DA528D96778BE404C8330800554A3BBD0A88D097232C6` |
| `verify-artifacts/pq1-20261229/backend-verify-final/migrations.log` | `9DDFF80B25D36BD1DE3DD33B07351F85E52C0A247FD92D64B80BE4E0B6488CB3` |
| `verify-artifacts/pq1-20261229/backend-verify-final/pytest_run.log` | `94D0CDA28B0BE8EB9C69ABC7FC0E0B4B4721F96DDC06CFECF6A680F3B2A0FDDD` |

---

## 6. Recommended Next Qualification Batch

**PQ2 — Document Processing & Evidence Integrity:** Fix raw DOCX inline MIME/disposition (`documents.py:1675-1681`), qualify durable upload storage (**TR-002**), atomic multi-instance job leases/recovery (**TR-003**), truthful ingestion stage completion (**TR-001**), version replacement/diff UI, and resolve absent-corpus document tests.
