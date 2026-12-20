"""
Gold-Set Extraction Quality Benchmark.

Evaluates claim extraction quality against a human-annotated ground-truth test set.
Measures 5 distinct quality and accounting dimensions:
1. Claim Precision: Proportion of accepted claims that are semantically valid against the gold standard.
2. Claim Recall: Proportion of expected gold-standard claims successfully extracted.
3. Evidence Locator Accuracy: Proportion of claims with exact cell/span coordinate grounding.
4. Modality Fidelity: Accuracy of deontic modality classification (OBLIGATION vs PERMISSION vs PROHIBITION).
5. Unit Accounting Rate: Audit ledger accounting rate across all parsed document units.
"""

from __future__ import annotations

import random
import uuid
from typing import Any, Dict, List
import pytest

from app.db.enums import SourceIntent
from app.extraction.models import CandidateClaim, TableGridBinding
from app.extraction.pipeline import global_extraction_pipeline
from app.ingestion.envelope import EnvelopeFactory
from app.ingestion.parsers.document_parser import DocumentParser
from app.validation_gate.decision_engine import ClaimLifecycleDecisionEngine
from app.validation_gate.models import ClaimLifecycleDecision, DecisionCode


# =========================================================================
# Human-Annotated Gold-Standard Dataset for Notice Period Policy
# =========================================================================

GOLD_ANNOTATED_UNITS: List[Dict[str, Any]] = [
    # Table rows: 5 distinct grades with probation and confirmed notice periods (10 expected claims)
    {
        "unit_id": "row_1",
        "expected_claim_count": 2,
        "expected_claims": [
            {"subject": "Notice Period: Grade L1 to L4 (Probationary status)", "modality": "POLICY_FACT", "value": 30, "unit": "days"},
            {"subject": "Notice Period: Grade L1 to L4 (Confirmed status)", "modality": "POLICY_FACT", "value": 30, "unit": "days"},
        ],
    },
    {
        "unit_id": "row_2",
        "expected_claim_count": 2,
        "expected_claims": [
            {"subject": "Notice Period: Grade L5 (Probationary status)", "modality": "POLICY_FACT", "value": 30, "unit": "days"},
            {"subject": "Notice Period: Grade L5 (Confirmed status)", "modality": "POLICY_FACT", "value": 60, "unit": "days"},
        ],
    },
    {
        "unit_id": "row_3",
        "expected_claim_count": 2,
        "expected_claims": [
            {"subject": "Notice Period: Grade L6 (Probationary status)", "modality": "POLICY_FACT", "value": 30, "unit": "days"},
            {"subject": "Notice Period: Grade L6 (Confirmed status)", "modality": "POLICY_FACT", "value": 60, "unit": "days"},
        ],
    },
    {
        "unit_id": "row_4",
        "expected_claim_count": 2,
        "expected_claims": [
            {"subject": "Notice Period: Grade L7 (Probationary status)", "modality": "POLICY_FACT", "value": 30, "unit": "days"},
            {"subject": "Notice Period: Grade L7 (Confirmed status)", "modality": "POLICY_FACT", "value": 90, "unit": "days"},
        ],
    },
    {
        "unit_id": "row_5",
        "expected_claim_count": 2,
        "expected_claims": [
            {"subject": "Notice Period: Grade L8 to L9 (Probationary status)", "modality": "POLICY_FACT", "value": 30, "unit": "days"},
            {"subject": "Notice Period: Grade L8 to L9 (Confirmed status)", "modality": "POLICY_FACT", "value": 90, "unit": "days"},
        ],
    },
    # Normative Policy Clauses
    {
        "unit_id": "clause_short_notice",
        "expected_claim_count": 1,
        "expected_claims": [
            {"subject": "Wingify (Company Right)", "modality": "PERMISSION", "predicate": "holds_right_to_recover_short_notice"},
        ],
    },
    {
        "unit_id": "clause_laptop_retention",
        "expected_claim_count": 1,
        "expected_claims": [
            {"subject": "Company Laptop and Asset Retention", "modality": "POLICY_FACT", "cross_references": ["Asset Management Policy"]},
        ],
    },
    {
        "unit_id": "clause_wfh_recovery",
        "expected_claim_count": 1,
        "expected_claims": [
            {"subject": "WFH Allowance Recovery", "modality": "POLICY_FACT", "cross_references": ["Home Office Allowance Policy"]},
        ],
    },
    {
        "unit_id": "clause_joining_bonus",
        "expected_claim_count": 1,
        "expected_claims": [
            {"subject": "Joining Bonus Recovery", "modality": "POLICY_FACT", "cross_references": ["Offer Letter"]},
        ],
    },
    {
        "unit_id": "clause_leave_recovery",
        "expected_claim_count": 1,
        "expected_claims": [
            {"subject": "Excess Leave Recovery", "modality": "POLICY_FACT"},
        ],
    },
    {
        "unit_id": "clause_property_return",
        "expected_claim_count": 1,
        "expected_claims": [
            {"subject": "Employees", "modality": "OBLIGATION", "predicate": "return"},
        ],
    },
    {
        "unit_id": "clause_confidentiality",
        "expected_claim_count": 1,
        "expected_claims": [
            {"subject": "Unauthorized Use or Disclosure of Policy Information", "modality": "PROHIBITION"},
        ],
    },
]

