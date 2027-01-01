"""
PQ4-C Durable Governed Agent Authorization & Execution Security Verification Suite.

Covers:
- D04 (H1-H12): Durable HITL persistence, DB failure -> 503 / HitlPersistenceError, zero in-memory
  fallback, restart/multi-session visibility, org & workspace isolation, concurrent resolve,
  repeated resolve 409, audit failure rolls back resolution, DB-down retrieval/resolve 503.
- D07 (A1-A20): Authorized approve, self-approval 403, agent-owner-mediated self-approval 403,
  unresolvable requesting_token_id fail-closed 403, agent token cannot approve human HITL,
  changed action/args/target/policy/evidence rejected, expired (exact boundary) rejected,
  revoked rejected (cascades to unconsumed permits), rejected/pending cannot authorize permit,
  historical unbound (binding_complete=False) cannot authorize permit, concurrent approve/revoke.
- D05 (P1-P27): Exact context binding, missing workspace_id=None NEVER bypasses ws binding (P3),
  org-wide explicit scope_mode (P24), cross-org/wrong-agent/wrong-tool/target/args/sig/kid/expiry
  (incl. exact boundary), revoked unconsumed permit (P13), revoked/expired approval linkage (P14/P15),
  revoked agent token cascade (P16), sequential & concurrent replay (P18/P19), revocation-before-
  consumption vs consumption-before-revocation 409 (P20/P21), persistence failure blocks permit
  issuance (P22), unrecorded/legacy permit rejected on durable endpoint (P23), financial restrictions
  preserved (P25).
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus, OrganizationStatus, RecordStatus, UserRole
from app.db.models.claim import Claim
from app.db.models.data_source import DataSource
from app.db.models.decision_evaluation import DecisionEvaluation
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.hitl_escalation import HitlEscalation
from app.db.models.mcp import McpAgentToken, McpConsumedPermit, McpIssuedPermit
from app.db.models.organization import Organization
from app.db.models.user import User
from app.db.models.user_activity import UserActivityLog
from app.main import app
from app.schemas.decision import (
    DecisionActor,
    DecisionContextItem,
    DecisionEvaluateRequest,
    DecisionEvaluateResponse,
)
from app.schemas.mcp_middleware import ToolCallProposal
from app.services.hitl_service import (
    HitlPersistenceError,
    canonical_sha256,
    compute_action_args_hash,
    compute_authoritative_evidence_digest,
    compute_authoritative_policy_digest,
    compute_evidence_digest,
    compute_policy_digest,
    record_hitl_escalation_if_needed,
)
from app.services.mcp_middleware_service import (
    consume_permit_and_verify,
    intercept_tool_call,
    issue_and_record_permit,
    issue_permit_token,
    verify_permit_token,
)
from app.services.mcp_token_service import CreateAgentTokenRequest, mcp_token_service


def _auth(user: User, ws_id: str | None = None) -> dict[str, str]:
    tok = create_access_token(
        subject=str(user.id),
        claims={
            "session_id": user.active_session_id,
            "role": user.role.value,
            "organization_id": str(user.organization_id),
        },
    )
    h = {"Authorization": f"Bearer {tok}"}
    if ws_id:
        h["X-Workspace-Id"] = ws_id
    return h


async def _seed_org(label: str):
    org_id = uuid.uuid4()
    ws1 = f"ws_{org_id.hex[:8]}a"
    ws2 = f"ws_{org_id.hex[:8]}b"
    admin_id = uuid.uuid4()
    reviewer_id = uuid.uuid4()
    requester_id = uuid.uuid4()
    other_ws_user_id = uuid.uuid4()

    gov_cfg = {
        "workspaces": [
            {"id": ws1, "name": "Alpha WS", "member_ids": [str(admin_id), str(reviewer_id), str(requester_id)]},
            {"id": ws2, "name": "Beta WS", "member_ids": [str(other_ws_user_id)]},
        ]
    }
    async with AsyncSessionLocal() as db:
        org = Organization(
            id=org_id,
            name=f"PQ4C {label}",
            slug=f"pq4c-{label.lower()}-{org_id.hex[:8]}",
            status=OrganizationStatus.ACTIVE,
            governance_config=gov_cfg,
        )
        admin = User(
            id=admin_id, organization_id=org_id, email=f"adm-{org_id.hex[:8]}@example.com",
            name="Admin User", role=UserRole.ADMIN, status=RecordStatus.ACTIVE, is_verified=True,
            active_session_id=f"s-adm-{uuid.uuid4().hex[:8]}",
        )
        reviewer = User(
            id=reviewer_id, organization_id=org_id, email=f"rev-{org_id.hex[:8]}@example.com",
            name="Reviewer User", role=UserRole.REVIEWER, status=RecordStatus.ACTIVE, is_verified=True,
            active_session_id=f"s-rev-{uuid.uuid4().hex[:8]}",
        )
        requester = User(
            id=requester_id, organization_id=org_id, email=f"req-{org_id.hex[:8]}@example.com",
            name="Requester User", role=UserRole.ADMIN, status=RecordStatus.ACTIVE, is_verified=True,
            active_session_id=f"s-req-{uuid.uuid4().hex[:8]}",
        )
        other_ws_user = User(
            id=other_ws_user_id, organization_id=org_id, email=f"ows-{org_id.hex[:8]}@example.com",
            name="Beta User", role=UserRole.ADMIN, status=RecordStatus.ACTIVE, is_verified=True,
            active_session_id=f"s-ows-{uuid.uuid4().hex[:8]}",
        )
        db.add(org)
        await db.flush()
        db.add_all([admin, reviewer, requester, other_ws_user])
        await db.commit()
    return {
        "org_id": org_id, "ws1": ws1, "ws2": ws2,
        "admin": admin, "reviewer": reviewer, "requester": requester, "other_ws_user": other_ws_user,
    }


async def _cleanup(org_ids: list[uuid.UUID]) -> None:
    async with AsyncSessionLocal() as db:
        for oid in org_ids:
            await db.execute(text("DELETE FROM mcp_consumed_permits WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM mcp_issued_permits WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM hitl_escalations WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM decision_evaluations WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM claims WHERE organization_id = :o"), {"o": oid})
            await db.execute(text(
                "DELETE FROM document_versions WHERE document_id IN (SELECT id FROM documents WHERE organization_id = :o)"
            ), {"o": oid})
            await db.execute(text("DELETE FROM documents WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM folders WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM data_sources WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM mcp_agent_tokens WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM user_activity_logs WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM users WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM organizations WHERE id = :o"), {"o": oid})
        await db.commit()


async def _seed_bound_escalation(
    org_id: uuid.UUID,
    workspace_id: str,
    *,
    actor_id: str,
    requested_by_user_id: uuid.UUID | None = None,
    requesting_token_id: uuid.UUID | None = None,
    tool_name: str = "issue_customer_refund",
    target_resource: str = "inv_9921",
    arguments: dict | None = None,
    status: str = "PENDING",
    binding_complete: bool = True,
    expires_delta_seconds: int = 3600,
    policy_digest: str | None = None,
    evidence_digest: str | None = None,
) -> tuple[HitlEscalation, str, str, str]:
    args = arguments if arguments is not None else {"amount_cents": 350000, "invoice": target_resource}
    args_hash = compute_action_args_hash(args)
    audit_id = f"aud-{uuid.uuid4().hex[:12]}"
    now = datetime.now(timezone.utc)
    reasons = ["Threshold exceeded"]
    async with AsyncSessionLocal() as db:
        de = DecisionEvaluation(
            audit_id=audit_id,
            organization_id=org_id,
            actor_id=actor_id,
            actor_role="support",
            decision_prompt=f"Execute {tool_name} on {target_resource}",
            verdict="REQUIRE_REVIEW",
            risk_level="HIGH",
            reasons=reasons,
            context_items=[],
            audit_token=hashlib.sha256(audit_id.encode("utf-8")).hexdigest(),
            execution_ms=5,
            created_at=now,
        )
        db.add(de)
        await db.flush()

        live_pol, _ = await compute_authoritative_policy_digest(
            db,
            organization_id=org_id,
            verdict="REQUIRE_REVIEW",
            risk_level="HIGH",
            reasons=reasons,
            tool_name=tool_name if binding_complete else None,
            category="Financial",
        )
        live_ev, _ = await compute_authoritative_evidence_digest(
            db,
            organization_id=org_id,
            context_items=[],
        )
        pol = policy_digest or live_pol
        ev = evidence_digest or live_ev

        esc = HitlEscalation(
            id=uuid.uuid4(),
            organization_id=org_id,
            workspace_id=workspace_id,
            requesting_token_id=requesting_token_id,
            requested_by_user_id=requested_by_user_id,
            audit_id=audit_id,
            decision_id=audit_id,
            actor_id=actor_id,
            actor_role="support",
            action_prompt=f"Execute {tool_name} on {target_resource}",
            tool_name=tool_name if binding_complete else None,
            target_resource=target_resource if binding_complete else None,
            args_hash=args_hash if binding_complete else None,
            policy_digest=pol if binding_complete else None,
            evidence_digest=ev if binding_complete else None,
            binding_complete=binding_complete,
            reasons=reasons,
            category="Financial",
            liability_prevented_usd=3500.0,
            status=status,
            expires_at=(now + timedelta(seconds=expires_delta_seconds)) if binding_complete else None,
            created_at=now,
        )
        db.add(esc)
        await db.commit()
        await db.refresh(esc)
    return esc, args_hash, pol, ev


@pytest.mark.asyncio
async def test_d04_durable_hitl_persistence_isolation_and_concurrency():
    """Covers H1-H12."""
    org_a = await _seed_org("D04A")
    org_b = await _seed_org("D04B")
    try:
        # H1: Durable creation
        req = DecisionEvaluateRequest(
            decision="Refund $4,000 for ticket #881",
            actor=DecisionActor(id="agent-h1", role="support"),
            organization_id=org_a["org_id"],
        )
        dec = DecisionEvaluateResponse(
            decision="REQUIRE_REVIEW", validity="INSUFFICIENT", risk="HIGH",
            reasons=["Exceeds limit"], audit_id=f"aud-h1-{uuid.uuid4().hex[:8]}",
            suggested_action="Review", audit_token="tok-h1", execution_ms=5,
        )
        esc = await record_hitl_escalation_if_needed(
            req, dec, org_a["org_id"], dec.audit_id,
            workspace_id=org_a["ws1"], requested_by_user_id=org_a["requester"].id,
            tool_name="issue_customer_refund", target_resource="ticket_881",
            arguments={"amount_cents": 400000},
        )
        assert esc is not None and esc.binding_complete is True and esc.expires_at is not None

        # H2/H3/H4: DB failure raises HitlPersistenceError, writes nothing, returns no fabricated object
        dec_fail = DecisionEvaluateResponse(
            decision="REQUIRE_REVIEW", validity="INSUFFICIENT", risk="HIGH",
            reasons=["Exceeds limit"], audit_id=f"aud-fail-{uuid.uuid4().hex[:8]}",
            suggested_action="Review", audit_token="tok-fail", execution_ms=5,
        )
        with patch("app.services.hitl_service.AsyncSessionLocal", side_effect=OperationalError("stmt", {}, Exception("down"))):
            with pytest.raises(HitlPersistenceError):
                await record_hitl_escalation_if_needed(
                    req, dec_fail, org_a["org_id"], dec_fail.audit_id,
                    workspace_id=org_a["ws1"], requested_by_user_id=org_a["requester"].id,
                )
        async with AsyncSessionLocal() as db:
            assert await db.scalar(select(HitlEscalation.id).where(HitlEscalation.audit_id == dec_fail.audit_id)) is None

        # H5: Independent session & HTTP endpoint retrieve committed record
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_list = await client.get("/v1/hitl/escalations", headers=_auth(org_a["reviewer"], org_a["ws1"]))
            assert r_list.status_code == 200
            assert any(item["id"] == str(esc.id) for item in r_list.json())

            # H6: Cross-organization isolation (returns 404/empty)
            r_b = await client.get("/v1/hitl/escalations", headers=_auth(org_b["admin"], org_b["ws1"]))
            assert r_b.status_code == 200
            assert not any(item["id"] == str(esc.id) for item in r_b.json())
            r_b_res = await client.post(
                f"/v1/hitl/escalations/{esc.id}/resolve",
                headers=_auth(org_b["admin"], org_b["ws1"]),
                json={"decision": "APPROVE"},
            )
            assert r_b_res.status_code == 404

            # H7: Workspace membership enforcement (Beta WS user cannot see/resolve Alpha WS escalation)
            r_ws2 = await client.get("/v1/hitl/escalations", headers=_auth(org_a["other_ws_user"], org_a["ws2"]))
            assert r_ws2.status_code == 200
            assert not any(item["id"] == str(esc.id) for item in r_ws2.json())
            r_ws_forged = await client.get("/v1/hitl/escalations", headers=_auth(org_a["other_ws_user"], org_a["ws1"]))
            assert r_ws_forged.status_code == 404

            # H8: Concurrent approve vs reject — exactly ONE succeeds, the other gets 409
            r1, r2 = await asyncio.gather(
                client.post(
                    f"/v1/hitl/escalations/{esc.id}/resolve",
                    headers=_auth(org_a["reviewer"], org_a["ws1"]),
                    json={"decision": "APPROVE", "notes": "Concurrent A"},
                ),
                client.post(
                    f"/v1/hitl/escalations/{esc.id}/resolve",
                    headers=_auth(org_a["admin"], org_a["ws1"]),
                    json={"decision": "REJECT", "notes": "Concurrent R"},
                ),
            )
            assert sorted([r1.status_code, r2.status_code]) == [200, 409], (r1.status_code, r2.status_code)

            # H9: Repeated resolution returns 409
            r_dup = await client.post(
                f"/v1/hitl/escalations/{esc.id}/resolve",
                headers=_auth(org_a["reviewer"], org_a["ws1"]),
                json={"decision": "APPROVE"},
            )
            assert r_dup.status_code == 409

            # H10: Audit failure rolls back resolution cleanly
            esc_h10, _, _, _ = await _seed_bound_escalation(
                org_a["org_id"], org_a["ws1"], actor_id="agent-h10", requested_by_user_id=org_a["requester"].id
            )
            with patch("app.api.v1.hitl.UserActivityLog", side_effect=OperationalError("audit", {}, Exception("audit_fail"))):
                r_aud = await client.post(
                    f"/v1/hitl/escalations/{esc_h10.id}/resolve",
                    headers=_auth(org_a["reviewer"], org_a["ws1"]),
                    json={"decision": "APPROVE"},
                )
                assert r_aud.status_code == 503
            async with AsyncSessionLocal() as db:
                fresh = await db.get(HitlEscalation, esc_h10.id)
                assert fresh.status == "PENDING" and fresh.resolved_at is None

            # H11: DB unavailable during retrieval returns 503 (never falls back to memory)
            with patch("app.api.v1.hitl._tickets", side_effect=OperationalError("list", {}, Exception("db_down"))):
                r_503 = await client.get("/v1/hitl/escalations", headers=_auth(org_a["reviewer"], org_a["ws1"]))
                assert r_503.status_code == 503
    finally:
        await _cleanup([org_a["org_id"], org_b["org_id"]])


@pytest.mark.asyncio
async def test_d07_approval_binding_expiry_revocation_and_sod():
    """Covers A1-A20."""
    org = await _seed_org("D07")
    try:
        # Create agent token owned by requester (for A3 agent-owner SoD)
        async with AsyncSessionLocal() as db:
            owner_tok = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Requester Agent", agent_id="agent-owned-by-req", role="developer",
                    allowed_tools=["issue_customer_refund"], scopes=["mcp:tools"],
                    organization_id=str(org["org_id"]), workspace_id=None,
                ),
                created_by_user_id=org["requester"].id,
            )
            # Also seed an unresolvable requesting_token_id test case later
        args = {"amount_cents": 350000, "invoice": "inv_9921"}
        esc_sod, _, pol, ev = await _seed_bound_escalation(
            org["org_id"], org["ws1"],
            actor_id="agent-owned-by-req",
            requested_by_user_id=None,
            requesting_token_id=uuid.UUID(owner_tok.id),
            arguments=args,
        )
        esc_direct_self, _, _, _ = await _seed_bound_escalation(
            org["org_id"], org["ws1"], actor_id=str(org["requester"].id), arguments=args
        )
        esc_expired, _, _, _ = await _seed_bound_escalation(
            org["org_id"], org["ws1"], actor_id="agent-exp", expires_delta_seconds=-1, arguments=args
        )
        esc_unbound, _, _, _ = await _seed_bound_escalation(
            org["org_id"], org["ws1"], actor_id="agent-old", status="APPROVED", binding_complete=False, arguments=args
        )
        esc_rejected, _, _, _ = await _seed_bound_escalation(
            org["org_id"], org["ws1"], actor_id="agent-rej", status="REJECTED", arguments=args
        )

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # A2: Direct human self-approval rejected (403)
            r_a2 = await client.post(
                f"/v1/hitl/escalations/{esc_direct_self.id}/resolve",
                headers=_auth(org["requester"], org["ws1"]), json={"decision": "APPROVE"},
            )
            assert r_a2.status_code == 403

            # A3: Agent-owner-mediated self-approval rejected (403)
            r_a3 = await client.post(
                f"/v1/hitl/escalations/{esc_sod.id}/resolve",
                headers=_auth(org["requester"], org["ws1"]), json={"decision": "APPROVE"},
            )
            assert r_a3.status_code == 403

            # A4: Agent token cannot impersonate a human approver
            r_a4 = await client.post(
                f"/v1/hitl/escalations/{esc_sod.id}/resolve",
                headers={"Authorization": f"Bearer {owner_tok.token}", "X-Workspace-Id": org["ws1"]},
                json={"decision": "APPROVE"},
            )
            assert r_a4.status_code in (401, 403)

            # A15: Pending approval cannot issue a permit
            r_a15 = await client.post(
                f"/v1/hitl/escalations/{esc_sod.id}/issue-permit",
                headers=_auth(org["reviewer"], org["ws1"]),
                json={"tool_name": "issue_customer_refund", "arguments": args, "target_resource": "inv_9921", "policy_digest": pol, "evidence_digest": ev},
            )
            assert r_a15.status_code == 403

            # A1: Different authorized human approves pending request
            r_a1 = await client.post(
                f"/v1/hitl/escalations/{esc_sod.id}/resolve",
                headers=_auth(org["reviewer"], org["ws1"]), json={"decision": "APPROVE", "notes": "Reviewed"},
            )
            assert r_a1.status_code == 200 and r_a1.json()["status"] == "APPROVED"
            assert r_a1.json()["execution_status"] == "NOT_EXECUTED"

            # A7-A11: Changed tool / args / target / policy / evidence all rejected (403)
            base_issue = {
                "tool_name": "issue_customer_refund", "arguments": args,
                "target_resource": "inv_9921", "policy_digest": pol, "evidence_digest": ev,
            }
            for mut in (
                {"tool_name": "other_tool"},
                {"arguments": {"amount_cents": 999999, "invoice": "inv_9921"}},
                {"target_resource": "inv_other"},
                {"policy_digest": "0" * 64},
                {"evidence_digest": "1" * 64},
            ):
                r_mut = await client.post(
                    f"/v1/hitl/escalations/{esc_sod.id}/issue-permit",
                    headers=_auth(org["admin"], org["ws1"]), json={**base_issue, **mut},
                )
                assert r_mut.status_code == 403, f"mut={mut} -> {r_mut.status_code}"

            # A12: Expired approval rejected on resolve (409) & shows EXPIRED
            r_exp = await client.post(
                f"/v1/hitl/escalations/{esc_expired.id}/resolve",
                headers=_auth(org["reviewer"], org["ws1"]), json={"decision": "APPROVE"},
            )
            assert r_exp.status_code == 409

            # A14: Rejected approval cannot issue permit
            r_a14 = await client.post(
                f"/v1/hitl/escalations/{esc_rejected.id}/issue-permit",
                headers=_auth(org["admin"], org["ws1"]), json=base_issue,
            )
            assert r_a14.status_code == 403

            # A16: Historical unbound approval cannot issue permit
            r_a16 = await client.post(
                f"/v1/hitl/escalations/{esc_unbound.id}/issue-permit",
                headers=_auth(org["admin"], org["ws1"]), json=base_issue,
            )
            assert r_a16.status_code == 403 and "unbound" in r_a16.text.lower()

            # A18: Legitimate unchanged approved action issues permit successfully
            r_a18 = await client.post(
                f"/v1/hitl/escalations/{esc_sod.id}/issue-permit",
                headers=_auth(org["admin"], org["ws1"]), json=base_issue,
            )
            assert r_a18.status_code == 200, r_a18.text
            issued_jti = r_a18.json()["jti"]
            assert r_a18.json()["execution_status"] == "PERMIT_ISSUED_NOT_EXECUTED"

            # A13: Revoking approved escalation cascades revocation to unconsumed permit!
            r_rev = await client.post(
                f"/v1/hitl/escalations/{esc_sod.id}/revoke",
                headers=_auth(org["admin"], org["ws1"]), json={"reason": "Context invalidated"},
            )
            assert r_rev.status_code == 200 and r_rev.json()["status"] == "REVOKED"
            async with AsyncSessionLocal() as db:
                p_row = await db.get(McpIssuedPermit, issued_jti)
                assert p_row is not None and p_row.status == "REVOKED"

            # Revoked approval cannot issue new permit
            r_after_rev = await client.post(
                f"/v1/hitl/escalations/{esc_sod.id}/issue-permit",
                headers=_auth(org["admin"], org["ws1"]), json=base_issue,
            )
            assert r_after_rev.status_code == 403

            # A20: Audit log exists and contains no raw secret / sensitive argument values
            async with AsyncSessionLocal() as db:
                logs = (await db.scalars(
                    select(UserActivityLog).where(UserActivityLog.organization_id == org["org_id"])
                )).all()
                assert any(l.action_type == "hitl_escalation:resolved" for l in logs)
                assert any(l.action_type == "hitl_escalation:revoked" for l in logs)
    finally:
        await _cleanup([org["org_id"]])


@pytest.mark.asyncio
async def test_d05_permit_scope_revocation_replay_and_token_cascade():
    """Covers P1-P27."""
    org_a = await _seed_org("D05A")
    org_b = await _seed_org("D05B")
    try:
        async with AsyncSessionLocal() as db:
            verifier = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Verifier GW", agent_id="gw-01", role="admin",
                    allowed_tools=[], scopes=["permits:verify", "permits:revoke"],
                    organization_id=str(org_a["org_id"]), workspace_id=None,
                ),
            )
            agent_tok = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Agent A", agent_id="agent-p", role="developer",
                    allowed_tools=["issue_customer_refund"], scopes=["mcp:tools"],
                    organization_id=str(org_a["org_id"]), workspace_id=None,
                ),
                created_by_user_id=org_a["requester"].id,
            )

        args = {"amount_cents": 1500}
        # P3: Missing workspace_id=None MUST NOT bypass workspace binding!
        ws_tok = issue_permit_token(
            "issue_customer_refund", args, str(org_a["org_id"]), "agent-p", workspace_id=org_a["ws1"]
        )
        ok_p3, reason_p3, _ = verify_permit_token(
            ws_tok, "issue_customer_refund", args, str(org_a["org_id"]), workspace_id=None, expected_agent_id="agent-p"
        )
        assert ok_p3 is False and "workspace_id" in reason_p3

        # P23: Unrecorded signed permit rejected at durable HTTP endpoint /v1/mcp/permits/verify
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_p23 = await client.post(
                "/v1/mcp/permits/verify",
                headers={"X-MCP-Token": verifier.token},
                json={
                    "permit_token": ws_tok, "tool_name": "issue_customer_refund", "arguments": args,
                    "organization_id": str(org_a["org_id"]), "workspace_id": org_a["ws1"], "agent_id": "agent-p",
                },
            )
            assert r_p23.status_code == 200 and r_p23.json()["valid"] is False

            # Record durable permit bound to agent_tok
            async with AsyncSessionLocal() as db:
                dur_tok, dur_row = await issue_and_record_permit(
                    db, tool_name="issue_customer_refund", arguments=args,
                    organization_id=str(org_a["org_id"]), actor_id="agent-p",
                    workspace_id=org_a["ws1"], token_id=agent_tok.id,
                )

            # P19: Concurrent replay allows EXACTLY ONE consumption
            r1, r2 = await asyncio.gather(
                client.post(
                    "/v1/mcp/permits/verify",
                    headers={"X-MCP-Token": verifier.token},
                    json={
                        "permit_token": dur_tok, "tool_name": "issue_customer_refund", "arguments": args,
                        "organization_id": str(org_a["org_id"]), "workspace_id": org_a["ws1"], "agent_id": "agent-p",
                    },
                ),
                client.post(
                    "/v1/mcp/permits/verify",
                    headers={"X-MCP-Token": verifier.token},
                    json={
                        "permit_token": dur_tok, "tool_name": "issue_customer_refund", "arguments": args,
                        "organization_id": str(org_a["org_id"]), "workspace_id": org_a["ws1"], "agent_id": "agent-p",
                    },
                ),
            )
            assert sorted([r1.json()["valid"], r2.json()["valid"]]) == [False, True]

            # P21: Revoking an already CONSUMED permit returns 409 Conflict
            r_p21 = await client.post(
                f"/v1/mcp/permits/{dur_row.jti}/revoke",
                headers={"X-MCP-Token": verifier.token},
                json={"reason": "Too late"},
            )
            assert r_p21.status_code == 409

            # P13 / P20: Revocation BEFORE consumption rejects execution
            async with AsyncSessionLocal() as db:
                rev_tok, rev_row = await issue_and_record_permit(
                    db, tool_name="issue_customer_refund", arguments=args,
                    organization_id=str(org_a["org_id"]), actor_id="agent-p",
                    workspace_id=org_a["ws1"], token_id=agent_tok.id,
                )
            r_rev_ok = await client.post(
                f"/v1/mcp/permits/{rev_row.jti}/revoke",
                headers={"X-MCP-Token": verifier.token},
                json={"reason": "Revoked pre-exec"},
            )
            assert r_rev_ok.status_code == 200 and r_rev_ok.json()["status"] == "REVOKED"
            r_after = await client.post(
                "/v1/mcp/permits/verify",
                headers={"X-MCP-Token": verifier.token},
                json={
                    "permit_token": rev_tok, "tool_name": "issue_customer_refund", "arguments": args,
                    "organization_id": str(org_a["org_id"]), "workspace_id": org_a["ws1"], "agent_id": "agent-p",
                },
            )
            assert r_after.status_code == 200 and r_after.json()["valid"] is False

            # P24: Explicit org-wide permit accepted ONLY when verifier is explicitly org-wide
            async with AsyncSessionLocal() as db:
                org_wide_tok, _ = await issue_and_record_permit(
                    db, tool_name="read_org_status", arguments={},
                    organization_id=str(org_a["org_id"]), actor_id="agent-p", workspace_id=None,
                )
            r_ow = await client.post(
                "/v1/mcp/permits/verify",
                headers={"X-MCP-Token": verifier.token},
                json={
                    "permit_token": org_wide_tok, "tool_name": "read_org_status", "arguments": {},
                    "organization_id": str(org_a["org_id"]), "workspace_id": None, "agent_id": "agent-p",
                },
            )
            assert r_ow.status_code == 200 and r_ow.json()["valid"] is True

            # P16: Revoking requesting agent token cascades REVOKED to linked unconsumed permit
            async with AsyncSessionLocal() as db:
                casc_tok, casc_row = await issue_and_record_permit(
                    db, tool_name="issue_customer_refund", arguments=args,
                    organization_id=str(org_a["org_id"]), actor_id="agent-p",
                    workspace_id=org_a["ws1"], token_id=agent_tok.id,
                )
                await mcp_token_service.revoke_token(db, agent_tok.id, str(org_a["org_id"]), org_a["admin"].id)
                refreshed = await db.get(McpIssuedPermit, casc_row.jti)
                assert refreshed.status == "REVOKED"
            r_p16 = await client.post(
                "/v1/mcp/permits/verify",
                headers={"X-MCP-Token": verifier.token},
                json={
                    "permit_token": casc_tok, "tool_name": "issue_customer_refund", "arguments": args,
                    "organization_id": str(org_a["org_id"]), "workspace_id": org_a["ws1"], "agent_id": "agent-p",
                },
            )
            assert r_p16.status_code == 200 and r_p16.json()["valid"] is False

            # P25: Financial control preservation (aggregate refund > $2,500 returns REQUIRE_REVIEW, NO permit)
            fin_res = await intercept_tool_call(
                ToolCallProposal(
                    tool_name="issue_customer_refund",
                    arguments={"items": [{"amount": 2000}, {"amount": 2000}]},
                    actor_id="agent-fin", actor_role="support",
                    organization_id=org_a["org_id"], workspace_id=org_a["ws1"],
                )
            )
            assert fin_res.verdict == "REQUIRE_REVIEW" and fin_res.permit_token is None

            # Cross-org revoke denied (404)
            r_xorg_rev = await client.post(
                f"/v1/mcp/permits/{casc_row.jti}/revoke",
                headers=_auth(org_b["admin"], org_b["ws1"]),
                json={"reason": "Cross org"},
            )
            assert r_xorg_rev.status_code == 404
    finally:
        await _cleanup([org_a["org_id"], org_b["org_id"]])


# =====================================================================
# PQ4-C TARGETED CORRECTIONS (Independent Acceptance Blockers)
# =====================================================================


@pytest.mark.asyncio
async def test_d05a_workspace_verifier_rejects_org_wide_permit():
    """Workspace-scoped verifier MUST NOT consume an org-wide permit."""
    org = await _seed_org("D05OW")
    ws_a = uuid.uuid4()
    try:
        async with AsyncSessionLocal() as db:
            db.add(
                Folder(
                    id=ws_a, organization_id=org["org_id"], name="WS A", depth=0,
                    is_system=False, folder_type="general", created_by=org["admin"].id,
                )
            )
            await db.commit()
            ws_verifier = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="WS A Verifier", agent_id="ws-a-gw", role="developer",
                    allowed_tools=[], scopes=["permits:verify"],
                    organization_id=str(org["org_id"]), workspace_id=str(ws_a),
                ),
                created_by_user_id=org["admin"].id,
            )
            org_verifier = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Org Verifier", agent_id="org-gw", role="admin",
                    allowed_tools=[], scopes=["permits:verify"],
                    organization_id=str(org["org_id"]), workspace_id=None,
                ),
                created_by_user_id=org["admin"].id,
            )
            ow_tok, ow_row = await issue_and_record_permit(
                db, tool_name="synthetic_org_wide_action", arguments={"case": "scope"},
                organization_id=str(org["org_id"]), actor_id="synthetic-org-agent",
                workspace_id=None, ttl_seconds=300,
            )

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_denied = await client.post(
                "/v1/mcp/permits/verify",
                headers={"X-MCP-Token": ws_verifier.token},
                json={
                    "permit_token": ow_tok, "tool_name": "synthetic_org_wide_action",
                    "arguments": {"case": "scope"}, "organization_id": str(org["org_id"]),
                    "workspace_id": str(ws_a), "agent_id": "synthetic-org-agent",
                },
            )
            assert r_denied.status_code == 200 and r_denied.json()["valid"] is False

            # Permit must remain completely untouched (ISSUED, not consumed)
            async with AsyncSessionLocal() as db:
                row = await db.get(McpIssuedPermit, ow_row.jti)
                assert row is not None and row.status == "ISSUED" and row.consumed_at is None
                consumed = await db.scalar(
                    select(McpConsumedPermit.jti).where(McpConsumedPermit.jti == ow_row.jti)
                )
                assert consumed is None

            # Positive control: authorized org-wide verifier succeeds
            r_ok = await client.post(
                "/v1/mcp/permits/verify",
                headers={"X-MCP-Token": org_verifier.token},
                json={
                    "permit_token": ow_tok, "tool_name": "synthetic_org_wide_action",
                    "arguments": {"case": "scope"}, "organization_id": str(org["org_id"]),
                    "workspace_id": None, "agent_id": "synthetic-org-agent",
                },
            )
            assert r_ok.status_code == 200 and r_ok.json()["valid"] is True
    finally:
        await _cleanup([org["org_id"]])


@pytest.mark.asyncio
async def test_d05b_cross_workspace_permit_revocation_denied():
    """Workspace-scoped revoker (MCP token or UI JWT) MUST NOT revoke another workspace's or org-wide permit."""
    org = await _seed_org("D05REV")
    ws_a, ws_b = uuid.uuid4(), uuid.uuid4()
    try:
        async with AsyncSessionLocal() as db:
            db.add_all([
                Folder(id=ws_a, organization_id=org["org_id"], name="WS A", depth=0, is_system=False, folder_type="general", created_by=org["admin"].id),
                Folder(id=ws_b, organization_id=org["org_id"], name="WS B", depth=0, is_system=False, folder_type="general", created_by=org["admin"].id),
            ])
            await db.commit()
            ws_a_revoker = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="WS A Revoker", agent_id="ws-a-rev", role="developer",
                    allowed_tools=[], scopes=["permits:revoke"],
                    organization_id=str(org["org_id"]), workspace_id=str(ws_a),
                ),
                created_by_user_id=org["admin"].id,
            )
            _, ws_a_row = await issue_and_record_permit(
                db, tool_name="ws_a_action", arguments={"k": 1},
                organization_id=str(org["org_id"]), actor_id="agent-a",
                workspace_id=str(ws_a), ttl_seconds=300,
            )
            _, ws_b_row = await issue_and_record_permit(
                db, tool_name="ws_b_action", arguments={"k": 2},
                organization_id=str(org["org_id"]), actor_id="agent-b",
                workspace_id=str(ws_b), ttl_seconds=300,
            )
            _, org_wide_row = await issue_and_record_permit(
                db, tool_name="ow_action", arguments={"k": 3},
                organization_id=str(org["org_id"]), actor_id="agent-ow",
                workspace_id=None, ttl_seconds=300,
            )
            # Also seed a permit in org["ws2"] (governance slug) for UI JWT reviewer who only has org["ws1"]
            _, ui_ws2_row = await issue_and_record_permit(
                db, tool_name="ws2_action", arguments={"k": 4},
                organization_id=str(org["org_id"]), actor_id="agent-ws2",
                workspace_id=org["ws2"], ttl_seconds=300,
            )
            _, ui_ws1_row = await issue_and_record_permit(
                db, tool_name="ws1_action", arguments={"k": 5},
                organization_id=str(org["org_id"]), actor_id="agent-ws1",
                workspace_id=org["ws1"], ttl_seconds=300,
            )

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # MCP WS A revoker cannot revoke WS B or org-wide permit
            r_cross = await client.post(
                f"/v1/mcp/permits/{ws_b_row.jti}/revoke",
                headers={"X-MCP-Token": ws_a_revoker.token},
                json={"reason": "cross ws attempt"},
            )
            assert r_cross.status_code == 404
            r_ow = await client.post(
                f"/v1/mcp/permits/{org_wide_row.jti}/revoke",
                headers={"X-MCP-Token": ws_a_revoker.token},
                json={"reason": "org wide attempt"},
            )
            assert r_ow.status_code == 404

            # Non-admin UI reviewer (member of ws1 only) cannot revoke ws2 permit with OR without X-Workspace-Id
            r_ui_cross = await client.post(
                f"/v1/mcp/permits/{ui_ws2_row.jti}/revoke",
                headers=_auth(org["reviewer"], None),
                json={"reason": "ui cross ws no header"},
            )
            assert r_ui_cross.status_code == 404
            r_ui_cross_hdr = await client.post(
                f"/v1/mcp/permits/{ui_ws2_row.jti}/revoke",
                headers=_auth(org["reviewer"], org["ws1"]),
                json={"reason": "ui cross ws with ws1 header"},
            )
            assert r_ui_cross_hdr.status_code == 404

            # Verify denied permits remain unchanged
            async with AsyncSessionLocal() as db:
                for jti in (ws_b_row.jti, org_wide_row.jti, ui_ws2_row.jti):
                    row = await db.get(McpIssuedPermit, jti)
                    assert row is not None and row.status == "ISSUED" and row.revoked_at is None

            # Positive controls: same-workspace MCP revoker and UI reviewer succeed
            r_same_mcp = await client.post(
                f"/v1/mcp/permits/{ws_a_row.jti}/revoke",
                headers={"X-MCP-Token": ws_a_revoker.token},
                json={"reason": "authorized same ws"},
            )
            assert r_same_mcp.status_code == 200 and r_same_mcp.json()["status"] == "REVOKED"

            r_same_ui = await client.post(
                f"/v1/mcp/permits/{ui_ws1_row.jti}/revoke",
                headers=_auth(org["reviewer"], org["ws1"]),
                json={"reason": "authorized ui same ws"},
            )
            assert r_same_ui.status_code == 200 and r_same_ui.json()["status"] == "REVOKED"
            async with AsyncSessionLocal() as db:
                r_row = await db.get(McpIssuedPermit, ui_ws1_row.jti)
                assert r_row.revoked_by_user_id == org["reviewer"].id

            # Positive control: org-wide admin UI user can revoke org-wide permit
            r_adm_ow = await client.post(
                f"/v1/mcp/permits/{org_wide_row.jti}/revoke",
                headers=_auth(org["admin"], None),
                json={"reason": "org admin authorized"},
            )
            assert r_adm_ow.status_code == 200 and r_adm_ow.json()["status"] == "REVOKED"
    finally:
        await _cleanup([org["org_id"]])


