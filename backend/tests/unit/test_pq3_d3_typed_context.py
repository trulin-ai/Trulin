"""PQ3-D3 Typed Verification Context, Provenance Binding, and Citation-Tail Segmentation Suite.

Covers:
  1. Lowercase and punctuation-led uncited tails after [Source N] across all 3 modes.
  2. Legitimate post-citation controls and compound citation inheritance.
  3. Complete factual-metadata substitution matrix verifying EVERY field against
     authoritative VerificationContext values (absent ctx, untrusted origin, matching ctx,
     tampered value, trailing prose).
  4. Builder wiring tests (build_context_from_contract / build_context_from_decision).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.answer_verifier import (
    AnswerVerifier,
    CitationProvenance,
    VerificationContext,
)


LIMIT_EV = "Standard employee travel reimbursement limit is $880 USD per trip."
LIMIT_CIT = [
    {
        "source_index": 1,
        "source_title": "Travel Policy v2",
        "claim_text": LIMIT_EV,
        "verbatim_evidence": LIMIT_EV,
        "section": "Travel",
        "trust_score": 0.92,
        "certification_tier": "AUTOMATED_CERTIFIED",
    }
]
DISCREPANCY_CITS = [
    {"source_index": 1, "source_title": "Policy A", "claim_text": "Standard employee travel reimbursement limit is $880 USD per trip.", "section": "Sec 1", "trust_score": 0.95, "certification_tier": "AUTOMATED_CERTIFIED"},
    {"source_index": 2, "source_title": "Policy B", "claim_text": "Standard employee travel reimbursement limit is $650 USD per trip.", "section": "Sec 2", "trust_score": 0.85, "certification_tier": "AUTOMATED_CERTIFIED"},
]
ALL_MODES = ("document_qa", "action_evaluation", "custom_mode")


# =====================================================================
# 1. Citation-Tail Segmentation Matrix
# =====================================================================

@pytest.mark.parametrize("mode", ALL_MODES)
@pytest.mark.parametrize(
    "case_id,answer,expected_verified,expected_status",
    [
        # Exact independent HOLD probes
        ("T1_lowercase_tail", f"{LIMIT_EV} [Source 1] status is active.", False, "PARTIALLY_GROUNDED"),
        ("T2_punct_bang_tail", f"{LIMIT_EV} [Source 1] ! enabled", False, "PARTIALLY_GROUNDED"),
        # Adjacent punctuation/case/spacing variants
        ("T3_no_space_bang_tail", f"{LIMIT_EV} [Source 1]! enabled", False, "PARTIALLY_GROUNDED"),
        ("T4_comma_tail", f"{LIMIT_EV} [Source 1], enabled.", False, "PARTIALLY_GROUNDED"),
        ("T5_semicolon_tail", f"{LIMIT_EV} [Source 1]; active", False, "PARTIALLY_GROUNDED"),
        ("T6_colon_tail", f"{LIMIT_EV} [Source 1]: ok", False, "PARTIALLY_GROUNDED"),
        ("T7_paren_tail", f"{LIMIT_EV} [Source 1] (approved)", False, "PARTIALLY_GROUNDED"),
        ("T8_backtick_tail", f"{LIMIT_EV} [Source 1] `active`", False, "PARTIALLY_GROUNDED"),
        ("T9_dash_tail", f"{LIMIT_EV} [Source 1] - cleared", False, "PARTIALLY_GROUNDED"),
        ("T10_no_period_before_tag_lowercase", "Standard employee travel reimbursement limit is $880 USD per trip [Source 1] status is active.", False, "PARTIALLY_GROUNDED"),
        ("T11_no_period_before_tag_punct", "Standard employee travel reimbursement limit is $880 USD per trip [Source 1] ! enabled", False, "PARTIALLY_GROUNDED"),
        ("T12_unseen_lowercase_tail", f"{LIMIT_EV} [Source 1] xyzzy blorp.", False, "PARTIALLY_GROUNDED"),
        ("T13_period_after_tag_lowercase", "Standard employee travel reimbursement limit is $880 USD per trip [Source 1]. status is active.", False, "PARTIALLY_GROUNDED"),
        ("T14_digit_tail", f"{LIMIT_EV} [Source 1] 2x", False, "PARTIALLY_GROUNDED"),
        ("T15_intro_attr_unsupported_fact", "Based on our policy [Source 1], status is active.", False, "PARTIALLY_GROUNDED"),
        # Positive controls
        ("P1_clean_cited", f"{LIMIT_EV} [Source 1]", True, "VERIFIED"),
        ("P2_tag_before_period", "Standard employee travel reimbursement limit is $880 USD per trip [Source 1].", True, "VERIFIED"),
        ("P3_compound_inherit", "Employee travel reimbursement limit is $880 USD per trip and the maximum is $880 USD per trip [Source 1].", True, "VERIFIED"),
        ("P4_short_cited", "Travel reimbursement limit is $880 USD per trip. [Source 1]", True, "VERIFIED"),
    ],
)
def test_citation_tail_segmentation(mode: str, case_id: str, answer: str, expected_verified: bool, expected_status: str):
    res = AnswerVerifier.verify(answer, LIMIT_CIT, has_conflicts=False, mode=mode)
    assert res.is_verified is expected_verified, f"{case_id} ({mode}): {res.to_dict()}"
    assert res.verification_status == expected_status, f"{case_id} ({mode}): {res.to_dict()}"


def test_smuggled_lowercase_between_two_citations_after_period_rejected():
    ans = f"{LIMIT_EV} [Source 1] status is active. {DISCREPANCY_CITS[1]['claim_text']} [Source 2]"
    res = AnswerVerifier.verify(ans, DISCREPANCY_CITS, has_conflicts=True, mode="document_qa")
    assert res.is_verified is False, res.to_dict()
    assert res.verification_status == "PARTIALLY_GROUNDED"


# =====================================================================
# 2. Complete Authoritative Metadata Substitution Matrix
# =====================================================================

_PROV_1 = CitationProvenance(
    source_index=1,
    source_title="Travel Policy v2",
    section="Travel",
    trust_score=0.92,
    certification_tier="AUTOMATED_CERTIFIED",
)

METADATA_SUBSTITUTION_CASES = [
    (
        "conflict_classification",
        f"{LIMIT_EV} [Source 1]\n\n**Conflict Classification:** `DIRECT_CONTRADICTION` (HIGH Severity)",
        LIMIT_CIT,
        True,
        "document_qa",
        VerificationContext(source_origin="server_contract", expected_conflict_type="DIRECT_CONTRADICTION", expected_conflict_severity="HIGH"),
        VerificationContext(source_origin="server_contract", expected_conflict_type="NEEDS_SOURCE_CLARIFICATION", expected_conflict_severity="LOW"),
    ),
    (
        "conflict_severity_only_mismatch",
        f"{LIMIT_EV} [Source 1]\n\n**Conflict Classification:** `DIRECT_CONTRADICTION` (LOW Severity)",
        LIMIT_CIT,
        True,
        "document_qa",
        None,
        VerificationContext(source_origin="server_contract", expected_conflict_type="DIRECT_CONTRADICTION", expected_conflict_severity="HIGH"),
    ),
    (
        "decision_verdict",
        f"### Decision Governance Verdict: **ALLOW**\n\n• **[Source 1]** {LIMIT_EV}",
        LIMIT_CIT,
        False,
        "action_evaluation",
        VerificationContext(source_origin="server_decision", expected_decision="ALLOW"),
        VerificationContext(source_origin="server_decision", expected_decision="BLOCK"),
    ),
    (
        "audit_id_and_risk",
        f"• **[Source 1]** {LIMIT_EV}\n\n🔒 **Governance Audit ID:** `aud-real-123` • **Risk Assessment:** LOW",
        LIMIT_CIT,
        False,
        "action_evaluation",
        VerificationContext(source_origin="server_decision", expected_audit_id="aud-real-123", expected_risk_level="LOW"),
        VerificationContext(source_origin="server_decision", expected_audit_id="aud-real-123", expected_risk_level="HIGH"),
    ),
    (
        "audit_id_mismatch",
        f"• **[Source 1]** {LIMIT_EV}\n\n🔒 **Governance Audit ID:** `forged-999` • **Risk Assessment:** LOW",
        LIMIT_CIT,
        False,
        "action_evaluation",
        None,
        VerificationContext(source_origin="server_decision", expected_audit_id="aud-real-123", expected_risk_level="LOW"),
    ),
    (
        "scope_workspace_label",
        f"**Scope:** `Enterprise Baseline Scope · Workspace: ws_real`\n\n{LIMIT_EV} [Source 1]",
        LIMIT_CIT,
        False,
        "document_qa",
        VerificationContext(source_origin="server_contract", workspace_id="ws_real", expected_scope_label="Enterprise Baseline Scope · Workspace: ws_real"),
        VerificationContext(source_origin="server_contract", workspace_id="ws_other", expected_scope_label="Enterprise Baseline Scope · Workspace: ws_real"),
    ),
    (
        "scope_document_label",
        f"**Scope:** `Selected Document: Travel Policy v2 · Current Operative Version`\n\n{LIMIT_EV} [Source 1]",
        LIMIT_CIT,
        False,
        "document_qa",
        VerificationContext(source_origin="server_contract", workspace_id="ws_real", expected_scope_label="Selected Document: Travel Policy v2 · Current Operative Version"),
        VerificationContext(source_origin="server_contract", workspace_id="ws_real", expected_scope_label="Selected Document: Other Policy · Current Operative Version"),
    ),
    (
        "verification_status_telemetry",
        f"{LIMIT_EV} [Source 1]\n\n🔒 **Verification Status:** `VERIFIED` • Grounding: `1 Certified Operative Claims (100%)` • Temporal Validity: `current`",
        LIMIT_CIT,
        False,
        "document_qa",
        VerificationContext(source_origin="server_contract", expected_verification_status="VERIFIED", expected_claim_count=1, expected_grounding_pct=100, expected_temporal_validity="current"),
        VerificationContext(source_origin="server_contract", expected_verification_status="PARTIALLY_GROUNDED", expected_claim_count=1, expected_grounding_pct=70, expected_temporal_validity="current"),
    ),
    (
        "trust_footnote_exact",
        f"• **[Source 1]** {LIMIT_EV}\n  *(Travel Policy v2 • §Travel • Trust: 0.92 • AUTOMATED_CERTIFIED)*",
        LIMIT_CIT,
        False,
        "document_qa",
        VerificationContext(source_origin="server_contract", citation_provenance=(_PROV_1,)),
        VerificationContext(source_origin="server_contract", citation_provenance=(CitationProvenance(1, "Travel Policy v2", "Travel", 0.45, "AUTOMATED_CERTIFIED"),)),
    ),
    (
        "trust_footnote_tier_mismatch",
        f"• **[Source 1]** {LIMIT_EV}\n  *(Travel Policy v2 • §Travel • Trust: 0.92 • HUMAN_CERTIFIED)*",
        LIMIT_CIT,
        False,
        "document_qa",
        None,
        VerificationContext(source_origin="server_contract", citation_provenance=(_PROV_1,)),
    ),
    (
        "source_attribution_exact",
        f"{LIMIT_EV} [Source 1]\n\nSource attribution: Travel Policy v2 §Travel (trust score 0.92) [Source 1].",
        LIMIT_CIT,
        False,
        "document_qa",
        VerificationContext(source_origin="server_contract", citation_provenance=(_PROV_1,)),
        VerificationContext(source_origin="server_contract", citation_provenance=(CitationProvenance(1, "Travel Policy v2", "OtherSec", 0.92, "AUTOMATED_CERTIFIED"),)),
    ),
    (
        "section_context_header",
        f"> [!NOTE] Section Context (§Travel • Travel Policy v2)\n> *(Explanatory background only; does not establish an independent rule or obligation)*\n\n{LIMIT_EV} [Source 1]",
        LIMIT_CIT,
        False,
        "document_qa",
        VerificationContext(source_origin="server_contract", citation_provenance=(_PROV_1,)),
        VerificationContext(source_origin="server_contract", citation_provenance=(CitationProvenance(1, "Travel Policy v2", "DifferentSec", 0.92, "AUTOMATED_CERTIFIED"),)),
    ),
    (
        "primary_backing_source",
        f"• **[Source 1]** {LIMIT_EV}\n\nPrimary backing source: 'Travel Policy v2'.",
        LIMIT_CIT,
        False,
        "action_evaluation",
        VerificationContext(source_origin="server_decision", expected_preferred_source="Travel Policy v2"),
        VerificationContext(source_origin="server_decision", expected_preferred_source="Other Policy"),
    ),
    (
        "trusted_process_line",
        f"• **[Source 1]** {LIMIT_EV}\n\n- Authoritative policy verified.",
        LIMIT_CIT,
        False,
        "action_evaluation",
        VerificationContext(source_origin="server_decision", trusted_process_lines=frozenset({"authoritative policy verified"})),
        VerificationContext(source_origin="server_decision", trusted_process_lines=frozenset({"other server line"})),
    ),
]


@pytest.mark.parametrize(
    "case_id,answer,citations,has_conflicts,mode,matching_ctx,tampered_ctx",
    METADATA_SUBSTITUTION_CASES,
)
def test_metadata_provenance_matrix(case_id, answer, citations, has_conflicts, mode, matching_ctx, tampered_ctx):
    # 1. Without context: MUST ALWAYS fail closed
    res_none = AnswerVerifier.verify(answer, citations, has_conflicts=has_conflicts, mode=mode, verification_context=None)
    assert res_none.is_verified is False, f"{case_id} (no ctx): {res_none.to_dict()}"
    assert res_none.verification_status == "PARTIALLY_GROUNDED", f"{case_id} (no ctx): {res_none.to_dict()}"

    # 2. With untrusted source_origin: MUST ALWAYS fail closed
    untrusted_ctx = VerificationContext(
        source_origin="untrusted_candidate",
        workspace_id=(matching_ctx.workspace_id if matching_ctx else None),
        expected_decision=(matching_ctx.expected_decision if matching_ctx else None),
        expected_risk_level=(matching_ctx.expected_risk_level if matching_ctx else None),
        expected_audit_id=(matching_ctx.expected_audit_id if matching_ctx else None),
        expected_preferred_source=(matching_ctx.expected_preferred_source if matching_ctx else None),
        expected_conflict_type=(matching_ctx.expected_conflict_type if matching_ctx else None),
        expected_conflict_severity=(matching_ctx.expected_conflict_severity if matching_ctx else None),
        expected_scope_label=(matching_ctx.expected_scope_label if matching_ctx else None),
        expected_verification_status=(matching_ctx.expected_verification_status if matching_ctx else None),
        expected_claim_count=(matching_ctx.expected_claim_count if matching_ctx else None),
        expected_grounding_pct=(matching_ctx.expected_grounding_pct if matching_ctx else None),
        expected_temporal_validity=(matching_ctx.expected_temporal_validity if matching_ctx else None),
        citation_provenance=(matching_ctx.citation_provenance if matching_ctx else ()),
        trusted_process_lines=(matching_ctx.trusted_process_lines if matching_ctx else frozenset()),
    )
    res_untrusted = AnswerVerifier.verify(answer, citations, has_conflicts=has_conflicts, mode=mode, verification_context=untrusted_ctx)
    assert res_untrusted.is_verified is False, f"{case_id} (untrusted): {res_untrusted.to_dict()}"

    # 3. With mismatched/tampered authoritative context: MUST ALWAYS fail closed
    res_tampered = AnswerVerifier.verify(answer, citations, has_conflicts=has_conflicts, mode=mode, verification_context=tampered_ctx)
    assert res_tampered.is_verified is False, f"{case_id} (tampered): {res_tampered.to_dict()}"
    assert res_tampered.verification_status == "PARTIALLY_GROUNDED", f"{case_id} (tampered): {res_tampered.to_dict()}"

    # 4. With exact matching authoritative context (when valid positive case): MUST pass
    if matching_ctx is not None:
        res_ok = AnswerVerifier.verify(answer, citations, has_conflicts=has_conflicts, mode=mode, verification_context=matching_ctx)
        assert res_ok.is_verified is True, f"{case_id} (matching): {res_ok.to_dict()}"
        assert res_ok.verification_status == "VERIFIED", f"{case_id} (matching): {res_ok.to_dict()}"

        # 5. Appending trailing prose to a matching metadata line MUST STILL fail closed!
        res_trail = AnswerVerifier.verify(
            f"{answer} extra fact enabled.",
            citations,
            has_conflicts=has_conflicts,
            mode=mode,
            verification_context=matching_ctx,
        )
        assert res_trail.is_verified is False, f"{case_id} (trailing): {res_trail.to_dict()}"
        assert res_trail.verification_status == "PARTIALLY_GROUNDED"


def test_build_context_from_contract_and_decision_builders():
    contract = SimpleNamespace(
        scope_summary=SimpleNamespace(label="Selected Document: Travel Policy v2 · Current Operative Version"),
        conflict_analysis=None,
        answer_scope=SimpleNamespace(temporal_validity="current"),
        verified_claims_used=[
            SimpleNamespace(
                source_index=1,
                document_title="Travel Policy v2",
                section="Travel",
                trust_score=0.92,
                certification_tier="AUTOMATED_CERTIFIED",
            )
        ],
        grounding_score=1.0,
        verification_status="VERIFIED",
        recommended_human_action=None,
    )
    c_ctx = AnswerVerifier.build_context_from_contract(
        contract, citations=LIMIT_CIT, workspace_id="ws_1", has_conflicts=False
    )
    assert c_ctx.source_origin == "server_contract"
    assert c_ctx.expected_grounding_pct == 100
    assert c_ctx.citation_provenance[0].trust_score == 0.92

    eval_res = SimpleNamespace(
        decision="BLOCK",
        risk="HIGH",
        audit_id="aud-xyz-1",
        preferred_source="Travel Policy v2",
        reasons=["Policy Violation: approval required."],
        suggested_action="Escalate to supervisor.",
    )
    d_ctx = AnswerVerifier.build_context_from_decision(
        eval_res, citations=LIMIT_CIT, workspace_id="ws_1", has_conflicts=False
    )
    assert d_ctx.source_origin == "server_decision"
    assert d_ctx.expected_decision == "BLOCK"
    assert d_ctx.expected_audit_id == "aud-xyz-1"
    assert "policy violation: approval required" in d_ctx.trusted_process_lines
    assert "escalate to supervisor" in d_ctx.trusted_process_lines


def test_emit_typed_context_report():
    out_path = os.environ.get("PQ3_TC_RESULTS_OUT")
    if not out_path:
        return
    report = {
        "seg_lowercase_tail_post_fix": AnswerVerifier.verify(f"{LIMIT_EV} [Source 1] status is active.", LIMIT_CIT).to_dict(),
        "seg_punct_tail_post_fix": AnswerVerifier.verify(f"{LIMIT_EV} [Source 1] ! enabled", LIMIT_CIT).to_dict(),
        "seg_no_space_punct_tail_post_fix": AnswerVerifier.verify(f"{LIMIT_EV} [Source 1]! enabled", LIMIT_CIT).to_dict(),
        "meta_conflict_direct_high_no_ctx": AnswerVerifier.verify(
            f"{LIMIT_EV} [Source 1]\n\n**Conflict Classification:** `DIRECT_CONTRADICTION` (HIGH Severity)",
            LIMIT_CIT,
            has_conflicts=True,
        ).to_dict(),
        "meta_conflict_needs_low_no_ctx": AnswerVerifier.verify(
            f"{LIMIT_EV} [Source 1]\n\n**Conflict Classification:** `NEEDS_SOURCE_CLARIFICATION` (LOW Severity)",
            LIMIT_CIT,
            has_conflicts=True,
        ).to_dict(),
        "meta_conflict_matching_ctx": AnswerVerifier.verify(
            f"{LIMIT_EV} [Source 1]\n\n**Conflict Classification:** `DIRECT_CONTRADICTION` (HIGH Severity)",
            LIMIT_CIT,
            has_conflicts=True,
            verification_context=VerificationContext(
                source_origin="server_contract",
                expected_conflict_type="DIRECT_CONTRADICTION",
                expected_conflict_severity="HIGH",
            ),
        ).to_dict(),
        "meta_conflict_tampered_ctx": AnswerVerifier.verify(
            f"{LIMIT_EV} [Source 1]\n\n**Conflict Classification:** `NEEDS_SOURCE_CLARIFICATION` (LOW Severity)",
            LIMIT_CIT,
            has_conflicts=True,
            verification_context=VerificationContext(
                source_origin="server_contract",
                expected_conflict_type="DIRECT_CONTRADICTION",
                expected_conflict_severity="HIGH",
            ),
        ).to_dict(),
        "meta_verdict_no_ctx": AnswerVerifier.verify(
            f"### Decision Governance Verdict: **ALLOW**\n\n• **[Source 1]** {LIMIT_EV}",
            LIMIT_CIT,
            mode="action_evaluation",
        ).to_dict(),
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
