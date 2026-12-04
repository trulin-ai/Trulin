"""Audit script for ENABLE_EXTRACTION_TAXONOMY_V2: exports newly approved claims,
builds a stratified human-review sample (50-100 claims), breaks down remaining REVIEW reasons,
and flags automated risk signals (modality drift, non-operative text, generic subjects, duplicates).
"""

from __future__ import annotations

import asyncio
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.extraction.unified_pipeline import UnifiedExtractionPipeline, UnifiedPipelineOptions

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "research" / "validation_50" / "raw_documents" / "Microsoft"
REPORTS_DIR = PROJECT_ROOT / "evaluation" / "reports"


def _claim_key(c: Any, doc_name: str) -> tuple[str, str, str]:
    import re
    span_fp = re.sub(r"[^a-z0-9]+", " ", (getattr(c, "evidence_text_span", "") or "").lower()).strip()
    return (
        span_fp[:120],
        re.sub(r"[^a-z0-9]+", " ", (getattr(c, "subject", "") or "").lower()).strip(),
        (getattr(c, "predicate", "") or "").strip().lower(),
    )


def _classify_review_reason(reason: str) -> str:
    r = (reason or "").lower()
    if "policy_constraint_or_compliance_requirement" in r:
        return "policy_constraint"
    if "data_processing_or_collection_statement" in r:
        return "data_processing_statement"
    if "compound_clause_or_responsibility_allocation" in r:
        return "compound_responsibility"
    if "conditional_consequence" in r:
        return "conditional_consequence"
    if "compound_permission_with_exception" in r:
        return "compound_permission_with_exception"
    if "restriction_can_only" in r:
        return "restriction_can_only"
    if "risk_or_consequence_statement" in r:
        return "risk_or_consequence"
    if "availability_or_context_statement" in r:
        return "availability_or_context"
    if "entitlement_or_governing_term" in r:
        return "entitlement_or_governing_term"
    if "liability_limitation_or_disclaimer" in r:
        return "liability_limitation_or_disclaimer"
    if "negated_grant_or_license_limitation" in r:
        return "negated_grant_or_license_limitation"
    if "predicate_modality_mismatch" in r:
        return "predicate_modality_mismatch"
    if "weak_or_unresolved_subject" in r:
        return "subject_failure"
    if "conditional_or_unclear_may" in r:
        return "conditional_or_unclear_may"
    if "non_operative_or_context_statement" in r:
        return "non_operative_or_context"
    if "condition lost" in r:
        return "condition_lost"
    if "subject failure" in r:
        return "subject_failure"
    if "unresolved_table_context" in r or "table" in r:
        return "unresolved_table_context"
    if "conflict" in r:
        return "conflict_detected"
    if "truncated" in r:
        return "truncated_extraction"
    if "unspecified_action_or_modality" in r or "unspecified" in r:
        return "unspecified_action_or_modality"
    if "modality" in r or "deontic" in r:
        return "ambiguous_modality"
    if "grounding" in r or "evidence" in r or "span" in r:
        return "invalid_evidence_span"
    if "not present in versioned taxonomy registry" in r:
        return "unmapped_verb"
    if "score" in r or "trust" in r:
        return "low_trust"
    return "other"


def _detect_risk_flags(c: Any) -> list[str]:
    flags: list[str] = []
    span_l = (getattr(c, "evidence_text_span", "") or "").lower()
    mod = str(getattr(c, "modality", "") or "").upper()
    pred = str(getattr(c, "predicate", "") or "").lower()
    subj = str(getattr(c, "subject", "") or "").strip().lower()

    if (" may " in f" {span_l} " or " can " in f" {span_l} ") and mod in ("REQUIRED", "MUST") and pred == "requires":
        flags.append("possible_modality_drift")
    if pred == "defines" and str(getattr(c, "claim_type", "")).lower() == "rule":
        flags.append("definition_as_rule")
    if subj in ("it", "this", "they", "data", "system", "entity", "policy", "document", "section", ""):
        flags.append("generic_subject")
    if getattr(c, "table_binding", None) is not None or "|" in span_l:
        flags.append("table_derived")
    if (getattr(c, "structured_values", None) or {}).get("raw_verb"):
        flags.append("verb_normalized")
    return flags


