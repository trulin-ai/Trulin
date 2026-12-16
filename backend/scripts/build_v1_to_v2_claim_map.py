"""
Build a fail-closed v1-to-v2 claim UUID resolver for `microsoft_llm_v2_taxonomy`.

Reads all golden claim IDs from `evaluation/golden/llm_v1/*.jsonl` and
`evaluation/golden/llm_v1_heldout/*.jsonl` (never modifying them), loads v1
claim metadata from `evaluation/corpus/microsoft_llm_v1/claims_pinned.json` +
PostgreSQL (`claims` + `claim_evidence`), and matches against
`evaluation/corpus/microsoft_llm_v2_taxonomy/claims_pinned.json`.

Match statuses (fail-closed):
  - EXACT: Unique Tier-1 match in v2 with status APPROVED (`verified`)
  - EQUIVALENT: Unique Tier-2/3 match in v2 with status APPROVED (`verified`)
  - REVIEW: Unique match in v2 with status REVIEW (needs human review)
  - REJECTED: Unique match in v2 with status REJECTED
  - AMBIGUOUS: Multiple competing v2 candidates without clear winner
  - MISSING: No valid v2 candidate found

Usage:
  python backend/scripts/build_v1_to_v2_claim_map.py
"""

from __future__ import annotations

import asyncio
import glob
import json
import re
import sys
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.database import AsyncSessionLocal  # noqa: E402

V1_ORG_ID = uuid.UUID("e7a10000-0000-4000-8000-000000000010")
V1_PINNED_PATH = REPO_ROOT / "evaluation" / "corpus" / "microsoft_llm_v1" / "claims_pinned.json"
V2_PINNED_PATH = REPO_ROOT / "evaluation" / "corpus" / "microsoft_llm_v2_taxonomy" / "claims_pinned.json"
OUT_MAP_PATH = REPO_ROOT / "evaluation" / "corpus" / "microsoft_llm_v2_taxonomy" / "v1_to_v2_claim_map.json"
PRIORITY_REVIEW_PATH = REPO_ROOT / "evaluation" / "corpus" / "microsoft_llm_v2_taxonomy" / "priority_review_golden_blocking.json"

GOLDEN_GLOBS = [
    str(REPO_ROOT / "evaluation" / "golden" / "llm_v1" / "*.jsonl"),
    str(REPO_ROOT / "evaluation" / "golden" / "llm_v1_heldout" / "*.jsonl"),
]

STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "for", "on", "with", "by",
    "is", "are", "be", "as", "at", "that", "this", "from", "its", "their",
}


def norm_ws(s: Optional[str]) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def norm_alnum(s: Optional[str]) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (s or "").lower())).strip()


def tokens(s: Optional[str]) -> Set[str]:
    return {t for t in norm_alnum(s).split() if t and t not in STOPWORDS}


def jaccard(a: Set[str], b: Set[str]) -> float:
    if not a and not b:
        return 0.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def load_golden_claim_refs() -> Tuple[Dict[str, Set[str]], Dict[str, List[str]]]:
    """Return (cid -> set(case_ids), cid -> list(suite_names))."""
    cid_cases: Dict[str, Set[str]] = {}
    cid_suites: Dict[str, Set[str]] = {}
    for pattern in GOLDEN_GLOBS:
        suite = "heldout" if "heldout" in pattern else "dev"
        for fpath in sorted(glob.glob(pattern)):
            with open(fpath, "r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    case = json.loads(line)
                    case_id = case.get("case_id", "")
                    for field in ("expected_claim_ids", "must_cite_claim_ids", "must_not_cite_claim_ids", "supporting_claim_ids"):
                        for cid in case.get(field) or []:
                            cid_cases.setdefault(cid, set()).add(case_id)
                            cid_suites.setdefault(cid, set()).add(suite)
    return cid_cases, {k: sorted(v) for k, v in cid_suites.items()}


async def fetch_v1_db_metadata(v1_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    if not v1_ids:
        return {}
    async with AsyncSessionLocal() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT c.id::text, c.claim_text, c.subject, c.predicate, c.object, c.claim_type, "
                    "       ce.text_span "
                    "FROM claims c "
                    "LEFT JOIN claim_evidence ce ON ce.claim_id = c.id "
                    "WHERE c.organization_id = :oid AND c.id::text = ANY(:ids)"
                ),
                {"oid": V1_ORG_ID, "ids": v1_ids},
            )
        ).fetchall()
    out: Dict[str, Dict[str, Any]] = {}
    for cid, ctext, subj, pred, obj, ctype, tspan in rows:
        out[cid] = {
            "claim_text": ctext,
            "subject": subj,
            "predicate": pred,
            "object": obj,
            "claim_type": ctype,
            "evidence_text_span": tspan or ctext,
        }
    return out