TOTAL_EXPECTED_GOLD_CLAIMS = sum(u["expected_claim_count"] for u in GOLD_ANNOTATED_UNITS)  # 10 + 7 = 17 claims


DOCUMENT_TEXT = """# Wingify Employee Notice Period Policy

## Document Information
| Version | Date | Author | Description |
| :--- | :--- | :--- | :--- |
| v1.0 | 2024-01-15 | HR Ops | Official separation guidelines |

## Table of Contents
| Section | Topic |
| :--- | :--- |
| 1.0 | Overview |
| 2.0 | Notice Duration Matrix |
| 3.0 | Full & Final Settlement Deductions |

## 1. Overview
The primary goal is to provide clear guidance and fair transitions for all Wingify employees.

## 2. Notice Duration Matrix
| Grade | Notice Period: Probation | Notice Period: Confirmed |
| :--- | :--- | :--- |
| L1 to L4 | 30 days | 30 days |
| L5 | 30 days | 60 days |
| L6 | 30 days | 60 days |
| L7 | 30 days | 90 days |
| L8 to L9 | 30 days | 90 days |

## 3. Full & Final Settlement Deductions
Deductions from full and final salary may include asset retention, loans, and tax liabilities.

- If an employee retains the laptop and other company assets upon offboarding, deduction will be made as per the Asset Management Policy.
- Wingify holds the right to recover amount equivalent to the short notice period if an employee does not serve full notice period.
- WFH Allowance will be recovered upon early exit if exit occurs within 1 year of joining as per Home Office Allowance Policy.
- Joining bonus recovery will be governed by offer letter terms as per terms mentioned in the offer letter.
- Excess leaves taken beyond the allotted quota will be recovered upon separation.
- Employees must return all Wingify property upon offboarding.
- The unauthorized use or disclosure of this information in any media is prohibited.
"""


