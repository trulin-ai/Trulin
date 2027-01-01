import uuid
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from app.db.models.hitl_escalation import HitlEscalation
from app.schemas.decision import DecisionActor, DecisionEvaluateRequest, DecisionEvaluateResponse
from app.services.hitl_service import (
    HitlPersistenceError,
    effective_approval_status,
    record_hitl_escalation_if_needed,
    validate_approval_for_authorization,
)


@pytest.mark.asyncio
async def test_hitl_escalation_skipped_for_allow():
    req = DecisionEvaluateRequest(
        decision="Check inventory for standard item #101",
        actor=DecisionActor(id="test-agent", role="catalog_reader"),
    )
    decision = DecisionEvaluateResponse(
        decision="ALLOW",
        validity="VALID",
        risk="LOW",
        reasons=[],
        audit_id="audit-123",
        suggested_action=None,
        audit_token="audit-allow-test-123",
        execution_ms=12,
    )
    res = await record_hitl_escalation_if_needed(req, decision, uuid.uuid4(), "audit-123")
    assert res is None


@pytest.mark.asyncio
async def test_hitl_escalation_fails_closed_when_db_unavailable():
    """
    PQ4-C (D04): Updated from historical in-memory fallback contract.
    When PostgreSQL is unavailable, record_hitl_escalation_if_needed MUST raise
    HitlPersistenceError instead of returning a fabricated non-durable object.
    """
    org_id = uuid.uuid4()
    req = DecisionEvaluateRequest(
        decision="Refund $3,200 payment for customer dispute ticket #441",
        actor=DecisionActor(id="billing-bot", role="billing_agent"),
        organization_id=org_id,
    )
    decision = DecisionEvaluateResponse(
        decision="REQUIRE_REVIEW",
        validity="INSUFFICIENT",
        risk="HIGH",
        reasons=["Dual custody rule requires secondary signoff on refund > $2,500"],
        audit_id="audit-456",
        suggested_action="Escalate to finance supervisor",
        audit_token="audit-token-456",
        execution_ms=25,
    )
    with patch("app.services.hitl_service.AsyncSessionLocal", side_effect=RuntimeError("db_offline")):
        with pytest.raises(HitlPersistenceError):
            await record_hitl_escalation_if_needed(
                req, decision, org_id, "audit-456", workspace_id="ws_alpha"
            )


def test_hitl_model_and_unbound_historical_rejection():
    org_id = uuid.uuid4()
    esc = HitlEscalation(
        organization_id=org_id,
        audit_id="audit-test-999",
        actor_id="agent-007",
        actor_role="compliance_officer",
        action_prompt="Modify data retention policy to 1 year",
        reasons=["Requires CISO sign-off"],
        category="Regulatory & Contractual SLA",
        liability_prevented_usd=15000.0,
        status="APPROVED",
        binding_complete=False,
        created_at=datetime.now(timezone.utc),
    )
    assert esc.category == "Regulatory & Contractual SLA"
    assert esc.liability_prevented_usd == 15000.0
    assert effective_approval_status(esc) == "APPROVED"
    ok, reason = validate_approval_for_authorization(
        esc,
        organization_id=str(org_id),
        workspace_id="ws_alpha",
        tool_name="update_policy",
        target_resource=None,
        args_hash="a" * 64,
        policy_digest=None,
        evidence_digest=None,
    )
    assert ok is False and "unbound" in reason.lower()