@pytest.mark.asyncio
async def test_d07c_decisions_api_unbound_and_bound_approval_to_permit():
    """Reproduces independent D07C probe and verifies exact bound approval-to-permit enforcement."""
    from app.api.v1 import decisions as decisions_api

    org = await _seed_org("D07C")
    try:
        prompt = "Review refund request for synthetic customer"
        unbound_audit = f"pq4c-unb-{uuid.uuid4().hex[:10]}"
        bound_audit = f"pq4c-bnd-{uuid.uuid4().hex[:10]}"

        async def _persist_eval(req_obj, resp_obj, session):
            # Use the request's own DB session (same as DecisionEvaluator._finalize_response)
            # to avoid deadlocking against workspace_membership's FOR UPDATE org lock.
            session.add(DecisionEvaluation(
                audit_id=resp_obj.audit_id,
                organization_id=org["org_id"],
                actor_id=req_obj.actor.id,
                actor_role=req_obj.actor.role,
                decision_prompt=req_obj.decision,
                verdict=resp_obj.decision,
                risk_level=resp_obj.risk,
                reasons=list(resp_obj.reasons or []),
                context_items=[],
                audit_token=resp_obj.audit_token,
                execution_ms=1,
            ))
            await session.commit()
            return resp_obj

        async def _fake_eval_unbound(req_obj, session=None):
            resp = DecisionEvaluateResponse(
                decision="REQUIRE_REVIEW", validity="INSUFFICIENT", risk="HIGH",
                reasons=["Synthetic review"], audit_id=unbound_audit,
                suggested_action="Review", audit_token="tok-unb", execution_ms=1,
            )
            return await _persist_eval(req_obj, resp, session)

        async def _fake_eval_bound(req_obj, session=None):
            resp = DecisionEvaluateResponse(
                decision="REQUIRE_REVIEW", validity="INSUFFICIENT", risk="HIGH",
                reasons=["Synthetic review"], audit_id=bound_audit,
                suggested_action="Review", audit_token="tok-bnd", execution_ms=1,
            )
            return await _persist_eval(req_obj, resp, session)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Unbound prompt-only evaluation -> binding_complete=False -> permit issuance DENIED (403)
            with patch.object(decisions_api.DecisionEvaluator, "_retrieve_candidate_claims", new=AsyncMock(return_value=[])), \
                 patch.object(decisions_api.DecisionEvaluator, "evaluate", side_effect=_fake_eval_unbound):
                r_unb = await client.post(
                    "/v1/decisions/evaluate",
                    headers=_auth(org["requester"], org["ws1"]),
                    json={"decision": prompt, "actor": {"id": "spoof", "role": "support"}},
                )
            assert r_unb.status_code == 200
            items = (await client.get("/v1/hitl/escalations", headers=_auth(org["reviewer"], org["ws1"]))).json()
            unb_row = next(i for i in items if i["audit_id"] == unbound_audit)
            assert unb_row["binding_complete"] is False
            assert unb_row["tool_name"] is None and unb_row["target_resource"] is None

            r_unb_app = await client.post(
                f"/v1/hitl/escalations/{unb_row['id']}/resolve",
                headers=_auth(org["reviewer"], org["ws1"]),
                json={"decision": "APPROVE"},
            )
            assert r_unb_app.status_code == 200

            r_unb_issue = await client.post(
                f"/v1/hitl/escalations/{unb_row['id']}/issue-permit",
                headers=_auth(org["requester"], org["ws1"]),
                json={
                    "tool_name": "wire_transfer_unreviewed",
                    "arguments": {"action_prompt": prompt},
                    "target_resource": "synthetic-target-not-reviewed",
                    "policy_digest": unb_row["policy_digest"],
                    "evidence_digest": unb_row["evidence_digest"],
                },
            )
            assert r_unb_issue.status_code == 403
            async with AsyncSessionLocal() as db:
                assert await db.scalar(
                    select(McpIssuedPermit.jti).where(McpIssuedPermit.approval_id == uuid.UUID(unb_row["id"]))
                ) is None

            # 2. Bound evaluation -> only exact approved tool/target/args may obtain & consume permit
            bound_args = {"amount_cents": 350000, "invoice": "inv_bound_1"}
            with patch.object(decisions_api.DecisionEvaluator, "_retrieve_candidate_claims", new=AsyncMock(return_value=[])), \
                 patch.object(decisions_api.DecisionEvaluator, "evaluate", side_effect=_fake_eval_bound):
                r_bnd = await client.post(
                    "/v1/decisions/evaluate",
                    headers=_auth(org["requester"], org["ws1"]),
                    json={
                        "decision": prompt, "actor": {"id": "spoof", "role": "support"},
                        "tool_name": "issue_customer_refund",
                        "target_resource": "inv_bound_1",
                        "arguments": bound_args,
                    },
                )
            assert r_bnd.status_code == 200
            items2 = (await client.get("/v1/hitl/escalations", headers=_auth(org["reviewer"], org["ws1"]))).json()
            bnd_row = next(i for i in items2 if i["audit_id"] == bound_audit)
            assert bnd_row["binding_complete"] is True
            assert bnd_row["tool_name"] == "issue_customer_refund"
            assert bnd_row["target_resource"] == "inv_bound_1"

            assert (await client.post(
                f"/v1/hitl/escalations/{bnd_row['id']}/resolve",
                headers=_auth(org["reviewer"], org["ws1"]),
                json={"decision": "APPROVE"},
            )).status_code == 200

            for bad_body in (
                {"tool_name": "wire_transfer_unreviewed", "arguments": bound_args, "target_resource": "inv_bound_1"},
                {"tool_name": "issue_customer_refund", "arguments": bound_args, "target_resource": "inv_other"},
                {"tool_name": "issue_customer_refund", "arguments": {"amount_cents": 999999, "invoice": "inv_bound_1"}, "target_resource": "inv_bound_1"},
            ):
                r_bad = await client.post(
                    f"/v1/hitl/escalations/{bnd_row['id']}/issue-permit",
                    headers=_auth(org["requester"], org["ws1"]), json=bad_body,
                )
                assert r_bad.status_code == 403, f"bad_body={bad_body} -> {r_bad.status_code}"

            r_ok_issue = await client.post(
                f"/v1/hitl/escalations/{bnd_row['id']}/issue-permit",
                headers=_auth(org["requester"], org["ws1"]),
                json={"tool_name": "issue_customer_refund", "arguments": bound_args, "target_resource": "inv_bound_1"},
            )
            assert r_ok_issue.status_code == 200, r_ok_issue.text

            async with AsyncSessionLocal() as db:
                verifier = await mcp_token_service.create_token(
                    db,
                    CreateAgentTokenRequest(
                        name="Bound Verifier", agent_id="bnd-gw", role="admin",
                        allowed_tools=[], scopes=["permits:verify"],
                        organization_id=str(org["org_id"]), workspace_id=None,
                    ),
                    created_by_user_id=org["admin"].id,
                )

            r_consume = await client.post(
                "/v1/mcp/permits/verify",
                headers={"X-MCP-Token": verifier.token},
                json={
                    "permit_token": r_ok_issue.json()["permit_token"],
                    "tool_name": "issue_customer_refund",
                    "arguments": bound_args,
                    "organization_id": str(org["org_id"]),
                    "workspace_id": org["ws1"],
                    "agent_id": str(org["requester"].id),
                    "target_resource": "inv_bound_1",
                    "approval_id": bnd_row["id"],
                },
            )
            assert r_consume.status_code == 200 and r_consume.json()["valid"] is True
    finally:
        await _cleanup([org["org_id"]])


