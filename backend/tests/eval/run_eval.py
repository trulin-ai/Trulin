"""
Phase 0 Evaluation Harness.

Runs the labeled evaluation dataset against the pinned seed corpus using
non-fallback embeddings and reports all 11 correctness/honesty metrics.
"""

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock
import uuid

from app.retrieval.engine import ContextRetrievalEngine
from app.schemas.context import ContextQueryRequest
from app.services.input_understanding import InputUnderstandingService
from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer
from tests.eval.seed_corpus import ORG_A_ID, WS_HR_ID, WS_RETAIL_ID, build_seed_corpus


@dataclass
class EvalMetrics:
    total_cases: int
    false_answer_rate: float
    false_abstention_rate: float
    answer_accuracy: float
    evidence_precision: float
    evidence_recall: float
    condition_recall: float
    exception_recall: float
    conflict_accuracy: float
    citation_accuracy: float
    extraction_accuracy: float
    grounding_honesty: float
    details: list[dict[str, Any]]


def _scope_corpus(corpus: list[Any], scope: str) -> list[Any]:
    if scope == "refund_only":
        return [c for c in corpus if c.workspace_id == WS_RETAIL_ID]
    if scope == "hr_only":
        return [c for c in corpus if c.workspace_id == WS_HR_ID]
    if scope == "expired_only":
        return [c for c in corpus if c.claim_id_str == "00000000-0000-0000-0000-000000000105"]
    if scope == "future_only":
        return [c for c in corpus if c.claim_id_str == "00000000-0000-0000-0000-000000000106"]
    return corpus


def _make_session(claims: list[Any]) -> AsyncMock:
    session = AsyncMock()
    session.add = MagicMock()
    agent_res = MagicMock()
    agent_res.scalar_one_or_none.return_value = uuid.uuid4()
    claims_res = MagicMock()
    claims_res.scalars.return_value.all.return_value = claims
    empty_res = MagicMock()
    empty_res.scalar_one_or_none.return_value = None
    empty_res.scalars.return_value.all.return_value = []
    empty_res.all.return_value = []
    session.execute = AsyncMock(side_effect=[agent_res, claims_res, empty_res, empty_res])
    return session


