"""Regression tests for Priority 5: Relevance-Gate Correctness (zero false answers + preserved recall)."""

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer


def test_password_rotation_rejects_generic_days_claims():
    query = "How many days must pass before employees are forced to rotate their Entra passwords?"
    unrelated_days_claims = [
        {"claim_id": "1", "claim_text": "Either party may terminate this agreement, without cause, upon 60 days' written notice.", "source_title": "Enterprise Agreement"},
        {"claim_id": "2", "claim_text": "In most cases, you may receive a refund within 30 days of your initial purchase.", "source_title": "Microsoft subscription refund policy"},
        {"claim_id": "3", "claim_text": "EU Customer may access, export, and delete EDDA up to 90 days after termination.", "source_title": "Microsoft Products and Services DPA"},
    ]
    res = PolicyAnswerSynthesizer.synthesize_structured(query=query, citations=unrelated_days_claims)
    assert res.status == "ABSTAINED"
    assert res.verification_status == "NO_VERIFIED_RULE"


def test_aws_iam_rejects_generic_account_requirements_claims():
    query = "What are the AWS IAM root account MFA requirements?"
    unrelated_claims = [
        {"claim_id": "4", "claim_text": "Non-Compliance with these requirements may affect your ability to do business with Microsoft.", "source_title": "SupplierComm Refresh"},
        {"claim_id": "5", "claim_text": "Microsoft reserves the right to verify eligibility and suspend Product use if requirements are not met.", "source_title": "Microsoft Customer Agreement"},
    ]
    res = PolicyAnswerSynthesizer.synthesize_structured(query=query, citations=unrelated_claims)
    assert res.status == "ABSTAINED"
    assert res.verification_status == "NO_VERIFIED_RULE"


def test_positive_guards_remain_answered():
    cases = [
        (
            "What is the purpose of device-based Conditional Access policies in Microsoft Entra?",
            [{"claim_id": "c1", "claim_text": "With device-based Conditional Access policies, you can ensure that access to resources in your environment is restricted.", "source_title": "Microsoft Entra security operations guide"}],
        ),
        (
            "Who can approve or deny group membership requests and delegate control of group membership?",
            [{"claim_id": "c2", "claim_text": "The owner of the group can approve or deny membership requests and can delegate control of group membership.", "source_title": "Microsoft Entra security operations guide"}],
        ),
        (
            "Under the Supplier Security and Privacy Assurance (SSPA) program, when must a supplier provide independent verification of compliance?",
            [{"claim_id": "c3", "claim_text": "Suppliers that are on a published Microsoft subprocessor list must also provide independent verification of compliance.", "source_title": "SSPA Program"}],
        ),
        (
            "What is the standard refund window for a Microsoft subscription purchased directly from Microsoft?",
            [{"claim_id": "c4", "claim_text": "In most cases, you may receive a refund within 30 days of your initial purchase or before your first recurring billing date.", "source_title": "Microsoft subscription refund policy"}],
        ),
        (
            "How many days' written notice is required to terminate the Microsoft Enterprise Agreement without cause?",
            [{"claim_id": "c5", "claim_text": "Either party may terminate this agreement, without cause, upon 60 days' written notice.", "source_title": "Enterprise Agreement"}],
        ),
    ]
    for query, cits in cases:
        res = PolicyAnswerSynthesizer.synthesize_structured(query=query, citations=cits)
        assert res.status != "ABSTAINED", f"Overblocked positive case: {query}"


def test_heldout_pos_003_preserves_waiver_negation():
    query = "Does failure to enforce a provision of the Microsoft Customer Agreement constitute a waiver?"
    cits = [
        {
            "claim_id": "e7a7893e-eff8-5976-a287-0523aa039b3b",
            "claim_text": "Failure to enforce any provision of this Agreement will not constitute a waiver.",
            "source_title": "Microsoft Customer Agreement",
        }
    ]
    res = PolicyAnswerSynthesizer.synthesize_structured(query=query, citations=cits)
    assert res.status != "ABSTAINED"
    assert "not constitute a waiver" in res.bottom_line_answer.lower()


def test_heldout_neg_003_abstention_does_not_echo_credit_score():
    query = "What is the minimum credit score required for enterprise billing?"
    unrelated = [
        {
            "claim_id": "1",
            "claim_text": "Microsoft reserves the right to verify eligibility and suspend Product use if requirements are not met.",
            "source_title": "Microsoft Customer Agreement",
        }
    ]
    res = PolicyAnswerSynthesizer.synthesize_structured(query=query, citations=unrelated)
    assert res.status == "ABSTAINED"
    assert res.verification_status == "NO_VERIFIED_RULE"
    assert "credit score" not in res.bottom_line_answer.lower()