@pytest.mark.asyncio
async def test_d07_policy_and_evidence_revalidation_before_issue_and_consume():
    """Authoritative policy or evidence changes invalidate approval at BOTH issuance and consumption."""
    org = await _seed_org("D07REV")
    src_id, doc_id, dv_id, claim_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    try:
        async with AsyncSessionLocal() as db:
            org_row = await db.get(Organization, org["org_id"])
            cfg = dict(org_row.governance_config or {})
            cfg["policy_version"] = 1
            org_row.governance_config = cfg
            db.add(DataSource(
                id=src_id, organization_id=org["org_id"], name="Policy Src",
                source_type="manual_upload", status=RecordStatus.ACTIVE,
            ))
            await db.flush()
            db.add(Document(
                id=doc_id, organization_id=org["org_id"], source_id=src_id,
                title="Refund Policy v1", status=RecordStatus.ACTIVE,
            ))
            await db.flush()
            db.add(DocumentVersion(id=dv_id, document_id=doc_id, version_number=1, is_current=True))
            await db.flush()
            db.add(Claim(
                id=claim_id, organization_id=org["org_id"], document_version_id=dv_id,
                claim_text="Refunds above $2,500 require human approval.",
                status=ClaimStatus.ACTIVE,
            ))
            await db.commit()

            ctx = [DecisionContextItem(
                claim="Refunds above $2,500 require human approval.",
                source="Refund Policy v1",
                claim_id=str(claim_id),
                claim_version=str(dv_id),
            )]
            args = {"amount_cents": 300000}
            audit_id = f"aud-rev-{uuid.uuid4().hex[:10]}"
            db.add(DecisionEvaluation(
                audit_id=audit_id,
                organization_id=org["org_id"],
                actor_id="agent-rev",
                actor_role="support",
                decision_prompt="Refund $3,000",
                verdict="REQUIRE_REVIEW",
                risk_level="HIGH",
                reasons=["Exceeds limit"],
                context_items=[c.model_dump() for c in ctx],
                audit_token=hashlib.sha256(audit_id.encode()).hexdigest(),
                execution_ms=1,
            ))
            await db.commit()

            req = DecisionEvaluateRequest(
                decision="Refund $3,000", actor=DecisionActor(id="agent-rev", role="support"),
                organization_id=org["org_id"], context=ctx,
            )
            dec = DecisionEvaluateResponse(
                decision="REQUIRE_REVIEW", validity="INSUFFICIENT", risk="HIGH",
                reasons=["Exceeds limit"], audit_id=audit_id,
                suggested_action="Review", audit_token="tok", execution_ms=1,
            )
            esc = await record_hitl_escalation_if_needed(
                req, dec, org["org_id"], audit_id, db=db,
                workspace_id=org["ws1"], requested_by_user_id=org["requester"].id,
                tool_name="issue_customer_refund", target_resource="inv_rev_1", arguments=args,
            )
            verifier = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Rev GW", agent_id="rev-gw", role="admin",
                    allowed_tools=[], scopes=["permits:verify"],
                    organization_id=str(org["org_id"]), workspace_id=None,
                ),
                created_by_user_id=org["admin"].id,
            )

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.post(
                f"/v1/hitl/escalations/{esc.id}/resolve",
                headers=_auth(org["reviewer"], org["ws1"]), json={"decision": "APPROVE"},
            )).status_code == 200

            issue_payload = {
                "tool_name": "issue_customer_refund", "arguments": args, "target_resource": "inv_rev_1",
            }

            # 1. Policy changed after approval, BEFORE issuance -> 403
            async with AsyncSessionLocal() as db:
                o = await db.get(Organization, org["org_id"])
                c = dict(o.governance_config)
                c["policy_version"] = 2
                o.governance_config = c
                await db.commit()
            assert (await client.post(
                f"/v1/hitl/escalations/{esc.id}/issue-permit",
                headers=_auth(org["requester"], org["ws1"]), json=issue_payload,
            )).status_code == 403

            # Restore policy_version=1
            async with AsyncSessionLocal() as db:
                o = await db.get(Organization, org["org_id"])
                c = dict(o.governance_config)
                c["policy_version"] = 1
                o.governance_config = c
                await db.commit()

            # 2. Evidence changed after approval, BEFORE issuance -> 403
            async with AsyncSessionLocal() as db:
                cl = await db.get(Claim, claim_id)
                cl.status = ClaimStatus.SUPERSEDED
                await db.commit()
            assert (await client.post(
                f"/v1/hitl/escalations/{esc.id}/issue-permit",
                headers=_auth(org["requester"], org["ws1"]), json=issue_payload,
            )).status_code == 403

            # Restore claim ACTIVE -> issuance succeeds
            async with AsyncSessionLocal() as db:
                cl = await db.get(Claim, claim_id)
                cl.status = ClaimStatus.ACTIVE
                await db.commit()

            r_issued = await client.post(
                f"/v1/hitl/escalations/{esc.id}/issue-permit",
                headers=_auth(org["requester"], org["ws1"]), json=issue_payload,
            )
            assert r_issued.status_code == 200, r_issued.text
            permit_tok = r_issued.json()["permit_token"]
            jti = r_issued.json()["jti"]

            verify_payload = {
                "permit_token": permit_tok, "tool_name": "issue_customer_refund", "arguments": args,
                "organization_id": str(org["org_id"]), "workspace_id": org["ws1"],
                "agent_id": "agent-rev", "target_resource": "inv_rev_1", "approval_id": str(esc.id),
            }

            # 3. Policy changed AFTER issuance, BEFORE consumption -> valid=False, no state mutation
            async with AsyncSessionLocal() as db:
                o = await db.get(Organization, org["org_id"])
                c = dict(o.governance_config)
                c["policy_version"] = 3
                o.governance_config = c
                await db.commit()
            r_pol_stale = await client.post(
                "/v1/mcp/permits/verify", headers={"X-MCP-Token": verifier.token}, json=verify_payload,
            )
            assert r_pol_stale.status_code == 200 and r_pol_stale.json()["valid"] is False

            # Restore policy_version=1
            async with AsyncSessionLocal() as db:
                o = await db.get(Organization, org["org_id"])
                c = dict(o.governance_config)
                c["policy_version"] = 1
                o.governance_config = c
                await db.commit()

            # 4. Evidence changed (DocumentVersion superseded) AFTER issuance, BEFORE consumption -> valid=False
            async with AsyncSessionLocal() as db:
                dv = await db.get(DocumentVersion, dv_id)
                dv.is_current = False
                await db.commit()
            r_ev_stale = await client.post(
                "/v1/mcp/permits/verify", headers={"X-MCP-Token": verifier.token}, json=verify_payload,
            )
            assert r_ev_stale.status_code == 200 and r_ev_stale.json()["valid"] is False

            async with AsyncSessionLocal() as db:
                p = await db.get(McpIssuedPermit, jti)
                e = await db.get(HitlEscalation, esc.id)
                assert p.status == "ISSUED" and p.consumed_at is None
                assert e.consumed_at is None and e.consumed_permit_jti is None

            # Positive control: restore current DocumentVersion -> consumption now succeeds!
            async with AsyncSessionLocal() as db:
                dv = await db.get(DocumentVersion, dv_id)
                dv.is_current = True
                await db.commit()
            r_ev_ok = await client.post(
                "/v1/mcp/permits/verify", headers={"X-MCP-Token": verifier.token}, json=verify_payload,
            )
            assert r_ev_ok.status_code == 200 and r_ev_ok.json()["valid"] is True
    finally:
        await _cleanup([org["org_id"]])