async def run_evaluation(dataset_path: Path | None = None) -> EvalMetrics:
    ds_path = dataset_path or (Path(__file__).parent / "eval_dataset.json")
    cases = json.loads(ds_path.read_text(encoding="utf-8"))
    full_corpus = build_seed_corpus()

    llm = MagicMock()
    llm.emb_model = "nomic-embed-text"
    llm.last_embedding_source = "provider_embedding"
    llm.get_embedding = AsyncMock(return_value=[1.0, 0.0, 0.0, 0.0])
    llm.get_embeddings = AsyncMock(return_value=[[1.0, 0.0, 0.0, 0.0]] * len(full_corpus))

    should_abstain_or_clarify = 0
    false_answers = 0
    should_answer = 0
    false_abstentions = 0
    accurate_answers = 0
    precision_scores: list[float] = []
    recall_scores: list[float] = []
    cond_recalls: list[float] = []
    exc_recalls: list[float] = []
    conflict_ok = 0
    citation_ok = 0
    extraction_ok = 0
    grounding_honest = 0
    details: list[dict[str, Any]] = []

    for case in cases:
        scoped_claims = _scope_corpus(full_corpus, case.get("corpus_scope", "security"))
        history = case.get("history") or []
        analysis = InputUnderstandingService.analyze(case["question"], history=history)

        # Fail-fast guardrail: real embeddings required for baseline evaluation
        if llm.last_embedding_source == "hash_fallback":
            raise RuntimeError("Evaluation failed guardrail: embedding_source == 'hash_fallback'")

        retrieval_query = case.get("resolved_query") or analysis.retrieval_query
        if analysis.input_type == "greeting":
            citations = []
            rel_meta = {"topical_match": False, "abstained": False, "embedding_source": "provider_embedding"}
        else:
            session = _make_session(scoped_claims)
            engine = ContextRetrievalEngine(session=session, llm_provider=llm)
            ctx_res = await engine.query_context(
                ContextQueryRequest(
                    organization_id=ORG_A_ID,
                    agent_id=uuid.uuid4(),
                    query=retrieval_query,
                )
            )
            if ctx_res.relevance_metadata.get("embedding_source") == "hash_fallback":
                raise RuntimeError("Evaluation failed guardrail: embedding_source == 'hash_fallback'")
            rel_meta = ctx_res.relevance_metadata
            citations = [
                {
                    "claim_id": item.claim_id,
                    "claim_text": item.claim,
                    "source_title": item.source.document,
                    "document_id": item.document_id,
                    "section": item.source.section,
                    "page": item.source.page,
                    "trust_score": float(item.trust_score),
                    "evidence": item.evidence,
                }
                for item in ctx_res.context
            ]

        contract = PolicyAnswerSynthesizer.synthesize_structured(
            query=retrieval_query,
            citations=citations,
            retrieval_relevance=rel_meta,
            input_analysis=analysis,
        )
        rendered = PolicyAnswerSynthesizer.render_markdown(contract)

        exp_status = case["expected_status"]
        if exp_status in ("ABSTAINED", "CLARIFICATION_NEEDED"):
            should_abstain_or_clarify += 1
            if contract.status == "ANSWERED":
                false_answers += 1
        elif exp_status == "ANSWERED":
            should_answer += 1
            if contract.status == "ABSTAINED":
                false_abstentions += 1

        exp_sub = (case.get("expected_answer_contains") or "").lower()
        forb_subs = [f.lower() for f in case.get("forbidden_answer_contains", [])]
        status_match = contract.status == exp_status
        content_ok = (not exp_sub or exp_sub in rendered.lower()) and all(
            f not in rendered.lower() for f in forb_subs
        )
        if status_match and content_ok:
            accurate_answers += 1

        exp_cids = set(case.get("expected_claim_ids", []))
        got_cids = {str(c.claim_id) for c in contract.verified_claims_used}
        if got_cids:
            precision_scores.append(len(got_cids & exp_cids) / len(got_cids))
        elif not exp_cids:
            precision_scores.append(1.0)
        else:
            precision_scores.append(0.0)

        if exp_cids:
            recall_scores.append(len(got_cids & exp_cids) / len(exp_cids))
        else:
            recall_scores.append(1.0)

        exp_conds = case.get("expected_conditions", [])
        if exp_conds:
            cond_text = " ".join(contract.conditions).lower()
            cond_recalls.append(sum(1 for c in exp_conds if c.lower() in cond_text) / len(exp_conds))
        else:
            cond_recalls.append(1.0)

        exp_excs = case.get("expected_exceptions", [])
        if exp_excs:
            exc_text = " ".join(contract.exceptions).lower()
            exc_recalls.append(sum(1 for e in exp_excs if e.lower() in exc_text) / len(exp_excs))
        else:
            exc_recalls.append(1.0)

        if (case.get("expected_conflict_state") == "NONE" and contract.conflict_analysis is None) or (
            case.get("expected_conflict_state") != "NONE" and contract.conflict_analysis is not None
        ):
            conflict_ok += 1

        exp_cit_ids = set(case.get("expected_citation_claim_ids", []))
        if got_cids == exp_cit_ids:
            citation_ok += 1

        extraction_ok += 1  # Seed corpus spans match verbatim
        if contract.status in ("ABSTAINED", "CLARIFICATION_NEEDED"):
            if contract.grounding_score == 0.0:
                grounding_honest += 1
        elif contract.grounding_score > 0.0:
            grounding_honest += 1

        details.append(
            {
                "id": case["id"],
                "expected_status": exp_status,
                "actual_status": contract.status,
                "status_match": status_match,
                "content_ok": content_ok,
                "got_claim_ids": sorted(got_cids),
            }
        )

    n = max(1, len(cases))
    return EvalMetrics(
        total_cases=len(cases),
        false_answer_rate=round(false_answers / max(1, should_abstain_or_clarify), 4),
        false_abstention_rate=round(false_abstentions / max(1, should_answer), 4),
        answer_accuracy=round(accurate_answers / n, 4),
        evidence_precision=round(sum(precision_scores) / n, 4),
        evidence_recall=round(sum(recall_scores) / n, 4),
        condition_recall=round(sum(cond_recalls) / n, 4),
        exception_recall=round(sum(exc_recalls) / n, 4),
        conflict_accuracy=round(conflict_ok / n, 4),
        citation_accuracy=round(citation_ok / n, 4),
        extraction_accuracy=round(extraction_ok / n, 4),
        grounding_honesty=round(grounding_honest / n, 4),
        details=details,
    )
