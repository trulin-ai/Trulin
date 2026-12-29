"""Live Quality Monitoring Service for production pilot observability."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from typing import Any, Deque, Dict, List, Optional


@dataclass
class QualityEvent:
    timestamp: str
    organization_id: str
    workspace_id: str
    status: str
    decision: str
    latency_ms: float
    timed_out: bool = False
    retrieval_missed: bool = False
    relevance_gate_rejected: bool = False
    citation_count: int = 0
    citation_valid: bool = True
    condition_covered: Optional[bool] = None
    sample_accurate: Optional[bool] = None
    is_false_answer: bool = False
    is_false_abstention: bool = False
    is_provider_error: bool = False
    evidence_precision: Optional[float] = None
    failing_stage: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


VALID_FEEDBACK_TYPES = {
    "helpful",
    "incorrect",
    "incomplete",
    "wrong_source",
    "should_have_abstained",
    "should_have_answered",
}


class QualityMonitorService:
    """In-memory ring-buffer telemetry tracker for live pilot quality metrics."""

    _lock = Lock()
    _events: Deque[QualityEvent] = deque(maxlen=2000)
    _feedback: Deque[Dict[str, Any]] = deque(maxlen=2000)

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._events.clear()
            cls._feedback.clear()

    @classmethod
    def record_feedback(
        cls,
        *,
        feedback_type: str,
        organization_id: str,
        workspace_id: Optional[str] = None,
        message_id: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        ft = (feedback_type or "").strip().lower().replace(" ", "_")
        if ft not in VALID_FEEDBACK_TYPES:
            raise ValueError(f"Unsupported feedback_type: {feedback_type}")
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "feedback_type": ft,
            "organization_id": organization_id,
            "workspace_id": workspace_id,
            "message_id": message_id,
            "notes": notes,
        }
        with cls._lock:
            cls._feedback.append(entry)
        return entry

    @classmethod
    def record_event(cls, event: QualityEvent) -> None:
        with cls._lock:
            cls._events.append(event)

    @classmethod
    def record_chat_outcome(
        cls,
        *,
        organization_id: str,
        workspace_id: str,
        status: str,
        decision: str,
        latency_ms: float,
        citations: List[dict[str, Any]],
        relevance_meta: Optional[dict[str, Any]] = None,
        timed_out: bool = False,
        failing_stage: Optional[str] = None,
    ) -> None:
        rel = relevance_meta or {}
        abstention_reason = str(rel.get("abstention_reason") or "")
        retrieval_missed = bool(rel.get("retrieval_degraded")) or abstention_reason == "no_relevant_authorized_policy"
        relevance_gate_rejected = abstention_reason in {
            "no_relevant_authorized_policy",
            "approval_authority_not_established",
            "behavior_permission_not_established",
            "malformed_claim_evidence",
        }
        cls.record_event(
            QualityEvent(
                timestamp=datetime.now(timezone.utc).isoformat(),
                organization_id=organization_id,
                workspace_id=workspace_id,
                status=status,
                decision=decision,
                latency_ms=round(float(latency_ms), 2),
                timed_out=timed_out,
                retrieval_missed=retrieval_missed,
                relevance_gate_rejected=relevance_gate_rejected,
                citation_count=len(citations),
                citation_valid=all(bool(c.get("claim_id")) for c in citations),
                failing_stage=failing_stage,
            )
        )

    @classmethod
    def get_summary(
        cls,
        *,
        organization_id: Optional[str] = None,
        workspace_id: Optional[str] = None,
        claim_review_backlog: int = 0,
    ) -> Dict[str, Any]:
        with cls._lock:
            events = [
                e for e in cls._events
                if (not organization_id or e.organization_id == organization_id)
                and (workspace_id is None or e.workspace_id == workspace_id)
            ]
            fb_items = [
                fb for fb in cls._feedback
                if (not organization_id or fb.get("organization_id") == organization_id)
                and (workspace_id is None or fb.get("workspace_id") == workspace_id)
            ]
        feedback_counts = {k: 0 for k in sorted(VALID_FEEDBACK_TYPES)}
        for fb in fb_items:
            ft = fb.get("feedback_type")
            if ft in feedback_counts:
                feedback_counts[ft] += 1

        total = len(events)
        if total == 0:
            return {
                "total_events": 0,
                "answer_accuracy_sample": None,
                "false_answer_rate": 0.0,
                "false_abstention_rate": 0.0,
                "citation_accuracy": None,
                "evidence_precision": None,
                "condition_recall": None,
                "latency_p50_ms": 0.0,
                "latency_p95_ms": 0.0,
                "timeout_rate": 0.0,
                "provider_error_rate": 0.0,
                "retrieval_miss_rate": 0.0,
                "relevance_gate_rejection_rate": 0.0,
                "claim_review_backlog": claim_review_backlog,
                "feedback_counts": feedback_counts,
            }

        latencies = sorted(e.latency_ms for e in events)
        p50 = latencies[int(0.50 * (total - 1))]
        p95 = latencies[int(0.95 * (total - 1))]

        sampled = [e for e in events if e.sample_accurate is not None]
        prec_vals = [e.evidence_precision for e in events if e.evidence_precision is not None]
        cond_vals = [e.condition_covered for e in events if e.condition_covered is not None]
        cited_events = [e for e in events if e.citation_count > 0]

        return {
            "total_events": total,
            "answer_accuracy_sample": (
                round(sum(1 for e in sampled if e.sample_accurate) / len(sampled), 4)
                if sampled else None
            ),
            "false_answer_rate": round(sum(1 for e in events if e.is_false_answer) / total, 4),
            "false_abstention_rate": round(sum(1 for e in events if e.is_false_abstention) / total, 4),
            "citation_accuracy": (
                round(sum(1 for e in cited_events if e.citation_valid) / len(cited_events), 4)
                if cited_events else None
            ),
            "evidence_precision": (
                round(sum(prec_vals) / len(prec_vals), 4) if prec_vals else None
            ),
            "condition_recall": (
                round(sum(1 for v in cond_vals if v) / len(cond_vals), 4)
                if cond_vals else None
            ),
            "latency_p50_ms": round(p50, 2),
            "latency_p95_ms": round(p95, 2),
            "timeout_rate": round(sum(1 for e in events if e.timed_out) / total, 4),
            "provider_error_rate": round(sum(1 for e in events if e.is_provider_error) / total, 4),
            "retrieval_miss_rate": round(sum(1 for e in events if e.retrieval_missed) / total, 4),
            "relevance_gate_rejection_rate": round(
                sum(1 for e in events if e.relevance_gate_rejected) / total, 4
            ),
            "claim_review_backlog": claim_review_backlog,
            "feedback_counts": feedback_counts,
        }
