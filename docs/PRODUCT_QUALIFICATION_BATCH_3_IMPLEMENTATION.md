# Trulin — Product Qualification Batch 3 (PQ3) Implementation Report

**Date:** 2026-12-30  
**Status:** `PQ3-D3 TYPED VERIFICATION CONTEXT COMPLETE — READY FOR INDEPENDENT ACCEPTANCE` *(Implemented `VerificationContext` & `CitationProvenance` binding every factual metadata field to authoritative server state, added bounded `_split_citation_segments()` closing lowercase/punctuation-led post-citation tails, minimally integrated `chat_service.py` with full D8 PG concurrency requalification, and persisted individual `gcp-act-035`/`gcp-act-036` outcomes. Genuine model-quality evaluation remains `NOT RUN — PROVIDER QUALIFICATION PENDING` under ₹0 budget; not production readiness proof.)*  
**Repository:** `B:\Trulin` (`main`)  
**Baseline `HEAD`:** `4305213ec5c7525fb2e10faab42da5998efad1ef` (PQ1, PQ2, PB1–PB4 independently accepted and committed)  
**Alembic head:** `l9a5b6c7d8e0` (unchanged; zero schema changes)  
**Spend:** ₹0 (remaining founder budget: ₹3,000)

---

## 1. AI Pipeline Inventory (Actual Executable Call Graph)

| Layer | File(s) | Role in Production Request Lifecycle |
| --- | --- | --- |
| API Entrypoints (AI factual/decision answers) | `backend/app/api/v1/chat.py`, `context.py`, `decisions.py`, `mcp.py` | Only routes executing `ChatService`, `ContextRetrievalEngine`, or `DecisionEvaluator`. Strict tenant/workspace membership checks (`active_member`, `workspace_access`, `_get_owned_session`). |
| Orchestration | `backend/app/services/chat_service.py` | Mode detection (`document_qa` vs `action_evaluation`), conversational short-circuit, query rewrite, retrieval, synthesis, wording refiner, `AnswerVerifier`, mid-gen citation revalidation, DB persistence. |
| Query Rewrite | `backend/app/services/context_resolver.py` | Follow-up reformulation with deterministic fallback and 5s timeout. |
| Retrieval & Auth | `backend/app/retrieval/engine.py`, `backend/app/services/policy_agent_access_gate.py`, `backend/app/db/repositories/claim_repository.py` | Hybrid lexical + embedding RRF scoring, `claim_folder_scope(..., current_only=True)`, `ClaimValidity` window checks, active `Document.status`, `ClaimGateEvaluator`, conflict fetch. |
| Synthesis & Refinement | `backend/app/services/policy_answer_synthesizer.py`, `backend/app/services/policy_wording_refiner.py` | Typed Schema v2 `PolicyAnswerContract`, conflict pathways, domain/jurisdiction/exact-fact abstention gates, optional mutation-checked wording refiner. |
| Verification | `backend/app/services/answer_verifier.py` | Inline `[Source X]` validation, multi-currency/date/numeric entity grounding, per-assertion polarity/modality/conditional checks, fail-closed `build_application_abstention()`. |
| Trust Scoring | `backend/app/trust_engine/calculator.py`, `current.py`, `backend/app/services/trust_service.py` | Multi-factor trust score (source, freshness, evidence, consistency, authority, human), tie-safe current score selector, DB status promotion. |
| Decision Governance | `backend/app/decision_engine/evaluator.py` | Threat interceptor (direct + indirect prompt injection), role gating, policy compliance blocks, conflict review (`REVIEW` — see `TR-005` note), SHA-256 audit token persistence. |
| LLM Providers | `backend/app/llm/factory.py`, `base.py`, `mock_provider.py`, `ollama_provider.py`, `openai_provider.py` | Abstracted provider interface; local PQ3 verification used `MockLLMProvider` only (zero paid calls). |
| Frontend Presentation | `frontend/src/components/AgentChatPlayground.jsx`, `frontend/src/utils/verificationDisplay.js` | SSE streaming client, scope/session isolation, fail-closed verification badges (`VERIFIED`, `PARTIALLY_GROUNDED`, `DISPUTED`, `ABSTAINED`, `CLARIFICATION_NEEDED`, `UNVERIFIED`, `HISTORICAL_UNAVAILABLE`). |

---

## 2. Implemented Corrections Summary

