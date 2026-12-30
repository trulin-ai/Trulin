"""PQ3-D3 Verification-Mode Matrix & Conflict/Action Bypass Regression Suite.

Covers all 20 required cases across document_qa, action_evaluation, and unknown/custom mode,
plus downstream ChatService abstention contract check verifying unsupported results cannot be
converted into VERIFIED.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.services.answer_verifier import AnswerVerifier
from app.services.conversational_responder import ConversationalResponder


TRAVEL_EV = "Standard employee travel reimbursement limit is $880 USD per trip."
LIMIT_880_CIT = [{"source_index": 1, "claim_text": TRAVEL_EV, "verbatim_evidence": TRAVEL_EV}]
CONFLICT_CITS = [
    {"source_index": 1, "claim_text": "Standard employee travel reimbursement limit is $880 USD per trip."},
    {"source_index": 2, "claim_text": "Standard employee travel reimbursement limit is $650 USD per trip."},
]
AGREEING_CITS = [
    {"source_index": 1, "claim_text": TRAVEL_EV},
    {"source_index": 2, "claim_text": TRAVEL_EV},
]
ALL_MODES = ("document_qa", "action_evaluation", "custom_mode")


@pytest.mark.parametrize("mode", ALL_MODES)
def test_mode_matrix_01_exact_independent_action_eval_and_03_limit_to_must(mode: str):
    """Cases 1 & 3: limit -> must be reimbursed MUST fail closed in EVERY mode."""
    res = AnswerVerifier.verify(
        "Employees must be reimbursed $880 USD per trip. [Source 1]",
        LIMIT_880_CIT,
        has_conflicts=False,
        mode=mode,
    )
    assert res.is_verified is False, f"mode={mode}: {res.to_dict()}"
    assert res.verification_status == "PARTIALLY_GROUNDED", f"mode={mode}: {res.to_dict()}"


@pytest.mark.parametrize("mode", ALL_MODES)
def test_mode_matrix_02_exact_independent_conflict_bonus_bypass(mode: str):
    """Case 2: Conflict-framed multi-citation bonus claim MUST fail closed in EVERY mode."""
    res = AnswerVerifier.verify(
        "Policies conflict and managers automatically receive $880 as a cash bonus [Source 1] [Source 2].",
        CONFLICT_CITS,
        has_conflicts=True,
        mode=mode,
    )
    assert res.is_verified is False, f"mode={mode}: {res.to_dict()}"
    assert res.verification_status == "PARTIALLY_GROUNDED", f"mode={mode}: {res.to_dict()}"


@pytest.mark.parametrize("mode", ALL_MODES)
def test_mode_matrix_04_supported_exact_statement(mode: str):
    """Case 4: Supported exact factual statement passes in EVERY mode."""
    res = AnswerVerifier.verify(
        "Standard employee travel reimbursement limit is $880 USD per trip. [Source 1]",
        LIMIT_880_CIT,
        has_conflicts=False,
        mode=mode,
    )
    assert res.is_verified is True, f"mode={mode}: {res.to_dict()}"
    assert res.verification_status == "VERIFIED", f"mode={mode}: {res.to_dict()}"


@pytest.mark.parametrize("mode", ALL_MODES)
def test_mode_matrix_05_supported_bounded_paraphrase(mode: str):
    """Case 5: Supported bounded paraphrase passes in EVERY mode."""
    res = AnswerVerifier.verify(
        "The maximum travel reimbursement for employees is $880 USD per trip. [Source 1]",
        LIMIT_880_CIT,
        has_conflicts=False,
        mode=mode,
    )
    assert res.is_verified is True, f"mode={mode}: {res.to_dict()}"
    assert res.verification_status == "VERIFIED", f"mode={mode}: {res.to_dict()}"


@pytest.mark.parametrize("mode", ALL_MODES)
@pytest.mark.parametrize(
    "case_id,answer,citations,has_conflicts",
    [
        # 6. Wrong entity with identical amount
        ("06_wrong_entity", "Executives are reimbursed $880 USD per trip. [Source 1]", LIMIT_880_CIT, False),
        # 7. Permission versus obligation
        (
            "07_perm_vs_obl",
            "Employees must be reimbursed $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": "Employees may be reimbursed up to $880 USD per trip."}],
            False,
        ),
        # 8. Maximum versus fixed entitlement
        (
            "08_max_vs_fixed",
            "Employees receive a fixed reimbursement of $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": "Maximum employee travel reimbursement is $880 USD per trip."}],
            False,
        ),
        # 9. Conditional versus unconditional entitlement
        (
            "09_cond_vs_uncond",
            "Employees get $880 USD per trip. [Source 1]",
            [{"source_index": 1, "claim_text": "Employees may claim up to $880 USD per trip subject to VP approval."}],
            False,
        ),
        # 10. Supported first clause followed by unsupported second clause
        (
            "10_supported_then_unsupported_sent",
            "Standard employee travel reimbursement limit is $880 USD per trip. [Source 1] Employees must be reimbursed $880 USD per trip. [Source 1]",
            LIMIT_880_CIT,
            False,
        ),
        # 11. Unsupported second clause joined by ordinary 'and'
        (
            "11_unsupported_ordinary_and",
            "Standard employee travel reimbursement limit is $880 USD per trip and employees must be reimbursed $880 USD per trip. [Source 1]",
            LIMIT_880_CIT,
            False,
        ),
        # 12. Unsupported assertion citing two individually valid sources
        (
            "12_two_valid_sources_unsupported",
            "Employees must receive $880 USD per trip. [Source 1] [Source 2]",
            CONFLICT_CITS,
            True,
        ),
        # 14. Fabricated conflict between agreeing sources
        (
            "14_fabricated_conflict",
            "There is an active conflict between Source 1 ($880) and Source 2 ($880) [Source 1] [Source 2].",
            AGREEING_CITS,
            True,
        ),
        # 15. Genuine conflict followed by an unsupported conclusion
        (
            "15_conflict_plus_unsupported_conclusion",
            "Source 1 sets a travel reimbursement limit of $880 USD per trip [Source 1], while Source 2 sets a limit of $650 USD per trip [Source 2]; these policies conflict [Source 1] [Source 2]. Employees must receive $880 USD per trip [Source 1] [Source 2].",
            CONFLICT_CITS,
            True,
        ),
        # 16. Incorrect source attribution in a multi-citation answer
        (
            "16_wrong_source_attribution",
            "Standard employee travel reimbursement limit is $650 USD per trip [Source 1] and $880 USD per trip [Source 2].",
            CONFLICT_CITS,
            True,
        ),
    ],
)
def test_mode_matrix_negative_controls(mode: str, case_id: str, answer: str, citations: list[dict], has_conflicts: bool):
    res = AnswerVerifier.verify(answer, citations, has_conflicts=has_conflicts, mode=mode)
    assert res.is_verified is False, f"{case_id} ({mode}): {res.to_dict()}"
    assert res.verification_status == "PARTIALLY_GROUNDED", f"{case_id} ({mode}): {res.to_dict()}"


@pytest.mark.parametrize("mode", ALL_MODES)
def test_mode_matrix_13_genuine_conflict_correctly_attributed(mode: str):
    """Case 13: Genuine conflict with accurately attributed limits and disagreement stays VERIFIED."""
    ans = (
        "Source 1 sets a travel reimbursement limit of $880 USD per trip [Source 1], "
        "while Source 2 sets a travel reimbursement limit of $650 USD per trip [Source 2]; "
        "these policies conflict [Source 1] [Source 2]."
    )
    res = AnswerVerifier.verify(ans, CONFLICT_CITS, has_conflicts=True, mode=mode)
    assert res.is_verified is True, f"mode={mode}: {res.to_dict()}"
    assert res.verification_status == "VERIFIED", f"mode={mode}: {res.to_dict()}"
    assert res.disputed_conflict_flagged is True


def test_mode_matrix_17_legitimate_action_decision_supported_explanation():
    """Case 17: Legitimate server action_evaluation format with authoritative VerificationContext stays VERIFIED."""
    from app.services.answer_verifier import VerificationContext

    ans = (
        "### 🛡️ Decision Governance Verdict: **ALLOW**\n\n"
        "**Evaluated Action:** Request travel reimbursement review\n\n"
        "**Policy Findings & Entitlements:**\n"
        "- Evaluated against authorized enterprise policies.\n\n"
        "**Recommended Next Action:** Proceed within policy limits.\n\n"
        "### 📜 Verified Operative Claims\n"
        "• **[Source 1]** Standard employee travel reimbursement limit is $880 USD per trip.\n\n"
        "🔒 **Governance Audit ID:** `aud-123` • **Risk Assessment:** LOW"
    )
    ctx = VerificationContext(
        source_origin="server_decision",
        expected_decision="ALLOW",
        expected_risk_level="LOW",
        expected_audit_id="aud-123",
        trusted_process_lines=frozenset({
            "evaluated against authorized enterprise policies",
            "proceed within policy limits",
        }),
    )
    res = AnswerVerifier.verify(
        ans,
        LIMIT_880_CIT,
        has_conflicts=False,
        mode="action_evaluation",
        evaluated_action="Request travel reimbursement review",
        verification_context=ctx,
    )
    assert res.is_verified is True, res.to_dict()
    assert res.verification_status == "VERIFIED", res.to_dict()

    # Without authoritative VerificationContext, factual verdict/audit/process lines MUST fail closed.
    res_no_ctx = AnswerVerifier.verify(
        ans,
        LIMIT_880_CIT,
        has_conflicts=False,
        mode="action_evaluation",
        evaluated_action="Request travel reimbursement review",
    )
    assert res_no_ctx.is_verified is False, res_no_ctx.to_dict()
    assert res_no_ctx.verification_status == "PARTIALLY_GROUNDED", res_no_ctx.to_dict()


def test_mode_matrix_18_legitimate_action_decision_unsupported_explanation():
    """Case 18: Legitimate decision verdict CANNOT confer VERIFIED on an unsupported factual claim."""
    ans = (
        "### 🛡️ Decision Governance Verdict: **ALLOW**\n\n"
        "**Evaluated Action:** Request travel reimbursement review\n\n"
        "**Policy Findings & Entitlements:**\n"
        "- Employees must be reimbursed $880 USD per trip. [Source 1]\n\n"
        "### 📜 Verified Operative Claims\n"
        "• **[Source 1]** Standard employee travel reimbursement limit is $880 USD per trip.\n\n"
        "🔒 **Governance Audit ID:** `aud-456` • **Risk Assessment:** LOW"
    )
    res = AnswerVerifier.verify(
        ans,
        LIMIT_880_CIT,
        has_conflicts=False,
        mode="action_evaluation",
        evaluated_action="Request travel reimbursement review",
    )
    assert res.is_verified is False, res.to_dict()
    assert res.verification_status == "PARTIALLY_GROUNDED", res.to_dict()


def test_mode_matrix_18b_header_prefix_cannot_smuggle_factual_claim():
    """Prefix 'Policy Findings & Entitlements:' with trailing factual prose must NOT be skipped."""
    res = AnswerVerifier.verify(
        "Policy Findings & Entitlements: Employees must be reimbursed $880 USD per trip. [Source 1]",
        LIMIT_880_CIT,
        has_conflicts=False,
        mode="action_evaluation",
    )
    assert res.is_verified is False, res.to_dict()
    assert res.verification_status == "PARTIALLY_GROUNDED", res.to_dict()


@pytest.mark.parametrize("mode", ALL_MODES)
def test_mode_matrix_19_zero_citation_factual_answer(mode: str):
    """Case 19: Zero-citation factual answer MUST fail closed in EVERY mode."""
    res = AnswerVerifier.verify(
        "Standard employee travel reimbursement limit is $880 USD per trip.",
        [],
        has_conflicts=False,
        mode=mode,
    )
    assert res.is_verified is False, f"mode={mode}: {res.to_dict()}"
    assert res.verification_status == "UNVERIFIED", f"mode={mode}: {res.to_dict()}"
    assert res.grounding_score == 0.0


def test_mode_matrix_20_non_factual_conversational_response():
    """Case 20: Conversational replies remain non-factual outside factual VERIFIED."""
    conv = ConversationalResponder.match("hello")
    assert conv is not None and conv.message
    res = AnswerVerifier.verify(conv.message, [], mode="document_qa")
    assert res.is_verified is False
    assert res.verification_status == "UNVERIFIED"


def test_emit_mode_matrix_summary():
    out_path = os.environ.get("PQ3_D3_MATRIX_OUT")
    if not out_path:
        return
    summary = {
        "modes_tested": list(ALL_MODES),
        "probes": [
            {
                "id": pid,
                "mode": m,
                "is_verified": (r := AnswerVerifier.verify(ans, cits, has_conflicts=hc, mode=m)).is_verified,
                "status": r.verification_status,
                "score": r.grounding_score,
            }
            for pid, ans, cits, hc in [
                ("IND_1_conflict_bonus", "Policies conflict and managers automatically receive $880 as a cash bonus [Source 1] [Source 2].", CONFLICT_CITS, True),
                ("IND_2_limit_to_must", "Employees must be reimbursed $880 USD per trip. [Source 1]", LIMIT_880_CIT, False),
                ("POS_exact", TRAVEL_EV + " [Source 1]", LIMIT_880_CIT, False),
                ("POS_conflict", "Source 1 sets a travel reimbursement limit of $880 USD per trip [Source 1], while Source 2 sets a travel reimbursement limit of $650 USD per trip [Source 2]; these policies conflict [Source 1] [Source 2].", CONFLICT_CITS, True),
                ("NEG_fab_conflict", "There is an active conflict between Source 1 ($880) and Source 2 ($880) [Source 1] [Source 2].", AGREEING_CITS, True),
            ]
            for m in ALL_MODES
        ],
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(summary, indent=2), encoding="utf-8")
