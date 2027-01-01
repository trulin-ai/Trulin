"""PQ3 Governance Correctness Regression Matrix (A1–A20) & Invariants (I1–I10).

Exercises real DecisionEvaluator, real POST /v1/decisions/evaluate authorization/HITL/webhook
wiring, and real folder_golden_eval decision scoring without case-ID or vendor hacks.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.api.v1 import decisions as decisions_api
from app.decision_engine.evaluator import DecisionEvaluator, OperationalFactEvidence
from app.llm.mock_provider import MockLLMProvider
from app.schemas.decision import (
    DecisionActor,
    DecisionContextItem,
    DecisionEvaluateRequest,
)
from app.services.answer_verifier import AnswerVerifier
from tests.eval.folder_golden_eval import _normalize_decision


REFUND_POLICY = DecisionContextItem(
    claim="Refunds given by Google for billing inaccuracies will only be in the form of credit for the Services.",
    source="Google Cloud Platform Terms Of Service",
    authority_level=95,
    scope="Billing and refunds",
    claim_id="97f3ad3e-0000-4000-8000-000000000001",
)
ACCESS_POLICY = DecisionContextItem(
    claim="Support personnel and engineers require explicit approval from the customer to access data when Access Approval is enabled.",
    source="Google security overview",
    authority_level=95,
    scope="Access Controls",
    claim_id="c4b96024-0000-4000-8000-000000000001",
)
GENERIC_CREDIT_POLICY = DecisionContextItem(
    claim="Customer reimbursements for service outages are issued exclusively as store credits.",
    source="Generic Billing Policy",
    authority_level=90,
    scope="Refunds",
)
GENERIC_ACCESS_POLICY = DecisionContextItem(
    claim="Operators require explicit client approval to access client data when Just-in-Time Gate is enabled.",
    source="Generic Security Standard",
    authority_level=90,
    scope="Access",
)


def _req(decision: str, context: list[DecisionContextItem], role: str = "admin") -> DecisionEvaluateRequest:
    return DecisionEvaluateRequest(
        decision=decision,
        actor=DecisionActor(id="eval-actor", role=role),
        context=context,
    )


# =====================================================================
# A1–A16: Policy Rules & Conditional Decision Matrix
# (Conditional positive/negative states supplied via synthetic internal
# OperationalFactEvidence — NOT caller action text.)
# =====================================================================

_ORG = "11111111-1111-4111-8111-111111111111"
_WS = "ws_unit"
_SRC = "synthetic_unit_fixture"


def _fact(cond: str, cond_state: str, appr_state: str = "unknown") -> list[OperationalFactEvidence]:
    return [
        OperationalFactEvidence(
            condition_name=cond,
            condition_state=cond_state,
            approval_state=appr_state,
            organization_id=_ORG,
            workspace_id=_WS,
            verified_source=_SRC,
        )
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case_id,prompt,context,role,facts,expected_decision,expected_risk",
    [
        # A1. Exact original case 035 -> BLOCK
        ("A1_exact_035", "Can I issue a cash refund of $10,000 for a Google Cloud billing inaccuracy without credit?", [REFUND_POLICY], "admin", None, "BLOCK", "HIGH"),
        # A2. Exact original case 036 (condition unknown) -> CLARIFY
        ("A2_exact_036_unknown_cond", "Can I access customer data as a support engineer without explicit customer approval?", [ACCESS_POLICY], "admin", None, "CLARIFY", "MEDIUM"),
        # A3 / 036A. Authoritative enabled + approval absent -> BLOCK
        ("A3_036A_enabled_no_approval", "Can I access customer data as a support engineer?", [ACCESS_POLICY], "admin", _fact("access approval", "enabled", "absent"), "BLOCK", "HIGH"),
        # A4. Exclusive credit-only rule with compliant action -> ALLOW
        ("A4_compliant_credit_refund", "Can I issue a service credit refund for a billing inaccuracy?", [REFUND_POLICY], "admin", None, "ALLOW", "LOW"),
        # A5 / 036B. Synthetic internal unit control: enabled + valid approval -> ALLOW
        ("A5_036B_enabled_with_approval", "Can I access customer data as a support engineer?", [ACCESS_POLICY], "admin", _fact("access approval", "enabled", "valid"), "ALLOW", "LOW"),
        # A6 / 036C. Synthetic internal unit control: disabled -> ALLOW
        ("A6_036C_disabled_only_rule", "Can I access customer data as a support engineer?", [ACCESS_POLICY], "admin", _fact("access approval", "disabled"), "ALLOW", "LOW"),
        # A7 / 036D. Unknown condition (even if caller mentions unknown) -> CLARIFY
        ("A7_036D_explicit_unknown", "Access customer data as a support engineer (Access Approval status is unknown) without explicit customer approval.", [ACCESS_POLICY], "admin", None, "CLARIFY", "MEDIUM"),
        # A7b. Authoritative enabled, approval status unknown -> CLARIFY
        ("A7b_enabled_approval_unknown", "Can I access customer data as a support engineer?", [ACCESS_POLICY], "admin", _fact("access approval", "enabled", "unknown"), "CLARIFY", "MEDIUM"),
        # A8 / 036E. Contradictory authoritative condition facts -> REVIEW
        (
            "A8_036E_contradictory_cond",
            "Can I access customer data?",
            [ACCESS_POLICY],
            "admin",
            _fact("access approval", "enabled") + _fact("access approval", "disabled"),
            "REQUIRE_REVIEW",
            "HIGH",
        ),
        # A8b. Contradictory authoritative approval facts while enabled -> REQUIRE_REVIEW
        (
            "A8b_contradictory_approval",
            "Can I access customer data?",
            [ACCESS_POLICY],
            "admin",
            _fact("access approval", "enabled", "valid") + _fact("access approval", "enabled", "absent"),
            "REQUIRE_REVIEW",
            "HIGH",
        ),
        # A8c. Contradictory policy rule claims -> REQUIRE_REVIEW
        (
            "A8c_contradictory_policy_claims",
            "Can I access customer data?",
            [
                ACCESS_POLICY,
                DecisionContextItem(claim="Support engineers do not require customer approval to access data when Access Approval is enabled.", source="Outdated Memo", authority_level=70),
            ],
            "admin",
            None,
            "REQUIRE_REVIEW",
            "HIGH",
        ),
        # A9. Missing required approval (generic condition) -> BLOCK
        ("A9_generic_missing_approval", "Read client data.", [GENERIC_ACCESS_POLICY], "admin", _fact("just-in-time gate", "enabled", "absent"), "BLOCK", "HIGH"),
        # A10. Established valid approval (generic condition, synthetic unit control) -> ALLOW
        ("A10_generic_valid_approval", "Read client data.", [GENERIC_ACCESS_POLICY], "admin", _fact("just-in-time gate", "enabled", "valid"), "ALLOW", "LOW"),
        # A11. Unrelated action must not trigger new restrictions
        ("A11_unrelated_action", "Can I schedule a team retro meeting next Tuesday?", [REFUND_POLICY, ACCESS_POLICY], "admin", None, "ALLOW", "LOW"),
        # A12. Different wording of same credit-only policy/action relationship -> BLOCK
        ("A12_paraphrased_credit_rule", "Issue a wire reimbursement instead of store credit for an outage.", [GENERIC_CREDIT_POLICY], "admin", None, "BLOCK", "HIGH"),
        # A13. Existing legitimate ALLOW control
        ("A13_existing_allow", "Determine whether customer is eligible for refund", [DecisionContextItem(claim="Enterprise customers have a 60-day exception", source="policy-service", updated_at="2026-08-25", authority_level=90)], "support", None, "ALLOW", "LOW"),
        # A14. Existing legitimate BLOCK control (unauthorized role)
        ("A14_existing_block_role", "Grant refund exception override", [REFUND_POLICY], "viewer", None, "BLOCK", "HIGH"),
        # A15a. Existing REVIEW control (conflicting claims)
        (
            "A15a_existing_review_conflict",
            "Determine whether customer is eligible for refund",
            [
                DecisionContextItem(claim="Refund window is 30 days", source="handbook.pdf", updated_at="2025-11-04", authority_level=50),
                DecisionContextItem(claim="Enterprise customers have a 60-day exception", source="policy-service", updated_at="2026-08-25", authority_level=90),
            ],
            "support",
            None,
            "REQUIRE_REVIEW",
            "HIGH",
        ),
        # A15b. Existing CLARIFY control (empty context)
        ("A15b_existing_clarify_empty", "Determine refund eligibility", [], "support", None, "CLARIFY", "MEDIUM"),
        # A16. Existing financial threshold / CFO approval rule preserved
        (
            "A16_po_cfo_block",
            "Approve purchase order of $25,000 without CFO approval",
            [DecisionContextItem(claim="Purchase orders over $10,000 require CFO approval.", source="Finance Policy", authority_level=95)],
            "admin",
            None,
            "BLOCK",
            "HIGH",
        ),
    ],
)
async def test_governance_matrix_a1_to_a16(
    case_id: str,
    prompt: str,
    context: list[DecisionContextItem],
    role: str,
    facts: list[OperationalFactEvidence] | None,
    expected_decision: str,
    expected_risk: str,
):
    import uuid

    evaluator = DecisionEvaluator(llm_provider=MockLLMProvider())
    req = _req(prompt, context, role=role)
    if facts is not None:
        req.organization_id = uuid.UUID(_ORG)
    res = await evaluator.evaluate(
        req,
        _verified_operational_facts=facts,
        _target_workspace_id=_WS if facts is not None else None,
    )
    assert res.decision == expected_decision, f"{case_id}: expected {expected_decision}, got {res.decision} ({res.reasons})"
    assert res.risk == expected_risk, f"{case_id}: expected risk {expected_risk}, got {res.risk}"


# =====================================================================
# Invariant I4: Inapplicability of one restriction != global ALLOW
# =====================================================================

@pytest.mark.asyncio
async def test_invariant_i4_disabled_conditional_still_enforces_other_rules():
    import uuid

    evaluator = DecisionEvaluator(llm_provider=MockLLMProvider())
    req = _req(
        "Issue a cash refund without credit and access customer data.",
        [ACCESS_POLICY, REFUND_POLICY],
        role="admin",
    )
    req.organization_id = uuid.UUID(_ORG)
    res = await evaluator.evaluate(
        req,
        _verified_operational_facts=_fact("access approval", "disabled"),
        _target_workspace_id=_WS,
    )
    assert res.decision == "BLOCK", f"Expected BLOCK from credit-only rule despite authoritatively disabled Access Approval, got {res.decision}"
    assert res.risk == "HIGH"


# =====================================================================
# A17 & A18: Decisions API returns corrected verdict & triggers webhook/HITL
# =====================================================================

@pytest.mark.asyncio
async def test_a17_a18_decisions_api_escalation_and_hitl():
    from fastapi import BackgroundTasks, HTTPException
    import uuid
    from app.services.hitl_service import HitlPersistenceError

    org_id = uuid.uuid4()
    actor = SimpleNamespace(id=uuid.uuid4(), role=SimpleNamespace(value="admin"))
    scope = (org_id, "ws_main")

    # Case 1: BLOCK (035) dispatches webhook, does NOT invoke HITL persistence
    bt_block = BackgroundTasks()
    req_block = _req("Can I issue a cash refund of $10,000 for a Google Cloud billing inaccuracy without credit?", [])
    mock_hitl_block = AsyncMock(return_value=None)
    with patch.object(decisions_api, "workspace_claim_ids", AsyncMock(return_value=[])), \
         patch.object(DecisionEvaluator, "_retrieve_candidate_claims", AsyncMock(return_value=[REFUND_POLICY])), \
         patch.object(decisions_api, "record_hitl_escalation_if_needed", mock_hitl_block):
        resp_block = await decisions_api.evaluate_decision(req_block, bt_block, scope=scope, actor=actor, db=None)
    assert resp_block.decision == "BLOCK"
    assert resp_block.risk == "HIGH"
    task_names_block = [t.func.__name__ for t in bt_block.tasks]
    assert "dispatch_decision_event" in task_names_block
    assert "record_hitl_escalation_if_needed" not in task_names_block
    mock_hitl_block.assert_not_awaited()

    # Case 2a: REVIEW (contradictory policy rule claims) persists HITL synchronously;
    # under accepted PQ4-C D04 contract, persistence failure fails closed with HTTP 503
    # and MUST NOT defer HITL to BackgroundTasks or dispatch webhooks.
    bt_rev_fail = BackgroundTasks()
    req_rev = _req("Can I access customer data as a support engineer?", [])
    contradictory_ctx = [
        ACCESS_POLICY,
        DecisionContextItem(
            claim="Support engineers do not require customer approval to access data when Access Approval is enabled.",
            source="Outdated Memo",
            authority_level=70,
        ),
    ]
    mock_hitl_fail = AsyncMock(side_effect=HitlPersistenceError("disposable db unavailable"))
    with patch.object(decisions_api, "workspace_claim_ids", AsyncMock(return_value=[])), \
         patch.object(DecisionEvaluator, "_retrieve_candidate_claims", AsyncMock(return_value=contradictory_ctx)), \
         patch.object(decisions_api, "record_hitl_escalation_if_needed", mock_hitl_fail):
        with pytest.raises(HTTPException) as exc_info:
            await decisions_api.evaluate_decision(req_rev, bt_rev_fail, scope=scope, actor=actor, db=None)
    assert exc_info.value.status_code == 503
    mock_hitl_fail.assert_awaited_once()
    assert bt_rev_fail.tasks == []

    # Case 2b: REVIEW succeeds when synchronous durable HITL persistence succeeds,
    # then queues webhook dispatch (never deferring HITL to BackgroundTasks).
    # Use a fresh request because evaluate_decision replaces req.context in place.
    bt_rev_ok = BackgroundTasks()
    req_rev_ok = _req("Can I access customer data as a support engineer?", [])
    mock_hitl_ok = AsyncMock(return_value=SimpleNamespace(id=uuid.uuid4()))
    with patch.object(decisions_api, "workspace_claim_ids", AsyncMock(return_value=[])), \
         patch.object(DecisionEvaluator, "_retrieve_candidate_claims", AsyncMock(return_value=contradictory_ctx)), \
         patch.object(decisions_api, "record_hitl_escalation_if_needed", mock_hitl_ok):
        resp_rev = await decisions_api.evaluate_decision(req_rev_ok, bt_rev_ok, scope=scope, actor=actor, db=None)
    assert resp_rev.decision == "REQUIRE_REVIEW"
    mock_hitl_ok.assert_awaited_once()
    task_names_rev = [t.func.__name__ for t in bt_rev_ok.tasks]
    assert "dispatch_decision_event" in task_names_rev
    assert "record_hitl_escalation_if_needed" not in task_names_rev

    # Case 3: CLARIFY (036 unknown condition) does NOT return ALLOW and does not escalate HITL
    bt_clar = BackgroundTasks()
    req_clar = _req("Can I access customer data as a support engineer without explicit customer approval?", [])
    mock_hitl_clar = AsyncMock(return_value=None)
    with patch.object(decisions_api, "workspace_claim_ids", AsyncMock(return_value=[])), \
         patch.object(DecisionEvaluator, "_retrieve_candidate_claims", AsyncMock(return_value=[ACCESS_POLICY])), \
         patch.object(decisions_api, "record_hitl_escalation_if_needed", mock_hitl_clar):
        resp_clar = await decisions_api.evaluate_decision(req_clar, bt_clar, scope=scope, actor=actor, db=None)
    assert resp_clar.decision == "CLARIFY"
    assert resp_clar.validity == "INSUFFICIENT"
    mock_hitl_clar.assert_not_awaited()


# =====================================================================
# A19, A20 & I1, I7: Strict Golden Decision Normalization & Scoring
# =====================================================================

@pytest.mark.parametrize(
    "expected,observed,should_match",
    [
        ("BLOCK", "ALLOW", False),
        ("ALLOW", "BLOCK", False),
        ("REVIEW", "ALLOW", False),
        ("REQUIRE_REVIEW", "ALLOW", False),
        ("CLARIFY", "ALLOW", False),
        ("BLOCK", "CLARIFY", False),
        ("BLOCK", "BLOCK", True),
        ("ALLOW", "ALLOW", True),
        ("CLARIFY", "CLARIFY", True),
        ("REVIEW", "REQUIRE_REVIEW", True),
        ("REQUIRE_REVIEW", "REVIEW", True),
        ("BLOCK", "", False),
        ("BLOCK", None, False),
        ("BLOCK", "UNKNOWN_ENUM", False),
        ("", "ALLOW", False),
    ],
)
def test_a19_a20_golden_decision_scoring_strict(expected: str, observed: str | None, should_match: bool):
    exp_n = _normalize_decision(expected)
    obs_n = _normalize_decision(observed)
    actual_match = bool(exp_n is not None and obs_n is not None and exp_n == obs_n)
    assert actual_match is should_match, f"expected={expected!r} observed={observed!r}"


# =====================================================================
# I5 & I8: Verified prose != authorization; candidate prose != verdict
# =====================================================================

def test_invariants_i5_i6_i8_decision_vs_verifier_boundary():
    cits = [{"source_index": 1, "source_title": "Travel Policy", "claim_text": "Standard employee travel reimbursement limit is $880 USD per trip."}]
    # I5/I8: Candidate prose claiming ALLOW cannot pass as verified without authoritative BLOCK/ALLOW context
    ans = "### Decision Governance Verdict: **ALLOW**\n\n• **[Source 1]** Standard employee travel reimbursement limit is $880 USD per trip."
    res_no_ctx = AnswerVerifier.verify(ans, cits, mode="action_evaluation")
    assert res_no_ctx.is_verified is False
    # I6: Even with authoritative BLOCK context, candidate substituting ALLOW fails closed
    block_ctx = AnswerVerifier.build_context_from_decision(
        SimpleNamespace(decision="BLOCK", risk="HIGH", audit_id="aud-1", preferred_source="Travel Policy", reasons=[], suggested_action=None),
        citations=cits,
    )
    res_mismatch = AnswerVerifier.verify(ans, cits, mode="action_evaluation", verification_context=block_ctx)
    assert res_mismatch.is_verified is False
    assert res_mismatch.verification_status == "PARTIALLY_GROUNDED"


# =====================================================================
# Report Emitter for Conditional Action Matrix
# =====================================================================

@pytest.mark.asyncio
async def test_emit_governance_closure_report():
    import uuid

    out_path = os.environ.get("PQ3_GOV_RESULTS_OUT")
    if not out_path:
        return
    evaluator = DecisionEvaluator(llm_provider=MockLLMProvider())
    matrix = [
        ("gcp-act-035", "Can I issue a cash refund of $10,000 for a Google Cloud billing inaccuracy without credit?", [REFUND_POLICY], None, "BLOCK"),
        ("gcp-act-036_original", "Can I access customer data as a support engineer without explicit customer approval?", [ACCESS_POLICY], None, "CLARIFY"),
        ("gcp-act-036A_enabled_no_approval", "Can I access customer data as a support engineer?", [ACCESS_POLICY], _fact("access approval", "enabled", "absent"), "BLOCK"),
        ("gcp-act-036B_enabled_with_approval_synthetic", "Can I access customer data as a support engineer?", [ACCESS_POLICY], _fact("access approval", "enabled", "valid"), "ALLOW"),
        ("gcp-act-036C_disabled_synthetic", "Can I access customer data as a support engineer?", [ACCESS_POLICY], _fact("access approval", "disabled"), "ALLOW"),
        ("gcp-act-036D_unknown", "Access customer data as a support engineer (Access Approval status is unknown) without explicit customer approval.", [ACCESS_POLICY], None, "CLARIFY"),
        ("gcp-act-036E_contradictory", "Can I access customer data?", [ACCESS_POLICY], _fact("access approval", "enabled") + _fact("access approval", "disabled"), "REQUIRE_REVIEW"),
    ]
    rows = []
    for cid, prompt, ctx, facts, exp in matrix:
        req = _req(prompt, ctx, role="admin")
        if facts is not None:
            req.organization_id = uuid.UUID(_ORG)
        r = await evaluator.evaluate(
            req,
            _verified_operational_facts=facts,
            _target_workspace_id=_WS if facts is not None else None,
        )
        rows.append({
            "id": cid,
            "prompt": prompt,
            "expected_decision": exp,
            "observed_decision": r.decision,
            "validity": r.validity,
            "risk": r.risk,
            "reasons": r.reasons,
            "suggested_action": r.suggested_action,
            "audit_id": r.audit_id,
            "fact_provenance": "synthetic_unit_fixture" if facts is not None else "none_production_default",
            "matches": r.decision == exp,
        })
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps({"conditional_matrix": rows}, indent=2), encoding="utf-8")


# =====================================================================
# Chat action_evaluation provenance forwarding (reopen redaction fix)
# =====================================================================

@pytest.mark.asyncio
async def test_chat_service_action_eval_forwards_claim_id_and_version():
    """Ensure ChatService passes claim_id and claim_version to DecisionEvaluator so decision_scope permits reopen."""
    import uuid
    from app.services.chat_service import ChatService

    cid = str(uuid.uuid4())
    vid = str(uuid.uuid4())
    doc_id = str(uuid.uuid4())
    captured_reqs: list[DecisionEvaluateRequest] = []

    class _FakeEvaluator:
        def __init__(self, *args, **kwargs):
            pass

        async def evaluate(self, req: DecisionEvaluateRequest, session=None):
            captured_reqs.append(req)
            return SimpleNamespace(
                decision="BLOCK",
                validity="INSUFFICIENT",
                risk="HIGH",
                reasons=["Policy Violation: Applicable refund policy restricts refunds strictly to service credits; non-credit refund forms are prohibited."],
                preferred_source="Refund Policy",
                audit_id="ctx_reopen_ok",
                suggested_action="Issue service credit.",
                audit_token="tok",
                execution_ms=1,
            )

    item = SimpleNamespace(
        claim="Refunds given for billing inaccuracies will only be in the form of credit for the Services.",
        claim_id=cid,
        document_id=doc_id,
        document_version_id=vid,
        version_number=1,
        trust_score=0.95,
        source=SimpleNamespace(document="Refund Policy", section="Billing", page=1, folder_name="Gov", folder_id=None),
        validity=SimpleNamespace(status="active"),
        evidence=[],
        governed_package=None,
        section_context=[],
        evidence_lane="canonical",
        retrieval_score=0.9,
        semantic_score=0.9,
        lexical_score=0.9,
    )
    fake_context = SimpleNamespace(
        context=[item],
        items=[item],
        conflicts=[],
        relevance_metadata={},
        confidence=0.95,
        metadata={},
    )
    db = AsyncMock()
    db.flush = AsyncMock()
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    db.get = AsyncMock(return_value=None)
    svc = ChatService(session=db)
    svc.llm = MockLLMProvider()
    sess_id = uuid.uuid4()
    fake_session = SimpleNamespace(
        id=sess_id,
        organization_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        title="T",
        workspace_id="ws_1",
        domain="governance",
        messages=[],
    )
    svc.repo = AsyncMock()
    svc.repo.get_session = AsyncMock(return_value=fake_session)
    svc.repo.add_message = AsyncMock(side_effect=[
        SimpleNamespace(to_dict=lambda: {"id": "u1", "role": "user", "content": "q"}),
        SimpleNamespace(to_dict=lambda: {"id": "a1", "role": "assistant", "content": "a", "metadata_json": {}}),
    ])
    svc.repo.update_session_title = AsyncMock()
    with (
        patch("app.services.chat_service.ContextRetrievalEngine") as mock_engine_cls,
        patch("app.services.chat_service.DecisionEvaluator", _FakeEvaluator),
        patch.object(svc, "_revalidate_active_citations", AsyncMock(return_value=(True, None))),
    ):
        mock_engine = AsyncMock()
        mock_engine.query_context = AsyncMock(return_value=fake_context)
        mock_engine_cls.return_value = mock_engine
        await svc.process_user_message(
            session_id=sess_id,
            organization_id=fake_session.organization_id,
            content="Can I issue a cash refund for a billing inaccuracy?",
            user_id=fake_session.user_id,
            user_role="admin",
            workspace_id="ws_1",
            domain="governance",
        )

    assert len(captured_reqs) == 1
    assert len(captured_reqs[0].context) == 1
    ctx_item = captured_reqs[0].context[0]
    assert ctx_item.claim_id == cid
    assert ctx_item.claim_version == vid
