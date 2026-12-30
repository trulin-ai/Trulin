"""PQ3 Reusable Evaluation Harness.

Strictly separates evidence into three non-overlapping categories:
- Category A: Deterministic application and security verification (real production logic + PG auth).
- Category B: Simulated model-response verification (controlled candidate outputs testing verifier/refiner/failures).
- Category C: Genuine model-quality evaluation (NOT RUN — PROVIDER QUALIFICATION PENDING under ₹0 budget).

Every metric reports its exact numerator, denominator, and formula. Categories are NEVER combined
into a single misleading AI accuracy percentage.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class MetricValue:
    name: str
    numerator: int
    denominator: int
    value: float | None
    formula: str
    category: str  # "A_deterministic" | "B_simulated" | "C_genuine_model"
    note: str = ""


@dataclass
class PQ3EvaluationReport:
    schema_version: str = "pq3-eval-v1"
    category_a_deterministic: list[MetricValue] = field(default_factory=list)
    category_b_simulated: list[MetricValue] = field(default_factory=list)
    category_c_genuine_model: dict[str, Any] = field(
        default_factory=lambda: {
            "status": "NOT RUN — PROVIDER QUALIFICATION PENDING",
            "reason": "Authorized PQ3 budget is ₹0; no external paid LLM inference or large local model download was performed.",
            "metrics": None,
        }
    )
    case_results: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "category_a_deterministic": [asdict(m) for m in self.category_a_deterministic],
            "category_b_simulated": [asdict(m) for m in self.category_b_simulated],
            "category_c_genuine_model": self.category_c_genuine_model,
            "case_results": self.case_results,
        }


def compute_ratio(name: str, numerator: int, denominator: int, formula: str, category: str, note: str = "") -> MetricValue:
    val = round(numerator / denominator, 4) if denominator > 0 else None
    return MetricValue(
        name=name,
        numerator=numerator,
        denominator=denominator,
        value=val,
        formula=formula,
        category=category,
        note=note,
    )


def compute_retrieval_metrics(retrieved_ids_per_query: list[list[str]], expected_ids_per_query: list[set[str]], k: int = 5) -> dict[str, MetricValue]:
    """Compute Recall@K, Precision@K, and MRR over labeled queries."""
    total_q = len(expected_ids_per_query)
    recall_hits = 0
    total_expected = 0
    prec_hits = 0
    total_retrieved_k = 0
    rr_sum = 0.0

    for retrieved, expected in zip(retrieved_ids_per_query, expected_ids_per_query):
        top_k = retrieved[:k]
        total_expected += len(expected)
        total_retrieved_k += len(top_k)
        hits = [rid for rid in top_k if rid in expected]
        recall_hits += len(set(hits))
        prec_hits += len(hits)
        for rank, rid in enumerate(top_k, start=1):
            if rid in expected:
                rr_sum += 1.0 / rank
                break

    return {
        f"recall_at_{k}": compute_ratio(
            f"retrieval_recall_at_{k}",
            recall_hits,
            total_expected,
            f"relevant_in_top_{k} / total_relevant",
            "A_deterministic",
        ),
        f"precision_at_{k}": compute_ratio(
            f"retrieval_precision_at_{k}",
            prec_hits,
            total_retrieved_k,
            f"relevant_in_top_{k} / total_retrieved_in_top_{k}",
            "A_deterministic",
        ),
        "mrr": MetricValue(
            name="retrieval_mrr",
            numerator=int(round(rr_sum * 1000)),
            denominator=total_q * 1000 if total_q else 0,
            value=round(rr_sum / total_q, 4) if total_q else None,
            formula="mean(1 / first_relevant_rank)",
            category="A_deterministic",
            note="numerator/denominator scaled by 1000 for exact rational display",
        ),
    }
