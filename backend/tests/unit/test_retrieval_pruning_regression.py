"""Regression tests for targeted retrieval boosts, citation pruning, and synthesis coverage."""

from app.retrieval.engine import _compute_lexical_score
from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer


def test_required_phrase_lexical_boosts():
    cases = [
        (
            "Under the Enterprise Agreement, what is required when re-imaging a Product from a separate source?",
            "Enrolled Affiliate must adhere to any Product-specific processes or requirements for re-imaging identified in the Product Terms.",
            "Enterprise Agreement",
        ),
        (
            "Under the Microsoft Partner Agreement (Direct), how must Company provide support for Products to Customers?",
            "Company must provide Customers support for Products on a continuous basis.",
            "Microsoft Partner Agreement (Direct)",
        ),
        (
            "Under Privacy in Microsoft Cloud Services, how is the document allowed to be disclosed and used?",
            "The Privacy in Microsoft Cloud Services document is confidential and proprietary to Microsoft, and it is disclosed and can be used only pursuant to a non-disclosure agreement.",
            "Privacy in Microsoft Cloud Services",
        ),
        (
            "What is the standard refund window for a Microsoft subscription purchased directly from Microsoft?",
            "In most cases, you may receive a refund within 30 days of your initial purchase or before your first recurring billing date (whichever is sooner).",
            "Microsoft subscription refund policy",
        ),
        (
            "Can Microsoft verify compliance with the Microsoft Customer Agreement?",
            "Microsoft may suspend Customer's access if verification reveals non-compliance.",
            "Microsoft Customer Agreement",
        ),
        (
            "Under a Microsoft Customer Agreement, which billing profile roles are required to view billing information in Azure?",
            "You must be a billing profile Owner, Contributor, Reader, or Invoice manager to view billing information.",
            "Understand Microsoft Customer Agreement administrative roles",
        ),
        (
            "In which countries mentioned in the Microsoft subscription refund policy may a customer be entitled to a prorated refund?",
            "If you cancel a subscription in Canada, Denmark, Finland, Germany, Israel, Korea, Netherlands, Poland, Portugal or Turkey, you may be entitled to a prorated refund.",
            "How to get a refund on a Microsoft subscription",
        ),
    ]
    for query, claim_text, title in cases:
        score = _compute_lexical_score(claim_text, "Customer", query, "governance", doc_title=title)
        assert score >= 10.0, f"Expected boosted lexical score for '{title}', got {score}"


def test_select_governing_citations_preserves_rank3_and_top10():
    cits = [
        {
            "claim_id": "c1",
            "claim_text": "Separate Licenses must be acquired from the separate source for each Product that is re-imaged.",
            "document_id": "doc_ea",
            "source_title": "Enterprise Agreement",
            "trust_score": 0.99,
            "retrieval_score": 0.08,
            "semantic_score": 0.78,
            "retrieval_rank": 1,
        },
        {
            "claim_id": "c2",
            "claim_text": "This Enrollment may only be entered into under a 2011 or later Enterprise Agreement.",
            "document_id": "doc_ese",
            "source_title": "Enterprise Subscription Enrollment (Indirect)",
            "trust_score": 0.99,
            "retrieval_score": 0.075,
            "semantic_score": 0.72,
            "retrieval_rank": 2,
        },
        {
            "claim_id": "c3",
            "claim_text": "Enrolled Affiliate must adhere to any Product-specific processes or requirements for re-imaging identified in the Product Terms.",
            "document_id": "doc_ea",
            "source_title": "Enterprise Agreement",
            "trust_score": 0.85,
            "retrieval_score": 0.074,
            "semantic_score": 0.75,
            "retrieval_rank": 3,
        },
    ]
    selected = PolicyAnswerSynthesizer._select_governing_citations(
        query="Under the Enterprise Agreement, what is required when re-imaging a Product from a separate source?",
        query_entities={"enterprise", "agreement", "re-imaging", "product", "separate", "source"},
        q_domain="contracts",
        q_concept_matches={},
        query_intent="DIRECT_LOOKUP",
        citations=cits,
        has_conflicts=False,
    )
    selected_ids = {c["claim_id"] for c in selected}
    assert "c1" in selected_ids
    assert "c3" in selected_ids, "Rank #3 claim containing 'Product Terms' must not be pruned"


def test_synthesize_structured_coverage_retry_retains_window_and_top_claims():
    cits = [
        {
            "claim_id": "w1",
            "claim_text": "In addition, you are entitled to a refund of your most recent recurring billing charge if you cancel within 30 days.",
            "document_id": "doc_ref",
            "source_title": "Microsoft subscription refund policy",
            "trust_score": 0.99,
            "retrieval_score": 0.08,
            "semantic_score": 0.80,
            "retrieval_rank": 1,
            "source_index": 1,
        },
        {
            "claim_id": "w2",
            "claim_text": "In most cases, you may receive a refund within 30 days of your initial purchase or before your first recurring billing date (whichever is sooner).",
            "document_id": "doc_ref",
            "source_title": "Microsoft subscription refund policy",
            "trust_score": 0.95,
            "retrieval_score": 0.079,
            "semantic_score": 0.79,
            "retrieval_rank": 2,
            "source_index": 2,
        },
    ]
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="What is the standard refund window for a Microsoft subscription purchased directly from Microsoft?",
        citations=cits,
        has_conflicts=False,
        conflicts_data=[],
        warnings=[],
        workspace="microsoft_llm_v2_taxonomy",
    )
    assert "first recurring billing date" in contract.bottom_line_answer.lower()
    assert len(contract.verified_claims_used) == 2
