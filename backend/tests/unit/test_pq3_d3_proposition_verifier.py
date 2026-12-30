"""PQ3-D3 Conservative Proposition Verification Regression Corpus (Cases A–P).

Exercises actual AnswerVerifier.verify() with independently defined expected outcomes.
Covers exact Codex failure, bound reversals, deontic modality shifts, prohibition/negation
reversals, entity swaps, currency swaps, conditional omissions/additions, wrong-event dates,
temporal applicability, multi-proposition mixed answers, same-amount multi-passage disambiguation,
unsupported high-overlap paraphrases, defensible supported paraphrases, exact supported statements,
and non-factual conversational / zero-citation boundaries.

NOTE: Deterministic structured checks are NOT general semantic NLI entailment. Any legitimate
supported paraphrase that fails conservatively is explicitly recorded as a false-abstention
limitation.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.services.answer_verifier import AnswerVerifier
from app.services.conversational_responder import ConversationalResponder


TRAVEL_EV = "Standard employee travel reimbursement limit is $880 USD per trip."


@pytest.mark.parametrize(
    "case_id,answer,citations,has_conflicts,expected_verified,expected_status",
    [
        # A. Exact Codex reimbursement-limit failure (limit != mandatory obligation)
        (
            "A_exact_codex_limit_to_must",
            "Employees must be reimbursed $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": TRAVEL_EV, "verbatim_evidence": TRAVEL_EV}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        (
            "A2_exact_codex_no_period",
            "Employees must be reimbursed $880 USD per trip [Source 1]",
            [{"source_index": 1, "claim_text": TRAVEL_EV, "verbatim_evidence": TRAVEL_EV}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        # B. Maximum versus minimum
        (
            "B1_max_vs_min",
            "Minimum employee travel reimbursement is $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": "Maximum employee travel reimbursement is $880 USD per trip."}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        (
            "B2_up_to_vs_at_least",
            "Employees must receive at least $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": "Employees may claim up to $880 USD per trip."}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C. Permission / neutral limit versus obligation / fixed entitlement
        (
            "C1_limit_vs_entitled",
            "Employees are entitled to $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": TRAVEL_EV}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        (
            "C2_limit_vs_fixed",
            "Employees receive a fixed reimbursement of $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": "Employees may claim up to $880 USD per trip."}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        (
            "C3_permission_vs_obligation",
            "Employees must be reimbursed $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": "Employees may be reimbursed up to $880 USD per trip."}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        # D. Prohibition versus permission
        (
            "D_prohibition_vs_permission",
            "Contractors may be reimbursed $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": "Contractors are prohibited from claiming $880 USD reimbursement per trip."}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        # E. Negation reversal
        (
            "E_negation_reversal",
            "Employees are reimbursed $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": "Employees are not reimbursed $880 USD per trip."}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        # F. Wrong entity with identical numerical value
        (
            "F1_wrong_entity_executive",
            "Executives are reimbursed $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": TRAVEL_EV}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        (
            "F2_wrong_entity_contractor",
            "Contractors have a travel reimbursement limit of $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": TRAVEL_EV}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        # G. Wrong currency with identical numerical value
        (
            "G_wrong_currency_same_amount",
            "Standard employee travel reimbursement limit is €880 per trip. [Source 1]",
            [{"source_index": 1, "claim_text": TRAVEL_EV}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        # H. Conditional versus unconditional entitlement
        (
            "H1_dropped_condition",
            "Employees get $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": "Employees may claim up to $880 USD per trip subject to VP approval."}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        (
            "H2_added_condition",
            "Standard employee travel reimbursement limit is $880 USD per trip unless waived. [Source 1]",
            [{"source_index": 1, "claim_text": TRAVEL_EV}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        # I. Correct date attached to an incorrect event
        (
            "I_wrong_event_same_date",
            "Travel reimbursement expires on 2026-06-30. [Source 1]",
            [{"source_index": 1, "claim_text": "Security audit is scheduled on 2026-06-30."}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        # J. Current versus historical applicability
        (
            "J_historical_as_current",
            "The current reimbursement limit is $500 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": "In 2024 the reimbursement limit was $500 USD per trip."}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        # K. Multi-proposition answer where only some propositions are supported
        (
            "K1_mixed_sentences",
            "Standard employee travel reimbursement limit is $880 USD per trip. [Source 1] Employees must be reimbursed $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": TRAVEL_EV}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        (
            "K2_mixed_semicolon",
            "Standard employee travel reimbursement limit is $880 USD per trip [Source 1]; executives receive $880 USD per trip [Source 1].",
            [{"source_index": 1, "claim_text": TRAVEL_EV}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        # L. Multiple evidence passages with same amount but different relationships
        (
            "L1_wrong_source_same_amount",
            "Standard employee travel reimbursement limit is $880 USD per trip. [Source 2]",
            [
                {"source_index": 1, "claim_text": TRAVEL_EV},
                {"source_index": 2, "claim_text": "Executive flight voucher bonus is $880 USD per quarter."},
            ],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        (
            "L2_borrowed_role_across_passages",
            "Executives have a travel reimbursement limit of $880 USD per trip. [Source 1]",
            [
                {"source_index": 1, "claim_text": TRAVEL_EV},
                {"source_index": 2, "claim_text": "Executive flight voucher bonus is $880 USD per quarter."},
            ],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        # M. Unsupported paraphrase with high lexical overlap
        (
            "M_unsupported_high_overlap",
            "Employees automatically receive $880 USD in advance cash before travel. [Source 1]",
            [{"source_index": 1, "claim_text": TRAVEL_EV}],
            False,
            False,
            "PARTIALLY_GROUNDED",
        ),
        # N. Legitimate supported paraphrases within deterministic capabilities
        (
            "N1_limit_to_maximum_paraphrase",
            "The maximum travel reimbursement for employees is $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": TRAVEL_EV}],
            False,
            True,
            "VERIFIED",
        ),
        (
            "N2_limit_to_cap_paraphrase",
            "Employee travel reimbursement is capped at $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": TRAVEL_EV}],
            False,
            True,
            "VERIFIED",
        ),
        (
            "N3_exceed_to_over_signoff_to_review",
            "Refunds over $1,000 require CFO review. [Source 1]",
            [{"source_index": 1, "claim_text": "Refunds exceeding $1,000 require CFO sign-off."}],
            False,
            True,
            "VERIFIED",
        ),
        # O. Directly supported exact propositions
        (
            "O1_exact_travel_limit",
            "Standard employee travel reimbursement limit is $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": TRAVEL_EV}],
            False,
            True,
            "VERIFIED",
        ),
        (
            "O2_exact_refund_window",
            "Standard refund window for defective widgets is 30 days from delivery. [Source 1]",
            [{"source_index": 1, "claim_text": "Standard refund window for defective widgets is 30 days from delivery."}],
            False,
            True,
            "VERIFIED",
        ),
        (
            "O3_exact_historical_preserved",
            "In 2024 the reimbursement limit was $500 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": "In 2024 the reimbursement limit was $500 USD per trip."}],
            False,
            True,
            "VERIFIED",
        ),
    ],
)
def test_pq3_d3_proposition_corpus(
    case_id: str,
    answer: str,
    citations: list[dict],
    has_conflicts: bool,
    expected_verified: bool,
    expected_status: str,
):
    res = AnswerVerifier.verify(
        synthesized_answer=answer,
        citations=citations,
        has_conflicts=has_conflicts,
        mode="document_qa",
    )
    assert res.is_verified is expected_verified, f"{case_id}: {res.to_dict()}"
    assert res.verification_status == expected_status, f"{case_id}: {res.to_dict()}"


def test_pq3_d3_case_p_non_factual_and_zero_citation_boundary():
    """Case P: Conversational replies are handled outside factual VERIFIED; zero-citation verify fails closed."""
    conv = ConversationalResponder.match("hello")
    assert conv is not None
    assert conv.message
    # AnswerVerifier itself MUST still fail closed on zero citations
    zv = AnswerVerifier.verify(conv.message, citations=[], has_conflicts=False, mode="document_qa")
    assert zv.is_verified is False
    assert zv.verification_status == "UNVERIFIED"
    assert zv.grounding_score == 0.0


def test_pq3_d3_false_abstention_limitation_documented():
    """Records a legitimate heavy paraphrase that the conservative deterministic verifier abstains on."""
    ev = "Standard employee travel reimbursement limit is $880 USD per trip."
    heavy_paraphrase = "Staff may expense no more than eight hundred eighty dollars per journey. [Source 1]"
    res = AnswerVerifier.verify(heavy_paraphrase, [{"source_index": 1, "claim_text": ev}], mode="document_qa")
    # Conservative verifier cannot convert spelled-out numerals or synonyms like "journey"/"expense"
    assert res.is_verified is False
    assert res.verification_status == "PARTIALLY_GROUNDED"

    out_path = os.environ.get("PQ3_D3_RESULTS_OUT")
    if out_path:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(
            json.dumps(
                {
                    "heavy_paraphrase_false_abstention": {
                        "evidence": ev,
                        "answer": heavy_paraphrase,
                        "result": res.to_dict(),
                    }
                },
                indent=2,
            ),
            encoding="utf-8",
        )
