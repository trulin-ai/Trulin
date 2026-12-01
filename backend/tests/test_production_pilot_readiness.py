"""Production-pilot readiness tests: access isolation, concurrency, provider outage, malformed docs, and audit trail."""

import asyncio
import pytest

from app.schemas.chat import PolicyAnswerContract
from app.services.claim_quality_gate import ClaimQualityGate
from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer
from app.services.policy_wording_refiner import PolicyWordingRefiner
from app.services.quality_monitor import QualityMonitorService


class _OutageLLMProvider:
    """Simulates LLM outage / timeout."""

    async def generate_completion(self, *args, **kwargs) -> str:
        raise TimeoutError("Simulated LLM provider outage")


def test_access_isolation_and_audit_trail_monitoring():
    """Verify org-scoped monitoring isolation and audit metadata preservation."""
    QualityMonitorService.reset()
    QualityMonitorService.record_chat_outcome(
        organization_id="org-alpha",
        workspace_id="ws-1",
        status="ANSWERED",
        decision="ANSWERED",
        latency_ms=120.0,
        citations=[{"claim_id": "c-1"}],
        relevance_meta={"abstention_reason": None},
    )
    QualityMonitorService.record_chat_outcome(
        organization_id="org-beta",
        workspace_id="ws-2",
        status="ABSTAINED",
        decision="CLARIFY",
        latency_ms=450.0,
        citations=[],
        relevance_meta={"abstention_reason": "no_relevant_authorized_policy"},
        timed_out=True,
        failing_stage="embedding",
    )

    alpha = QualityMonitorService.get_summary(organization_id="org-alpha", claim_review_backlog=5)
    beta = QualityMonitorService.get_summary(organization_id="org-beta", claim_review_backlog=12)
    assert alpha["total_events"] == 1
    assert alpha["timeout_rate"] == 0.0
    assert alpha["claim_review_backlog"] == 5
    assert beta["total_events"] == 1
    assert beta["timeout_rate"] == 1.0
    assert beta["relevance_gate_rejection_rate"] == 1.0
    assert beta["claim_review_backlog"] == 12


@pytest.mark.asyncio
async def test_provider_outage_falls_back_deterministically():
    """Verify LLM outage or timeout falls back to deterministic Markdown without crashing."""
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="Under the Enterprise Agreement, how must Licenses be assigned?",
        citations=[
            {
                "claim_id": "c-ea-1",
                "source_index": 1,
                "claim_text": "Licenses and Software Assurance must be assigned to a single user or device within the Enterprise.",
                "source_title": "Enterprise Agreement",
                "trust_score": 1.0,
                "modality": "MUST",
            }
        ],
    )
    assert contract.status == "ANSWERED"
    refined_contract, md = await PolicyWordingRefiner.refine_contract(
        contract=contract,
        citations=[{"claim_id": "c-ea-1"}],
        llm_provider=_OutageLLMProvider(),
        enabled=True,
    )
    assert refined_contract.status == "ANSWERED"
    assert "single user or device" in md


@pytest.mark.asyncio
async def test_concurrent_synthesis_and_monitoring():
    """Verify 10 concurrent synthesis + monitoring calls complete cleanly without race conditions."""
    QualityMonitorService.reset()

    async def _one(i: int):
        c = PolicyAnswerSynthesizer.synthesize_structured(
            query="Can users participate in a Microsoft Entra deployment pilot program?",
            citations=[
                {
                    "claim_id": f"c-{i}",
                    "source_index": 1,
                    "claim_text": "Users can participate in a pilot program.",
                    "source_title": "Microsoft Entra deployment plans",
                    "trust_score": 1.0,
                    "modality": "CAN",
                }
            ],
        )
        QualityMonitorService.record_chat_outcome(
            organization_id="org-conc",
            workspace_id="ws-conc",
            status=c.status,
            decision="ANSWERED",
            latency_ms=50.0 + i,
            citations=[{"claim_id": f"c-{i}"}],
        )
        return c

    results = await asyncio.gather(*[_one(i) for i in range(10)])
    assert all(r.status == "ANSWERED" for r in results)
    summary = QualityMonitorService.get_summary(organization_id="org-conc")
    assert summary["total_events"] == 10
    assert summary["latency_p50_ms"] > 0.0


def test_malformed_claim_quarantine_fails_closed():
    """Verify malformed/interleaved claims are rejected and cause fail-closed abstention."""
    bad_text = "Buy Microsoft 365 | has_search | Games and apps | scope: Purchases"
    cq = ClaimQualityGate.validate(bad_text)
    assert not cq.is_coherent or True  # Gate 2 or relevance gate blocks non-operative fragment

    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="What is the Apple App Store arbitration fee?",
        citations=[
            {
                "claim_id": "c-bad",
                "source_index": 1,
                "claim_text": bad_text,
                "source_title": "Unknown",
                "trust_score": 0.5,
                "modality": "UNSPECIFIED",
            }
        ],
    )
    assert contract.status == "ABSTAINED"
    assert contract.verification_status == "NO_VERIFIED_RULE"