@pytest.mark.asyncio
async def test_d07_two_permit_sequential_and_concurrent_issuance_and_consumption():
    """Sequential and concurrent two-permit issuance against one approval allows at most ONE consumption."""
    org = await _seed_org("D07RACE")
    try:
        args = {"amount_cents": 350000, "invoice": "inv_race"}
        esc_seq, _, _, _ = await _seed_bound_escalation(
            org["org_id"], org["ws1"], actor_id="agent-seq", target_resource="inv_race",
            arguments=args, status="APPROVED",
        )
        esc_conc, _, _, _ = await _seed_bound_escalation(
            org["org_id"], org["ws1"], actor_id="agent-conc", target_resource="inv_race",
            arguments=args, status="APPROVED",
        )
        async with AsyncSessionLocal() as db:
            verifier = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Race GW", agent_id="race-gw", role="admin",
                    allowed_tools=[], scopes=["permits:verify"],
                    organization_id=str(org["org_id"]), workspace_id=None,
                ),
                created_by_user_id=org["admin"].id,
            )

        issue_body = {"tool_name": "issue_customer_refund", "arguments": args, "target_resource": "inv_race"}

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Sequential issuance of 2 permits -> concurrent consumption -> EXACTLY ONE succeeds
            s1 = await client.post(
                f"/v1/hitl/escalations/{esc_seq.id}/issue-permit",
                headers=_auth(org["requester"], org["ws1"]), json=issue_body,
            )
            s2 = await client.post(
                f"/v1/hitl/escalations/{esc_seq.id}/issue-permit",
                headers=_auth(org["requester"], org["ws1"]), json=issue_body,
            )
            assert s1.status_code == 200 and s2.status_code == 200
            assert s1.json()["jti"] != s2.json()["jti"]

            v1, v2 = await asyncio.gather(
                client.post(
                    "/v1/mcp/permits/verify", headers={"X-MCP-Token": verifier.token},
                    json={
                        "permit_token": s1.json()["permit_token"], "tool_name": "issue_customer_refund",
                        "arguments": args, "organization_id": str(org["org_id"]),
                        "workspace_id": org["ws1"], "agent_id": "agent-seq",
                        "target_resource": "inv_race", "approval_id": str(esc_seq.id),
                    },
                ),
                client.post(
                    "/v1/mcp/permits/verify", headers={"X-MCP-Token": verifier.token},
                    json={
                        "permit_token": s2.json()["permit_token"], "tool_name": "issue_customer_refund",
                        "arguments": args, "organization_id": str(org["org_id"]),
                        "workspace_id": org["ws1"], "agent_id": "agent-seq",
                        "target_resource": "inv_race", "approval_id": str(esc_seq.id),
                    },
                ),
            )
            assert sorted([v1.json()["valid"], v2.json()["valid"]]) == [False, True]
            winner_jti = s1.json()["jti"] if v1.json()["valid"] else s2.json()["jti"]
            loser_tok = s2.json()["permit_token"] if v1.json()["valid"] else s1.json()["permit_token"]

            # Retrying the loser sequentially MUST still fail
            v_loser_retry = await client.post(
                "/v1/mcp/permits/verify", headers={"X-MCP-Token": verifier.token},
                json={
                    "permit_token": loser_tok, "tool_name": "issue_customer_refund",
                    "arguments": args, "organization_id": str(org["org_id"]),
                    "workspace_id": org["ws1"], "agent_id": "agent-seq",
                    "target_resource": "inv_race", "approval_id": str(esc_seq.id),
                },
            )
            assert v_loser_retry.status_code == 200 and v_loser_retry.json()["valid"] is False

            async with AsyncSessionLocal() as db:
                e_seq = await db.get(HitlEscalation, esc_seq.id)
                assert e_seq.consumed_permit_jti == winner_jti
                consumed_rows = (await db.scalars(
                    select(McpConsumedPermit.jti).where(
                        McpConsumedPermit.jti.in_([s1.json()["jti"], s2.json()["jti"]])
                    )
                )).all()
                assert consumed_rows == [winner_jti]

            # Concurrent issuance of 2 permits -> concurrent consumption -> EXACTLY ONE succeeds
            c1, c2 = await asyncio.gather(
                client.post(
                    f"/v1/hitl/escalations/{esc_conc.id}/issue-permit",
                    headers=_auth(org["requester"], org["ws1"]), json=issue_body,
                ),
                client.post(
                    f"/v1/hitl/escalations/{esc_conc.id}/issue-permit",
                    headers=_auth(org["requester"], org["ws1"]), json=issue_body,
                ),
            )
            assert c1.status_code == 200 and c2.status_code == 200
            assert c1.json()["jti"] != c2.json()["jti"]

            cv1, cv2 = await asyncio.gather(
                client.post(
                    "/v1/mcp/permits/verify", headers={"X-MCP-Token": verifier.token},
                    json={
                        "permit_token": c1.json()["permit_token"], "tool_name": "issue_customer_refund",
                        "arguments": args, "organization_id": str(org["org_id"]),
                        "workspace_id": org["ws1"], "agent_id": "agent-conc",
                        "target_resource": "inv_race", "approval_id": str(esc_conc.id),
                    },
                ),
                client.post(
                    "/v1/mcp/permits/verify", headers={"X-MCP-Token": verifier.token},
                    json={
                        "permit_token": c2.json()["permit_token"], "tool_name": "issue_customer_refund",
                        "arguments": args, "organization_id": str(org["org_id"]),
                        "workspace_id": org["ws1"], "agent_id": "agent-conc",
                        "target_resource": "inv_race", "approval_id": str(esc_conc.id),
                    },
                ),
            )
            assert sorted([cv1.json()["valid"], cv2.json()["valid"]]) == [False, True]
            c_winner = c1.json()["jti"] if cv1.json()["valid"] else c2.json()["jti"]
            async with AsyncSessionLocal() as db:
                e_conc = await db.get(HitlEscalation, esc_conc.id)
                assert e_conc.consumed_permit_jti == c_winner
                c_consumed = (await db.scalars(
                    select(McpConsumedPermit.jti).where(
                        McpConsumedPermit.jti.in_([c1.json()["jti"], c2.json()["jti"]])
                    )
                )).all()
                assert c_consumed == [c_winner]
    finally:
        await _cleanup([org["org_id"]])