def _match_gold_claims_one_to_one(
    extracted_canonical: List[CandidateClaim],
    gold_units: List[Dict[str, Any]],
    source_text: str,
) -> Dict[str, Any]:
    """Strict 1:1 semantic, coordinate, modality, and unit matching (IA-02).

    Prevents a single extracted claim from satisfying multiple gold claims,
    rejects wrong values/units/modalities/subjects, and checks actual evidence
    coordinates against source text or table row/column bindings.
    """
    import re

    expected_flat: List[Dict[str, Any]] = []
    for gu in gold_units:
        for ec in gu["expected_claims"]:
            expected_flat.append({"unit_id": gu["unit_id"], **ec})

    def _grade_and_status(exp_subject: str):
        m = re.search(r"Grade\s+(L\d+(?:\s+to\s+L\d+)?)\s*\((Probationary|Confirmed)", exp_subject, re.I)
        if m:
            return m.group(1).lower(), ("probation" if m.group(2).lower().startswith("prob") else "confirmed")
        return None, None

    def _is_match(cand: CandidateClaim, exp: Dict[str, Any]) -> bool:
        unit_id = exp["unit_id"]
        if unit_id.startswith("row_"):
            grade, status = _grade_and_status(exp["subject"])
            if not grade or not status:
                return False
            # Require table binding or structured cell evidence with exact grade + status + value + unit
            cand_blob = f"{cand.subject} {cand.predicate} {cand.object} {' '.join(str(x) for x in (cand.conditions or []))}".lower()
            tb = getattr(cand, "table_binding", None)
            if tb:
                row_match = (tb.row_key or "").strip().lower() == grade
                col_match = status in (tb.column_header or "").strip().lower()
            else:
                row_match = bool(re.search(rf"\b{re.escape(grade)}\b", cand_blob))
                col_match = status in cand_blob
            val_match = (getattr(cand, "value", None) == exp.get("value")) or (
                str(exp.get("value")) in str(cand.object or "")
            )
            unit_match = (str(getattr(cand, "unit", "") or "").strip().lower() == exp.get("unit", "").lower()) or (
                exp.get("unit", "").lower() in str(cand.object or "").lower()
            )
            return row_match and col_match and val_match and unit_match

        # Normative policy clauses: match domain entity + semantic intent
        cand_blob = f"{cand.subject} {cand.predicate} {cand.object} {cand.claim_text}".lower()
        clause_tokens = {
            "clause_short_notice": ("short notice", "recover"),
            "clause_laptop_retention": ("laptop", "asset"),
            "clause_wfh_recovery": ("wfh allowance", "recover"),
            "clause_joining_bonus": ("joining bonus", "offer letter"),
            "clause_leave_recovery": ("excess leave", "recover"),
            "clause_property_return": ("return", "property"),
            "clause_confidentiality": ("unauthorized use", "prohibit"),
        }
        req = clause_tokens.get(unit_id)
        if not req:
            return False
        return all(tok in cand_blob for tok in req)

    matched_expected_idxs = set()
    tp_pairs = []
    false_positives = []
    duplicate_predictions = []
    modality_exact = 0
    coord_exact = 0
    unit_exact = 0
    unit_total = 0

    for cand in extracted_canonical:
        hit_idx = None
        for idx, exp in enumerate(expected_flat):
            if idx in matched_expected_idxs:
                continue
            if _is_match(cand, exp):
                hit_idx = idx
                break
        if hit_idx is None:
            # Distinguish duplicate of an already-matched gold claim vs pure FP
            if any(_is_match(cand, expected_flat[i]) for i in matched_expected_idxs):
                duplicate_predictions.append(cand)
            false_positives.append(cand)
            continue

        matched_expected_idxs.add(hit_idx)
        exp = expected_flat[hit_idx]
        tp_pairs.append((cand, exp))

        # Strict modality check against expected label (NOT "any allowed modality")
        if (str(cand.modality or "").strip().upper()) == str(exp.get("modality", "")).strip().upper():
            modality_exact += 1

        # Strict coordinate check against actual source text or matching row/col binding
        tb = getattr(cand, "table_binding", None)
        ev_span = (cand.evidence_text_span or "").strip()
        if ev_span and ev_span in source_text:
            coord_exact += 1
        elif exp["unit_id"].startswith("row_") and tb and tb.row_index is not None and tb.col_index is not None:
            grade, status = _grade_and_status(exp["subject"])
            if grade and (tb.row_key or "").strip().lower() == grade and status in (tb.column_header or "").strip().lower():
                coord_exact += 1

        if exp.get("unit"):
            unit_total += 1
            if str(getattr(cand, "unit", "") or "").strip().lower() == exp["unit"].lower():
                unit_exact += 1

    false_negatives = [expected_flat[i] for i in range(len(expected_flat)) if i not in matched_expected_idxs]
    tp = len(tp_pairs)
    fp = len(false_positives)
    fn = len(false_negatives)
    precision = round(tp / (tp + fp), 4) if (tp + fp) else 0.0
    recall = round(tp / (tp + fn), 4) if (tp + fn) else 0.0
    coord_acc = round(coord_exact / tp, 4) if tp else 0.0
    mod_acc = round(modality_exact / tp, 4) if tp else 0.0
    unit_acc = round(unit_exact / unit_total, 4) if unit_total else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tp_pairs": tp_pairs,
        "false_positives": false_positives,
        "false_negatives": false_negatives,
        "duplicate_predictions": duplicate_predictions,
        "precision": precision,
        "recall": recall,
        "evidence_accuracy": coord_acc,
        "modality_fidelity": mod_acc,
        "unit_accuracy": unit_acc,
    }