def score_candidate(v1: Dict[str, Any], v2: Dict[str, Any]) -> Tuple[int, float, str]:
    """
    Return (tier, score, reason).
    Tier 3 = Exact match
    Tier 2 = Same evidence span / high SPO+text equivalence
    Tier 1 = Strong text similarity
    Tier 0 = No match
    """
    v1_text = norm_ws(v1.get("claim_text"))
    v2_text = norm_ws(v2.get("claim_text"))
    v1_span = norm_alnum(v1.get("evidence_text_span") or v1.get("claim_text"))
    v2_span = norm_alnum(v2.get("evidence_text_span") or v2.get("claim_text"))

    v1_subj = norm_ws(v1.get("subject"))
    v2_subj = norm_ws(v2.get("subject"))
    v1_pred = norm_ws(v1.get("predicate"))
    v2_pred = norm_ws(v2.get("predicate"))
    v1_obj = norm_ws(v1.get("object"))
    v2_obj = norm_ws(v2.get("object"))

    if v1_text and v1_text == v2_text:
        return (3, 1.0, "exact_claim_text")

    if (
        v1_span
        and v1_span == v2_span
        and v1_subj == v2_subj
        and v1_pred == v2_pred
        and v1_obj == v2_obj
    ):
        return (3, 0.99, "exact_span_and_spo")

    text_sim = jaccard(tokens(v1.get("claim_text")), tokens(v2.get("claim_text")))
    spo_v1 = tokens(f"{v1.get('subject') or ''} {v1.get('object') or ''}")
    spo_v2 = tokens(f"{v2.get('subject') or ''} {v2.get('object') or ''}")
    spo_sim = jaccard(spo_v1, spo_v2)

    if v1_span and v2_span and (v1_span == v2_span or (len(v1_span) >= 40 and (v1_span in v2_span or v2_span in v1_span))):
        combined = 0.65 * text_sim + 0.35 * spo_sim
        if combined >= 0.55:
            return (2, round(0.80 + 0.19 * combined, 4), "same_evidence_span_and_spo")

    if text_sim >= 0.72 and spo_sim >= 0.50:
        return (1, round(0.70 * text_sim + 0.30 * spo_sim, 4), "high_text_and_spo_similarity")

    return (0, 0.0, "no_match")


