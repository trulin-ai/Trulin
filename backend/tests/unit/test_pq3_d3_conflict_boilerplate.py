"""PQ3-D3 Third Targeted Corrective Regression Matrix (C1–C13, B1–B10, I1–I4 + Adversarial).

Exercises actual AnswerVerifier.verify() across applicable modes. Asserts both is_verified
and verification_status, never weakening existing tests and never testing helpers in isolation only.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.services.answer_verifier import AnswerVerifier


LIMIT_EV = "Standard employee travel reimbursement limit is $880 USD per trip."
LIMIT_CIT = [{"source_index": 1, "claim_text": LIMIT_EV, "verbatim_evidence": LIMIT_EV}]
COMPAT_CITS = [
    {"source_index": 1, "claim_text": "Employees may submit claims up to $880 per trip."},
    {"source_index": 2, "claim_text": "The maximum employee reimbursement claim is $880 per trip."},
]
DISCREPANCY_CITS = [
    {"source_index": 1, "claim_text": "Standard employee travel reimbursement limit is $880 USD per trip."},
    {"source_index": 2, "claim_text": "Standard employee travel reimbursement limit is $650 USD per trip."},
]
ALL_MODES = ("document_qa", "action_evaluation", "custom_mode")


# =====================================================================
# Conflict Detection Matrix (C1–C13)
# =====================================================================

@pytest.mark.parametrize("mode", ALL_MODES)
@pytest.mark.parametrize(
    "case_id,citations,answer,has_conflicts,expected_rel,expected_verified,expected_status",
    [
        # C1. Exact independent compatible-paraphrase failure
        ("C1_exact_compatible_paraphrases", COMPAT_CITS, "These policies conflict. [Source 1] [Source 2]", True, "COMPATIBLE", False, "PARTIALLY_GROUNDED"),
        # C2. Identical source passages
        ("C2_identical_passages", [LIMIT_CIT[0], {"source_index": 2, "claim_text": LIMIT_EV}], "These policies conflict. [Source 1] [Source 2]", True, "COMPATIBLE", False, "PARTIALLY_GROUNDED"),
        # C3. Equivalent upper-bound wording with different sentence structure
        (
            "C3_equiv_upper_bound_wording",
            [
                {"source_index": 1, "claim_text": "Travel expenses for employees are capped at $500 per trip."},
                {"source_index": 2, "claim_text": "The employee travel reimbursement limit is $500 per trip."},
            ],
            "These policies conflict. [Source 1] [Source 2]",
            True,
            "COMPATIBLE",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C4. Same policy value with equivalent currency notation ($880 vs 880 USD)
        (
            "C4_equiv_currency_notation",
            [
                {"source_index": 1, "claim_text": "Employee travel reimbursement limit is $880 per trip."},
                {"source_index": 2, "claim_text": "Employee travel reimbursement limit is 880 USD per trip."},
            ],
            "These policies conflict. [Source 1] [Source 2]",
            True,
            "COMPATIBLE",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C5. Different values for different roles
        (
            "C5_different_roles",
            [
                {"source_index": 1, "claim_text": "Employee travel reimbursement limit is $880 per trip."},
                {"source_index": 2, "claim_text": "Executive travel reimbursement limit is $1,500 per trip."},
            ],
            "These policies conflict. [Source 1] [Source 2]",
            True,
            "INDETERMINATE",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C6. Different values for different expense categories
        (
            "C6_different_categories",
            [
                {"source_index": 1, "claim_text": "Employee hotel reimbursement limit is $300 per night."},
                {"source_index": 2, "claim_text": "Employee meal reimbursement limit is $75 per night."},
            ],
            "These policies conflict. [Source 1] [Source 2]",
            True,
            "INDETERMINATE",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C7. Different values for different temporal scopes
        (
            "C7_different_temporal_scopes",
            [
                {"source_index": 1, "claim_text": "In 2024 the employee travel reimbursement limit was $500 per trip."},
                {"source_index": 2, "claim_text": "In 2025 the employee travel reimbursement limit is $880 per trip."},
            ],
            "These policies conflict. [Source 1] [Source 2]",
            True,
            "INDETERMINATE",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C8. General policy and explicitly conditional exception
        (
            "C8_general_vs_conditional_exception",
            [
                {"source_index": 1, "claim_text": "Employees may claim up to $880 per trip."},
                {"source_index": 2, "claim_text": "Employees may claim up to $1,500 per trip subject to VP approval."},
            ],
            "These policies conflict. [Source 1] [Source 2]",
            True,
            "INDETERMINATE",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C9. Unrelated source passages
        (
            "C9_unrelated_passages",
            [
                {"source_index": 1, "claim_text": "Cafeteria serves tomato soup on Tuesday."},
                {"source_index": 2, "claim_text": "Standard employee travel reimbursement limit is $880 USD per trip."},
            ],
            "These policies conflict. [Source 1] [Source 2]",
            True,
            "INDETERMINATE",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C10. Genuine same-scope $880 vs $650 policy discrepancy (positive control)
        (
            "C10_genuine_880_vs_650",
            DISCREPANCY_CITS,
            "Source 1 sets a travel reimbursement limit of $880 USD per trip [Source 1], while Source 2 sets a travel reimbursement limit of $650 USD per trip [Source 2]; these policies conflict [Source 1] [Source 2].",
            True,
            "CONFLICTING",
            True,
            "VERIFIED",
        ),
        # C11. Demonstrable permission vs prohibition for same subject and scope (positive control)
        (
            "C11_perm_vs_prohibition",
            [
                {"source_index": 1, "claim_text": "Contractors may submit travel expenses for reimbursement."},
                {"source_index": 2, "claim_text": "Contractors are prohibited from submitting travel expenses for reimbursement."},
            ],
            "These policies conflict on whether contractors may submit travel expenses [Source 1] [Source 2].",
            True,
            "CONFLICTING",
            True,
            "VERIFIED",
        ),
        # C12. Genuine conflict with an unsupported entitlement appended
        (
            "C12_conflict_plus_unsupported_entitlement",
            DISCREPANCY_CITS,
            "Source 1 sets a travel reimbursement limit of $880 USD per trip [Source 1], while Source 2 sets a travel reimbursement limit of $650 USD per trip [Source 2]; these policies conflict [Source 1] [Source 2]. Employees must receive $880 USD per trip [Source 1] [Source 2].",
            True,
            "CONFLICTING",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C13. Indeterminate relationship (different currencies) cannot receive verified conflict status
        (
            "C13_different_currencies_indeterminate",
            [
                {"source_index": 1, "claim_text": "Employee travel reimbursement limit is $880 USD per trip."},
                {"source_index": 2, "claim_text": "Employee travel reimbursement limit is €880 EUR per trip."},
            ],
            "These policies conflict. [Source 1] [Source 2]",
            True,
            "INDETERMINATE",
            False,
            "PARTIALLY_GROUNDED",
        ),
    ],
)
def test_conflict_matrix_c1_to_c13(
    mode: str,
    case_id: str,
    citations: list[dict],
    answer: str,
    has_conflicts: bool,
    expected_rel: str,
    expected_verified: bool,
    expected_status: str,
):
    assert AnswerVerifier._classify_source_relationship(citations) == expected_rel, case_id
    res = AnswerVerifier.verify(answer, citations, has_conflicts=has_conflicts, mode=mode)
    assert res.is_verified is expected_verified, f"{case_id} ({mode}): {res.to_dict()}"
    assert res.verification_status == expected_status, f"{case_id} ({mode}): {res.to_dict()}"


# =====================================================================
# Boilerplate Exemption Matrix (B1–B10)
# =====================================================================

@pytest.mark.parametrize("mode", ("action_evaluation", "document_qa", "custom_mode"))
@pytest.mark.parametrize(
    "case_id,answer,expected_verified,expected_status",
    [
        # B1. Exact independent Recommended Next Action failure
        (
            "B1_exact_recommended_next_action",
            f"{LIMIT_EV} [Source 1]\n\n**Recommended Next Action:** Managers receive cash bonuses.",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # B2. Recognized heading with unsupported trailing prose
        (
            "B2_policy_findings_trailing_prose",
            f"{LIMIT_EV} [Source 1]\n\nPolicy Findings: Vendors receive priority settlements.",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # B3. Case and whitespace variants
        (
            "B3_case_whitespace_variant",
            f"{LIMIT_EV} [Source 1]\n\n   recommended   next   action :   staff get free flights   ",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # B4. Markdown and bullet variants
        (
            "B4_markdown_bullet_variant",
            f"{LIMIT_EV} [Source 1]\n\n- **Recommended Action:** `Contractors enjoy unlimited PTO.`",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # B5. Supported statement followed by uncited factual content (no heading, no modal, no number)
        (
            "B5_uncited_plain_factual_prose",
            f"{LIMIT_EV} [Source 1]\n\nManagers receive cash bonuses.",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # B6. Standalone legitimate process heading
        (
            "B6_standalone_heading",
            f"**Policy Findings & Entitlements:**\n• **[Source 1]** {LIMIT_EV}\n\n**Recommended Next Action:**",
            True,
            "VERIFIED",
        ),
        # B7. Legitimate deterministic decision label with supported factual explanation
        (
            "B7_decision_label_supported",
            (
                "### Decision Governance Verdict: **ALLOW**\n\n"
                "**Policy Findings & Entitlements:**\n"
                f"- {LIMIT_EV} [Source 1]\n\n"
                f"• **[Source 1]** {LIMIT_EV}"
            ),
            True,
            "VERIFIED",
        ),
        # B8. Legitimate deterministic decision label with unsupported factual explanation
        (
            "B8_decision_label_unsupported",
            (
                "### Decision Governance Verdict: **ALLOW**\n\n"
                "**Policy Findings & Entitlements:**\n"
                "- Managers receive cash bonuses.\n\n"
                f"• **[Source 1]** {LIMIT_EV}"
            ),
            False,
            "PARTIALLY_GROUNDED",
        ),
        # B9. Supported factual payload with valid citation after heading
        (
            "B9_supported_payload_after_heading",
            f"**Recommended Next Action:** {LIMIT_EV} [Source 1]",
            True,
            "VERIFIED",
        ),
        # B10. Multiple factual propositions following a recognized heading
        (
            "B10_multiple_props_after_heading",
            f"**Recommended Next Action:** {LIMIT_EV} [Source 1] Managers receive cash bonuses.",
            False,
            "PARTIALLY_GROUNDED",
        ),
    ],
)
def test_boilerplate_matrix_b1_to_b10(mode: str, case_id: str, answer: str, expected_verified: bool, expected_status: str):
    from app.services.answer_verifier import VerificationContext

    ctx = None
    if case_id in ("B7_decision_label_supported", "B8_decision_label_unsupported"):
        ctx = VerificationContext(source_origin="server_decision", expected_decision="ALLOW")
    res = AnswerVerifier.verify(answer, LIMIT_CIT, has_conflicts=False, mode=mode, verification_context=ctx)
    assert res.is_verified is expected_verified, f"{case_id} ({mode}): {res.to_dict()}"
    assert res.verification_status == expected_status, f"{case_id} ({mode}): {res.to_dict()}"


# =====================================================================
# Citation Inheritance Matrix (I1–I4)
# =====================================================================

@pytest.mark.parametrize("mode", ALL_MODES)
def test_inheritance_i1_supported_compound(mode: str):
    ans = "Employee travel reimbursement limit is $880 USD per trip and the maximum is $880 USD per trip [Source 1]."
    res = AnswerVerifier.verify(ans, LIMIT_CIT, mode=mode)
    assert res.is_verified is True, res.to_dict()
    assert res.verification_status == "VERIFIED"


@pytest.mark.parametrize("mode", ALL_MODES)
def test_inheritance_i2_unsupported_inherited_clause(mode: str):
    ans = "Standard employee travel reimbursement limit is $880 USD per trip, and managers receive cash bonuses [Source 1]."
    res = AnswerVerifier.verify(ans, LIMIT_CIT, mode=mode)
    assert res.is_verified is False, res.to_dict()
    assert res.verification_status == "PARTIALLY_GROUNDED"


@pytest.mark.parametrize("mode", ALL_MODES)
def test_inheritance_i3_wrong_explicit_source_attribution(mode: str):
    ans = "Standard employee travel reimbursement limit is $650 USD per trip [Source 1] and $880 USD per trip [Source 2]."
    res = AnswerVerifier.verify(ans, DISCREPANCY_CITS, has_conflicts=True, mode=mode)
    assert res.is_verified is False, res.to_dict()
    assert res.verification_status == "PARTIALLY_GROUNDED"


@pytest.mark.parametrize("mode", ALL_MODES)
def test_inheritance_i4_unsupported_conclusion_after_conflict(mode: str):
    ans = (
        "Source 1 sets a travel reimbursement limit of $880 USD per trip [Source 1], "
        "while Source 2 sets a travel reimbursement limit of $650 USD per trip [Source 2]; "
        "these policies conflict [Source 1] [Source 2]. "
        "Employees are entitled to automatic payouts."
    )
    res = AnswerVerifier.verify(ans, DISCREPANCY_CITS, has_conflicts=True, mode=mode)
    assert res.is_verified is False, res.to_dict()
    assert res.verification_status == "PARTIALLY_GROUNDED"


# =====================================================================
# Bounded Independent Adversarial Probes (distinct from primary fixtures)
# =====================================================================

@pytest.mark.parametrize(
    "probe_id,answer,citations,has_conflicts,mode,expected_verified",
    [
        (
            "ADV_1_domestic_vs_intl_per_diem",
            "These policies conflict. [Source 1] [Source 2]",
            [
                {"source_index": 1, "claim_text": "Employee domestic travel limit is $120 per day."},
                {"source_index": 2, "claim_text": "Employee international travel limit is $240 per day."},
            ],
            True,
            "document_qa",
            False,
        ),
        (
            "ADV_2_decision_verdict_trailing_claim",
            "Standard employee travel reimbursement limit is $880 USD per trip. [Source 1]\n\nDecision Governance Verdict: ALLOW — Board directors receive relocation grants.",
            LIMIT_CIT,
            False,
            "action_evaluation",
            False,
        ),
        (
            "ADV_3_missing_punctuation_heading_smuggle",
            "Standard employee travel reimbursement limit is $880 USD per trip. [Source 1]\n\nRecommended Next Action: interns keep company laptops permanently",
            LIMIT_CIT,
            False,
            "action_evaluation",
            False,
        ),
        (
            "ADV_4_single_line_multi_statement_heading",
            "Recommended Next Action: Proceed within policy limits. Shipping takes two days.",
            LIMIT_CIT,
            False,
            "action_evaluation",
            False,
        ),
        (
            "ADV_5_conflict_word_only_different_sentence_length",
            "These two rules contradict each other. [Source 1] [Source 2]",
            [
                {"source_index": 1, "claim_text": "Refund window for defective hardware is 30 days."},
                {"source_index": 2, "claim_text": "Customers may request a refund for defective hardware within 30 days."},
            ],
            True,
            "document_qa",
            False,
        ),
        (
            "ADV_6_indeterminate_sources_reported_separately",
            "Employee hotel reimbursement limit is $300 per night [Source 1]. Employee meal reimbursement limit is $75 per night [Source 2].",
            [
                {"source_index": 1, "claim_text": "Employee hotel reimbursement limit is $300 per night."},
                {"source_index": 2, "claim_text": "Employee meal reimbursement limit is $75 per night."},
            ],
            False,
            "document_qa",
            True,
        ),
    ],
)
def test_bounded_adversarial_probes(
    probe_id: str,
    answer: str,
    citations: list[dict],
    has_conflicts: bool,
    mode: str,
    expected_verified: bool,
):
    res = AnswerVerifier.verify(answer, citations, has_conflicts=has_conflicts, mode=mode)
    assert res.is_verified is expected_verified, f"{probe_id}: {res.to_dict()}"


def test_emit_conflict_boilerplate_report():
    out_path = os.environ.get("PQ3_CB_RESULTS_OUT")
    if not out_path:
        return
    report = {
        "failure_a_post_fix": AnswerVerifier.verify(
            "These policies conflict. [Source 1] [Source 2]",
            COMPAT_CITS,
            has_conflicts=True,
            mode="document_qa",
        ).to_dict(),
        "failure_a_relationship": AnswerVerifier._classify_source_relationship(COMPAT_CITS),
        "failure_b_post_fix": AnswerVerifier.verify(
            f"{LIMIT_EV} [Source 1]\n\n**Recommended Next Action:** Managers receive cash bonuses.",
            LIMIT_CIT,
            has_conflicts=False,
            mode="action_evaluation",
        ).to_dict(),
        "variant_b3_post_fix": AnswerVerifier.verify(
            f"{LIMIT_EV} [Source 1]\n\nManagers receive cash bonuses.",
            LIMIT_CIT,
            has_conflicts=False,
            mode="document_qa",
        ).to_dict(),
        "c10_genuine_conflict_post_fix": AnswerVerifier.verify(
            "Source 1 sets a travel reimbursement limit of $880 USD per trip [Source 1], while Source 2 sets a travel reimbursement limit of $650 USD per trip [Source 2]; these policies conflict [Source 1] [Source 2].",
            DISCREPANCY_CITS,
            has_conflicts=True,
            mode="document_qa",
        ).to_dict(),
        "c10_relationship": AnswerVerifier._classify_source_relationship(DISCREPANCY_CITS),
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
