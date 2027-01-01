# Trulin — Product Qualification Batch 4 Plan (PQ4-B, PQ4-C, PQ4-D)

**Date:** 2026-12-30  
**Repository:** `B:\Trulin` (`main`, baseline `0b3ada86000e370d6a6e59c3c88777988600014e`)  
**Audit Basis:** [PRODUCT_QUALIFICATION_BATCH_4_AUDIT.md](PRODUCT_QUALIFICATION_BATCH_4_AUDIT.md)  
**Authorized Spend:** ₹0 (remaining project budget: ₹3,000)  
**Status:** Proposed — awaiting founder scope approval before implementation begins.

---

## 1. Mandatory PQ4 Exit-Criteria Reconciliation

| Category | Requirement IDs | Scope & Gate | Local vs External |
| --- | --- | --- | --- |
| **A. Mandatory Local Qualification** | `Q4-01`, `Q4-02` (local controls), `Q4-03`, `Q4-04`, `Q4-05`, `Q4-06`, `Q4-08`, `Q4-09`, `Q4-10`, `Q4-11`, `Q4-12`, `Q4-13` | Fix `PQ4-D01`..`PQ4-D05`, `PQ4-D07`..`PQ4-D09`; verify cross-tenant/cross-workspace, webhook HMAC+encryption, HITL durability & SoD/expiry/binding, permit `ws_id`/revocation, and live-backend Chrome integration workflows. | **Local disposable PG + loopback fixtures + real Chrome (₹0)** |
| **B. Genuine External-Provider Qualification** | `Q4-14` (GitHub, Jira, Confluence, Slack, PostgreSQL, MongoDB Atlas) | Live sandbox sync, incremental update, deletion protection, credential rotation, disconnect, rate limits, and MongoDB replica-topology/TLS validation. | **External sandboxes + founder-provided test credentials** (blocked at ₹0/no credentials; do not mark passed from local mocks) |
| **C. Future Feature Activation Prerequisites** | `Q4-07` (Authoritative Operational Facts), live external MCP proxy execution | Do **not** activate positive conditional `ALLOW` or real external third-party tool execution until qualified server-authorized source adapters exist and pass PQ4-C/founder gate. | Founder product & integration decision |
| **D. PQ5 Production Infrastructure** | `TR-002`, `TR-003`, `TR-006` (multi-host failover), `TR-010`, `TR-011`, `TR-013`, Google OIDC live IdP test, VPC egress firewall for MongoDB | Multi-host failover, backup/restore drills, locked dependencies, deployment TLS/secrets rotation. | PQ5 staging infrastructure |
| **E. Optional Improvements** | `PQ4-D10` (dedicated `/v1/agents` CRUD), `PQ4-D11` (legacy stub cleanup) | Nice-to-have maintainability/UX; not launch blockers unless founder prioritizes. | Optional |

---

## 2. PQ4 Qualification Matrix (`Q4-01` – `Q4-14`)

- **Q4-01:** MCP workspace-token contract (`ws_<hex>` vs root-folder UUID + UI selector) — **PQ4-B corrective pass complete (`PQ4-D01`, pending re-review)**
- **Q4-02:** Connector auth & credential security (SSRF, DNS pinning, rotation, binding, MongoDB TLS/replica blocker) — Locally strong; **MongoDB contained fail-closed (`PQ4-D06`, prod egress blocked)**
- **Q4-03:** Connector configuration & error handling — Locally hardened; legacy stubs (`PQ4-D11`)
- **Q4-04:** Synchronization, pagination & recovery (GitHub/Jira/Confluence/Slack/PG/Mongo) — Locally accepted; live pending
- **Q4-05:** Evidence freshness & source revocation — Locally accepted; cross-workflow regression in PQ4-D
- **Q4-06:** Agent identity & permission boundaries — `mcp_agent_tokens` strong; no `/v1/agents` CRUD (`PQ4-D10`)
- **Q4-07:** Authoritative operational facts — Fail-closed `CLARIFY`; **no prod producer** (activation gated)
- **Q4-08:** Human approval & escalation integrity — **PQ4-C implemented & locally verified (`PQ4-D04`, `PQ4-D07`, pending independent review)**
- **Q4-09:** Permit issuance, expiry & replay protection — **PQ4-C implemented & locally verified (`PQ4-D05`, `PQ4-D07`, pending independent review)**
- **Q4-10:** Governed execution & audit integrity — Pre-dispatch durable intent & recovery strong; external proxy disabled/fail-closed
- **Q4-11:** Webhook delivery & failure recovery — **Locally fixed in PQ4-B (`PQ4-D02`, `PQ4-D03`, `PQ4-D08`, pending review)**
- **Q4-12:** Integration UI & error transparency — `[object Object]` fixed; workspace-token UI implemented (`PQ4-D01`); 6 live provider icons bundled offline (`PQ4-D09`)
- **Q4-13:** End-to-end governed agent workflows — Planned in PQ4-D
- **Q4-14:** Genuine external-provider qualification — **Blocked pending founder sandboxes/credentials**

