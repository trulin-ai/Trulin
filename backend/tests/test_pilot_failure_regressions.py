"""Regression tests for synthesis fact preservation, selection, status contract, and refiner timeout fallback."""

import asyncio
import pytest

from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer
from app.services.policy_wording_refiner import PolicyWordingRefiner
from scripts.run_document_evaluation import map_to_eval_status


def test_ms_contract_mpa_001_preserves_continuous_basis():
    """Ensure ms_contract_mpa_001 selects the continuous-support claim and preserves 'continuous basis'."""
    q = "Under the Microsoft Partner Agreement (Direct), how must Company provide support for Products to Customers?"
    citations = [
        {
            "source_index": 1,
            "claim_id": "5b2dab6a-34e4-5596-8cf7-adeef1707625",
            "document_id": "doc-mpa",
            "claim_text": "Company must provide Customers support for Products on a continuous basis.",
            "source_title": "Microsoft Partner Agreement (Direct)",
            "trust_score": 1.0,
            "modality": "MUST",
        },
        {
            "source_index": 2,
            "claim_id": "59816b32-d100-53d4-a86d-e27602acd080",
            "document_id": "doc-mpa",
            "claim_text": "Company must maintain accurate records of all Customer orders.",
            "source_title": "Microsoft Partner Agreement (Direct)",
            "trust_score": 1.0,
            "modality": "MUST",
        },
    ]
    contract = PolicyAnswerSynthesizer.synthesize_structured(query=q, citations=citations)
    assert contract.status == "ANSWERED"
    assert "continuous basis" in contract.bottom_line_answer.lower()


def test_ms_hr_scoc_001_selects_and_preserves_business_impact():
    """Ensure ms_hr_scoc_001 selects 86cb2bbc and preserves 'affect your ability to do business with Microsoft'."""
    q = "What happens if a supplier does not comply with the Microsoft Supplier Code of Conduct?"
    citations = [
        {
            "source_index": 1,
            "claim_id": "0e08e70f-bc71-5527-8678-0a4cee639906",
            "document_id": "doc-scoc",
            "claim_text": "Microsoft expects suppliers to uphold the Microsoft Supplier Code of Conduct.",
            "source_title": "SupplierComm Refresh July 2024 WebVersion",
            "trust_score": 1.0,
            "modality": "MUST",
        },
        {
            "source_index": 2,
            "claim_id": "86cb2bbc-4e55-5293-999f-c47c2959cc53",
            "document_id": "doc-scoc",
            "claim_text": "Non-Compliance with these requirements may affect your ability to do business with Microsoft.",
            "source_title": "Microsoft Supplier Code of Conduct (SupplierComm Refresh July 2024)",
            "trust_score": 1.0,
            "modality": "MAY",
        },
    ]
    contract = PolicyAnswerSynthesizer.synthesize_structured(query=q, citations=citations)
    assert contract.status == "ANSWERED"
    assert any(vc.claim_id == "86cb2bbc-4e55-5293-999f-c47c2959cc53" for vc in contract.verified_claims_used)
    assert "affect your ability to do business with microsoft" in contract.bottom_line_answer.lower()


def test_heldout_pos_001_preserves_verify_and_suspend():
    """Ensure heldout_pos_001 preserves both 'verify' and 'suspend' when supported by evidence."""
    q = "Can Microsoft verify compliance with the Microsoft Customer Agreement?"
    citations = [
        {
            "source_index": 1,
            "claim_id": "06850c9b-304e-5c3c-9f62-92cd98b5a7d4",
            "document_id": "doc-mca",
            "claim_text": "Microsoft reserves the right to verify eligibility and suspend Product use if requirements are not met.",
            "source_title": "Microsoft Customer Agreement",
            "trust_score": 1.0,
            "modality": "MAY",
        },
        {
            "source_index": 2,
            "claim_id": "b8dc1eb5-6ff0-51b4-98fc-c50103f39599",
            "document_id": "doc-mca",
            "claim_text": "Microsoft may terminate any Customer's status as a Customer for compliance with Law.",
            "source_title": "Microsoft Customer Agreement",
            "trust_score": 1.0,
            "modality": "MAY",
        },
    ]
    contract = PolicyAnswerSynthesizer.synthesize_structured(query=q, citations=citations)
    assert contract.status == "ANSWERED"
    assert "verify" in contract.bottom_line_answer.lower()
    assert "suspend" in contract.bottom_line_answer.lower()