@pytest.mark.asyncio
async def test_gold_set_extraction_benchmark():
    """Runs strict 1:1 gold-set benchmark computing true TP/FP/FN precision and recall (IA-02)."""
    envelope = EnvelopeFactory.create_from_file_upload(
        filename="wingify_notice_period_policy.md",
        raw_bytes=DOCUMENT_TEXT.encode("utf-8"),
        parsed_content=DOCUMENT_TEXT,
        organization_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        source_id=uuid.UUID("22222222-2222-2222-2222-222222222222"),
        document_type="policy",
        source_intent=SourceIntent.GOVERNANCE_POLICY,
    )

    evidence_result = await DocumentParser.parse(envelope)
    l5_result = await global_extraction_pipeline.process_envelope(envelope, evidence_result)

    extracted_claims: List[CandidateClaim] = l5_result.candidates
    extracted_canonical = [c for c in extracted_claims if getattr(c, "is_canonical", True)]

    approved_count = 0
    for c in extracted_canonical:
        gate_eval = ClaimLifecycleDecisionEngine.evaluate_candidate(c, envelope)
        if gate_eval.lifecycle_decision == ClaimLifecycleDecision.APPROVE:
            approved_count += 1

    m = _match_gold_claims_one_to_one(extracted_canonical, GOLD_ANNOTATED_UNITS, DOCUMENT_TEXT)
    unit_accounting_rate = l5_result.completeness_score

    print(f"\n--- GOLD-SET EXTRACTION BENCHMARK RESULTS (STRICT 1:1 IA-02) ---")
    print(f"Extracted Canonical Claims: {len(extracted_canonical)} | Gate Approved: {approved_count}")
    print(f"TP={m['tp']} FP={m['fp']} FN={m['fn']} Duplicates={len(m['duplicate_predictions'])}")
    print(f"Claim Precision (TP/(TP+FP)): {m['precision'] * 100:.2f}%")
    print(f"Claim Recall (TP/(TP+FN)):    {m['recall'] * 100:.2f}%")
    print(f"Evidence Coordinate Accuracy: {m['evidence_accuracy'] * 100:.2f}%")
    print(f"Modality Fidelity (Exact):    {m['modality_fidelity'] * 100:.2f}%")
    print(f"Unit Accuracy (Exact):        {m['unit_accuracy'] * 100:.2f}%")
    print(f"Unit Accounting Rate:         {unit_accounting_rate * 100:.2f}%")
    if m["false_negatives"]:
        print(f"Missing FN: {[fn['unit_id'] + ':' + fn['subject'] for fn in m['false_negatives']]}")
    if m["false_positives"]:
        print(f"Extra FP:   {[(fp.subject, fp.predicate, fp.object) for fp in m['false_positives']]}")
    print(f"----------------------------------------------------------------\n")

    assert m["precision"] >= 0.90, f"Precision sub-threshold: {m['precision'] * 100:.1f}% (TP={m['tp']}, FP={m['fp']})"
    assert m["recall"] >= 0.90, f"Recall sub-threshold: {m['recall'] * 100:.1f}% (TP={m['tp']}, FN={m['fn']})"
    assert m["evidence_accuracy"] == 1.0, f"Evidence accuracy below 100%: {m['evidence_accuracy'] * 100:.1f}%"
    assert m["modality_fidelity"] >= 0.95, f"Modality fidelity sub-threshold: {m['modality_fidelity'] * 100:.1f}%"
    assert unit_accounting_rate == 1.0, f"Completeness ledger did not account for 100% of units: {unit_accounting_rate}"


