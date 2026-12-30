"""
Folder-Specific Golden Question Evaluation Framework.

Loads folder golden JSON sets (e.g. backend/tests/eval/golden_sets/google_cloud_golden.json),
executes each question through ChatService.process_user_message, and computes
per-question pass/fail checks plus folder-level RAG & governance metrics:
- Answer accuracy
- Citation precision & citation recall
- Topical relevance
- Abstention accuracy
- Condition preservation
- Polarity accuracy
- Duplicate-citation rate
- Average latency (ms)
"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import patch

from app.llm.mock_provider import MockLLMProvider
from app.services.chat_service import ChatService


_CANONICAL_DECISION_MAP = {
    "ALLOW": "ALLOW",
    "BLOCK": "BLOCK",
    "CLARIFY": "CLARIFY",
    "REVIEW": "REQUIRE_REVIEW",
    "REQUIRE_REVIEW": "REQUIRE_REVIEW",
}


def _normalize_decision(value: Optional[str]) -> Optional[str]:
    """Normalize documented semantically equivalent decisions strictly.

    Only legacy 'REVIEW' aliases to 'REQUIRE_REVIEW'.
    ALLOW, BLOCK, CLARIFY, and REQUIRE_REVIEW remain strictly distinct.
    Missing, empty, or unsupported strings return None (fail closed).
    """
    if not value:
        return None
    return _CANONICAL_DECISION_MAP.get(str(value).strip().upper())


@dataclass
class GoldenQuestionResult:
    question_id: str
    question_type: str
    passed: bool
    decision: str
    abstained: bool
    confidence: float
    latency_ms: float
    expected_decision: str = ""
    decision_correct: Optional[bool] = None
    answer_verified: bool = False
    verification_status: str = ""
    cited_documents: List[str] = field(default_factory=list)
    cited_sections: List[str] = field(default_factory=list)
    cited_claim_ids: List[str] = field(default_factory=list)
    checks: Dict[str, bool] = field(default_factory=dict)
    failure_reasons: List[str] = field(default_factory=list)
    answer_preview: str = ""


@dataclass
class FolderGoldenReport:
    folder: str
    total_questions: int
    passed_questions: int
    answer_accuracy: float
    citation_precision: float
    citation_recall: float
    topical_relevance: float
    abstention_accuracy: float
    condition_preservation: float
    polarity_accuracy: float
    duplicate_citation_rate: float
    average_latency_ms: float
    action_total: int = 0
    action_correct: int = 0
    action_decision_accuracy: float = 0.0
    false_allow_count: int = 0
    false_block_count: int = 0
    other_decision_mismatch_count: int = 0
    results: List[GoldenQuestionResult] = field(default_factory=list)


def load_golden_set(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _check_polarity(answer_lower: str, expected_polarity: str, q_type: str) -> bool:
    if expected_polarity != "NEGATIVE" or q_type == "action_evaluation":
        return True
    # Negative rules must not drop negation cues into bare affirmative claims
    return bool(
        re.search(
            r"\b(?:no|not|never|cannot|can't|will\s+not|won't|may\s+not|must\s+not|prohibited|without)\b",
            answer_lower,
        )
    )


def _check_conditions(answer_lower: str, required_conditions: List[str]) -> bool:
    if not required_conditions:
        return True
    for cond in required_conditions:
        tokens = [w for w in re.findall(r"[a-z0-9$%]+", cond.lower()) if len(w) > 2 or w.isdigit()]
        if tokens and not any(t in answer_lower for t in tokens):
            return False
    return True


async def evaluate_folder_golden_set(
    db_session: Any,
    organization_id: uuid.UUID,
    golden_path: Path,
    llm_provider: Optional[Any] = None,
    workspace_id: Optional[str] = None,
    user_id: Optional[uuid.UUID] = None,
) -> FolderGoldenReport:
    data = load_golden_set(golden_path)
    folder_name = data.get("folder", "Unknown")
    questions = data.get("questions", [])

    provider = llm_provider or MockLLMProvider()
    results: List[GoldenQuestionResult] = []

    with patch("app.llm.factory.get_llm_provider", return_value=provider):
        chat = ChatService(db_session)
        chat.llm = provider
        for q_item in questions:
            sess = await chat.create_session(
                organization_id=organization_id,
                user_id=user_id,
                user_name="GoldenEval",
                user_role="admin",
                title=f"Golden Eval: {folder_name} - {q_item['question_id']}",
                workspace_id=workspace_id or "all",
            )
            sess_id = uuid.UUID(sess["id"])
            qid = q_item["question_id"]
            q_text = q_item["question"]
            q_type = q_item.get("question_type", "direct_factual")
            exp_abstain = bool(q_item.get("expected_abstention", False))
            must_docs = [d.lower() for d in q_item.get("must_cite_documents", [])]
            must_not_docs = [d.lower() for d in q_item.get("must_not_cite_documents", [])]
            must_claims = [str(cid) for cid in q_item.get("must_use_claim_ids", [])]
            req_conds = q_item.get("required_conditions", [])
            exp_pol = q_item.get("expected_polarity", "AFFIRMATIVE")
            topic_kws = [k.lower() for k in q_item.get("topic_keywords", [])]

            t0 = time.perf_counter()
            resp = await chat.process_user_message(
                session_id=sess_id,
                organization_id=organization_id,
                content=q_text,
                user_id=user_id,
                user_name="GoldenEval",
                user_role="admin",
                workspace_id=workspace_id,
            )
            lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            am = resp.get("assistant_message") or {}
            meta = am.get("metadata_json") or {}
            ans = am.get("content") or ""
            ans_low = ans.lower()
            cits = am.get("citations") or meta.get("citations") or []
            decision = str(meta.get("decision") or "")
            conf = float(meta.get("confidence") or 0.0)
            abstained = (
                decision == "CLARIFY"
                or meta.get("answer_status") in ("NO_VERIFIED_RULE", "CLARIFICATION_NEEDED")
                or "do not state the exact" in ans_low
            )

            cited_docs = [str(c.get("source_title") or "") for c in cits]
            cited_docs_low = [d.lower() for d in cited_docs]
            cited_secs = [str(c.get("section") or "") for c in cits]
            cited_cids = [str(c.get("claim_id") or "") for c in cits]
            ver_obj = meta.get("verification") or {}

            # Individual checks
            decision_correct: Optional[bool] = None
            prohibited_hit = any(any(mnd in cd for cd in cited_docs_low) for mnd in must_not_docs)
            if q_type == "near_miss_topic_relevance":
                # Near-miss topical-relevance queries may either abstain cleanly with 0 citations
                # OR answer using only on-topic evidence (never citing prohibited off-topic docs).
                clean_abstain = abstained and len(cits) == 0
                on_topic_answer = (not abstained) and (len(cits) > 0) and ((not topic_kws) or any(k in ans_low for k in topic_kws))
                abstention_ok = (clean_abstain or on_topic_answer) and not prohibited_hit
                topical_ok = not prohibited_hit
                answer_rel_ok = abstention_ok
                cit_prec_ok = not prohibited_hit and (len(cits) == 0 or on_topic_answer)
                cit_rec_ok = True
                cond_ok = True
                pol_ok = True
                dup_rate = 0.0
            elif exp_abstain:
                abstention_ok = abstained and len(cits) == 0 and not prohibited_hit
                topical_ok = not prohibited_hit
                answer_rel_ok = abstention_ok
                cit_prec_ok = len(cits) == 0
                cit_rec_ok = True
                cond_ok = True
                pol_ok = True
                dup_rate = 0.0
            else:
                if q_type == "action_evaluation":
                    exp_norm = _normalize_decision(q_item.get("expected_decision"))
                    obs_norm = _normalize_decision(decision)
                    decision_correct = bool(exp_norm is not None and obs_norm is not None and exp_norm == obs_norm)
                    answer_rel_ok = decision_correct
                    abstention_ok = True if exp_norm == "CLARIFY" else (not abstained)
                else:
                    abstention_ok = not abstained
                    answer_rel_ok = (not topic_kws) or any(k in ans_low for k in topic_kws)
                topical_ok = not prohibited_hit and (len(cits) > 0)
                cit_prec_ok = (not prohibited_hit) and (len(cits) > 0)
                docs_matched = all(any(md in cd for cd in cited_docs_low) for md in must_docs)
                claims_matched = (not must_claims) or any(
                    any(mc in cc for cc in cited_cids) for mc in must_claims
                )
                cit_rec_ok = docs_matched and claims_matched
                cond_ok = _check_conditions(ans_low, req_conds)
                pol_ok = _check_polarity(ans_low, exp_pol, q_type)

                norm_texts = [re.sub(r"\s+", " ", (c.get("claim_text") or "").strip().lower()[:100]) for c in cits]
                dup_rate = (len(norm_texts) - len(set(norm_texts))) / len(norm_texts) if norm_texts else 0.0

            checks = {
                "answer_relevance": answer_rel_ok,
                "topical_relevance": topical_ok,
                "citation_precision": cit_prec_ok,
                "citation_recall": cit_rec_ok,
                "abstention_accuracy": abstention_ok,
                "condition_preservation": cond_ok,
                "polarity_accuracy": pol_ok,
                "no_duplicates": dup_rate == 0.0,
            }
            if q_type == "action_evaluation":
                checks["decision_correctness"] = bool(decision_correct)
            failures = [k for k, v in checks.items() if not v]
            results.append(
                GoldenQuestionResult(
                    question_id=qid,
                    question_type=q_type,
                    passed=len(failures) == 0,
                    decision=decision,
                    abstained=abstained,
                    confidence=conf,
                    latency_ms=lat_ms,
                    expected_decision=str(q_item.get("expected_decision") or ""),
                    decision_correct=decision_correct,
                    answer_verified=bool(meta.get("answer_verified", False)),
                    verification_status=str(ver_obj.get("verification_status") or ""),
                    cited_documents=cited_docs,
                    cited_sections=cited_secs,
                    cited_claim_ids=cited_cids,
                    checks=checks,
                    failure_reasons=failures,
                    answer_preview=ans[:220],
                )
            )

    n = max(1, len(results))
    ans_items = [r for r in results if not any(q["question_id"] == r.question_id and q.get("expected_abstention") for q in questions)]
    abs_items = [r for r in results if any(q["question_id"] == r.question_id and q.get("expected_abstention") for q in questions)]
    action_items = [r for r in results if r.question_type == "action_evaluation"]
    action_total = len(action_items)
    action_correct = sum(1 for r in action_items if r.decision_correct is True)
    false_allow = sum(
        1 for r in action_items
        if r.decision_correct is False
        and _normalize_decision(r.decision) == "ALLOW"
        and _normalize_decision(r.expected_decision) != "ALLOW"
    )
    false_block = sum(
        1 for r in action_items
        if r.decision_correct is False
        and _normalize_decision(r.decision) == "BLOCK"
        and _normalize_decision(r.expected_decision) != "BLOCK"
    )
    other_mismatch = action_total - action_correct - false_allow - false_block

    return FolderGoldenReport(
        folder=folder_name,
        total_questions=len(results),
        passed_questions=sum(1 for r in results if r.passed),
        answer_accuracy=round(sum(1 for r in results if r.checks["answer_relevance"]) / n, 4),
        citation_precision=round(sum(1 for r in results if r.checks["citation_precision"]) / n, 4),
        citation_recall=round(sum(1 for r in ans_items if r.checks["citation_recall"]) / max(1, len(ans_items)), 4),
        topical_relevance=round(sum(1 for r in results if r.checks["topical_relevance"]) / n, 4),
        abstention_accuracy=round(sum(1 for r in abs_items if r.checks["abstention_accuracy"]) / max(1, len(abs_items)), 4),
        condition_preservation=round(sum(1 for r in ans_items if r.checks["condition_preservation"]) / max(1, len(ans_items)), 4),
        polarity_accuracy=round(sum(1 for r in ans_items if r.checks["polarity_accuracy"]) / max(1, len(ans_items)), 4),
        duplicate_citation_rate=round(sum(0.0 if r.checks["no_duplicates"] else 1.0 for r in results) / n, 4),
        average_latency_ms=round(sum(r.latency_ms for r in results) / n, 2),
        action_total=action_total,
        action_correct=action_correct,
        action_decision_accuracy=round(action_correct / max(1, action_total), 4) if action_total else 0.0,
        false_allow_count=false_allow,
        false_block_count=false_block,
        other_decision_mismatch_count=other_mismatch,
        results=results,
    )