async def build_map() -> int:
    cid_cases, cid_suites = load_golden_claim_refs()
    v1_ids = sorted(cid_cases.keys())

    v1_pinned_list = json.loads(V1_PINNED_PATH.read_text(encoding="utf-8"))
    v1_pinned = {c["claim_id"]: c for c in v1_pinned_list}
    v1_db = await fetch_v1_db_metadata(v1_ids)

    v2_pinned_list = json.loads(V2_PINNED_PATH.read_text(encoding="utf-8"))
    v2_by_doc: Dict[str, List[Dict[str, Any]]] = {}
    for c in v2_pinned_list:
        v2_by_doc.setdefault(c.get("document_id", ""), []).append(c)

    mappings: Dict[str, Dict[str, Any]] = {}
    status_counts: Counter[str] = Counter()
    priority_review_items: List[Dict[str, Any]] = []

    for cid in v1_ids:
        base = dict(v1_pinned.get(cid, {}))
        dbm = v1_db.get(cid, {})
        v1_meta = {**base, **dbm}
        doc_id = v1_meta.get("document_id", "")
        pool = v2_by_doc.get(doc_id, [])

        scored: List[Tuple[int, float, str, Dict[str, Any]]] = []
        for cand in pool:
            tier, score, reason = score_candidate(v1_meta, cand)
            if tier > 0:
                scored.append((tier, score, reason, cand))

        scored.sort(key=lambda x: (x[0], x[1], 1 if x[3].get("status") == "APPROVED" else 0), reverse=True)

        if not scored:
            match_status = "MISSING"
            entry = {
                "v1_claim_id": cid,
                "v2_claim_id": None,
                "match_status": match_status,
                "match_reason": "no_v2_candidate_in_document",
                "confidence": 0.0,
                "document_id": doc_id,
                "document_title": v1_meta.get("document_title"),
                "v1_claim_text": v1_meta.get("claim_text"),
                "v2_claim_text": None,
                "v2_status": None,
                "suites": cid_suites.get(cid, []),
                "golden_case_ids": sorted(cid_cases.get(cid, set())),
            }
            mappings[cid] = entry
            status_counts[match_status] += 1
            continue

        non_rejected = [s for s in scored if str(s[3].get("status") or "").upper() != "REJECTED"]
        active_scored = non_rejected if non_rejected else scored
        top_tier, top_score, top_reason, top_cand = active_scored[0]
        if str(top_cand.get("status") or "").upper() == "REJECTED":
            repaired_cands = [
                c for c in pool
                if c.get("repaired_from_claim_id") == top_cand["claim_id"]
                and str(c.get("status") or "").upper() == "APPROVED"
            ]
            if len(repaired_cands) == 1:
                top_cand = repaired_cands[0]
                top_tier = 2
                top_score = 0.95
                top_reason = "repaired_from_quarantined_v2_claim"
                active_scored = [(top_tier, top_score, top_reason, top_cand)]
        is_ambiguous = False
        if len(active_scored) > 1:
            sec_tier, sec_score, _, sec_cand = active_scored[1]
            # Fail closed if two distinct claims tie or are very close at the same tier
            if (
                sec_cand["claim_id"] != top_cand["claim_id"]
                and sec_tier == top_tier
                and (top_score - sec_score) < 0.08
                and norm_ws(sec_cand.get("claim_text")) != norm_ws(top_cand.get("claim_text"))
            ):
                is_ambiguous = True

        if is_ambiguous:
            match_status = "AMBIGUOUS"
            entry = {
                "v1_claim_id": cid,
                "v2_claim_id": None,
                "match_status": match_status,
                "match_reason": f"ambiguous_candidates_top2_tier_{top_tier}",
                "confidence": top_score,
                "document_id": doc_id,
                "document_title": v1_meta.get("document_title"),
                "v1_claim_text": v1_meta.get("claim_text"),
                "v2_claim_text": None,
                "v2_status": None,
                "candidates": [
                    {
                        "v2_claim_id": c["claim_id"],
                        "score": s,
                        "status": c.get("status"),
                        "claim_text": c.get("claim_text"),
                    }
                    for _, s, _, c in scored[:3]
                ],
                "suites": cid_suites.get(cid, []),
                "golden_case_ids": sorted(cid_cases.get(cid, set())),
            }
            mappings[cid] = entry
            status_counts[match_status] += 1
            continue

        v2_status = str(top_cand.get("status") or "").upper()
        if v2_status == "APPROVED":
            match_status = "EXACT" if top_tier == 3 else "EQUIVALENT"
        elif v2_status == "REVIEW":
            match_status = "REVIEW"
        elif v2_status == "REJECTED":
            match_status = "REJECTED"
        else:
            match_status = "MISSING"

        entry = {
            "v1_claim_id": cid,
            "v2_claim_id": top_cand["claim_id"],
            "match_status": match_status,
            "match_reason": top_reason,
            "confidence": top_score,
            "document_id": doc_id,
            "document_title": v1_meta.get("document_title"),
            "v1_claim_text": v1_meta.get("claim_text"),
            "v2_claim_text": top_cand.get("claim_text"),
            "v2_status": v2_status,
            "v2_review_reason": top_cand.get("review_reason"),
            "suites": cid_suites.get(cid, []),
            "golden_case_ids": sorted(cid_cases.get(cid, set())),
        }
        mappings[cid] = entry
        status_counts[match_status] += 1

        if match_status == "REVIEW":
            priority_review_items.append({
                "v2_claim_id": top_cand["claim_id"],
                "v1_claim_id": cid,
                "document_id": doc_id,
                "document_title": top_cand.get("document_title"),
                "claim_text": top_cand.get("claim_text"),
                "subject": top_cand.get("subject"),
                "predicate": top_cand.get("predicate"),
                "object": top_cand.get("object"),
                "modality": top_cand.get("modality"),
                "evidence_text_span": top_cand.get("evidence_text_span"),
                "review_reason": top_cand.get("review_reason"),
                "is_ambiguous": top_cand.get("is_ambiguous"),
                "suites": cid_suites.get(cid, []),
                "golden_case_ids": sorted(cid_cases.get(cid, set())),
                "match_reason": top_reason,
                "confidence": top_score,
            })

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_golden_v1_claims": len(v1_ids),
        "status_counts": dict(status_counts),
        "mappings": mappings,
    }
    OUT_MAP_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    PRIORITY_REVIEW_PATH.write_text(
        json.dumps(
            {
                "generated_at": payload["generated_at"],
                "total_priority_review": len(priority_review_items),
                "claims": priority_review_items,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    print(f"Built v1-to-v2 claim map: total={len(v1_ids)}, counts={dict(status_counts)}")
    print(f"Saved map -> {OUT_MAP_PATH}")
    print(f"Saved Priority-1 review queue ({len(priority_review_items)} claims) -> {PRIORITY_REVIEW_PATH}")
    return 0


def main() -> None:
    sys.exit(asyncio.run(build_map()))


if __name__ == "__main__":
    main()
