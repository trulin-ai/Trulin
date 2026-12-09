"""Regression tests for PDF kerning normalization, 402 budget retry, and descriptive privacy prose retention."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest

from app.extraction.candidate_discovery import CandidateDiscoveryEngine
from app.extraction.extractors.llm_extractor import LLMSemanticExtractor
from app.extraction.models import ExtractionStrategyType
from app.extraction.pipeline import _InFlightTokenBudget
from app.ingestion.parsers.evidence_model import ContentRole, ParsedEvidenceUnit
from app.ingestion.universal_file_parser import UniversalFileParser


def test_normalize_pdf_kerning_repairs_all_artifacts():
    samples = [
        ("G oogle", "Google"),
        ("Ser vices", "Services"),
        ("primar y", "primary"),
        ("cer tain", "certain"),
        ("Of ferings", "Offerings"),
        ("shor t", "short"),
        ("suppor t", "support"),
        ("por ting", "porting"),
        ("bet ween", "between"),
        ("HIPA A", "HIPAA"),
    ]
    for dirty, clean in samples:
        assert UniversalFileParser.normalize_pdf_kerning(dirty) == clean


@pytest.mark.asyncio
async def test_llm_extractor_retries_402_and_tracks_telemetry():
    provider = MagicMock()
    call_count = 0

    async def flaky_extract(**kwargs):
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            raise RuntimeError("Error code: 402 - in_flight_budget_exhausted")
        return SimpleNamespace(
            extraction_model="z-ai/glm-5.3-flash",
            claims=[
                SimpleNamespace(
                    claim_text="Google may terminate this Agreement upon 30 days' notice.",
                    subject="Google",
                    predicate="has_notice_period",
                    object="this Agreement upon 30 days' notice",
                    claim_type="policy",
                    modality="PERMISSION",
                    evidence_text_span="Google may terminate this Agreement upon 30 days' notice.",
                )
            ],
        )

    provider.extract_claims = AsyncMock(side_effect=flaky_extract)
    extractor = LLMSemanticExtractor(provider=provider)

    unit = ParsedEvidenceUnit(
        unit_id="u1",
        envelope_id=uuid.uuid4(),
        asset_id="a1",
        block_type="paragraph",
        content_text="Google may terminate this Agreement upon 30 days' notice.",
        content_hash="h1",
        content_role=ContentRole.POLICY_RULE,
    )

    with patch("app.extraction.extractors.llm_extractor.asyncio.sleep", new=AsyncMock()):
        claims = await extractor.extract_from_unit(unit)

    assert len(claims) == 1
    assert extractor.telemetry["provider_402_errors"] == 2
    assert extractor.telemetry["llm_calls"] == 3
    assert extractor.telemetry["fallback_events"] == 0


@pytest.mark.asyncio
async def test_llm_extractor_marks_budget_fallback_as_ambiguous():
    provider = MagicMock()
    provider.extract_claims = AsyncMock(side_effect=RuntimeError("402 in_flight_budget_exhausted"))
    extractor = LLMSemanticExtractor(provider=provider)

    unit = ParsedEvidenceUnit(
        unit_id="u2",
        envelope_id=uuid.uuid4(),
        asset_id="a1",
        block_type="paragraph",
        content_text="Customer must notify Google within 30 days of any unauthorized use.",
        content_hash="h2",
        content_role=ContentRole.POLICY_RULE,
    )

    with patch("app.extraction.extractors.llm_extractor.asyncio.sleep", new=AsyncMock()):
        claims = await extractor.extract_from_unit(unit)

    assert extractor.telemetry["fallback_events"] == 1
    assert all(c.review_reason == "provider_budget_fallback" and c.is_ambiguous for c in claims)


@pytest.mark.asyncio
async def test_in_flight_token_budget_caps_concurrency():
    budget = _InFlightTokenBudget(max_tokens=5000)
    held = await budget.acquire(3000)
    assert budget.in_flight == 3000
    await budget.release(held)
    assert budget.in_flight == 0


def test_candidate_discovery_retains_descriptive_privacy_prose():
    unit = ParsedEvidenceUnit(
        unit_id="u3",
        envelope_id=uuid.uuid4(),
        asset_id="a1",
        block_type="paragraph",
        content_text="We collect Service Data to provide cloud services, protect security, and honor user deletion and privacy rights.",
        content_hash="h3",
        content_role=ContentRole.POLICY_RULE,
    )
    ok, strat, reason = CandidateDiscoveryEngine.is_candidate(unit)
    assert ok is True
    assert strat == ExtractionStrategyType.LLM_SEMANTIC
    assert "privacy" in reason.lower()


def test_normalize_pdf_kerning_repairs_priority2_artifacts():
    sample = (
        "G oogle and its par ties and counterpar ties may rely on super vision, repor ting, por ting, "
        "par t of Aler ts in the industr y."
    )
    cleaned = UniversalFileParser.normalize_pdf_kerning(sample)
    for bad in ("G oogle", "par ties", "counterpar ties", "super vision", "repor ting", "por ting", "par t", "Aler ts", "industr y"):
        assert bad not in cleaned
    assert "Google" in cleaned
    assert "parties" in cleaned
    assert "counterparties" in cleaned
    assert "supervision" in cleaned
    assert "reporting" in cleaned
    assert "porting" in cleaned
    assert "part" in cleaned
    assert "Alerts" in cleaned
    assert "industry" in cleaned


def test_q5_exact_pricing_abstains_on_generic_fee_claims(caplog):
    from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer

    q5 = "What is the exact annual enterprise license fee in USD per user for Google Workspace Enterprise Plus?"
    generic_cits = [
        {
            "claim_id": "c1",
            "claim_text": "'Reseller Fees' means the fees (if any) for Services used or ordered by the Customer as agreed in a Reseller Agreement, plus any applicable Taxes.",
            "evidence": "'Reseller Fees' means the fees (if any) for Services used or ordered by the Customer as agreed in a Reseller Agreement, plus any applicable Taxes.",
            "source_title": "Google Workspace – Specific Terms",
            "trust_score": 0.9,
            "is_canonical": True,
        },
        {
            "claim_id": "c2",
            "claim_text": "Applicable Fees and other costs arising from the Customer's or End Users' use of Google Telephony Services are invoiced separately from other Google Workspace Fees.",
            "evidence": "Applicable Fees and other costs arising from the Customer's or End Users' use of Google Telephony Services are invoiced separately from other Google Workspace Fees.",
            "source_title": "Google Workspace – Specific Terms",
            "trust_score": 0.9,
            "is_canonical": True,
        },
    ]
    with caplog.at_level("WARNING"):
        contract = PolicyAnswerSynthesizer.synthesize_structured(query=q5, citations=generic_cits)

    assert contract.status == "ABSTAINED"
    assert contract.verification_status == "NO_VERIFIED_RULE"
    assert "Google Workspace Enterprise Plus" in contract.bottom_line_answer
    assert contract.relevance.abstention_reason == "generic_fee_evidence_only"
    assert "generic_fee_evidence_only" in caplog.text


@pytest.mark.parametrize(
    "query,cits,expected_reason",
    [
        (
            "What is the exact annual enterprise license fee in USD per user for Google Workspace Enterprise Plus?",
            [{
                "claim_id": "c1",
                "claim_text": "Google Voice Business Standard is priced at $10 USD per user per month under the standard commercial plan.",
                "evidence": "Google Voice Business Standard is priced at $10 USD per user per month under the standard commercial plan.",
                "source_title": "Pricing",
                "trust_score": 0.9,
                "is_canonical": True,
            }],
            "missing_product_match",
        ),
        (
            "What is the exact annual enterprise license fee in USD per user for Google Workspace Enterprise Plus?",
            [{
                "claim_id": "c2",
                "claim_text": "Google Workspace Enterprise Plus is priced at 25 EUR per user annually for enterprise customers.",
                "evidence": "Google Workspace Enterprise Plus is priced at 25 EUR per user annually for enterprise customers.",
                "source_title": "Pricing",
                "trust_score": 0.9,
                "is_canonical": True,
            }],
            "missing_currency",
        ),
        (
            "What is the exact annual enterprise license fee in USD per user for Google Workspace Enterprise Plus?",
            [{
                "claim_id": "c3",
                "claim_text": "Google Workspace Enterprise Plus has a flat $500 USD platform fee.",
                "evidence": "Google Workspace Enterprise Plus has a flat $500 USD platform fee.",
                "source_title": "Pricing",
                "trust_score": 0.9,
                "is_canonical": True,
            }],
            "missing_billing_unit",
        ),
    ],
)
def test_exact_pricing_abstains_on_missing_constraints(query, cits, expected_reason):
    from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer

    contract = PolicyAnswerSynthesizer.synthesize_structured(query=query, citations=cits)
    assert contract.status == "ABSTAINED"
    assert contract.verification_status == "NO_VERIFIED_RULE"
    assert contract.relevance.abstention_reason == expected_reason


def test_exact_pricing_answers_when_all_constraints_explicitly_grounded():
    from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer

    q = "What is the exact annual enterprise license fee in USD per user for Google Workspace Enterprise Plus?"
    cits = [
        {
            "claim_id": "c_ok",
            "claim_text": "Google Workspace Enterprise Plus is priced at $264 USD per user per year (annual commitment).",
            "evidence": "Google Workspace Enterprise Plus is priced at $264 USD per user per year (annual commitment).",
            "source_title": "Google Workspace Pricing Schedule",
            "trust_score": 0.95,
            "is_canonical": True,
        }
    ]
    contract = PolicyAnswerSynthesizer.synthesize_structured(query=q, citations=cits)
    assert contract.status != "ABSTAINED"
    assert "$264" in contract.bottom_line_answer


@pytest.mark.asyncio
async def test_llm_extractor_honors_429_retry_in_delay():
    provider = MagicMock()
    call_count = 0

    async def rate_limited_extract(**kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError("Error code: 429 - RESOURCE_EXHAUSTED. Please retry in 12.5s.")
        return SimpleNamespace(
            extraction_model="gemini-3.5-flash-lite",
            claims=[
                SimpleNamespace(
                    claim_text="Google may terminate this Agreement upon 30 days' notice.",
                    subject="Google",
                    predicate="has_notice_period",
                    object="this Agreement upon 30 days' notice",
                    claim_type="policy",
                    modality="PERMISSION",
                    evidence_text_span="Google may terminate this Agreement upon 30 days' notice.",
                )
            ],
        )

    provider.extract_claims = AsyncMock(side_effect=rate_limited_extract)
    extractor = LLMSemanticExtractor(provider=provider)
    unit = ParsedEvidenceUnit(
        unit_id="u_429",
        envelope_id=uuid.uuid4(),
        asset_id="a1",
        block_type="paragraph",
        content_text="Google may terminate this Agreement upon 30 days' notice.",
        content_hash="h429",
        content_role=ContentRole.POLICY_RULE,
    )

    sleep_mock = AsyncMock()
    with patch("app.extraction.extractors.llm_extractor.asyncio.sleep", new=sleep_mock):
        claims = await extractor.extract_from_unit(unit)

    assert len(claims) == 1
    assert extractor.telemetry["rate_limits"] == 1
    assert extractor.telemetry["fallback_events"] == 0
    sleep_mock.assert_awaited_once_with(13.5)


@pytest.mark.asyncio
async def test_pipeline_paces_gemini_15_rpm_and_respects_sequential_concurrency():
    import asyncio
    from app.core.config import settings
    from app.extraction.pipeline import Layer5ExtractionPipeline

    units = [
        ParsedEvidenceUnit(
            unit_id=f"u_seq_{i}",
            envelope_id=uuid.uuid4(),
            asset_id="a1",
            block_type="paragraph",
            content_text=f"Google must protect Customer Data under clause {i}. " + ("Additional compliance terms apply. " * 75),
            content_hash=f"hs{i}",
            content_role=ContentRole.POLICY_RULE,
        )
        for i in range(2)
    ]
    envelope = MagicMock()
    envelope.envelope_id = uuid.uuid4()
    envelope.asset_id = "a1"
    evidence_result = MagicMock()
    evidence_result.units = units
    evidence_result.assets = []

    active = 0
    max_active = 0
    real_sleep = asyncio.sleep

    async def tracked_extract(unit, strategy):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await real_sleep(0)
        active -= 1
        return []

    sleep_mock = AsyncMock()
    pipeline = Layer5ExtractionPipeline(enable_concurrency=True)
    with (
        patch.object(settings, "llm_provider", "openai"),
        patch.object(settings, "openai_base_url", "https://generativelanguage.googleapis.com/v1beta/openai/"),
        patch.object(settings, "extraction_concurrency", 1),
        patch("app.extraction.pipeline.CandidateDiscoveryEngine.is_candidate", return_value=(True, ExtractionStrategyType.LLM_SEMANTIC, "test")),
        patch.object(pipeline.router, "extract", side_effect=tracked_extract),
        patch("app.extraction.pipeline.asyncio.sleep", new=sleep_mock),
    ):
        res = await pipeline.process_envelope(envelope, evidence_result)

    assert max_active == 1
    assert res.ledger_summary["concurrency_used"] == 1
    gemini_sleeps = [c.args[0] for c in sleep_mock.await_args_list if c.args and c.args[0] == 4.2]
    assert len(gemini_sleeps) == 2


def test_evidence_locator_controlled_normalization_and_fuzzy_matching():
    from app.services.evidence_locator_service import EvidenceLocatorService

    src = "We will not use Customer Data to train generative AI models without prior written permission."

    ok_exact, mode_exact, _, _, _ = EvidenceLocatorService.match_evidence_in_text(
        "We will not use Customer Data to train generative AI models", src
    )
    assert ok_exact is True and mode_exact == "exact"

    ok_norm, mode_norm, _, _, _ = EvidenceLocatorService.match_evidence_in_text(
        "Enterprise will not use Customer Data to train generative AI models without prior written permission", src
    )
    assert ok_norm is True and mode_norm == "normalized"

    ok_sem, mode_sem, score_sem, _, _ = EvidenceLocatorService.match_evidence_in_text(
        "Google must not use Customer Data for training generative AI models without permission.", src
    )
    assert ok_sem is True and mode_sem == "semantic_verified" and score_sem >= 0.65

    ok_bad, mode_bad, _, _, _ = EvidenceLocatorService.match_evidence_in_text(
        "Enterprise charges $500 USD per seat annually for Workspace Enterprise Plus.", src
    )
    assert ok_bad is False and mode_bad == "unmatched"


@pytest.mark.asyncio
async def test_llm_extractor_batch_traceability_and_chunk_cache():
    from app.extraction.extractors.llm_extractor import _CHUNK_EXTRACTION_CACHE

    _CHUNK_EXTRACTION_CACHE.clear()
    provider = MagicMock()

    async def fake_batch(document_title, chunks):
        assert len(chunks) == 3
        return {
            c["chunk_id"]: SimpleNamespace(
                extraction_model="gemini-3.5-flash-lite",
                claims=[
                    SimpleNamespace(
                        claim_text=f"Google must comply with {c['chunk_id']} terms.",
                        subject="Google",
                        predicate="must_comply_with",
                        object=f"{c['chunk_id']} terms",
                        claim_type="policy",
                        modality="OBLIGATION",
                        evidence_text_span=c["content"],
                    )
                ],
            )
            for c in chunks
        }

    provider.model = "gemini-3.5-flash-lite"
    provider.extract_claims_batch = AsyncMock(side_effect=fake_batch)
    extractor = LLMSemanticExtractor(provider=provider)

    u1 = ParsedEvidenceUnit(
        unit_id="u_b1",
        envelope_id=uuid.uuid4(),
        asset_id="a1",
        block_type="paragraph",
        content_text="Google must protect Customer Data under Section 1.",
        content_hash="hb1",
        content_role=ContentRole.POLICY_RULE,
    )
    u2 = ParsedEvidenceUnit(
        unit_id="u_b2",
        envelope_id=u1.envelope_id,
        asset_id="a1",
        block_type="paragraph",
        content_text="Google may terminate Pre-GA Offerings with written notice.",
        content_hash="hb2",
        content_role=ContentRole.POLICY_RULE,
    )
    u3 = ParsedEvidenceUnit(
        unit_id="u_b3",
        envelope_id=u1.envelope_id,
        asset_id="a1",
        block_type="paragraph",
        content_text="Customer must not use Services for High Risk Activities.",
        content_hash="hb3",
        content_role=ContentRole.POLICY_RULE,
    )

    out1 = await extractor.extract_from_batch([u1, u2, u3])
    assert provider.extract_claims_batch.await_count == 1
    assert out1["u_b1"][0].unit_id == "u_b1"
    assert out1["u_b2"][0].unit_id == "u_b2"
    assert out1["u_b3"][0].unit_id == "u_b3"
    assert extractor.telemetry["batch_calls"] == 1

    # Second call with identical text should hit chunk-hash cache (0 extra LLM calls)
    out2 = await extractor.extract_from_batch([u1, u2, u3])
    assert provider.extract_claims_batch.await_count == 1
    assert extractor.telemetry["cache_hits"] == 3
    assert len(out2["u_b1"]) == 1


@pytest.mark.asyncio
async def test_llm_extractor_batch_malformed_json_isolates_failure():
    from app.extraction.extractors.llm_extractor import _CHUNK_EXTRACTION_CACHE

    _CHUNK_EXTRACTION_CACHE.clear()
    provider = MagicMock()
    provider.model = "gemini-3.5-flash-lite"
    provider.extract_claims_batch = AsyncMock(side_effect=ValueError("Malformed batch JSON"))
    extractor = LLMSemanticExtractor(provider=provider)

    u1 = ParsedEvidenceUnit(
        unit_id="u_m1",
        envelope_id=uuid.uuid4(),
        asset_id="a1",
        block_type="paragraph",
        content_text="Customer must notify Google within 30 days of any unauthorized use.",
        content_hash="hm1",
        content_role=ContentRole.POLICY_RULE,
    )
    out = await extractor.extract_from_batch([u1])
    assert extractor.telemetry["fallback_events"] == 1
    assert all(c.is_ambiguous and c.review_reason == "llm_fallback" for c in out["u_m1"])


def test_candidate_discovery_early_triage_skips_boilerplate_and_keeps_policy():
    env_id = uuid.uuid4()
    nav = ParsedEvidenceUnit(
        unit_id="u_nav",
        envelope_id=env_id,
        asset_id="a1",
        block_type="paragraph",
        content_text="Back to Google Cloud Terms Directory",
        content_hash="hnav",
        content_role=ContentRole.INTRODUCTORY_CONTEXT,
    )
    ok_nav, _, reason_nav = CandidateDiscoveryEngine.is_candidate(nav)
    assert ok_nav is False
    assert "triage" in reason_nav.lower()

    cta = ParsedEvidenceUnit(
        unit_id="u_cta",
        envelope_id=env_id,
        asset_id="a1",
        block_type="paragraph",
        content_text="Contact sales Start Free Trial",
        content_hash="hcta",
        content_role=ContentRole.NON_RULE_CONTEXT,
    )
    ok_cta, _, _ = CandidateDiscoveryEngine.is_candidate(cta)
    assert ok_cta is False

    pol = ParsedEvidenceUnit(
        unit_id="u_pol",
        envelope_id=env_id,
        asset_id="a1",
        block_type="paragraph",
        content_text="Google must not use Customer Data to train generative AI models without prior permission.",
        content_hash="hpol",
        content_role=ContentRole.POLICY_RULE,
    )
    ok_pol, strat_pol, _ = CandidateDiscoveryEngine.is_candidate(pol)
    assert ok_pol is True
    assert strat_pol == ExtractionStrategyType.LLM_SEMANTIC


@pytest.mark.parametrize(
    "query,cits,expected_reason",
    [
        (
            "What is the exact monthly uptime SLA percentage credit threshold for Google Workspace Core Services?",
            [{
                "claim_id": "s1",
                "claim_text": "Google's total liability arising out of or relating to these terms is limited to US $500 or 125% of the fees paid.",
                "evidence": "Google's total liability arising out of or relating to these terms is limited to US $500 or 125% of the fees paid.",
                "source_title": "Google Terms of Service",
                "trust_score": 0.9,
                "is_canonical": True,
            }],
            "missing_product_match",
        ),
        (
            "What is the exact monthly uptime SLA percentage credit threshold for Google Workspace Core Services?",
            [{
                "claim_id": "s2",
                "claim_text": "Google Workspace Core Services are governed by the Google Workspace Specific Terms and acceptable use policies.",
                "evidence": "Google Workspace Core Services are governed by the Google Workspace Specific Terms and acceptable use policies.",
                "source_title": "Google Workspace – Specific Terms",
                "trust_score": 0.9,
                "is_canonical": True,
            }],
            "missing_exact_value",
        ),
        (
            "What is the exact street address of Google's Frankfurt Tier-4 data center?",
            [{
                "claim_id": "d1",
                "claim_text": "Google will provide appropriate transparency and control over the use of Customer Data.",
                "evidence": "Google will provide appropriate transparency and control over the use of Customer Data.",
                "source_title": "AI Principles",
                "trust_score": 0.9,
                "is_canonical": True,
            }],
            "missing_location_match",
        ),
        (
            "When will Google release Gemini 5 Ultra Enterprise Workspace edition?",
            [{
                "claim_id": "f1",
                "claim_text": "Google may suspend or terminate a user's access to services if the user materially breaches terms.",
                "evidence": "Google may suspend or terminate a user's access to services if the user materially breaches terms.",
                "source_title": "Google Terms of Service",
                "trust_score": 0.9,
                "is_canonical": True,
            }],
            "unsupported_future_product",
        ),
        (
            "What is the exact maximum RSA key bit length mandated by Google Cloud for customer-managed encryption keys?",
            [{
                "claim_id": "n1",
                "claim_text": "Google Cloud must encrypt Customer Data at rest using industry-standard encryption algorithms and managed keys.",
                "evidence": "Google Cloud must encrypt Customer Data at rest using industry-standard encryption algorithms and managed keys.",
                "source_title": "Google Cloud Security",
                "trust_score": 0.9,
                "is_canonical": True,
            }],
            "missing_exact_value",
        ),
    ],
)
def test_specific_fact_grounding_abstains_on_unsupported_sla_location_future_and_security(query, cits, expected_reason):
    from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer

    contract = PolicyAnswerSynthesizer.synthesize_structured(query=query, citations=cits)
    assert contract.status == "ABSTAINED"
    assert contract.verification_status == "NO_VERIFIED_RULE"
    assert contract.relevance.abstention_reason == expected_reason


def test_specific_fact_grounding_answers_when_sla_percentage_explicit():
    from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer

    q = "What is the exact monthly uptime SLA percentage credit threshold for Google Workspace Core Services?"
    cits = [
        {
            "claim_id": "s_ok",
            "claim_text": "Google Workspace Core Services provide a 99.9% monthly uptime SLA percentage commitment with service credits below 99.9%.",
            "evidence": "Google Workspace Core Services provide a 99.9% monthly uptime SLA percentage commitment with service credits below 99.9%.",
            "source_title": "Google Workspace SLA",
            "trust_score": 0.95,
            "is_canonical": True,
        }
    ]
    contract = PolicyAnswerSynthesizer.synthesize_structured(query=q, citations=cits)
    assert contract.status != "ABSTAINED"
    assert "99.9%" in contract.bottom_line_answer


@pytest.mark.parametrize(
    "predicate,subject,claim_text,evidence_quote",
    [
        (
            "has_indemnification_obligation",
            "Sections 13.1 and 13.2",
            "Sections 13.1 and 13.2 will not apply to any Services provided to Customer free of charge.",
            "Sections 13.1 and 13.2 will not apply to any Services provided to Customer free of charge in the case of Google or any of its Affiliates as the indemnifying party.",
        ),
        (
            "has_permitted_use_scope",
            "Customers",
            "US or other government customers may not use test or experimental data with Pre-GA Offerings.",
            "US or other government customers, including federal, national, state, provincial or local government or regulatory entities or agencies, may not use test or experimental data with Pre-GA Offerings.",
        ),
    ],
)
def test_polarity_inversion_blocks_negated_obligation_and_permission(predicate, subject, claim_text, evidence_quote):
    from app.services.gate_contract import GateFailureCode, SharedGateRequest, SharedGovernanceGateEngine

    res = SharedGovernanceGateEngine.evaluate(
        SharedGateRequest(
            claim_text=claim_text,
            subject=subject,
            predicate=predicate,
            object_val="Pre-GA Offerings or free Services",
            evidence_quote=evidence_quote,
            document_text=evidence_quote,
            claim_type="rule",
        )
    )
    assert res.polarity_consistency is False
    assert GateFailureCode.ERR_POLARITY_INVERSION.value in res.reason_codes
    assert res.all_gates_passed is False
    assert res.certification_tier == "REVIEW_REQUIRED"


@pytest.mark.parametrize(
    "raw_pred,expected_canonical",
    [
        ("must_not_generate", "prohibits_generation"),
        ("must_not_engage_in", "prohibits_engagement"),
        ("must_not_facilitate", "prohibits_facilitation"),
        ("must_not_misrepresent", "prohibits_misrepresentation"),
    ],
)
def test_genai_prohibition_predicate_aliases_route_through_validation(raw_pred, expected_canonical):
    from app.extraction.predicate_registry import PredicateRegistry
    from app.services.gate_contract import GateFailureCode, SharedGateRequest, SharedGovernanceGateEngine

    assert PredicateRegistry.get_predicate_class(raw_pred) == "alias"
    assert PredicateRegistry.RAW_PHRASE_MAPPINGS[raw_pred] == expected_canonical
    assert PredicateRegistry.get_predicate_class(expected_canonical) == "canonical"

    # Valid prohibition phrasing passes predicate normativity & polarity
    ok_res = SharedGovernanceGateEngine.evaluate(
        SharedGateRequest(
            claim_text="Users are prohibited from generating hatred or hate speech.",
            subject="User",
            predicate=raw_pred,
            object_val="hatred or hate speech",
            evidence_quote="Users are prohibited from generating hatred or hate speech.",
            document_text="Users are prohibited from generating hatred or hate speech.",
            claim_type="rule",
        )
    )
    assert ok_res.predicate_normativity is True
    assert ok_res.polarity_consistency is True

    # Affirmative phrasing without negation fails polarity even with canonicalized alias
    bad_res = SharedGovernanceGateEngine.evaluate(
        SharedGateRequest(
            claim_text="Users may generate helpful content.",
            subject="User",
            predicate=raw_pred,
            object_val="helpful content",
            evidence_quote="Users may generate helpful content.",
            document_text="Users may generate helpful content.",
            claim_type="rule",
        )
    )
    assert bad_res.polarity_consistency is False
    assert GateFailureCode.ERR_POLARITY_INVERSION.value in bad_res.reason_codes


@pytest.mark.parametrize(
    "text,expected_intent",
    [
        ("Hi", "greeting"),
        ("Thanks!", "thanks"),
        ("Goodbye", "goodbye"),
        ("Who are you?", "identity"),
        ("What can you do?", "capability"),
        ("Got it", "acknowledgment"),
    ],
)
def test_conversational_responder_handles_small_talk_without_retrieval(text, expected_intent):
    from app.services.conversational_responder import ConversationalResponder

    reply = ConversationalResponder.match(text)
    assert reply is not None
    assert reply.intent_type == expected_intent
    assert reply.message


def test_conversational_responder_does_not_intercept_policy_questions():
    from app.services.conversational_responder import ConversationalResponder

    assert ConversationalResponder.match("Can Google use customer data to train AI?") is None
    assert ConversationalResponder.match("What is the exact annual fee for Workspace?") is None


def test_policy_answer_contract_populates_copilot_ux_fields_and_feedback_reason():
    from app.services.feedback_telemetry_service import FeedbackSubmitRequest
    from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer

    cits = [
        {
            "claim_id": "c_ai",
            "claim_text": "Google will not use Customer Data to train generative AI models without prior permission.",
            "evidence": "Google will not use Customer Data to train generative AI models without prior permission.",
            "source_title": "Google Workspace – Specific Terms",
            "predicate": "will_not_use_customer_data_for_ai_training_without_permission",
            "trust_score": 0.96,
            "is_canonical": True,
        }
    ]
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="Can Google use our customer data to train its generative AI models?",
        citations=cits,
    )
    assert contract.direct_answer == contract.bottom_line_answer
    assert contract.answer_status == contract.status
    assert contract.confidence is not None
    assert len(contract.suggested_follow_ups) >= 1

    fb = FeedbackSubmitRequest(
        message_id="m1",
        session_id="s1",
        rating="thumbs_down",
        reason_code="missing_citation",
    )
    assert fb.reason_code == "missing_citation"
    assert bad_res.all_gates_passed is False


def test_excludes_indemnification_obligation_passes_with_negated_evidence_and_blocks_affirmative():
    from app.services.gate_contract import GateFailureCode, SharedGateRequest, SharedGovernanceGateEngine

    ok_res = SharedGovernanceGateEngine.evaluate(
        SharedGateRequest(
            claim_text="Sections 13.1 and 13.2 will not apply to any Services provided to Customer free of charge.",
            subject="Sections 13.1 and 13.2",
            predicate="excludes_indemnification_obligation",
            object_val="free of charge Services",
            evidence_quote="Sections 13.1 and 13.2 will not apply to any Services provided to Customer free of charge.",
            document_text="Sections 13.1 and 13.2 will not apply to any Services provided to Customer free of charge.",
            claim_type="rule",
        )
    )
    assert ok_res.predicate_normativity is True
    assert ok_res.polarity_consistency is True

    bad_res = SharedGovernanceGateEngine.evaluate(
        SharedGateRequest(
            claim_text="Customer will indemnify Google against Third-Party Legal Proceedings.",
            subject="Customers",
            predicate="excludes_indemnification_obligation",
            object_val="Google",
            evidence_quote="Customer will indemnify Google against Third-Party Legal Proceedings.",
            document_text="Customer will indemnify Google against Third-Party Legal Proceedings.",
            claim_type="rule",
        )
    )
    assert bad_res.polarity_consistency is False
    assert GateFailureCode.ERR_POLARITY_INVERSION.value in bad_res.reason_codes


@pytest.mark.parametrize(
    "text,expected_intent",
    [
        ("Hi", "greeting"),
        ("Thanks!", "thanks"),
        ("Goodbye", "goodbye"),
        ("Who are you?", "identity"),
        ("What can you do?", "capability"),
        ("Got it", "acknowledgment"),
    ],
)
def test_conversational_responder_handles_small_talk_without_retrieval(text, expected_intent):
    from app.services.conversational_responder import ConversationalResponder

    reply = ConversationalResponder.match(text)
    assert reply is not None
    assert reply.intent_type == expected_intent
    assert reply.message


def test_conversational_responder_does_not_intercept_policy_questions():
    from app.services.conversational_responder import ConversationalResponder

    assert ConversationalResponder.match("Can Google use customer data to train AI?") is None
    assert ConversationalResponder.match("What is the exact annual fee for Workspace?") is None


def test_policy_answer_contract_populates_copilot_ux_fields_and_feedback_reason():
    from app.services.feedback_telemetry_service import FeedbackSubmitRequest
    from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer

    cits = [
        {
            "claim_id": "c_ai",
            "claim_text": "Google will not use Customer Data to train generative AI models without prior permission.",
            "evidence": "Google will not use Customer Data to train generative AI models without prior permission.",
            "source_title": "Google Workspace – Specific Terms",
            "predicate": "will_not_use_customer_data_for_ai_training_without_permission",
            "trust_score": 0.96,
            "is_canonical": True,
        }
    ]
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="Can Google use our customer data to train its generative AI models?",
        citations=cits,
    )
    assert contract.direct_answer == contract.bottom_line_answer
    assert contract.answer_status == contract.status
    assert contract.confidence is not None
    assert len(contract.suggested_follow_ups) >= 1

    fb = FeedbackSubmitRequest(
        message_id="m1",
        session_id="s1",
        rating="thumbs_down",
        reason_code="missing_citation",
    )
    assert fb.reason_code == "missing_citation"


def test_maps_condition_preservation_and_termination_for_convenience():
    from app.services.gate_contract import GateFailureCode, SharedGateRequest, SharedGovernanceGateEngine

    # Condition preserved with "subject to"
    ok_indem = SharedGovernanceGateEngine.evaluate(
        SharedGateRequest(
            claim_text="Google's indemnity obligations are subject to the liability cap in Section 15.1(b).",
            subject="Google",
            predicate="has_indemnification_obligation",
            object_val="subject to the liability cap in Section 15.1(b)",
            conditions=["subject to the liability cap in Section 15.1(b)"],
            evidence_quote="Google's indemnity obligations are subject to the liability cap in Section 15.1(b).",
            document_text="Google's indemnity obligations are subject to the liability cap in Section 15.1(b).",
            claim_type="rule",
        )
    )
    assert ok_indem.condition_preservation is True
    assert ok_indem.modality_consistency is True

    # Condition dropped -> ERR_CONDITION_LOST
    lost_cond = SharedGovernanceGateEngine.evaluate(
        SharedGateRequest(
            claim_text="Google has indemnity obligations.",
            subject="Google",
            predicate="has_indemnification_obligation",
            object_val="Customer",
            evidence_quote="Google's indemnity obligations are subject to the liability cap in Section 15.1(b).",
            document_text="Google's indemnity obligations are subject to the liability cap in Section 15.1(b).",
            claim_type="rule",
        )
    )
    assert lost_cond.condition_preservation is False
    assert GateFailureCode.ERR_CONDITION_LOST.value in lost_cond.reason_codes

    # Termination for convenience with condition preserved
    ok_term = SharedGovernanceGateEngine.evaluate(
        SharedGateRequest(
            claim_text="Subject to any financial commitments in an Order Form, Customer may terminate this Agreement for its convenience.",
            subject="Customers",
            predicate="may_terminate_for_convenience",
            object_val="this Agreement for its convenience",
            conditions=["Subject to any financial commitments in an Order Form"],
            evidence_quote="Subject to any financial commitments in an Order Form, Customer may terminate this Agreement for its convenience.",
            document_text="Subject to any financial commitments in an Order Form, Customer may terminate this Agreement for its convenience.",
            claim_type="rule",
        )
    )
    assert ok_term.predicate_normativity is True
    assert ok_term.condition_preservation is True


@pytest.mark.parametrize(
    "raw_pred,expected_canonical",
    [
        ("must_not_make", "prohibits_creation"),
        ("cannot_make", "prohibits_creation"),
        ("can_make", "may_create"),
        (
            "cannot_make_automated_decisions_with_material_detrimental_impact_without_human_supervision_in_high_risk_domains",
            "requires_human_oversight_for_high_risk_automated_decisions",
        ),
        ("is stored securely until physical destruction", "requires_secure_storage_until_physical_destruction"),
        ("are recycled at a secure facility", "requires_secure_recycling_of_retired_storage"),
        ("can_issue_deletion_requests_automatically", "may_issue_deletion_requests_automatically"),
    ],
)
def test_narrow_genai_oversight_and_deletion_predicate_aliases(raw_pred, expected_canonical):
    from app.extraction.predicate_registry import PredicateRegistry

    assert PredicateRegistry.get_predicate_class(raw_pred) == "alias"
    assert PredicateRegistry.RAW_PHRASE_MAPPINGS[raw_pred] == expected_canonical
    assert PredicateRegistry.get_predicate_class(expected_canonical) == "canonical"


def test_priority_b_predicates_settlement_gate_and_controlled_remediation():
    from app.extraction.predicate_registry import PredicateRegistry
    from app.services.claim_remediation_service import derive_remediated_spo
    from app.services.gate_contract import GateFailureCode, SharedGateRequest, SharedGovernanceGateEngine

    for p in (
        "requires_fee_disclosure_consent",
        "may_terminate_for_legal_violation",
        "may_terminate_for_inactivity_after_notice",
    ):
        assert PredicateRegistry.get_predicate_class(p) == "canonical"

    # Non-actor 'settlement' subject on indemnification fails gate
    bad_subj = SharedGovernanceGateEngine.evaluate(
        SharedGateRequest(
            claim_text="Any settlement requiring the indemnified party to admit liability requires prior written consent.",
            subject="settlement",
            predicate="has_indemnification_obligation",
            object_val="indemnified party's prior written consent",
            evidence_quote="Any settlement requiring the indemnified party to admit liability requires the indemnified party's prior written consent.",
            document_text="Any settlement requiring the indemnified party to admit liability requires the indemnified party's prior written consent.",
            claim_type="rule",
        )
    )
    assert bad_subj.spo_compatibility is False
    assert GateFailureCode.ERR_INSTRUMENT_OBLIGATION.value in bad_subj.reason_codes

    # Controlled remediation resolves evidence-backed defects without touching genuine without-cause termination
    assert derive_remediated_spo(
        "Google",
        "has_indemnification_obligation",
        "Google's generated output indemnification obligation does not apply.",
        "Google's generated output indemnification obligation does not apply.",
    )[1] == "excludes_indemnification_obligation"

    assert derive_remediated_spo(
        "Customers",
        "has_liability_cap",
        "Customer must procure consents for disclosure of Reseller Fees.",
        "Upon Google's request, the Customer must procure any consents necessary to enable disclosure of Reseller Fees.",
    )[1] == "requires_fee_disclosure_consent"

    assert derive_remediated_spo(
        "Google",
        "may_terminate_without_cause",
        "Google may terminate for Anti-Bribery Laws violation.",
        "Google may terminate if Customer violated Anti-Bribery Laws or Export Control Laws.",
    )[1] == "may_terminate_for_legal_violation"

    assert derive_remediated_spo(
        "Google",
        "may_terminate_without_cause",
        "Google reserves the right to terminate upon 30 days' notice if there is no access or use for 60 consecutive days.",
        "Google reserves the right to terminate upon 30 days' notice if there is no access or use for 60 consecutive days.",
    )[1] == "may_terminate_for_inactivity_after_notice"

    # Genuine Pre-GA termination without cause must NOT be rewritten
    _, unchanged_pred, reason = derive_remediated_spo(
        "Google",
        "may_terminate_without_cause",
        "Google may terminate the Customer's use of a Pre-GA Offering at any time with written notice for any reason.",
        "Google may terminate the Customer's use of a Pre-GA Offering at any time with written notice for any reason.",
    )
    assert unchanged_pred == "may_terminate_without_cause"
    assert reason is None

    # Settlement resolved to governing actor
    new_subj, _, _ = derive_remediated_spo(
        "settlement",
        "has_indemnification_obligation",
        "Any settlement requiring the indemnified party to admit liability requires prior written consent.",
        "Any settlement requiring the indemnified party to admit liability requires the indemnified party's and indemnifying party's consent.",
    )
    assert new_subj == "Each party"


@pytest.mark.parametrize(
    "pred",
    [
        "requires_temporary_access_on_demand_grant",
        "requires_customer_approval_for_support_access",
        "requires_security_and_privacy_training",
        "requires_customer_notification_of_data_requests",
        "requires_lawful_process_for_data_disclosure",
        "requires_data_owner_responsibility",
        "requires_mfa_and_biometric_data_center_access",
        "requires_accurate_emergency_address_registration",
        "requires_emergency_address_update_notification",
        "may_not_support_emergency_alerts",
        "may_not_support_text_to_emergency_services",
        "requires_12_month_deprecation_notice",
        "will_not_use_customer_data_for_ai_training",
        "is_solely_responsible_for",
        "requires_prompt_removal_or_reassignment_of_unused_accounts",
        "requires_user_consent_for_new_purposes",
        "requires_30_day_change_notice",
        "issues_billing_refunds_as_service_credits",
        "requires_payment_by_due_date",
        "will_not_use_customer_data_for_ai_training_without_permission",
        "prohibits_clinical_or_medical_ai_use",
        "prohibits_exceeding_ai_service_limits",
        "prohibits_reverse_engineering_generated_output",
        "may_suspend_or_terminate_for_policy_violation",
        "may_not_support_emergency_calls_via_one_way_dialing",
        "requires_alternative_emergency_calling_access",
        "requires_15_day_non_renewal_notice",
        "terminates_access_on_non_renewal",
        "requires_legal_notice_to_designated_address",
    ],
)
def test_selective_batch_canonical_predicates_registered(pred):
    from app.extraction.predicate_registry import PredicateRegistry

    assert PredicateRegistry.get_predicate_class(pred) == "canonical"


def test_google_voice_limitation_predicates_enforce_negative_polarity():
    from app.services.gate_contract import GateFailureCode, SharedGateRequest, SharedGovernanceGateEngine

    ok_res = SharedGovernanceGateEngine.evaluate(
        SharedGateRequest(
            claim_text="Emergency Alerts may not be received via Google Voice if devices are set to Wi-Fi only mode.",
            subject="Emergency Alerts",
            predicate="may_not_support_emergency_alerts",
            object_val="if devices are set to Wi-Fi only mode",
            conditions=["if devices are set to Wi-Fi only mode"],
            evidence_quote="Emergency Alerts may not be received via Google Voice if devices are set to Wi-Fi only mode.",
            document_text="Emergency Alerts may not be received via Google Voice if devices are set to Wi-Fi only mode.",
            claim_type="rule",
        )
    )
    assert ok_res.polarity_consistency is True
    assert ok_res.condition_preservation is True

    bad_res = SharedGovernanceGateEngine.evaluate(
        SharedGateRequest(
            claim_text="Emergency Alerts are always supported via Google Voice.",
            subject="Emergency Alerts",
            predicate="may_not_support_emergency_alerts",
            object_val="Google Voice",
            evidence_quote="Emergency Alerts are always supported via Google Voice.",
            document_text="Emergency Alerts are always supported via Google Voice.",
            claim_type="rule",
        )
    )
    assert bad_res.polarity_consistency is False
    assert GateFailureCode.ERR_POLARITY_INVERSION.value in bad_res.reason_codes


@pytest.mark.parametrize(
    "text,expected_intent",
    [
        ("Hi", "greeting"),
        ("Thanks!", "thanks"),
        ("Goodbye", "goodbye"),
        ("Who are you?", "identity"),
        ("What can you do?", "capability"),
        ("Got it", "acknowledgment"),
    ],
)
def test_conversational_responder_handles_small_talk_without_retrieval(text, expected_intent):
    from app.services.conversational_responder import ConversationalResponder

    reply = ConversationalResponder.match(text)
    assert reply is not None
    assert reply.intent_type == expected_intent
    assert reply.message


def test_conversational_responder_does_not_intercept_policy_questions():
    from app.services.conversational_responder import ConversationalResponder

    assert ConversationalResponder.match("Can Google use customer data to train AI?") is None
    assert ConversationalResponder.match("What is the exact annual fee for Workspace?") is None


def test_policy_answer_contract_populates_copilot_ux_fields_and_feedback_reason():
    from app.services.feedback_telemetry_service import FeedbackSubmitRequest
    from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer

    cits = [
        {
            "claim_id": "c_ai",
            "claim_text": "Google will not use Customer Data to train generative AI models without prior permission.",
            "evidence": "Google will not use Customer Data to train generative AI models without prior permission.",
            "source_title": "Google Workspace – Specific Terms",
            "predicate": "will_not_use_customer_data_for_ai_training_without_permission",
            "trust_score": 0.96,
            "is_canonical": True,
        }
    ]
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="Can Google use our customer data to train its generative AI models?",
        citations=cits,
    )
    assert contract.direct_answer == contract.bottom_line_answer
    assert contract.answer_status == contract.status
    assert contract.confidence is not None
    assert len(contract.suggested_follow_ups) >= 1

    fb = FeedbackSubmitRequest(
        message_id="m1",
        session_id="s1",
        rating="thumbs_down",
        reason_code="missing_citation",
    )
    assert fb.reason_code == "missing_citation"