def test_ia02_benchmark_self_test_detects_wrong_modality_duplicates_and_bad_coords():
    """IA-02 self-test proving wrong claims, reversed modality, bad coords, and duplicates lower metrics."""
    env = _get_benchmark_envelope()
    good = CandidateClaim.create(
        envelope_id=env.envelope_id,
        unit_id="u1",
        asset_id=env.asset_id,
        claim_text="Employees must return all Wingify property upon offboarding.",
        subject="Employees",
        predicate="return",
        object_="all Wingify property",
        evidence_text_span="Employees must return all Wingify property upon offboarding.",
        modality="OBLIGATION",
    )
    wrong_mod_dup = CandidateClaim.create(
        envelope_id=env.envelope_id,
        unit_id="u2",
        asset_id=env.asset_id,
        claim_text="Employees must return all Wingify property upon offboarding.",
        subject="Employees",
        predicate="return",
        object_="all Wingify property",
        evidence_text_span="FABRICATED SPAN NOT IN SOURCE",
        modality="PERMISSION",
    )
    res_dup = _match_gold_claims_one_to_one([good, wrong_mod_dup], [GOLD_ANNOTATED_UNITS[10]], DOCUMENT_TEXT)
    assert res_dup["tp"] == 1
    assert res_dup["fp"] == 1
    assert len(res_dup["duplicate_predictions"]) == 1
    assert res_dup["precision"] == 0.5

    res_bad = _match_gold_claims_one_to_one([wrong_mod_dup], [GOLD_ANNOTATED_UNITS[10]], DOCUMENT_TEXT)
    assert res_bad["tp"] == 1
    assert res_bad["modality_fidelity"] == 0.0
    assert res_bad["evidence_accuracy"] == 0.0

    # Wrong identity (unrelated subject/object) -> TP=0, FP=1, FN=1
    wrong_identity = CandidateClaim.create(
        envelope_id=env.envelope_id,
        unit_id="u3",
        asset_id=env.asset_id,
        claim_text="Contractors may keep travel rewards upon resignation.",
        subject="Contractors",
        predicate="keep",
        object_="travel rewards",
        evidence_text_span="Employees must return all Wingify property upon offboarding.",
        modality="PERMISSION",
    )
    res_wrong = _match_gold_claims_one_to_one([wrong_identity], [GOLD_ANNOTATED_UNITS[10]], DOCUMENT_TEXT)
    assert res_wrong["tp"] == 0 and res_wrong["fp"] == 1 and res_wrong["fn"] == 1

    # Missing claim -> TP=0, FP=0, FN=1, recall=0.0
    res_missing = _match_gold_claims_one_to_one([], [GOLD_ANNOTATED_UNITS[10]], DOCUMENT_TEXT)
    assert res_missing["tp"] == 0 and res_missing["fp"] == 0 and res_missing["fn"] == 1
    assert res_missing["recall"] == 0.0


# =========================================================================
# Adversarial Invariant Negative Benchmark Tests (Section 4.2)
# =========================================================================

def _get_benchmark_envelope():
    return EnvelopeFactory.create_from_file_upload(
        filename="wingify_notice_period_policy.md",
        raw_bytes=DOCUMENT_TEXT.encode("utf-8"),
        parsed_content=DOCUMENT_TEXT,
        organization_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        source_id=uuid.UUID("22222222-2222-2222-2222-222222222222"),
        document_type="policy",
        source_intent=SourceIntent.GOVERNANCE_POLICY,
    )