All 12 confirmed PQ3 defects (`PQ3-D1`–`PQ3-D12`) were reproduced pre-fix ([pre_fix_repro.json](file:///b:/Trulin/verify-artifacts/pq3-20261230/pre_fix_repro.json)) and fixed minimally; full details in [PRODUCT_QUALIFICATION_BATCH_3_CORRECTIVE_REGISTER.md](PRODUCT_QUALIFICATION_BATCH_3_CORRECTIVE_REGISTER.md):

- **P0 fixes:**
  - `PQ3-D2`: `TrustScoreCalculator` caps `evidence_score=0.15` and `overall<=0.49` when `has_evidence=False`; `TrustService` requires `len(claim.evidence) > 0` before auto-promoting to `VERIFIED`.
  - `PQ3-D5`: `AnswerVerifier.verify()` fails closed (`UNVERIFIED`, `is_verified=False`, `grounding_score=0.0`) on zero citations in **both** `document_qa` and `action_evaluation`.
  - `PQ3-D6`: `DecisionEvaluator.evaluate()` blocks indirect prompt-injection override directives embedded inside retrieved claim text (`it.claim`), and stops inflating authority to `85` merely because a filename contains `"policy"`/`"service"`.
  - `PQ3-D10`: `DecisionEvaluator._retrieve_candidate_claims()` enforces `Document.status == ACTIVE`, `DocumentVersion.is_current == True`, and `Claim.status.in_([ACTIVE, VERIFIED])`.
- **P1 fixes:**
  - `PQ3-D1`: `ChatService.process_user_message()` returns the standard response dict on `input_analysis.input_type == "greeting"` instead of a raw SQLAlchemy ORM object (prevented SSE `/stream` crash).
  - `PQ3-D3`: `AnswerVerifier` now validates multi-currency symbols/codes (`$`, `€`, `£`, `₹`, `USD`, `EUR`, `GBP`, `INR`), ISO dates (`YYYY-MM-DD`), written dates, and quarters (`Q1–Q4 YYYY`) with paired currency/unit matching.
  - `PQ3-D4`: Added optional `document_version_id` and `version_number` to `ContextItemResponse` and chat citation payloads (using safe `getattr` for lightweight test doubles).
  - `PQ3-D7`: Keyed `_EMBEDDING_CACHE` by `(embedding_model, claim_text)` with bounded FIFO cap (`2048`).
  - `PQ3-D8`: Added `ChatService._revalidate_active_citations()` checking active `User.status`, workspace membership, `SOURCES_READ`, active `Document`, and current `DocumentVersion` before persisting citations — abstains fail-closed if changed mid-generation.
  - `PQ3-D9`: `avg_trust` defaults to `0.0` (never fabricated `0.50`) when zero claims are retrieved.
  - `PQ3-D11`: `AgentChatPlayground.jsx` adds `AbortController`, `sessionReqRef`, `detailReqRef`, `activeScopeKeyRef`, synchronous state clearing on org/workspace/user change, and honest error bubble on failed/aborted sends.
  - `PQ3-D12`: `PolicyWordingRefiner` wraps statements inside `<untrusted_evidence_data>...</untrusted_evidence_data>` delimiters with explicit untrusted-data security directive.

*(Preserved without breaking accepted contracts: `TR-005` decision vocabulary drift `REVIEW` vs `REQUIRE_REVIEW` remains documented rather than silently mutating `DecisionEvaluator`'s tested contract.)*

---

## 3. Verification Summary

- **Pre-fix reproduction:** `PRE_FIX_REPRO_EXIT=0` ([pre_fix_repro.json](file:///b:/Trulin/verify-artifacts/pq3-20261230/pre_fix_repro.json)) — reproduced all 12 defects.
- **Canonical backend (`scripts/verify_backend.ps1`, `trulin-verify-pq3b-20261230`, `trulin_test_fresh_2612300850`):**
  - `MIGRATIONS_EXIT=0` (`l9a5b6c7d8e0`, `No new upgrade operations detected.`)
  - `COLLECT_EXIT=0` (`1,706` nodes, `TEST_INVENTORY_SHA256=48B6C631A1DED75B8B95226FB5DEED6B057D9E9EAC8EEF98EA5E1615D3049AFD`)
  - **`PYTEST_EXIT=0` — `1,696 passed, 0 failed, 0 errors, 10 skipped, 7 warnings, 5 subtests passed in 211.05s (0:03:31)`** (`VERIFY_BACKEND_EXIT=0`).
  - *(Intermediate run `trulin-verify-pq3-20261230` surfaced 4 `SimpleNamespace.document_version_id` errors and 1 read-only `/app` `tmp_path` test error — both fixed before the green run above.)*
- **PQ3 Evaluation Corpus & Harness:** `test_pq3_ai_qualification.py` passed `4/4` (`PQ3_CORPUS_EXIT=0`); full metrics in [PRODUCT_QUALIFICATION_BATCH_3_EVALUATION_REPORT.md](PRODUCT_QUALIFICATION_BATCH_3_EVALUATION_REPORT.md) and [pq3_eval_report.json](file:///b:/Trulin/verify-artifacts/pq3-20261230/pq3_eval_report.json).
- **Frontend tests & production build:** `66/66 passed` (`FE_TEST_EXIT=0`), `1,912 modules` built (`FE_BUILD_EXIT=0`), `AgentChatPlayground.jsx` hash stable (`POST MATCH=True`).
- **Real-Chrome AI Copilot E2E (`pq3_copilot_browser_e2e.mjs`, zero route mocks):** **`PQ3_COPILOT_E2E_EXIT=0`, `"pass": true`**, `0` HTTP 5xx / page / console errors (`01_copilot_ws1_verified_and_abstained.png`, `02_copilot_ws2_isolated.png`).
- **Hygiene & cleanup:** `docker_cleanup_listing.txt` (`MATCH_COUNT=0 EXIT=0`); `HEAD=4305213ec5c7525fb2e10faab42da5998efad1ef`; `STAGED=0`; `DIFF_CHECK_EXIT=0`; protected hashes (`CandidateApprovalsStudio.jsx`, `PatternApprovalBoard.jsx`) & 3 PB3 v1 scripts intact; 32-entry manifest at [sha256_manifest.txt](file:///b:/Trulin/verify-artifacts/pq3-20261230/sha256_manifest.txt).

## 4. Open Boundaries
- **Genuine LLM model-quality evaluation (`Category C`):** `NOT RUN — PROVIDER QUALIFICATION PENDING` (authorized budget ₹0).
- **Infrastructure & remaining backlog:** `TR-002`, `TR-003`, `TR-005` (`REVIEW` vs `REQUIRE_REVIEW` contract reconciliation), `TR-006`, `TR-007` (real-provider confidence calibration), `TR-008` (review queue pagination), and **PQ4–PQ6**.

---

## 5. Governance Correctness & Final Integration Closure (2026-12-30)

**Status: `PQ3 GOVERNANCE AND INTEGRATION CLOSURE COMPLETE — READY FOR FINAL INDEPENDENT ACCEPTANCE` (₹0 spent; ₹3,000 remains).**

- Fixed `DecisionEvaluator` ([evaluator.py](file:///b:/Trulin/backend/app/decision_engine/evaluator.py), `36083`, `A0D38B6F...`) with vendor-agnostic credit-only refund (`BLOCK`/`HIGH`) and conditional `"when <cond> is enabled"` access-approval rules (`enabled+absent→BLOCK`, `enabled+present→continue`, `disabled→continue`, `unknown→CLARIFY`, `contradictory→REVIEW`/`HIGH`).
- Hardened golden action-decision scoring ([folder_golden_eval.py](file:///b:/Trulin/backend/tests/eval/folder_golden_eval.py), `14007`, `CC6DEC69...`) to enforce exact match (legacy `REVIEW` → `REQUIRE_REVIEW` only; missing/unknown fails closed) while preserving `google_cloud_golden.json` unmodified.
- Fixed real production reopen-redaction bug discovered by zero-mock Chrome E2E: forwarded `claim_id` & `claim_version` (`document_version_id`) on `DecisionContextItem` in [chat_service.py](file:///b:/Trulin/backend/app/services/chat_service.py) (`55256`, `D578FB4F...`, 2 lines). Frozen D3 verifier & D8 lock files (`answer_verifier.py`, `test_pq3_d3_typed_context.py`, `document_lifecycle.py`, `chat.py`) remain byte-for-byte unchanged.
- Verified: conditional matrix **`7/7`**, unmodified GCP golden **`34/36`** (`false_allow=0, false_block=0, other_mismatch=1` on `036` original `BLOCK` fixture, `gcp-deprec-005` preserved), targeted post-fix **`124/124`** (incl. D8 `A–G`), fresh canonical backend **`2,126 passed, 0 failed, 10 skipped`** (`2,136` collected, `VERIFY_BACKEND_FINAL_EXIT=0`, `l9a5b6c7d8e0`), real Chrome E2E **`14/14` `pass: true` (`route_mock_count: 0`, `0` 5xx/page/console errors)**, Docker cleanup `MATCH_COUNT=0 EXIT=0`.

---

## 6. Conditional Governance Trust-Boundary Closure (2026-12-30)

**Status: `PQ3 CONDITIONAL GOVERNANCE AUTHORITY CLOSURE COMPLETE — READY FOR INDEPENDENT ACCEPTANCE` (₹0 spent; ₹3,000 remains).**

- Removed caller action text and policy claim text as sources of `Access Approval` state or customer approval inside [evaluator.py](file:///b:/Trulin/backend/app/decision_engine/evaluator.py) (`38926`, `8143CADB...`). Added internal-only frozen `OperationalFactEvidence` validating `verified_source`, `condition_name`, `organization_id`, `workspace_id`, `resource_id`, `action_scope`, `revoked`, and `expires_at`.
- No production authoritative source exists in Trulin today; reachable `POST /v1/decisions/evaluate` and `ChatService` paths pass `_verified_operational_facts=None` and fail closed to **`CLARIFY`** (`INSUFFICIENT`, `MEDIUM`). Synthetic unit positive controls (`T8`/`T9`/`036B`/`036C`) are not reachable in production.
- Verified: `T1–T22` + same-org revocation-on-reopen ([test_pq3_governance_authority.py](file:///b:/Trulin/backend/tests/integration/test_pq3_governance_authority.py)), **`4/4`** caller assertion rejection, **`9/9`** scope/expiry rejection, **`6/6`** synthetic unit positive controls, **`34/36`** unmodified GCP golden corpus, **`142/142`** targeted, **`2,144 passed, 0 failed, 10 skipped`** canonical (`2,154` collected, `l9a5b6c7d8e0`), and **`10/10`** focused zero-mock real Chrome E2E (`0` 5xx/page/console errors). All frozen D3/D8/refund/golden/chat/protected files unchanged byte-for-byte.

---

## 7. Mandatory Contract Closure — TR-005 & TR-008 (2026-12-30)

**Status: `PQ3 MANDATORY CONTRACT CLOSURE COMPLETE — READY FOR FINAL INDEPENDENT ACCEPTANCE` (₹0 spent; ₹3,000 remains).**

- **TR-005 / P0-05:** Added centralized `decision_vocabulary.py` & `decisionDisplay.js`. Runtime governance producers (`evaluator.py`, `chat_service.py` 4 literals, `mcp.py`) now emit canonical `REQUIRE_REVIEW`; consumers (`decisions.py`, `audit.py`, `hitl_service.py`, `webhook_service.py`, `mcp_telemetry_service.py`, UI) keep historical `REVIEW` readable/filterable/safeguarded with **zero schema migration** (`String(20)`). Unrelated workflow `REVIEW` states untouched.
- **TR-008:** Replaced unbounded `fetchPages(...&limit=1000)` in `CandidateApprovalsStudio.jsx` with bounded 50-item server-side pages (`limit=51` exact `hasMore`), forwarded `activeWorkspace` from `ContextCuratorStudio.jsx`, added synchronous scope reset, `AbortController` + generation guard, accessible `Previous`/`Next` footer, retryable error state (`retryPageIndex`), and post-mutation refresh.
- **Verified:** Targeted **`161/161`** (incl. `1,053`-claim equal-timestamp walk + real persisted action revocation), canonical **`2,148 passed, 0 failed, 10 skipped`** (`2,158` collected, `l9a5b6c7d8e0`), frontend **`73/73`** & **`1,914` modules**, zero-mock Chrome E2E **`pass: true` (`0` 5xx/page/console errors)**, GCP golden **`34/36`**. PQ4 fact gate, `TR-007`, and `Category C` remain pending.

---

## 8. B11 Final Component Verification — Failure & Retry (2026-12-30)

**Status: `PQ3 B11 VERIFICATION COMPLETE — READY FOR FINAL INDEPENDENT ACCEPTANCE` (verification-only; ₹0 spent; ₹3,000 remains; zero defects discovered; executable source unchanged byte-for-byte).**

- Mounted the actual [CandidateApprovalsStudio.jsx](file:///b:/Trulin/frontend/src/components/CandidateApprovalsStudio.jsx) (`76066`, `EC4ECF68...`) in headless system Chrome via [candidate_approvals_b11_retry.mjs](file:///b:/Trulin/frontend/e2e/candidate_approvals_b11_retry.mjs) (Vite `createServer` virtual mount + controlled `page.route('**/v1/**')` boundary; distinct from the retained zero-mock full-stack Chrome E2E).
- Verified exact request sequence `offset=0&limit=51 -> 200`, `offset=50&limit=51 -> 503` (controlled failure on `Next`), `offset=50&limit=51 -> 200` (retry success on `Retry`) for both unfiltered (`62` rows) and `document_id`-filtered (`57` rows) scopes: page-1 rows/identities and `Page 1` index preserved on failure with honest error + `Retry` and loading cleared; retry preserved `offset=50`, `limit=51`, `organization_id`, `document_id`, and `Authorization`, advancing cleanly to `Page 2` with exact page-2 rows and cleared error/loading.
- Verified `6/6` assertion sensitivity checks, focused component test **`B11_EXIT=0`**, and full frontend unit suite **`73/73 passed` (`FE_TEST_EXIT=0`)**. Retained production build (`1914 modules`, `27.21s`) and backend suites remain applicable (zero executable/build/dependency/backend edits). Evidence in `verify-artifacts/pq3-b11-final-20261230/`.
- Limitation: controlled network-boundary failure injection (not live backend fault injection); does not claim independent acceptance or production readiness.