---

## 3. Proposed Bounded Implementation Batches

### Batch PQ4-B — Integration, Webhook & MCP Workspace-Token Contract Corrections
- **Scope / Findings:** `PQ4-D01` (MCP workspace-token contract + UI selector), `PQ4-D02` (exact-byte webhook HMAC signing), `PQ4-D03` (encrypt `WebhookSubscription.secret_token`), `PQ4-D08` (stream-bound webhook response + `X-CTL-Event-ID` header + bounded failure handling), optional `PQ4-D09` (local icons for 6 live providers).
- **Expected files:** `backend/app/api/v1/mcp.py`, `backend/app/services/webhook_service.py`, `backend/app/api/v1/webhooks.py`, `backend/app/db/models/webhook.py` (+ forward Alembic migration only if column/length change needed for encrypted envelope), `frontend/src/components/McpIntegrationStudio.jsx`, `frontend/src/components/ConnectorIcon.jsx` (if included).
- **Required tests:** Loopback webhook receiver verifying `X-CTL-Signature` matches raw wire bytes + encrypted DB rest storage + response-size cap; persisted MCP token creation for org-scoped, valid workspace-scoped, invalid slug, and cross-workspace rejected cases; frontend UI test for workspace-scoped token selector.
- **Stop condition:** Do not alter accepted PQ3 D3/D8, `CandidateApprovalsStudio.jsx`, or existing connector security policy.
- **Complexity:** Medium (estimated 1 bounded pass).

### Batch PQ4-C — Governed Agent, HITL Durability & Permit Revocation Corrections
- **Scope / Findings:** `PQ4-D04` (remove silent HITL in-memory fallback / persist durably in DB tx), `PQ4-D05` (reject workspace-scoped permit when verifier passes `workspace_id=None` + unconsumed-permit revocation check), `PQ4-D07` (HITL `expires_at`, action/policy/evidence-hash binding, agent-owner SoD check). Keep `OperationalFactEvidence` fail-closed (`CLARIFY`) — do **not** fabricate an authoritative producer.
- **Expected files:** `backend/app/services/hitl_service.py`, `backend/app/api/v1/hitl.py`, `backend/app/db/models/hitl_escalation.py` (+ forward migration if adding `expires_at`/hash columns), `backend/app/services/mcp_middleware_service.py`, `backend/app/api/v1/mcp.py`.
- **Required tests:** DB-failure HITL persistence refusal, expired/revoked approval rejection, changed-action/policy/evidence invalidation, agent-owner SoD rejection, permit `workspace_id=None` rejection, unconsumed-permit revocation after token revoke / permission drop.
- **Stop condition:** Zero activation of positive conditional `ALLOW` without qualified external source; zero real external execution.
- **Complexity:** Medium (estimated 1 bounded pass).

### Batch PQ4-D — Integrated Qualification, Real Chrome Workflows & Final Canonical Run
- **Scope:** Controlled local HTTP/DB provider simulations, real Chrome E2E against disposable PostgreSQL covering connector lifecycle (incl. disconnected `403` UX clarity & `[object Object]` regression), workspace-scoped MCP token UI, HITL approval/expiry, webhook loopback test, and **one single fresh canonical backend run** (`scripts/verify_backend.ps1`) + frontend suite + production build after PQ4-B/PQ4-C stabilize.
- **Dependency:** PQ4-B and PQ4-C accepted locally.
- **External gate (`Q4-14`):** Execute genuine-provider sandbox qualification only when founder supplies authorized test sandboxes/credentials and approves any spend.

---

## 4. PQ4-Specific Verification Matrix (Distinct from PQ3 Categories)

| PQ4 Category | Scope | Key Negative Controls |
| --- | --- | --- |
| **PQ4-Cat-A** | Deterministic unit & contract verification | HMAC wire-byte mismatch, malformed monetary values, permit tamper/expiry/`ws_id=None`, `ws_<hex>` vs UUID, forged caller assertions |
| **PQ4-Cat-B** | Local FastAPI + disposable PostgreSQL integration | Cross-tenant/cross-workspace token & HITL access, expired/revoked credentials, DB-failure HITL persistence, permit replay & post-revoke rejection, source destination change (`409`), partial sync deletion refusal, stale evidence |
| **PQ4-Cat-C** | Controlled local external-provider simulation (loopback HTTP/DB fixtures) | Rate limits/429, truncated pagination, redirect credential strip, oversized response abort, webhook receiver HMAC verification & failure isolation |
| **PQ4-Cat-D** | Real Chrome user-facing workflows (disposable backend) | Connector create/test/discover/sync/disconnect (`403` message), workspace-scoped MCP token create/revoke, HITL approve/reject/expiry, webhook test & error visibility, zero console/page/5xx errors |
| **PQ4-Cat-E** | Genuine external-provider qualification | Live GitHub, Jira, Confluence, Slack, PostgreSQL, MongoDB Atlas TLS/replica tests (**blocked pending founder sandboxes/credentials**) |
