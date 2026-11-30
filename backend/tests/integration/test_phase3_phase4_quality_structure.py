import uuid

from app.schemas.chat import StructuredClaimV2
from app.schemas.governed_context import GovernedContextPackage
from app.services.claim_quality_gate import ClaimQualityGate
from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer


def test_phase3_unspecified_and_unverified_modality_rejected_for_synthesis():
    res_unspec = ClaimQualityGate.validate_for_synthesis(
        "Remote employees use corporate VPN on public Wi-Fi.",
        modality="UNSPECIFIED",
    )
    assert res_unspec.is_coherent is False
    assert res_unspec.reason == "missing_modality"

    res_legacy = ClaimQualityGate.validate_for_synthesis(
        "Remote employees must use corporate VPN on public Wi-Fi.",
        modality="MUST",
        modality_status="UNVERIFIED",
    )
    assert res_legacy.is_coherent is False
    assert res_legacy.reason == "unverified_legacy_modality"

    pkg = GovernedContextPackage(
        claim_id="cl_test_1",
        document_title="VPN Policy",
        rule_text="Remote employees use corporate VPN.",
        verbatim_evidence="Remote employees use corporate VPN.",
    )
    assert pkg.modality == "UNSPECIFIED"


def test_phase3_evidence_span_validation():
    src = "Section 4.2: Remote employees must not work from public Wi-Fi without an active corporate VPN."
    ok = ClaimQualityGate.validate_evidence_span(
        "Remote employees must not work from public Wi-Fi without an active corporate VPN.",
        src,
    )
    assert ok.is_coherent is True

    bad = ClaimQualityGate.validate_evidence_span(
        "Remote employees may freely use public Wi-Fi without VPN.",
        src,
    )
    assert bad.is_coherent is False
    assert bad.reason == "EXTRACTION_FAILED_REVIEW"


def test_phase4_structured_claim_v2_and_conditions_attached_to_claims():
    sc = StructuredClaimV2(
        actor="remote employees",
        action="access corporate resources",
        condition="using public Wi-Fi",
        requirement="use corporate VPN",
        modality="MUST",
        scope="all remote workers",
        source_span="Remote employees must use corporate VPN when using public Wi-Fi.",
    )
    assert sc.modality == "MUST"
    assert sc.negation is False

    cid = str(uuid.uuid4())
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="Can contractors use corporate VPN?",
        citations=[
            {
                "claim_id": cid,
                "source_index": 1,
                "claim_text": "Contractors may access corporate portals provided that they use an approved corporate VPN.",
                "source_title": "Remote Access Policy",
                "document_id": str(uuid.uuid4()),
                "modality": "MAY",
                "trust_score": 0.96,
            }
        ],
    )
    assert len(contract.conditions_by_claim) >= 1
    assert contract.conditions_by_claim[0].claim_id == cid
    assert contract.conditions_by_claim[0].source_index == 1


def test_phase4_conflict_classification_by_claim_identity_and_neutral_wording():
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="Can remote employees use public Wi-Fi without VPN?",
        citations=[
            {
                "claim_id": "cl_vpn_a",
                "source_index": 1,
                "claim_text": "Remote employees must use corporate VPN on public Wi-Fi.",
                "source_title": "Security Policy v2",
                "document_id": str(uuid.uuid4()),
                "modality": "MUST",
                "trust_score": 0.95,
            }
        ],
        has_conflicts=True,
        conflicts_data=[
            {
                "claim_a_id": "cl_vpn_a",
                "claim_b_id": "cl_vpn_b",
                "claim_a_text": "Remote employees must use corporate VPN on public Wi-Fi.",
                "claim_b_text": "Remote employees cannot connect from public Wi-Fi under any circumstance.",
                "modality_a": "MUST",
                "modality_b": "CANNOT",
                "condition_a": "public wi-fi",
                "condition_b": "public wi-fi",
                "source_a": "Security Policy v2",
                "source_b": "Zero Trust Standard",
            }
        ],
    )
    assert contract.status == "DISPUTED"
    assert contract.conflict_analysis is not None
    assert contract.conflict_analysis.conflict_type == "DIRECT_CONTRADICTION"
    assert "refund" not in contract.bottom_line_answer.lower()
    assert "cancellation" not in contract.bottom_line_answer.lower()
