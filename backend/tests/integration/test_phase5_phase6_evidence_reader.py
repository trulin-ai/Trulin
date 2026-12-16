import uuid

from app.core.config import settings
from app.schemas.chat import DecisionOutcome, EvidenceReaderResult
from app.services.evidence_reader import EvidenceReader
from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer


def test_phase5_evidence_reader_decisions_and_validators():
    c_prohibit = {
        "claim_id": "cl_vpn_1",
        "claim_text": "Remote employees must not work from public Wi-Fi without an active corporate VPN.",
        "modality": "CANNOT",
    }
    res = EvidenceReader.read_evidence(
        question="Can remote employees work from public Wi-Fi without VPN?",
        intent="action_assessment",
        candidate_claims=[c_prohibit],
    )
    assert res.validated is True
    assert res.decision == DecisionOutcome.PROHIBITED
    assert res.selected_claim_ids == ["cl_vpn_1"]

    # Validator blocks PROHIBITED resting solely on MAY/SHOULD without prohibitive text
    bad_prohibit = EvidenceReaderResult(
        decision=DecisionOutcome.PROHIBITED,
        selected_claim_ids=["cl_may_1"],
        rationale="Employees may use corporate VPN.",
    )
    validated_bad = EvidenceReader.validate_result(
        bad_prohibit,
        [{"claim_id": "cl_may_1", "claim_text": "Employees may use corporate VPN.", "modality": "MAY"}],
    )
    assert validated_bad.validated is False
    assert validated_bad.decision == DecisionOutcome.NOT_ESTABLISHED
    assert "prohibited_decision_cannot_rest_on_may_or_should" in validated_bad.validation_errors

    # Validator blocks unknown claim_id and ungrounded numbers
    bad_num = EvidenceReaderResult(
        decision=DecisionOutcome.PERMITTED,
        selected_claim_ids=["cl_1"],
        rationale="Session timeout is 99 hours.",
    )
    validated_num = EvidenceReader.validate_result(
        bad_num,
        [{"claim_id": "cl_1", "claim_text": "Session timeout is 8 hours.", "modality": "IS"}],
    )
    assert validated_num.validated is False
    assert any("ungrounded_numbers" in e for e in validated_num.validation_errors)


def test_phase6_evidence_reader_flag_and_server_side_depth(monkeypatch):
    monkeypatch.setattr(settings, "enable_evidence_reader", True)
    citations = [
        {
            "claim_id": "cl_vpn_1",
            "source_index": 1,
            "claim_text": "Remote employees must not work from public Wi-Fi without an active corporate VPN.",
            "source_title": "Remote Access Policy",
            "document_id": str(uuid.uuid4()),
            "modality": "CANNOT",
            "trust_score": 0.96,
        }
    ]
    brief_contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="Can remote employees work from public Wi-Fi without VPN?",
        citations=citations,
        requested_depth="brief",
    )
    assert brief_contract.decision_outcome == "PROHIBITED"
    assert brief_contract.explanation_blocks == []

    detailed_contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="Can remote employees work from public Wi-Fi without VPN?",
        citations=citations,
        requested_depth="detailed",
    )
    assert detailed_contract.decision_outcome == "PROHIBITED"
    assert len(detailed_contract.explanation_blocks) >= 1
