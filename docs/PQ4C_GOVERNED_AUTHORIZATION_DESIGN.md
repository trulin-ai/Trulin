# Trulin — PQ4-C Durable Governed Authorization & Execution Security Design

**Date:** 2026-12-31  
**Scope:** `PQ4-D04` (durable HITL persistence), `PQ4-D05` (permit scope binding & revocation), `PQ4-D07` (approval lifecycle, context binding, expiry, revocation & SoD)  
**Migration:** `n2b3c4d5e6f7` (`down_revision = m1a2b3c4d5e6`)  
**Budget:** ₹0 spent (disposable PostgreSQL & controlled local verification only; external execution remains disabled)

---

## 1. Confirmed Pre-Fix Failure Paths

1. **D04 — Non-durable HITL fallback (`hitl_service.py`, `api/v1/decisions.py`):**
   - `record_hitl_escalation_if_needed()` stored escalations in process-local `_IN_MEMORY_ESCALATIONS` and swallowed DB failures, returning a fabricated escalation object.
   - `POST /v1/decisions/evaluate` scheduled HITL creation as a post-response `BackgroundTask`, so DB failure could not fail closed.
2. **D05 — Missing-workspace bypass & no issued-permit revocation (`mcp_middleware_service.py`, `api/v1/mcp.py`, `db/models/mcp.py`):**
   - `verify_permit_token()` skipped workspace validation whenever `workspace_id=None`, even on workspace-bound permits.
   - No durable `mcp_issued_permits` table existed to revoke unconsumed permits or revalidate linked approvals/tokens at consumption time.
3. **D07 — Incomplete approval binding, expiry, revocation & agent-owner SoD (`hitl_escalation.py`, `api/v1/hitl.py`):**
   - `HitlEscalation` lacked `workspace_id`, `requesting_token_id`, `requested_by_user_id`, `tool_name`, `target_resource`, `args_hash`, `policy_digest`, `evidence_digest`, `decision_id`, `expires_at`, `revoked_at`, `revoked_by_user_id`, `revocation_reason`, `resolved_by_user_id`, `consumed_at`, `consumed_permit_jti`, and `binding_complete`.
   - Self-approval check compared only `actor_id == current_user.id`, missing agent-owner-mediated self-approval (`McpAgentToken.created_by_user_id` / `created_by` / `requested_by_user_id`).

---

## 2. State Models & Transitions

### Approval (`hitl_escalations.status`)
- `PENDING` → `APPROVED` (authorized human, not self, not requester, not requesting-token owner, not expired)
- `PENDING` → `REJECTED` (authorized human)
- `PENDING` → `EXPIRED` (derived on reads and enforced atomically when `expires_at <= now_utc`)
- `PENDING | APPROVED` → `REVOKED` (authorized human; atomically cascades `REVOKED` to unconsumed linked `mcp_issued_permits`)
- Terminal states: `REJECTED`, `EXPIRED`, `REVOKED` (cannot transition back to `PENDING` or `APPROVED`).
- Historical rows migrate with `binding_complete = FALSE` (visible for audit, non-executable for permit issuance/execution — zero fabricated metadata).

### Permit (`mcp_issued_permits.status`)
- `ISSUED` → `CONSUMED` (atomic inside one DB transaction after verifying signature, expiry, `not simulated`, exact context bindings, linked approval validity, linked token active state, and `INSERT INTO mcp_consumed_permits`)
- `ISSUED` → `REVOKED` (explicit permit revoke, approval revoke cascade, or agent token revoke cascade)
- `CONSUMED` → revocation returns `409 Conflict` (cannot retroactively undo dispatched execution)
- `EXPIRED` (enforced atomically when `expires_at <= now_utc`, exact boundary rejected)

---

## 3. Canonical Binding & Missing-Workspace Policy

- `canonical_sha256(value)` computes full 64-character lowercase SHA-256 hex over deterministic JSON (`sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False`).
- Server derives `args_hash`, `policy_digest`, `evidence_digest`, `organization_id`, `workspace_id`, `requested_by_user_id`, `requesting_token_id`, and `expires_at` (`DEFAULT_HITL_APPROVAL_TTL_SECONDS = 3600`, max `86400`).
- **Missing workspace (`D05`):**
  - Workspace-bound permits (`scope_mode="workspace"` or `ws_id != None`) **always reject** `workspace_id=None`.
  - Organization-wide permits require explicit `scope_mode="org_wide"`, `ws_id=None`, AND verifier `allow_org_wide=True`.
  - Legacy permits lacking `scope_mode` or durable issuance rows in `mcp_issued_permits` fail closed at the durable enforcement boundary.

---

## 4. Transaction Boundaries & Strict Lock Ordering

Total lock order (deadlock-free across workers):
1. `organizations` (`FOR UPDATE` on writes / `FOR SHARE` on reads)
2. `hitl_escalations` (`FOR UPDATE`)
3. `mcp_agent_tokens` (`FOR SHARE` / `FOR UPDATE` on token revocation)
4. `mcp_issued_permits` (`FOR UPDATE`)
5. `mcp_consumed_permits` (`INSERT ... ON CONFLICT (jti) DO NOTHING`)
6. `user_activity_logs` (same transaction — audit write failure rolls back the authorization transition)

No database transaction is held across external network calls. External MCP proxy execution remains disabled/fail-closed.

---

## 5. Failure, Recovery & Compatibility

- DB failure during `POST /v1/decisions/evaluate` escalation persistence rolls back and returns HTTP `503` (never returns a fabricated ID or queues in memory).
- DB failure during HITL retrieval/resolution fails closed (`503`).
- `n2b3c4d5e6f7` downgrade refuses to drop security binding/revocation state if any bound approval (`binding_complete = TRUE`) or issued permit row exists (restore from verified pre-migration backup instead).
- Historical unbound approvals (`binding_complete = FALSE`) and historical unrecorded permits cannot authorize new execution; re-evaluation/re-approval is required.
- Operational-fact authority (`OperationalFactEvidence`) and financial controls remain untouched and fail-closed.