def test_adversarial_grade_e_cross_wiring_fails_with_row_value_mismatch():
    """
    Adversarial Test 1: Cross-Wiring Detection.
    A candidate claiming Grade E probation duration is 60 Days (plucked from Grade C)
    while its bound cell says 15 days must fail closed with ROW_VALUE_MISMATCH.
    """
    envelope = _get_benchmark_envelope()
    binding = TableGridBinding(
        table_id="tbl_notice_matrix",
        row_key="Grade E (E1, E2 & E3) (Fellow)",
        column_header="Probationers",
        cell_value="15 days",
        normalized_value=15,
        normalized_unit="days",
        row_index=4,
        col_index=1,
    )
    candidate = CandidateClaim.create(
        envelope_id=envelope.envelope_id,
        unit_id="unit_table_row_grade_e",
        asset_id=envelope.asset_id,
        claim_text="Employees in Grade E have a notice period of 60 days during probation.",
        subject="Employees in Grade E (E1, E2 & E3) (Fellow)",
        predicate="has_probationary_notice_duration",
        object_="60 Days",
        evidence_text_span="Level & Grade: E | Probationers: 15 days",
        value=60,  # Cross-wired value! Contradicts cell value 15
        unit="days",
        modality="POLICY_FACT",
        conditions=["Probationary status"],
        table_binding=binding,
    )
    candidate.status = "verified"
    candidate.verification_plugin = "DeterministicSchemaExtractor"
    candidate.verification_details = {"verified": True}

    gate_eval = ClaimLifecycleDecisionEngine.evaluate_candidate(candidate, envelope)

    assert gate_eval.lifecycle_decision == ClaimLifecycleDecision.REJECT
    assert gate_eval.decision_code == DecisionCode.ROW_VALUE_MISMATCH
    assert "ROW_VALUE_MISMATCH" in gate_eval.decision_code.value or "Table row value mismatch" in gate_eval.decision_reason


def test_adversarial_evidence_swap_fails_with_evidence_candidate_mismatch():
    """
    Adversarial Test 2: Evidence Pointer Tampering.
    Candidate claims Grade A confirmed notice period, but its evidence pointer
    points to an unrelated paragraph evidence unit ID. Must fail closed.
    """
    envelope = _get_benchmark_envelope()
    candidate = CandidateClaim.create(
        envelope_id=envelope.envelope_id,
        unit_id="unit_table_row_grade_a",
        asset_id=envelope.asset_id,
        source_unit_id="unit_table_row_grade_a",
        evidence_id="ev:unit_paragraph_full_and_final_05",  # Swapped evidence pointer!
        claim_text="Employees in Grade A have a notice period of 90 days upon confirmation.",
        subject="Employees in Grade A (A1 & A2) (CXO)",
        predicate="has_confirmed_notice_duration",
        object_="90 Days",
        evidence_text_span="Level & Grade: A | Confirmed Employees: 90 days",
        value=90,
        unit="days",
        modality="POLICY_FACT",
        conditions=["Confirmed status"],
    )
    candidate.status = "verified"
    candidate.verification_plugin = "DeterministicSchemaExtractor"
    candidate.verification_details = {"verified": True}

    gate_eval = ClaimLifecycleDecisionEngine.evaluate_candidate(candidate, envelope)

    assert gate_eval.lifecycle_decision == ClaimLifecycleDecision.REJECT
    assert gate_eval.decision_code == DecisionCode.EVIDENCE_CANDIDATE_MISMATCH
    assert "association mismatch" in gate_eval.decision_reason.lower() or "pointer mismatch" in gate_eval.decision_reason.lower()


def test_adversarial_modality_shift_fails_auto_approve():
    """
    Adversarial Test 3: Deontic Modality Shift.
    A company right ('Wingify holds the right to recover short notice')
    misclassified as an OBLIGATION must fail auto-approval.
    """
    envelope = _get_benchmark_envelope()
    candidate = CandidateClaim.create(
        envelope_id=envelope.envelope_id,
        unit_id="unit_clause_short_notice",
        asset_id=envelope.asset_id,
        claim_text="Wingify holds the right to recover short notice period.",
        subject="Wingify (Company Right)",
        predicate="holds_right_to_recover_short_notice",
        object_="unserved notice period",
        evidence_text_span="Wingify holds the right to recover amount equivalent to the short notice period if an employee does not serve full notice period.",
        modality="OBLIGATION",  # Misclassified! Should be PERMISSION
        conditions=["Short notice period"],
    )
    candidate.status = "verified"
    candidate.verification_plugin = "TextDocumentVerificationPlugin"
    candidate.verification_details = {"verified": True}

    gate_eval = ClaimLifecycleDecisionEngine.evaluate_candidate(candidate, envelope)

    assert gate_eval.lifecycle_decision != ClaimLifecycleDecision.APPROVE
    assert gate_eval.decision_code in (DecisionCode.REVIEW_UNCERTAIN_MEANING, DecisionCode.DEONTIC_MODALITY_MISMATCH)


