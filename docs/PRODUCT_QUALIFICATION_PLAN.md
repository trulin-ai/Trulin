# Trulin — Product Qualification Plan (PQ1–PQ6)

**Date:** 2026-12-29
**Repository:** `B:\Trulin` (`main`, baseline `3fb48d14cf1ed9d1db5e7e038a0083c039e6d3fe`)
**Total remaining project budget:** ₹3,000 (PQ1 expenditure: **₹0**)
**Status:** Active — PQ1 executed locally; production readiness is **not** claimed.

---

## Purpose

Completed engineering batches (PB1–PB4, security closure TR-014/015/018/019, Live Connectors completion, MCP Agent Hub completion) established strong local engineering foundations. **Local engineering acceptance does not establish production readiness.** Product Qualification turns those subsystems into a verified, honest, reliable product across real customer journeys before launch.

## Qualification Stages

| Batch | Focus | Primary Scope & Authoritative Findings | Exit Gate | Budget Guidance |
| --- | --- | --- | --- | --- |
| **PQ1** *(this batch)* | **Functional completeness & product honesty** | End-to-end local journeys A–G against disposable PostgreSQL 16 + live FastAPI (lifespan/worker/scheduler) + production `frontend/dist` in real Chrome. Fix P0/P1 and adjacent P2 defects (mobile sign-in clipping, fabricated SOP fallback, fake trust/hash/metrics, abstention-as-revocation bug). Build initial Qualification Matrix. | All safely resolvable P0/P1/P2 defects fixed & reproduced before/after; canonical backend suite & frontend suite/build green; browser tour clean with 0 HTTP 5xx / page errors / console errors. | ₹0 |
| **PQ2** | **Document processing & evidence integrity** | Raw DOCX preview MIME/disposition headers (`backend/app/api/v1/documents.py:1675-1681`), durable object storage & restore drill (**TR-002**), atomic multi-instance ingestion job leases & recovery (**TR-003**), truthful ingestion completion/degraded states (**TR-001**), version comparison UI, and broader PDF/DOCX/XLSX/PPTX fixture qualification (resolve absent-corpus skipped tests). | Uploaded files survive container replacement; forced timeout/failure at any ingestion stage never yields false `READY`; raw DOCX renders inline safely with `nosniff`; competing workers process jobs exactly once. | ₹0 (local MinIO/volume) |
| **PQ3** | **AI answer quality & trust verification** | Real LLM provider evaluation against labeled golden QA/conflict/abstention corpus; citation-verification failure abstention policy (**TR-004**, **TR-020**); confidence calibration without arbitrary floors (**TR-007**); canonical public decision vocabulary reconciliation (`REVIEW` vs `REQUIRE_REVIEW`, **TR-005**, P0-05); review queue pagination (**TR-008**). | Quantified precision/recall/abstention/hallucination metrics on real provider; zero unsupported factual leakage on verification failure; consistent `ALLOW/REQUIRE_REVIEW/BLOCK/CLARIFY` contract across API/UI/MCP. | Small bounded API budget (founder-approved) |
| **PQ4** | **Real integrations & governed execution** | Live provider qualification for all 6 live-flagged connectors (GitHub, Jira, Slack, Confluence, PostgreSQL, MongoDB Atlas); resolve **MongoDB production blocker** (replica-topology-aware controlled egress + Atlas TLS); distributed sync locks (**TR-006**); align MCP token `workspace_id` contract (`ws_<hex>` governance slug vs root-folder `UUID`); decide/build real external MCP proxy execution beyond fail-closed simulation. | Every claimed live connector completes sync, incremental update, deletion protection, credential rotation, and disconnect against real sandboxes; zero secret leaks; real governed action test under explicit founder sandbox. | Free-tier sandboxes / ₹0 where possible |
| **PQ5** | **Production security & infrastructure** | Full dependency lockfile/reproducibility (**TR-010**); explicit migration discipline & removal of masked dev fallbacks (**TR-011**, **TR-013**, P0-07); production deployment rehearsal (TLS, secrets rotation, backup/restore drill, alerting, real webhook delivery SLO); founder decisions on `AuthLandingView` Google-only vs email/password fallback and `DemoSeederService` auto-seeding on public signup. | Reproducible clean build; restore drill verified; external security checklist passed; zero critical/high open findings. | Free/minimal staging infra |
| **PQ6** | **Customer onboarding & launch acceptance** | End-to-end pilot customer UAT across personas (admin, reviewer, compliance_officer, auditor, developer, viewer); responsive layout audit across all secondary studios (beyond landing page); incremental `App.jsx` modularization (**TR-012**); legal/privacy/SLA copy check (remove any remaining unverified claims); go-live approval. | Real pilot cohort completes onboarding -> upload -> grounded answer -> governance review -> audit export without blocker defects; founder launch sign-off. | ₹0 |

## Adjustments Relative to Proposed Boundaries

1. **Product honesty & abstention visibility moved into PQ1:** Live E2E inspection revealed fabricated empty-state metrics (`100%` / `8.5 ms` in `audit.py`, `citation_accuracy: 1.0` in `quality_monitor.py`), fabricated OP-204 fallback document text (`SmartDocumentCanvas.jsx`), fabricated Asset 360° trust/hash/draft numbers (`VisualLineageGraph.jsx`), unverified `< 50ms Async` webhook SLA (`WebhookSettingsModal.jsx`), clipped mobile Sign-In (`AuthLandingView.jsx`), and abstained chat responses mis-rendered as revoked access (`chat.py`). All were fixed directly in PQ1.
2. **Governance workspace slug vs MCP token root-folder UUID mismatch flagged for PQ4:** `POST /v1/mcp/tokens` intentionally requires a `folders.id` root UUID (`mcp.py:1013-1037`), whereas `GET /v1/organizations/{id}/workspaces` returns string IDs (`ws_<hex>`). Recorded without weakening `mcp.py`'s existing security invariant.
3. **Raw DOCX MIME/disposition (`documents.py:1675-1681`) kept in PQ2:** Structured-text fallback works; changing binary response MIME/disposition requires dedicated security/header review alongside PQ2 document handling.
4. **PQ2 local scope vs TR-002/TR-003 infrastructure qualification (2026-12-29 clarification):** PQ2 local qualification verifies secure inline DOCX preview (`PQ2-D1`), version-isolated ingestion (`PQ2-D2`), atomic version-bound canonical publication (`PQ2-D3`), worker-safe permanent deletion (`PQ2-D4`), and local persistent-volume behavior on disposable PostgreSQL 16. **Multi-host durable object storage / container-replacement restore drill (TR-002)** and **cross-host lease/failover qualification (TR-003)** are **NOT** satisfied by local single-host checks and remain explicitly open for PQ5/infrastructure qualification.
5. **Founder product decisions kept explicit (not unilaterally changed):**
   - `AuthLandingView.jsx` currently offers Google Sign-In only (no email/password login toggle on landing view; `SignInModal.jsx` supports email/password).
   - `POST /v1/auth/register` invokes `DemoSeederService.seed_starter_knowledge()` and silently swallows errors (`auth.py:139-147`).

## Non-Goals / Guardrails

- No production readiness claim from PQ1 alone.
- Zero paid services, zero production DB access, zero external provider calls in PQ1.
- Preserve protected frontend components (`CandidateApprovalsStudio.jsx`, `PatternApprovalBoard.jsx`) byte-for-byte unless explicitly authorized.
- Preserve all accepted PB1–PB4 and security-closure invariants.