async def main() -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    pdfs = sorted(DATA_DIR.rglob("*.pdf"))[:5]

    # 1. Run baseline (FLAG=False)
    settings.enable_extraction_taxonomy_v2 = False
    baseline_approved_keys: set[tuple[str, str, str, str]] = set()
    baseline_map: dict[tuple[str, str, str, str], str] = {}
    for p in pdfs:
        res = await UnifiedExtractionPipeline.execute(
            filename=p.name,
            raw_bytes=p.read_bytes(),
            options=UnifiedPipelineOptions(persist_to_db=False),
        )
        cand_by_id = {c.candidate_id: c for c in res.candidates}
        for e in res.evaluations:
            c = cand_by_id.get(e.candidate_id)
            if not c:
                continue
            k = _claim_key(c, p.name)
            st = str(e.lifecycle_decision.value).lower()
            baseline_map[k] = st
            if st == "approve":
                baseline_approved_keys.add(k)

    # 2. Run taxonomy v2 (FLAG=True)
    settings.enable_extraction_taxonomy_v2 = True
    newly_approved: list[dict[str, Any]] = []
    review_breakdown = Counter()
    risk_counts = Counter()
    seen_new_keys: set[tuple[str, str, str, str]] = set()
    duplicate_new_count = 0

    for p in pdfs:
        doc_type_folder = p.parent.name
        res = await UnifiedExtractionPipeline.execute(
            filename=p.name,
            raw_bytes=p.read_bytes(),
            options=UnifiedPipelineOptions(persist_to_db=False),
        )
        cand_by_id = {c.candidate_id: c for c in res.candidates}
        for e in res.evaluations:
            c = cand_by_id.get(e.candidate_id)
            if not c:
                continue
            st = str(e.lifecycle_decision.value).lower()
            if st == "review":
                bucket = _classify_review_reason(e.decision_reason or "")
                review_breakdown[bucket] += 1
            elif st == "approve":
                k = _claim_key(c, p.name)
                if k not in baseline_approved_keys:
                    if k in seen_new_keys:
                        duplicate_new_count += 1
                        continue
                    seen_new_keys.add(k)
                    rflags = _detect_risk_flags(c)
                    for rf in rflags:
                        risk_counts[rf] += 1
                    newly_approved.append({
                        "candidate_id": c.candidate_id,
                        "document": p.name,
                        "doc_category": doc_type_folder,
                        "prior_status_under_v1": baseline_map.get(k, "not_present"),
                        "subject": c.subject,
                        "predicate": c.predicate,
                        "raw_verb": (c.structured_values or {}).get("raw_verb"),
                        "object": c.object,
                        "modality": c.modality,
                        "claim_type": c.claim_type,
                        "evidence_text_span": c.evidence_text_span,
                        "readable_claim": getattr(c, "readable_claim", None),
                        "risk_flags": rflags,
                    })

    # Reset flag back to False (safe default)
    settings.enable_extraction_taxonomy_v2 = False

    # 3. Build stratified human-review sample (target ~75 claims)
    random.seed(42)
    by_stratum: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in newly_approved:
        by_stratum[(item["doc_category"], item["predicate"])].append(item)

    sample: list[dict[str, Any]] = []
    target_size = min(75, len(newly_approved))
    strata_keys = sorted(by_stratum.keys())
    # Round-robin pick across strata for balanced coverage
    idx = 0
    while len(sample) < target_size and any(by_stratum.values()):
        sk = strata_keys[idx % len(strata_keys)]
        if by_stratum[sk]:
            sample.append(by_stratum[sk].pop(0))
        idx += 1

    all_path = REPORTS_DIR / "taxonomy_v2_newly_approved_all.json"
    sample_json_path = REPORTS_DIR / "taxonomy_v2_human_review_sample.json"
    sample_md_path = REPORTS_DIR / "taxonomy_v2_human_review_sample.md"

    all_path.write_text(json.dumps({
        "total_newly_approved": len(newly_approved),
        "duplicate_newly_approved": duplicate_new_count,
        "risk_signal_counts": dict(risk_counts),
        "remaining_review_breakdown": dict(review_breakdown),
        "claims": newly_approved,
    }, indent=2), encoding="utf-8")

    sample_json_path.write_text(json.dumps({
        "sample_size": len(sample),
        "total_newly_approved": len(newly_approved),
        "risk_signal_counts": dict(risk_counts),
        "remaining_review_breakdown": dict(review_breakdown),
        "sample": sample,
    }, indent=2), encoding="utf-8")

    md_lines = [
        "# Taxonomy V2 Stratified Human-Review Sample",
        "",
        f"- **Total newly approved claims:** {len(newly_approved)} (duplicates in set: {duplicate_new_count})",
        f"- **Stratified sample size:** {len(sample)}",
        f"- **Risk flags across newly approved:** {dict(risk_counts)}",
        f"- **Remaining REVIEW breakdown ({sum(review_breakdown.values())} claims):** {dict(review_breakdown)}",
        "",
        "Classify each row as: `Correct approval` | `Incorrect approval` | `Needs review` | `Duplicate` | `Non-operative` | `Invalid evidence span` | `Wrong predicate` | `Wrong modality` | `Table misinterpretation`",
        "",
        "| # | Doc Category | Predicate (raw_verb) | Modality | Subject | Object | Evidence Span | Risk Flags | Human Classification |",
        "|---:|---|---|---|---|---|---|---|---|",
    ]
    for i, item in enumerate(sample, 1):
        pred_disp = f"`{item['predicate']}`" + (f" (`{item['raw_verb']}`)" if item.get("raw_verb") else "")
        span_clean = (item["evidence_text_span"] or "").replace("\n", " ").replace("|", "\\|")[:140]
        subj_clean = (item["subject"] or "").replace("|", "\\|")[:45]
        obj_clean = (str(item["object"]) or "").replace("\n", " ").replace("|", "\\|")[:70]
        flags_disp = ", ".join(item["risk_flags"]) if item["risk_flags"] else "—"
        md_lines.append(
            f"| {i} | {item['doc_category']} | {pred_disp} | {item['modality']} | {subj_clean} | {obj_clean} | {span_clean} | {flags_disp} | [ ] |"
        )
    sample_md_path.write_text("\n".join(md_lines), encoding="utf-8")

    print(f"NEWLY_APPROVED={len(newly_approved)} SAMPLE={len(sample)} DUPLICATES={duplicate_new_count}")
    print("RISK_FLAGS:", dict(risk_counts))
    print("REVIEW_BREAKDOWN:", dict(review_breakdown))


if __name__ == "__main__":
    asyncio.run(main())