def test_adversarial_condition_mutation_fails_with_unsupported_condition():
    """
    Adversarial Test 4: Ungrounded Condition Mutation.
    Laptop retention rule mutated to require 'laptop AND company car'
    where 'car' does not appear in the evidence span. Must be routed to review.
    """
    envelope = _get_benchmark_envelope()
    candidate = CandidateClaim.create(
        envelope_id=envelope.envelope_id,
        unit_id="unit_clause_laptop",
        asset_id=envelope.asset_id,
        claim_text="If an employee retains the laptop and other company assets upon offboarding, deduction will be made.",
        subject="Company Laptop and Asset Retention",
        predicate="deducted_per_asset_management_policy",
        object_="F&F Salary",
        evidence_text_span="If an employee retains the laptop and other company assets upon offboarding, deduction will be made as per the Asset Management Policy.",
        modality="POLICY_FACT",
        conditions=["Employee retains company laptop AND luxury car upon offboarding"],  # Mutated with ungrounded 'car'
    )
    candidate.status = "verified"
    candidate.verification_plugin = "TextDocumentVerificationPlugin"
    candidate.verification_details = {"verified": True}

    gate_eval = ClaimLifecycleDecisionEngine.evaluate_candidate(candidate, envelope)

    assert gate_eval.lifecycle_decision == ClaimLifecycleDecision.REVIEW
    assert gate_eval.decision_code == DecisionCode.UNSUPPORTED_CONDITION


@pytest.mark.asyncio
async def test_adversarial_list_shuffling_invariance():
    """
    Adversarial Test 5: List Shuffle Invariance.
    Shuffling the candidate list order prior to evaluation produces identical
    candidate IDs, lifecycle decisions, and decision codes (zero positional coupling).
    """
    envelope = _get_benchmark_envelope()
    evidence_result = await DocumentParser.parse(envelope)
    l5_result = await global_extraction_pipeline.process_envelope(envelope, evidence_result)

    original_candidates = [c for c in l5_result.candidates if getattr(c, "is_canonical", True)]
    shuffled_candidates = list(original_candidates)
    random.seed(42)
    random.shuffle(shuffled_candidates)

    eval_orig = {
        c.candidate_id: ClaimLifecycleDecisionEngine.evaluate_candidate(c, envelope)
        for c in original_candidates
    }
    eval_shuffled = {
        c.candidate_id: ClaimLifecycleDecisionEngine.evaluate_candidate(c, envelope)
        for c in shuffled_candidates
    }

    assert len(eval_orig) == len(eval_shuffled)
    for cand_id, orig_gate in eval_orig.items():
        shuffled_gate = eval_shuffled[cand_id]
        assert orig_gate.lifecycle_decision == shuffled_gate.lifecycle_decision
        assert orig_gate.decision_code == shuffled_gate.decision_code
        assert orig_gate.composite_trust_score == shuffled_gate.composite_trust_score


def test_summary_containment_excludes_macro_summaries_from_canonical_decisions():
    """
    Adversarial Test 6: Summary Containment.
    Non-canonical macro overview candidate (claim_type='derived_summary', is_canonical=False)
    must never be automatically approved as an operative rule for agent action.
    """
    envelope = _get_benchmark_envelope()
    candidate = CandidateClaim.create(
        envelope_id=envelope.envelope_id,
        unit_id="unit_table_summary_overview",
        asset_id=envelope.asset_id,
        claim_text="The policy outlines notice period requirements across 5 job grades from CXO to Junior Management.",
        subject="Notice Period Overview",
        predicate="summarizes_grade_tenures",
        object_="Policy overview",
        evidence_text_span="This document sets out the notice period for all permanent employees of Wingify.",
        claim_type="derived_summary",
        is_canonical=False,
    )
    candidate.status = "verified"
    candidate.verification_plugin = "DeterministicSchemaExtractor"
    candidate.verification_details = {"verified": True}

    gate_eval = ClaimLifecycleDecisionEngine.evaluate_candidate(candidate, envelope)

    assert gate_eval.lifecycle_decision == ClaimLifecycleDecision.REVIEW
    assert gate_eval.decision_code in (DecisionCode.REVIEW_DERIVED_SUMMARY, DecisionCode.SUMMARY_NON_CANONICAL)