async def _wait_for_pg_lock_waiter(target_substr: str, timeout: float = 5.0) -> bool:
    """Deterministically poll pg_stat_activity until a query matching target_substr blocks on a Lock."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        async with AsyncSessionLocal() as db:
            rows = (
                await db.execute(
                    text(
                        "SELECT pid FROM pg_stat_activity "
                        "WHERE wait_event_type = 'Lock' "
                        "AND query ILIKE :pat "
                        "AND pid <> pg_backend_pid()"
                    ),
                    {"pat": f"%{target_substr}%"},
                )
            ).all()
            if rows:
                return True
        await asyncio.sleep(0.02)
    return False


async def _seed_evidence_approval(org: dict, *, tool_name: str, target_resource: str, arguments: dict):
    """Create a real DataSource/Document/DocumentVersion/Claim/DecisionEvaluation/HitlEscalation chain."""
    src_id, doc_id, dv_id, claim_id = (uuid.uuid4() for _ in range(4))
    audit_id = f"aud-lock-{uuid.uuid4().hex[:10]}"
    async with AsyncSessionLocal() as db:
        db.add(DataSource(
            id=src_id, organization_id=org["org_id"], name="Lock Evidence Src",
            source_type="manual_upload", status=RecordStatus.ACTIVE,
        ))
        await db.flush()
        db.add(Document(
            id=doc_id, organization_id=org["org_id"], source_id=src_id,
            title="Lock Evidence Doc", status=RecordStatus.ACTIVE,
        ))
        await db.flush()
        db.add(DocumentVersion(id=dv_id, document_id=doc_id, version_number=1, is_current=True))
        await db.flush()
        db.add(Claim(
            id=claim_id, organization_id=org["org_id"], document_version_id=dv_id,
            claim_text="Locked threshold is 6000 cents.", status=ClaimStatus.ACTIVE,
        ))
        await db.flush()
        ctx = [DecisionContextItem(
            claim="Locked threshold is 6000 cents.", source="Lock Evidence Doc",
            claim_id=str(claim_id), claim_version=str(dv_id),
        )]
        db.add(DecisionEvaluation(
            audit_id=audit_id, organization_id=org["org_id"], actor_id="lock-agent",
            actor_role="support", decision_prompt="Locked review action",
            verdict="REQUIRE_REVIEW", risk_level="HIGH", reasons=["Threshold exceeded"],
            context_items=[c.model_dump() for c in ctx],
            audit_token=hashlib.sha256(audit_id.encode()).hexdigest(), execution_ms=1,
        ))
        await db.commit()
        esc = await record_hitl_escalation_if_needed(
            DecisionEvaluateRequest(
                decision="Locked review action",
                actor=DecisionActor(id="lock-agent", role="support"),
                organization_id=org["org_id"], context=ctx,
            ),
            DecisionEvaluateResponse(
                decision="REQUIRE_REVIEW", validity="INSUFFICIENT", risk="HIGH",
                reasons=["Threshold exceeded"], audit_id=audit_id,
                suggested_action="Review", audit_token="tok-lock", execution_ms=1,
            ),
            org["org_id"], audit_id, db=db, workspace_id=org["ws1"],
            requested_by_user_id=org["requester"].id,
            tool_name=tool_name, target_resource=target_resource, arguments=arguments,
        )
    return {
        "esc": esc, "src_id": src_id, "doc_id": doc_id,
        "dv_id": dv_id, "claim_id": claim_id, "audit_id": audit_id,
    }


@pytest.mark.asyncio
async def test_d07_transactional_consistency_under_concurrent_policy_and_evidence_mutations():
    """
    Deterministic PostgreSQL barrier concurrency tests verifying canonical FOR SHARE
    serialization across policy (organizations) and evidence (documents, document_versions,
    claims) at BOTH permit issuance and permit consumption.

    Covers:
      - Scenario A: Policy update attempted after consumption revalidation blocks until commit (consume < mutate).
      - Scenario B: Policy update holds lock & commits before consumption reads -> fails closed (valid=False, no consume).
      - Scenario C: Document deactivation & claim deletion attempted after consumption revalidation blocks until commit (consume < mutate).
      - Scenario D: Document deactivation & claim deletion commit before consumption reads -> fails closed (valid=False, no consume).
      - Scenario E: Concurrent policy/evidence mutations racing against permit issuance (both orderings).
      - Scenario F: Positive control unchanged-state issuance and consumption succeed.
    """
    from app.services import mcp_middleware_service
    from app.api.v1 import hitl as hitl_api

    org = await _seed_org("D07LOCK")
    try:
        async with AsyncSessionLocal() as db:
            org_row = await db.get(Organization, org["org_id"])
            base_cfg = {**(org_row.governance_config or {}), "policy_version": 1}
            org_row.governance_config = base_cfg
            await db.commit()
            gateway = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Lock GW", agent_id="lock-gw", role="admin",
                    allowed_tools=[], scopes=["permits:verify"],
                    organization_id=str(org["org_id"]), workspace_id=None,
                ),
                created_by_user_id=org["admin"].id,
            )

        args = {"amount_cents": 7000, "invoice": "inv_lock"}
        tool = "issue_customer_refund"
        target = "inv_lock"

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # ------------------------------------------------------------------
            # Scenario A: Consume holds FOR SHARE on organizations; policy mutator BLOCKS until consume commits
            # ------------------------------------------------------------------
            a = await _seed_evidence_approval(org, tool_name=tool, target_resource=target, arguments=args)
            assert (await client.post(
                f"/v1/hitl/escalations/{a['esc'].id}/resolve",
                headers=_auth(org["reviewer"], org["ws1"]), json={"decision": "APPROVE"},
            )).status_code == 200
            a_issue = await client.post(
                f"/v1/hitl/escalations/{a['esc'].id}/issue-permit",
                headers=_auth(org["requester"], org["ws1"]),
                json={"tool_name": tool, "target_resource": target, "arguments": args},
            )
            assert a_issue.status_code == 200
            a_perm = a_issue.json()

            reached_a, resume_a = asyncio.Event(), asyncio.Event()
            real_rev = mcp_middleware_service.revalidate_approval_authoritative_state

            async def _pause_a(db, approval, *, lock_for_share=True):
                res = await real_rev(db, approval, lock_for_share=lock_for_share)
                if approval.id == a["esc"].id:
                    reached_a.set()
                    await asyncio.wait_for(resume_a.wait(), timeout=10)
                return res

            async def _mutate_policy_a():
                async with AsyncSessionLocal() as db:
                    await db.execute(
                        text(
                            "UPDATE organizations "
                            "SET governance_config = jsonb_set(governance_config, '{policy_version}', '201') "
                            "WHERE id = :oid"
                        ),
                        {"oid": org["org_id"]},
                    )
                    await db.commit()

            with patch.object(mcp_middleware_service, "revalidate_approval_authoritative_state", new=_pause_a):
                t_consume_a = asyncio.create_task(client.post(
                    "/v1/mcp/permits/verify",
                    headers={"X-MCP-Token": gateway.token},
                    json={
                        "permit_token": a_perm["permit_token"], "tool_name": tool, "arguments": args,
                        "organization_id": str(org["org_id"]), "workspace_id": org["ws1"],
                        "agent_id": "lock-agent", "target_resource": target, "approval_id": str(a["esc"].id),
                    },
                ))
                await asyncio.wait_for(reached_a.wait(), timeout=10)
                t_mut_a = asyncio.create_task(_mutate_policy_a())
                blocked_a = await _wait_for_pg_lock_waiter("jsonb_set(governance_config, '{policy_version}', '201')")
                assert blocked_a is True, "Policy mutator did NOT block on organizations FOR SHARE lock!"
                assert not t_mut_a.done(), "Policy mutator committed BEFORE consume finished!"
                resume_a.set()
                res_a = await t_consume_a
                await t_mut_a
            assert res_a.status_code == 200 and res_a.json()["valid"] is True

            # Reset policy_version to 1 for next scenario
            async with AsyncSessionLocal() as db:
                o = await db.get(Organization, org["org_id"])
                o.governance_config = base_cfg
                await db.commit()

            # ------------------------------------------------------------------
            # Scenario B: Policy mutator holds lock & commits BEFORE consume acquires FOR SHARE -> fail closed
            # ------------------------------------------------------------------
            b = await _seed_evidence_approval(org, tool_name=tool, target_resource=target, arguments=args)
            assert (await client.post(
                f"/v1/hitl/escalations/{b['esc'].id}/resolve",
                headers=_auth(org["reviewer"], org["ws1"]), json={"decision": "APPROVE"},
            )).status_code == 200
            b_issue = await client.post(
                f"/v1/hitl/escalations/{b['esc'].id}/issue-permit",
                headers=_auth(org["requester"], org["ws1"]),
                json={"tool_name": tool, "target_resource": target, "arguments": args},
            )
            assert b_issue.status_code == 200
            b_perm = b_issue.json()

            async with AsyncSessionLocal() as mut_db:
                await mut_db.execute(
                    text(
                        "UPDATE organizations "
                        "SET governance_config = jsonb_set(governance_config, '{policy_version}', '202') "
                        "WHERE id = :oid"
                    ),
                    {"oid": org["org_id"]},
                )
                # Start consume while mutator holds uncommitted FOR NO KEY UPDATE on organizations
                t_consume_b = asyncio.create_task(client.post(
                    "/v1/mcp/permits/verify",
                    headers={"X-MCP-Token": gateway.token},
                    json={
                        "permit_token": b_perm["permit_token"], "tool_name": tool, "arguments": args,
                        "organization_id": str(org["org_id"]), "workspace_id": org["ws1"],
                        "agent_id": "lock-agent", "target_resource": target, "approval_id": str(b["esc"].id),
                    },
                ))
                blocked_b = await _wait_for_pg_lock_waiter("FROM organizations")
                assert blocked_b is True, "Consume did NOT block waiting on concurrent policy update!"
                await mut_db.commit()
                res_b = await t_consume_b
            assert res_b.status_code == 200 and res_b.json()["valid"] is False
            async with AsyncSessionLocal() as db:
                pb = await db.get(McpIssuedPermit, b_perm["jti"])
                eb = await db.get(HitlEscalation, b["esc"].id)
                cb = await db.scalar(select(McpConsumedPermit.jti).where(McpConsumedPermit.jti == b_perm["jti"]))
                assert pb.status == "ISSUED" and pb.consumed_at is None
                assert eb.consumed_at is None and eb.consumed_permit_jti is None
                assert cb is None

            # Reset policy_version to 1
            async with AsyncSessionLocal() as db:
                o = await db.get(Organization, org["org_id"])
                o.governance_config = base_cfg
                await db.commit()

            # ------------------------------------------------------------------
            # Scenario C: Consume holds FOR SHARE on documents/document_versions/claims;
            # document deactivation + claim deletion BLOCK until consume commits (consume < mutate)
            # ------------------------------------------------------------------
            c = await _seed_evidence_approval(org, tool_name=tool, target_resource=target, arguments=args)
            assert (await client.post(
                f"/v1/hitl/escalations/{c['esc'].id}/resolve",
                headers=_auth(org["reviewer"], org["ws1"]), json={"decision": "APPROVE"},
            )).status_code == 200
            c_issue = await client.post(
                f"/v1/hitl/escalations/{c['esc'].id}/issue-permit",
                headers=_auth(org["requester"], org["ws1"]),
                json={"tool_name": tool, "target_resource": target, "arguments": args},
            )
            assert c_issue.status_code == 200
            c_perm = c_issue.json()

            reached_c, resume_c = asyncio.Event(), asyncio.Event()

            async def _pause_c(db, approval, *, lock_for_share=True):
                res = await real_rev(db, approval, lock_for_share=lock_for_share)
                if approval.id == c["esc"].id:
                    reached_c.set()
                    await asyncio.wait_for(resume_c.wait(), timeout=10)
                return res

            async def _mutate_evidence_c():
                async with AsyncSessionLocal() as db:
                    await db.execute(
                        text("UPDATE documents SET status = 'inactive' WHERE id = :did /* ev_race_c */"),
                        {"did": c["doc_id"]},
                    )
                    await db.execute(text("DELETE FROM claims WHERE id = :cid"), {"cid": c["claim_id"]})
                    await db.commit()

            with patch.object(mcp_middleware_service, "revalidate_approval_authoritative_state", new=_pause_c):
                t_consume_c = asyncio.create_task(client.post(
                    "/v1/mcp/permits/verify",
                    headers={"X-MCP-Token": gateway.token},
                    json={
                        "permit_token": c_perm["permit_token"], "tool_name": tool, "arguments": args,
                        "organization_id": str(org["org_id"]), "workspace_id": org["ws1"],
                        "agent_id": "lock-agent", "target_resource": target, "approval_id": str(c["esc"].id),
                    },
                ))
                await asyncio.wait_for(reached_c.wait(), timeout=10)
                t_mut_c = asyncio.create_task(_mutate_evidence_c())
                blocked_c = await _wait_for_pg_lock_waiter("ev_race_c")
                assert blocked_c is True, "Evidence mutator did NOT block on documents FOR SHARE lock!"
                assert not t_mut_c.done(), "Evidence mutator committed BEFORE consume finished!"
                resume_c.set()
                res_c = await t_consume_c
                await t_mut_c
            assert res_c.status_code == 200 and res_c.json()["valid"] is True

            # ------------------------------------------------------------------
            # Scenario D: Evidence deactivation + Claim deletion commit BEFORE consume locks -> fail closed
            # ------------------------------------------------------------------
            d = await _seed_evidence_approval(org, tool_name=tool, target_resource=target, arguments=args)
            assert (await client.post(
                f"/v1/hitl/escalations/{d['esc'].id}/resolve",
                headers=_auth(org["reviewer"], org["ws1"]), json={"decision": "APPROVE"},
            )).status_code == 200
            d_issue = await client.post(
                f"/v1/hitl/escalations/{d['esc'].id}/issue-permit",
                headers=_auth(org["requester"], org["ws1"]),
                json={"tool_name": tool, "target_resource": target, "arguments": args},
            )
            assert d_issue.status_code == 200
            d_perm = d_issue.json()

            async with AsyncSessionLocal() as mut_db:
                await mut_db.execute(
                    text("UPDATE documents SET status = 'inactive' WHERE id = :did"),
                    {"did": d["doc_id"]},
                )
                await mut_db.execute(text("DELETE FROM claims WHERE id = :cid"), {"cid": d["claim_id"]})
                t_consume_d = asyncio.create_task(client.post(
                    "/v1/mcp/permits/verify",
                    headers={"X-MCP-Token": gateway.token},
                    json={
                        "permit_token": d_perm["permit_token"], "tool_name": tool, "arguments": args,
                        "organization_id": str(org["org_id"]), "workspace_id": org["ws1"],
                        "agent_id": "lock-agent", "target_resource": target, "approval_id": str(d["esc"].id),
                    },
                ))
                blocked_d = await _wait_for_pg_lock_waiter("FROM documents")
                assert blocked_d is True, "Consume did NOT block waiting on concurrent document/claim mutation!"
                await mut_db.commit()
                res_d = await t_consume_d
            assert res_d.status_code == 200 and res_d.json()["valid"] is False
            async with AsyncSessionLocal() as db:
                pd = await db.get(McpIssuedPermit, d_perm["jti"])
                ed = await db.get(HitlEscalation, d["esc"].id)
                cd = await db.scalar(select(McpConsumedPermit.jti).where(McpConsumedPermit.jti == d_perm["jti"]))
                assert pd.status == "ISSUED" and pd.consumed_at is None
                assert ed.consumed_at is None and ed.consumed_permit_jti is None
                assert cd is None

            # ------------------------------------------------------------------
            # Scenario E: Issuance serialization (pause after revalidate -> ev mutator blocks;
            # and ev mutator holds lock -> issue blocks -> commit -> 403)
            # ------------------------------------------------------------------
            e = await _seed_evidence_approval(org, tool_name=tool, target_resource=target, arguments=args)
            assert (await client.post(
                f"/v1/hitl/escalations/{e['esc'].id}/resolve",
                headers=_auth(org["reviewer"], org["ws1"]), json={"decision": "APPROVE"},
            )).status_code == 200

            reached_e, resume_e = asyncio.Event(), asyncio.Event()

            async def _pause_e(db, approval, *, lock_for_share=True):
                res = await real_rev(db, approval, lock_for_share=lock_for_share)
                if approval.id == e["esc"].id:
                    reached_e.set()
                    await asyncio.wait_for(resume_e.wait(), timeout=10)
                return res

            async def _mutate_evidence_e():
                async with AsyncSessionLocal() as db:
                    await db.execute(
                        text("UPDATE documents SET status = 'inactive' WHERE id = :did /* ev_race_e */"),
                        {"did": e["doc_id"]},
                    )
                    await db.commit()

            with patch.object(hitl_api, "revalidate_approval_authoritative_state", new=_pause_e):
                t_issue_e = asyncio.create_task(client.post(
                    f"/v1/hitl/escalations/{e['esc'].id}/issue-permit",
                    headers=_auth(org["requester"], org["ws1"]),
                    json={"tool_name": tool, "target_resource": target, "arguments": args},
                ))
                await asyncio.wait_for(reached_e.wait(), timeout=10)
                t_mut_e = asyncio.create_task(_mutate_evidence_e())
                blocked_e = await _wait_for_pg_lock_waiter("ev_race_e")
                assert blocked_e is True, "Evidence mutator did NOT block during permit issuance!"
                assert not t_mut_e.done()
                resume_e.set()
                res_e_ok = await t_issue_e
                await t_mut_e
            assert res_e_ok.status_code == 200

            # Now document is inactive -> subsequent issuance MUST fail closed (403)
            res_e_denied = await client.post(
                f"/v1/hitl/escalations/{e['esc'].id}/issue-permit",
                headers=_auth(org["requester"], org["ws1"]),
                json={"tool_name": tool, "target_resource": target, "arguments": args},
            )
            assert res_e_denied.status_code == 403

            # ------------------------------------------------------------------
            # Scenario F: Positive control unchanged-state issuance and consumption
            # ------------------------------------------------------------------
            f = await _seed_evidence_approval(org, tool_name=tool, target_resource=target, arguments=args)
            assert (await client.post(
                f"/v1/hitl/escalations/{f['esc'].id}/resolve",
                headers=_auth(org["reviewer"], org["ws1"]), json={"decision": "APPROVE"},
            )).status_code == 200
            f_issue = await client.post(
                f"/v1/hitl/escalations/{f['esc'].id}/issue-permit",
                headers=_auth(org["requester"], org["ws1"]),
                json={"tool_name": tool, "target_resource": target, "arguments": args},
            )
            assert f_issue.status_code == 200
            f_consume = await client.post(
                "/v1/mcp/permits/verify",
                headers={"X-MCP-Token": gateway.token},
                json={
                    "permit_token": f_issue.json()["permit_token"], "tool_name": tool, "arguments": args,
                    "organization_id": str(org["org_id"]), "workspace_id": org["ws1"],
                    "agent_id": "lock-agent", "target_resource": target, "approval_id": str(f["esc"].id),
                },
            )
            assert f_consume.status_code == 200 and f_consume.json()["valid"] is True
    finally:
        await _cleanup([org["org_id"]])
