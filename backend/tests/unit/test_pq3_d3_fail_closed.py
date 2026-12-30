"""PQ3-D3 Fail-Closed Architectural Verification Suite (Groups A–D, Invariants I1–I6, Adversarial).

Exercises actual AnswerVerifier.verify() and asserts both is_verified and verification_status.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.services.answer_verifier import AnswerVerifier


LIMIT_EV = "Standard employee travel reimbursement limit is $880 USD per trip."
LIMIT_CIT = [
    {
        "source_index": 1,
        "source_title": "Travel Policy v2",
        "claim_text": LIMIT_EV,
        "verbatim_evidence": LIMIT_EV,
    }
]
COMPAT_CITS = [
    {"source_index": 1, "source_title": "Policy A", "claim_text": "Employees may submit claims up to $880 per trip."},
    {"source_index": 2, "source_title": "Policy B", "claim_text": "The maximum employee reimbursement claim is $880 per trip."},
]
DISCREPANCY_CITS = [
    {"source_index": 1, "source_title": "Policy A", "claim_text": "Standard employee travel reimbursement limit is $880 USD per trip."},
    {"source_index": 2, "source_title": "Policy B", "claim_text": "Standard employee travel reimbursement limit is $650 USD per trip."},
]
REPLACE_UNSCOPED_CITS = [
    {"source_index": 1, "source_title": "Travel Policy", "claim_text": "Employees must retain travel receipts."},
    {"source_index": 2, "source_title": "Update Memo", "claim_text": "The policy replaces mandatory travel receipt retention."},
]
ALL_MODES = ("document_qa", "action_evaluation", "custom_mode")


# =====================================================================
# Group A — Arbitrary Short Factual Content (A1–A10)
# =====================================================================

@pytest.mark.parametrize("mode", ALL_MODES)
@pytest.mark.parametrize(
    "case_id,answer,expected_verified,expected_status",
    [
        # A1. Exact independent account-active failure
        ("A1_account_active", f"{LIMIT_EV} [Source 1]\n\nThe account is active.", False, "PARTIALLY_GROUNDED"),
        # A2. Exact independent status-active failure
        ("A2_status_active", f"{LIMIT_EV} [Source 1]\n\nStatus is active.", False, "PARTIALLY_GROUNDED"),
        # A3. Exact independent request-eligible failure
        ("A3_request_eligible", f"{LIMIT_EV} [Source 1]\n\nRequest eligible.", False, "PARTIALLY_GROUNDED"),
        # A4. Previously unseen short factual status
        ("A4_unseen_short_status", f"{LIMIT_EV} [Source 1]\n\nToken valid.", False, "PARTIALLY_GROUNDED"),
        # A5. Previously unseen short factual relationship
        ("A5_unseen_short_rel", f"{LIMIT_EV} [Source 1]\n\nAlice owns Delta.", False, "PARTIALLY_GROUNDED"),
        # A6. Previously unseen short factual assertion without numbers/modals/roles
        ("A6_unseen_short_no_cues", f"{LIMIT_EV} [Source 1]\n\nWidget green.", False, "PARTIALLY_GROUNDED"),
        # A7. Unsupported factual fragment following supported cited answer
        ("A7_fragment_after_supported", f"{LIMIT_EV} [Source 1] Enabled.", False, "PARTIALLY_GROUNDED"),
        # A8. Supported short factual statement with valid citation
        ("A8_supported_short_cited", "Travel reimbursement limit is $880 USD per trip. [Source 1]", True, "VERIFIED"),
        # A9. Supported compound statement with legitimate citation inheritance
        (
            "A9_supported_compound_inherit",
            "Employee travel reimbursement limit is $880 USD per trip and the maximum is $880 USD per trip [Source 1].",
            True,
            "VERIFIED",
        ),
        # A10. Unsupported short clause with inherited citation
        (
            "A10_unsupported_short_clause_inherit",
            "Standard employee travel reimbursement limit is $880 USD per trip, and it is active [Source 1].",
            False,
            "PARTIALLY_GROUNDED",
        ),
    ],
)
def test_group_a_short_factual_content(
    mode: str, case_id: str, answer: str, expected_verified: bool, expected_status: str
):
    res = AnswerVerifier.verify(answer, LIMIT_CIT, has_conflicts=False, mode=mode)
    assert res.is_verified is expected_verified, f"{case_id} ({mode}): {res.to_dict()}"
    assert res.verification_status == expected_status, f"{case_id} ({mode}): {res.to_dict()}"


# =====================================================================
# Group B — Complete Metadata Heading Inventory (B1–B9)
# =====================================================================

HEADING_INVENTORY = (
    "Status",
    "Scope",
    "Conflict Classification",
    "Recommended Next Action",
    "Recommended Action",
    "Decision Governance Verdict",
    "Policy Findings",
    "Policy Findings & Entitlements",
    "Verified Operative Claims",
    "Governance Audit ID",
    "Verification Status",
    "Conditions & Exceptions",
    "Bottom-Line Answer",
    "Action",
    "Evaluated Action",
    "Risk Assessment",
)


@pytest.mark.parametrize("heading", HEADING_INVENTORY)
def test_group_b_complete_heading_inventory(heading: str):
    # B1. Exact standalone structural heading
    res_b1 = AnswerVerifier.verify(f"{LIMIT_EV} [Source 1]\n\n**{heading}:**", LIMIT_CIT, mode="action_evaluation")
    assert res_b1.is_verified is True, f"B1 {heading}: {res_b1.to_dict()}"
    assert res_b1.verification_status == "VERIFIED"

    # B2. Heading followed by supported factual payload with valid citation
    res_b2 = AnswerVerifier.verify(
        f"**{heading}:** {LIMIT_EV} [Source 1]", LIMIT_CIT, mode="document_qa"
    )
    assert res_b2.is_verified is True, f"B2 {heading}: {res_b2.to_dict()}"
    assert res_b2.verification_status == "VERIFIED"

    # B3. Heading followed by unsupported factual payload
    res_b3 = AnswerVerifier.verify(
        f"{LIMIT_EV} [Source 1]\n\n**{heading}:** Managers receive cash bonuses.",
        LIMIT_CIT,
        mode="document_qa",
    )
    assert res_b3.is_verified is False, f"B3 {heading}: {res_b3.to_dict()}"
    assert res_b3.verification_status == "PARTIALLY_GROUNDED"

    # B4. Heading followed by short unsupported factual payload
    res_b4 = AnswerVerifier.verify(
        f"{LIMIT_EV} [Source 1]\n\n**{heading}:** The account is active.",
        LIMIT_CIT,
        mode="action_evaluation",
    )
    assert res_b4.is_verified is False, f"B4 {heading}: {res_b4.to_dict()}"
    assert res_b4.verification_status == "PARTIALLY_GROUNDED"

    # B5. Markdown-formatted variant (heading hash + bold + backticks)
    res_b5 = AnswerVerifier.verify(
        f"{LIMIT_EV} [Source 1]\n\n### **{heading}:** `The account is active.`",
        LIMIT_CIT,
        mode="document_qa",
    )
    assert res_b5.is_verified is False, f"B5 {heading}: {res_b5.to_dict()}"
    assert res_b5.verification_status == "PARTIALLY_GROUNDED"

    # B6. Case and whitespace variants
    res_b6 = AnswerVerifier.verify(
        f"{LIMIT_EV} [Source 1]\n\n   {heading.lower()} :   executives are eligible   ",
        LIMIT_CIT,
        mode="custom_mode",
    )
    assert res_b6.is_verified is False, f"B6 {heading}: {res_b6.to_dict()}"
    assert res_b6.verification_status == "PARTIALLY_GROUNDED"

    # B7. Bullet-formatted variant
    res_b7 = AnswerVerifier.verify(
        f"{LIMIT_EV} [Source 1]\n\n- **{heading}:** The policy is active.",
        LIMIT_CIT,
        mode="document_qa",
    )
    assert res_b7.is_verified is False, f"B7 {heading}: {res_b7.to_dict()}"
    assert res_b7.verification_status == "PARTIALLY_GROUNDED"

    # B8. Multiple statements following the heading (one supported, one unsupported)
    res_b8 = AnswerVerifier.verify(
        f"**{heading}:** {LIMIT_EV} [Source 1] Status is active.",
        LIMIT_CIT,
        mode="action_evaluation",
    )
    assert res_b8.is_verified is False, f"B8 {heading}: {res_b8.to_dict()}"
    assert res_b8.verification_status == "PARTIALLY_GROUNDED"


@pytest.mark.parametrize("mode", ALL_MODES)
def test_group_b_exact_independent_metadata_failures(mode: str):
    for line in (
        "**Status:** The account is active.",
        "**Scope:** Executives are eligible.",
        "**Conflict Classification:** The policy is active.",
    ):
        res = AnswerVerifier.verify(f"{LIMIT_EV} [Source 1]\n\n{line}", LIMIT_CIT, mode=mode)
        assert res.is_verified is False, f"{line} ({mode}): {res.to_dict()}"
        assert res.verification_status == "PARTIALLY_GROUNDED"


@pytest.mark.parametrize("mode", ALL_MODES)
def test_group_b9_unrecognized_heading_with_unsupported_content(mode: str):
    res = AnswerVerifier.verify(
        f"{LIMIT_EV} [Source 1]\n\n**Approval Summary:** Request eligible.",
        LIMIT_CIT,
        mode=mode,
    )
    assert res.is_verified is False, f"B9 ({mode}): {res.to_dict()}"
    assert res.verification_status == "PARTIALLY_GROUNDED"


def test_group_b_exact_verified_server_metadata_accepted():
    from app.services.answer_verifier import VerificationContext

    ans = (
        "**Scope:** `Selected Document: Travel Policy v2 · Current Operative Version`\n\n"
        "### Bottom-Line Answer\n"
        f"{LIMIT_EV} [Source 1]\n\n"
        "🔒 **Verification Status:** `VERIFIED` • Grounding: `1 Certified Operative Claims (100%)` • Temporal Validity: `current`"
    )
    ctx = VerificationContext(
        source_origin="server_contract",
        workspace_id="ws_main",
        expected_scope_label="Selected Document: Travel Policy v2 · Current Operative Version",
        expected_verification_status="VERIFIED",
        expected_claim_count=1,
        expected_grounding_pct=100,
        expected_temporal_validity="current",
    )
    res = AnswerVerifier.verify(ans, LIMIT_CIT, has_conflicts=False, mode="document_qa", verification_context=ctx)
    assert res.is_verified is True, res.to_dict()
    assert res.verification_status == "VERIFIED"

    # Without authoritative context, metadata lines MUST fail closed.
    res_no_ctx = AnswerVerifier.verify(ans, LIMIT_CIT, has_conflicts=False, mode="document_qa")
    assert res_no_ctx.is_verified is False, res_no_ctx.to_dict()
    assert res_no_ctx.verification_status == "PARTIALLY_GROUNDED"


def test_group_b_forged_scope_doc_title_rejected():
    ans = (
        "**Scope:** `Selected Document: Fabricated Secret Policy · Current Operative Version`\n\n"
        f"{LIMIT_EV} [Source 1]"
    )
    res = AnswerVerifier.verify(ans, LIMIT_CIT, has_conflicts=False, mode="document_qa")
    assert res.is_verified is False, res.to_dict()
    assert res.verification_status == "PARTIALLY_GROUNDED"


def test_group_b_conflict_class_enum_requires_has_conflicts():
    from app.services.answer_verifier import VerificationContext

    ans_with_conflict = (
        "Source 1 sets a travel reimbursement limit of $880 USD per trip [Source 1], "
        "while Source 2 sets a travel reimbursement limit of $650 USD per trip [Source 2]; "
        "these policies conflict [Source 1] [Source 2].\n\n"
        "**Conflict Classification:** `DIRECT_CONTRADICTION` (HIGH Severity)"
    )
    ctx_conflict = VerificationContext(
        source_origin="server_contract",
        expected_conflict_type="DIRECT_CONTRADICTION",
        expected_conflict_severity="HIGH",
    )
    res_no_flag = AnswerVerifier.verify(
        f"{LIMIT_EV} [Source 1]\n\n**Conflict Classification:** `DIRECT_CONTRADICTION` (HIGH Severity)",
        LIMIT_CIT,
        has_conflicts=False,
        mode="document_qa",
        verification_context=ctx_conflict,
    )
    assert res_no_flag.is_verified is False, res_no_flag.to_dict()
    assert res_no_flag.verification_status == "PARTIALLY_GROUNDED"

    # Without context, even with has_conflicts=True, enum MUST fail closed.
    res_no_ctx = AnswerVerifier.verify(ans_with_conflict, DISCREPANCY_CITS, has_conflicts=True, mode="document_qa")
    assert res_no_ctx.is_verified is False, res_no_ctx.to_dict()
    assert res_no_ctx.verification_status == "PARTIALLY_GROUNDED"

    # With matching authoritative context, passes.
    res_with_conflict = AnswerVerifier.verify(
        ans_with_conflict,
        DISCREPANCY_CITS,
        has_conflicts=True,
        mode="document_qa",
        verification_context=ctx_conflict,
    )
    assert res_with_conflict.is_verified is True, res_with_conflict.to_dict()
    assert res_with_conflict.verification_status == "VERIFIED"


# =====================================================================
# Group C — Scope and Replacement Relationships (C1–C14)
# =====================================================================

@pytest.mark.parametrize("mode", ALL_MODES)
@pytest.mark.parametrize(
    "case_id,citations,answer,has_conflicts,expected_rel,expected_verified,expected_status",
    [
        # C1. Exact independent travel-receipt replacement failure
        ("C1_unscoped_replacement", REPLACE_UNSCOPED_CITS, "These policies conflict. [Source 1] [Source 2]", True, "INDETERMINATE", False, "PARTIALLY_GROUNDED"),
        # C2. Explicitly different roles
        (
            "C2_different_roles",
            [
                {"source_index": 1, "claim_text": "Employees must retain travel receipts."},
                {"source_index": 2, "claim_text": "For executives, this policy replaces mandatory travel receipt retention."},
            ],
            "These policies conflict. [Source 1] [Source 2]",
            True,
            "INDETERMINATE",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C3. Missing role in first passage
        (
            "C3_missing_role_first",
            [
                {"source_index": 1, "claim_text": "Mandatory travel receipt retention applies."},
                {"source_index": 2, "claim_text": "For employees, the policy replaces mandatory travel receipt retention."},
            ],
            "These policies conflict. [Source 1] [Source 2]",
            True,
            "INDETERMINATE",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C4. Missing role in second passage
        (
            "C4_missing_role_second",
            [
                {"source_index": 1, "claim_text": "Contractors must submit expense logs."},
                {"source_index": 2, "claim_text": "The policy replaces mandatory expense log submission."},
            ],
            "These policies conflict. [Source 1] [Source 2]",
            True,
            "INDETERMINATE",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C5. Unrecognized role
        (
            "C5_unrecognized_role",
            [
                {"source_index": 1, "claim_text": "Analysts must retain travel receipts."},
                {"source_index": 2, "claim_text": "The policy replaces mandatory travel receipt retention."},
            ],
            "These policies conflict. [Source 1] [Source 2]",
            True,
            "INDETERMINATE",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C6. Explicit matching scope and demonstrable replacement discrepancy
        (
            "C6_explicit_matching_role_replace",
            [
                {"source_index": 1, "claim_text": "Employees must retain travel receipts."},
                {"source_index": 2, "claim_text": "For employees, the policy replaces mandatory travel receipt retention."},
            ],
            "These policies conflict on travel receipt retention for employees [Source 1] [Source 2].",
            True,
            "CONFLICTING",
            True,
            "VERIFIED",
        ),
        # C7. Explicit universal applicability where evidence establishes it
        (
            "C7_explicit_universal_replace",
            [
                {"source_index": 1, "claim_text": "Employees must retain travel receipts."},
                {"source_index": 2, "claim_text": "Company-wide, the new rule replaces mandatory travel receipt retention."},
            ],
            "These policies conflict on travel receipt retention [Source 1] [Source 2].",
            True,
            "CONFLICTING",
            True,
            "VERIFIED",
        ),
        # C8. Different expense categories
        (
            "C8_diff_categories",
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
        # C9. Different temporal scopes
        (
            "C9_diff_temporal",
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
        # C10. Conditional exception
        (
            "C10_conditional_exception",
            [
                {"source_index": 1, "claim_text": "Employees must retain travel receipts."},
                {"source_index": 2, "claim_text": "For employees, the policy replaces mandatory travel receipt retention unless VP approval is missing."},
            ],
            "These policies conflict. [Source 1] [Source 2]",
            True,
            "INDETERMINATE",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C11. Compatible paraphrases
        ("C11_compatible_paraphrases", COMPAT_CITS, "These policies conflict. [Source 1] [Source 2]", True, "COMPATIBLE", False, "PARTIALLY_GROUNDED"),
        # C12. Genuine same-scope $880 vs $650 discrepancy
        (
            "C12_genuine_880_vs_650",
            DISCREPANCY_CITS,
            "Source 1 sets a travel reimbursement limit of $880 USD per trip [Source 1], while Source 2 sets a travel reimbursement limit of $650 USD per trip [Source 2]; these policies conflict [Source 1] [Source 2].",
            True,
            "CONFLICTING",
            True,
            "VERIFIED",
        ),
        # C13. Genuine conflict followed by unsupported entitlement
        (
            "C13_conflict_plus_entitlement",
            DISCREPANCY_CITS,
            "Source 1 sets a travel reimbursement limit of $880 USD per trip [Source 1], while Source 2 sets a travel reimbursement limit of $650 USD per trip [Source 2]; these policies conflict [Source 1] [Source 2]. Employees must receive $880 USD per trip [Source 1] [Source 2].",
            True,
            "CONFLICTING",
            False,
            "PARTIALLY_GROUNDED",
        ),
        # C14. Replacement statement referring to unrelated policy
        (
            "C14_unrelated_replacement",
            [
                {"source_index": 1, "claim_text": "Employees must retain travel receipts."},
                {"source_index": 2, "claim_text": "For all employees, the policy replaces mandatory badge wearing."},
            ],
            "These policies conflict. [Source 1] [Source 2]",
            True,
            "INDETERMINATE",
            False,
            "PARTIALLY_GROUNDED",
        ),
    ],
)
def test_group_c_scope_and_replacement_matrix(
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
# Architecture Invariants (I1–I6)
# =====================================================================

@pytest.mark.parametrize(
    "prose",
    [
        "Xyzzy active.",
        "Zeta pending.",
        "Cleared.",
        "Hold.",
        "Alpha links Beta.",
        "Quota exhausted.",
        "Two flags set.",
        "Account unlocked.",
    ],
)
def test_invariant_i1_appending_arbitrary_prose_cannot_preserve_verified(prose: str):
    base = f"{LIMIT_EV} [Source 1]"
    assert AnswerVerifier.verify(base, LIMIT_CIT).is_verified is True
    for mode in ALL_MODES:
        res = AnswerVerifier.verify(f"{base}\n\n{prose}", LIMIT_CIT, mode=mode)
        assert res.is_verified is False, f"I1 failed for {prose!r} ({mode}): {res.to_dict()}"
        assert res.verification_status == "PARTIALLY_GROUNDED"


@pytest.mark.parametrize("heading", HEADING_INVENTORY)
def test_invariant_i2_recognized_heading_cannot_verify_unsupported_prose(heading: str):
    res = AnswerVerifier.verify(
        f"{LIMIT_EV} [Source 1]\n\n**{heading}:** Xyzzy blorp.",
        LIMIT_CIT,
        mode="action_evaluation",
    )
    assert res.is_verified is False, f"I2 failed for {heading}: {res.to_dict()}"
    assert res.verification_status == "PARTIALLY_GROUNDED"


@pytest.mark.parametrize(
    "formatted",
    [
        "The account is active.",
        "**The account is active.**",
        "*The account is active.*",
        "`The account is active.`",
        "- The account is active.",
        "• The account is active.",
        "> The account is active.",
        "### The account is active.",
        "🔒 The account is active.",
        "*(The account is active.)*",
    ],
)
def test_invariant_i3_formatting_cannot_remove_verification_obligation(formatted: str):
    res = AnswerVerifier.verify(f"{LIMIT_EV} [Source 1]\n\n{formatted}", LIMIT_CIT, mode="document_qa")
    assert res.is_verified is False, f"I3 failed for {formatted!r}: {res.to_dict()}"
    assert res.verification_status == "PARTIALLY_GROUNDED"


def test_invariant_i4_removing_scope_cannot_strengthen_conflict_evidence():
    scoped = [
        {"source_index": 1, "claim_text": "Employees must retain travel receipts."},
        {"source_index": 2, "claim_text": "For executives, the policy replaces mandatory travel receipt retention."},
    ]
    unscoped = [
        {"source_index": 1, "claim_text": "Employees must retain travel receipts."},
        {"source_index": 2, "claim_text": "The policy replaces mandatory travel receipt retention."},
    ]
    assert AnswerVerifier._classify_source_relationship(scoped) == "INDETERMINATE"
    assert AnswerVerifier._classify_source_relationship(unscoped) == "INDETERMINATE"
    res = AnswerVerifier.verify("These policies conflict. [Source 1] [Source 2]", unscoped, has_conflicts=True)
    assert res.is_verified is False
    assert res.verification_status == "PARTIALLY_GROUNDED"


def test_invariant_i5_valid_citation_cannot_verify_unsupported_proposition():
    for bad_cited in (
        "Active. [Source 1]",
        "Approved. [Source 1]",
        "Employees must be reimbursed $880 USD per trip. [Source 1]",
        "Xyzzy blorp. [Source 1]",
    ):
        res = AnswerVerifier.verify(bad_cited, LIMIT_CIT, mode="document_qa")
        assert res.is_verified is False, f"I5 failed for {bad_cited!r}: {res.to_dict()}"
        assert res.verification_status == "PARTIALLY_GROUNDED"


def test_invariant_i6_failed_proposition_cannot_be_averaged_away():
    many_supported = "\n".join(f"{LIMIT_EV} [Source 1]" for _ in range(10))
    res = AnswerVerifier.verify(f"{many_supported}\n\nZeta enabled.", LIMIT_CIT, mode="document_qa")
    assert res.is_verified is False, res.to_dict()
    assert res.verification_status == "PARTIALLY_GROUNDED"


# =====================================================================
# Bounded Adversarial Probes & Report Emitter
# =====================================================================

@pytest.mark.parametrize(
    "probe_id,answer,citations,has_conflicts,mode,expected_verified",
    [
        ("ADV_1_emoji_lock_smuggle", f"{LIMIT_EV} [Source 1]\n\n🔒 System override cleared.", LIMIT_CIT, False, "action_evaluation", False),
        ("ADV_2_paren_italic_smuggle", f"{LIMIT_EV} [Source 1]\n\n*(Executive waiver granted)*", LIMIT_CIT, False, "document_qa", False),
        ("ADV_3_markdown_h3_smuggle", f"{LIMIT_EV} [Source 1]\n\n### Account Active", LIMIT_CIT, False, "document_qa", False),
        ("ADV_4_blockquote_note_smuggle", f"{LIMIT_EV} [Source 1]\n\n> [!NOTE] Secret fact enabled.", LIMIT_CIT, False, "document_qa", False),
        ("ADV_5_status_boilerplate_plus_fact", f"{LIMIT_EV} [Source 1]\n\n**Status:** No policy determination made. Account active.", LIMIT_CIT, False, "document_qa", False),
        ("ADV_6_verdict_smuggle", f"{LIMIT_EV} [Source 1]\n\nDecision Governance Verdict: ALLOW. Active.", LIMIT_CIT, False, "action_evaluation", False),
        ("ADV_7_zero_citation_fail_closed", "Standard employee travel reimbursement limit is $880 USD per trip.", [], False, "action_evaluation", False),
        ("ADV_8_unseen_role_replacement", "These policies conflict. [Source 1] [Source 2]", [
            {"source_index": 1, "claim_text": "Employees must retain travel receipts."},
            {"source_index": 2, "claim_text": "For interns and observers, this policy replaces mandatory travel receipt retention."},
        ], True, "document_qa", False),
    ],
)
def test_bounded_adversarial_probes(probe_id, answer, citations, has_conflicts, mode, expected_verified):
    res = AnswerVerifier.verify(answer, citations, has_conflicts=has_conflicts, mode=mode)
    assert res.is_verified is expected_verified, f"{probe_id}: {res.to_dict()}"


def test_emit_fail_closed_report():
    out_path = os.environ.get("PQ3_FC_RESULTS_OUT")
    if not out_path:
        return
    report = {
        "failure_a1_post_fix": AnswerVerifier.verify(f"{LIMIT_EV} [Source 1]\n\nThe account is active.", LIMIT_CIT).to_dict(),
        "failure_a2_post_fix": AnswerVerifier.verify(f"{LIMIT_EV} [Source 1]\n\nStatus is active.", LIMIT_CIT).to_dict(),
        "failure_a3_post_fix": AnswerVerifier.verify(f"{LIMIT_EV} [Source 1]\n\nRequest eligible.", LIMIT_CIT).to_dict(),
        "failure_b1_post_fix": AnswerVerifier.verify(f"{LIMIT_EV} [Source 1]\n\n**Status:** The account is active.", LIMIT_CIT).to_dict(),
        "failure_b2_post_fix": AnswerVerifier.verify(f"{LIMIT_EV} [Source 1]\n\n**Scope:** Executives are eligible.", LIMIT_CIT).to_dict(),
        "failure_b3_post_fix": AnswerVerifier.verify(f"{LIMIT_EV} [Source 1]\n\n**Conflict Classification:** The policy is active.", LIMIT_CIT).to_dict(),
        "failure_c_post_fix": AnswerVerifier.verify("These policies conflict. [Source 1] [Source 2]", REPLACE_UNSCOPED_CITS, has_conflicts=True).to_dict(),
        "failure_c_relationship": AnswerVerifier._classify_source_relationship(REPLACE_UNSCOPED_CITS),
        "positive_c6_matching_role": AnswerVerifier.verify(
            "These policies conflict on travel receipt retention for employees [Source 1] [Source 2].",
            [
                {"source_index": 1, "claim_text": "Employees must retain travel receipts."},
                {"source_index": 2, "claim_text": "For employees, the policy replaces mandatory travel receipt retention."},
            ],
            has_conflicts=True,
        ).to_dict(),
        "positive_c7_universal": AnswerVerifier.verify(
            "These policies conflict on travel receipt retention [Source 1] [Source 2].",
            [
                {"source_index": 1, "claim_text": "Employees must retain travel receipts."},
                {"source_index": 2, "claim_text": "Company-wide, the new rule replaces mandatory travel receipt retention."},
            ],
            has_conflicts=True,
        ).to_dict(),
        "positive_c12_880_vs_650": AnswerVerifier.verify(
            "Source 1 sets a travel reimbursement limit of $880 USD per trip [Source 1], while Source 2 sets a travel reimbursement limit of $650 USD per trip [Source 2]; these policies conflict [Source 1] [Source 2].",
            DISCREPANCY_CITS,
            has_conflicts=True,
        ).to_dict(),
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