@pytest.mark.asyncio
async def test_heldout_pos_023_refiner_timeout_returns_answered_with_citations():
    """Ensure wording-refiner timeout falls back to deterministic ANSWERED response with valid citations, not ERROR_TIMEOUT."""
    class _SlowRefinerProvider:
        async def generate_completion(self, *args, **kwargs) -> str:
            await asyncio.sleep(0.05)
            raise TimeoutError("Simulated wording refiner timeout")

    assert map_to_eval_status("EVALUATED", None, "BLOCK") == "PARTIAL"
    cits = [
        {
            "source_index": 1,
            "claim_id": "d4431e6c-4a8c-5bbe-a49f-a0b5b112bc21",
            "document_id": "doc-transfer",
            "claim_text": "Instead, the user can also choose to go back to the selection page and unselect this Azure subscription.",
            "source_title": "Transfer Azure product billing ownership",
            "trust_score": 1.0,
            "modality": "CAN",
        }
    ]
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="During an Azure product billing ownership transfer, what can a user do instead if they want to exclude an Azure subscription?",
        citations=cits,
    )
    refined, md = await PolicyWordingRefiner.refine_contract(
        contract=contract,
        citations=cits,
        llm_provider=_SlowRefinerProvider(),
        enabled=True,
        required_terms=["unselect"],
        required_claim_ids=["d4431e6c-4a8c-5bbe-a49f-a0b5b112bc21"],
    )
    assert refined.status == "ANSWERED"
    assert refined.verified_claims_used[0].claim_id == "d4431e6c-4a8c-5bbe-a49f-a0b5b112bc21"
    assert "unselect" in md.lower()


def test_enterprise_annual_contract_refund_abstains_on_consumer_store_claims():
    """Consumer Store/M365 refund claims must not answer an enterprise annual contract refund question."""
    q = "What is our company refund window for enterprise annual contracts?"
    cits = [
        {
            "source_index": 1,
            "claim_id": "c-store-1",
            "document_id": "doc-store",
            "claim_text": "Digital goods like apps, games, add-on content, subscriptions, movies, TV shows, and books aren't refundable unless the offer or applicable law states that you're eligible for a refund.",
            "source_title": "Get a refund for apps and games purchased from Microsoft Store",
            "trust_score": 1.0,
            "modality": "IS",
        },
        {
            "source_index": 2,
            "claim_id": "c-m365-1",
            "document_id": "doc-m365",
            "claim_text": "In most cases, you may receive a refund within 30 days of your initial purchase or before your first recurring billing date.",
            "source_title": "Microsoft subscription refund policy",
            "trust_score": 1.0,
            "modality": "MAY",
        },
    ]
    contract = PolicyAnswerSynthesizer.synthesize_structured(query=q, citations=cits)
    assert contract.status == "ABSTAINED"
    assert contract.verification_status == "NO_VERIFIED_RULE"


def test_supporting_operative_rule_preserves_full_negation_not_truncated_object():
    """Supporting rules in explanation_blocks must use verbatim_evidence, never a truncated object dropping 'will not'."""
    q = "What are the governing requirements for refund?"
    cits = [
        {
            "source_index": 1,
            "claim_id": "c-sub-1",
            "document_id": "doc-sub",
            "claim_text": "In some countries/regions, Microsoft may offer a prorated refund when an eligible subscription is cancelled after billing.",
            "source_title": "Microsoft subscription refund policy",
            "trust_score": 1.0,
            "modality": "MAY",
        },
        {
            "source_index": 2,
            "claim_id": "c-mpa-1",
            "document_id": "doc-mpa",
            "claim_text": "Microsoft (i) will not provide a refund in connection with Company's cancellation of a Subscription if such cancellation occurs outside of the stated Return Period.",
            "object": "provide a refund in connection with Company's cancellation of a Subscription if such cancellation occurs outside of the stated Return Period",
            "source_title": "Microsoft Partner Agreement (Direct)",
            "trust_score": 1.0,
            "modality": "MUST_NOT",
        },
    ]
    contract = PolicyAnswerSynthesizer.synthesize_structured(query=q, citations=cits, requested_depth="standard")
    all_blk_text = " ".join(
        st.text for b in contract.explanation_blocks for st in b.statements
    )
    assert "will not provide a refund" in all_blk_text.lower()
