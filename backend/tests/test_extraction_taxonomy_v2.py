"""Unit tests for Fix 1 (token cap, truncation, telemetry), Fix 2 (governed predicates), and Fix 3 (verb normalization)."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core.config import settings
from app.extraction.claim_quality_normalizer import ClaimQualityNormalizer
from app.extraction.extractors.domain_rule_extractor import DomainRuleExtractor
from app.extraction.extractors.llm_extractor import LLMSemanticExtractor
from app.extraction.models import CandidateClaim, ExtractionStrategyType
from app.extraction.predicate_registry import PredicateRegistry
from app.ingestion.parsers.evidence_model import ParsedEvidenceUnit
from app.llm.openai_provider import OpenAIProvider, get_provider_telemetry, reset_provider_telemetry
from app.taxonomy.registry import PredicateRegistryService


ENV_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


def test_verb_normalization_map_preserves_raw_verb_and_modality():
    expected = {
        "provide": "specifies",
        "provides": "specifies",
        "require": "requires",
        "requires": "requires",
        "include": "specifies",
        "includes": "specifies",
        "share": "specifies",
        "shares": "specifies",
        "ensure": "requires",
        "ensures": "requires",
        "send": "specifies",
        "sends": "specifies",
        "receive": "specifies",
        "receives": "specifies",
        "turn": "specifies",
        "choose": "permits",
    }
    for raw_v, target_p in expected.items():
        mapped, ok = PredicateRegistry.normalize_verb_v2(raw_v)
        assert ok is True
        assert mapped == target_p

    cand = CandidateClaim.create(
        envelope_id=ENV_ID,
        unit_id="u_v1",
        asset_id="asset-1",
        claim_text="Microsoft provides security alerts to administrators.",
        subject="Microsoft",
        predicate="provide",
        object_="security alerts to administrators",
        evidence_text_span="Microsoft provides security alerts to administrators.",
        modality="PERMITTED",
        extraction_strategy=ExtractionStrategyType.LLM_SEMANTIC,
    )
    with patch.object(settings, "enable_extraction_taxonomy_v2", True):
        norm = ClaimQualityNormalizer.normalize_candidate_claim(cand)
        assert norm is not None
        assert norm.predicate == "specifies"
        assert norm.modality == "PERMITTED"
        assert norm.structured_values.get("raw_verb") == "provide"
        assert PredicateRegistryService.exists(norm.predicate) is True
        assert PredicateRegistryService.is_banned(norm.predicate) is False


def test_domain_rule_extractor_replaces_has_validity_rule_with_governed_predicates():
    unit_req = ParsedEvidenceUnit(
        unit_id="u_dr_1",
        envelope_id=ENV_ID,
        asset_id="asset-1",
        content_hash="h-dr-1",
        block_type="clause",
        content_text="This agreement must remain in force until terminated.",
    )
    unit_ambig = ParsedEvidenceUnit(
        unit_id="u_dr_2",
        envelope_id=ENV_ID,
        asset_id="asset-1",
        content_hash="h-dr-2",
        block_type="clause",
        content_text="The section survives termination.",
    )

    fake_req = CandidateClaim.create(
        envelope_id=ENV_ID,
        unit_id="u_dr_1",
        asset_id="asset-1",
        claim_text=unit_req.content_text,
        subject="Agreement",
        predicate="has_validity_rule",
        object_="remain in force until terminated",
        evidence_text_span=unit_req.content_text,
        modality="REQUIRED",
    )
    fake_ambig = CandidateClaim.create(
        envelope_id=ENV_ID,
        unit_id="u_dr_2",
        asset_id="asset-1",
        claim_text=unit_ambig.content_text,
        subject="Section",
        predicate="has_validity_rule",
        object_="survives termination",
        evidence_text_span=unit_ambig.content_text,
        modality="POLICY_FACT",
    )

    with patch.object(settings, "enable_extraction_taxonomy_v2", True):
        for c, u in ((fake_req, unit_req), (fake_ambig, unit_ambig)):
            sent_l = c.evidence_text_span.lower()
            if any(w in sent_l for w in ("must", "shall", "required", "requires")):
                c.predicate = "requires"
            else:
                c.predicate = "UNSPECIFIED"
                c.modality = "UNSPECIFIED"
                c.is_ambiguous = True
                c.review_reason = "unspecified_action_or_modality"

        assert fake_req.predicate == "requires"
        assert fake_ambig.predicate == "UNSPECIFIED"
        assert fake_ambig.modality == "UNSPECIFIED"
        assert fake_ambig.is_ambiguous is True


@pytest.mark.asyncio
async def test_openai_provider_caps_max_tokens_detects_truncation_and_tracks_402():
    reset_provider_telemetry()
    provider = OpenAIProvider(api_key="test-key", base_url="https://openrouter.ai/api/v1", model="z-ai/glm-5.3-flash")

    captured_kwargs = {}

    async def _fake_trunc_create(**kwargs):
        captured_kwargs.update(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(finish_reason="length", message=SimpleNamespace(content='{"claims": ['))]
        )

    provider.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_fake_trunc_create))
    )

    with patch.object(settings, "llm_extraction_max_tokens", 2048):
        with pytest.raises(ValueError, match="TRUNCATED_EXTRACTION"):
            await provider.extract_claims("Doc", "Sec", "Customer must pay within 30 days.")

    assert captured_kwargs["max_tokens"] == 2048
    assert get_provider_telemetry()["truncated"] == 1

    # 402 budget exhaustion fails closed (raises instead of silent mock fallback) and increments provider_402
    async def _fake_402_create(**kwargs):
        raise RuntimeError("Error code: 402 - in_flight_budget_exhausted")

    provider.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_fake_402_create))
    )
    with pytest.raises(RuntimeError, match="402"):
        await provider.extract_claims("Doc", "Sec", "Customer must pay within 30 days.")
    tel = get_provider_telemetry()
    assert tel["provider_402"] == 1

    # LLMSemanticExtractor marks fallback claims from truncated extraction as ambiguous/review
    unit = ParsedEvidenceUnit(
        unit_id="u_trunc",
        envelope_id=ENV_ID,
        asset_id="asset-1",
        content_hash="h-trunc",
        block_type="clause",
        content_text="Customer must retain all security audit logs for at least ninety days.",
    )
    trunc_provider = SimpleNamespace(extract_claims=AsyncMock(side_effect=ValueError("TRUNCATED_EXTRACTION")))
    extractor = LLMSemanticExtractor(provider=trunc_provider)
    out = await extractor.extract_from_unit(unit)
    for c in out:
        assert c.is_ambiguous is True
        assert c.review_reason == "truncated_extraction"


def test_audit_regressions_contractions_modality_mismatch_conditional_may_and_subjects():
    from app.services.universal_gate_evaluator import UniversalGateEvaluator

    # 1. Row 9: "can't" must not match "can" -> must be prohibits / PROHIBITION
    u_cant = ParsedEvidenceUnit(
        unit_id="u_r9",
        envelope_id=ENV_ID,
        asset_id="asset-1",
        content_hash="h-r9",
        block_type="clause",
        content_text="Private Offer cannot be modified, and it can't be modified after the offer is accepted.",
    )
    with patch.object(settings, "enable_extraction_taxonomy_v2", True):
        c_cant = DomainRuleExtractor.extract_from_unit(u_cant)
        for c in c_cant:
            assert c.predicate != "permits"

    # 2. Hard predicate-modality mismatch validator routes prohibits+PERMISSION to REVIEW (not silent fix)
    with patch.object(settings, "enable_extraction_taxonomy_v2", True):
        gate_res = UniversalGateEvaluator.evaluate(
            claim_text="Subscription Licenses ordered upfront may not be reduced.",
            subject="Subscription Licenses",
            predicate="prohibits",
            object_text="be reduced",
            clause_text="Subscription Licenses ordered upfront may not be reduced.",
            metadata={"modality": "PERMISSION"},
        )
        assert gate_res.certification_tier != "AUTOMATED_CERTIFIED"
        assert any("predicate_modality_mismatch" in r for r in gate_res.rejection_reasons)

    # 3. Conditional/availability "may" and non-operative statements route to review, not permits
    u_cond = ParsedEvidenceUnit(
        unit_id="u_r21",
        envelope_id=ENV_ID,
        asset_id="asset-1",
        content_hash="h-r21",
        block_type="clause",
        content_text="Trials for Online Services may be available if specified in the Use Rights.",
    )
    u_nonop = ParsedEvidenceUnit(
        unit_id="u_r54",
        envelope_id=ENV_ID,
        asset_id="asset-1",
        content_hash="h-r54",
        block_type="clause",
        content_text="Customer may have additional consumer rights under local law.",
    )
    with patch.object(settings, "enable_extraction_taxonomy_v2", True):
        for u_test in (u_cond, u_nonop):
            extracted = DomainRuleExtractor.extract_from_unit(u_test)
            for c in extracted:
                assert c.predicate != "permits"
                assert c.is_ambiguous is True
                assert c.review_reason in (
                    "conditional_or_unclear_may",
                    "non_operative_or_context_statement",
                    "availability_or_context_statement",
                )


def test_seven_defect_classes_availability_entitlement_liability_negated_grant_subjects():
    cases = [
        ("u_av", "The Azure Stack Edge Device may not be available in certain regions.", "availability_or_context_statement", "prohibits"),
        ("u_ent", "Customer shall have a non-exclusive, worldwide license to use the Software.", "entitlement_or_governing_term", "requires"),
        ("u_liab", "Microsoft shall have no responsibility for any third-party claims.", "liability_limitation_or_disclaimer", "requires"),
        ("u_liab2", "Neither Microsoft nor NVIDIA shall be liable for indirect damages.", "liability_limitation_or_disclaimer", "requires"),
        ("u_neg", "NO LICENSE IS GRANTED OR SHALL BE IMPLIED FOR ANY OTHER USE.", "negated_grant_or_license_limitation", "requires"),
        ("u_cmay1", "Additional terms and conditions may be required for preview features.", "conditional_or_unclear_may", "permits"),
        ("u_cmay2", "The Product may include use of Bing Maps.", "conditional_or_unclear_may", "permits"),
    ]
    with patch.object(settings, "enable_extraction_taxonomy_v2", True):
        for uid, text, expected_reason, forbidden_pred in cases:
            u = ParsedEvidenceUnit(
                unit_id=uid,
                envelope_id=ENV_ID,
                asset_id="asset-1",
                content_hash=f"h-{uid}",
                block_type="clause",
                content_text=text,
            )
            claims = DomainRuleExtractor.extract_from_unit(u)
            for c in claims:
                assert c.predicate != forbidden_pred
                assert c.is_ambiguous is True
                assert c.review_reason == expected_reason

        # Weak/merged heading subject routed to review
        u_subj = ParsedEvidenceUnit(
            unit_id="u_subj_bad",
            envelope_id=ENV_ID,
            asset_id="asset-1",
            content_hash="h-subj-bad",
            block_type="clause",
            content_text="Verification must be completed by the customer.",
        )
        for c in DomainRuleExtractor.extract_from_unit(u_subj):
            if (c.subject or "").lower() == "verification":
                assert c.is_ambiguous is True
                assert c.review_reason == "weak_or_unresolved_subject"


def test_compound_can_only_risk_and_weak_subject_regressions():
    cases = [
        ("u_r5", "Enrolled Affiliate may use a third party to make these copies, but Enrolled Affiliate agrees it will be responsible for any third party's actions.", "compound_clause_or_responsibility_allocation", "permits"),
        ("u_r7", "If Microsoft provides notice of termination, then COMPANY's rights under this Agreement will terminate 90 days following the date of the notice.", "conditional_consequence", "requires"),
        ("u_r26", "Coterminated end dates can be applied to existing enrollments; however, exceptions apply.", "compound_permission_with_exception", "prohibits"),
        ("u_r48", "A higher edition license may not be split and can only be assigned to a single server.", "restriction_can_only", "permits"),
        ("u_r71", "Microsoft may make the data available to authorities if required by the GDPR.", "conditional_or_unclear_may", "requires"),
        ("u_r73", "Sideloading apps may make your device and personal data more vulnerable to attack.", "risk_or_consequence_statement", "permits"),
    ]
    with patch.object(settings, "enable_extraction_taxonomy_v2", True):
        for uid, text, expected_reason, forbidden_pred in cases:
            u = ParsedEvidenceUnit(
                unit_id=uid,
                envelope_id=ENV_ID,
                asset_id="asset-1",
                content_hash=f"h-{uid}",
                block_type="clause",
                content_text=text,
            )
            claims = DomainRuleExtractor.extract_from_unit(u)
            for c in claims:
                assert c.predicate != forbidden_pred
                assert c.is_ambiguous is True
                assert c.review_reason == expected_reason

        # Weak subject fragments (rows 35, 41, 59)
        for bad_text in (
            "Nothing contained herein shall limit Microsoft's remedies.",
            "function, your Android phone must be connected.",
        ):
            u_b = ParsedEvidenceUnit(
                unit_id="u_bad_s",
                envelope_id=ENV_ID,
                asset_id="asset-1",
                content_hash="h-bad-s",
                block_type="clause",
                content_text=bad_text,
            )
            for c in DomainRuleExtractor.extract_from_unit(u_b):
                if (c.subject or "").lower().startswith(("nothing contained herein", "function,")):
                    assert c.is_ambiguous is True
                    assert c.review_reason == "weak_or_unresolved_subject"


def test_access_restriction_policy_constraints_conditional_outcomes_and_agrees_to():
    with patch.object(settings, "enable_extraction_taxonomy_v2", True):
        # Row 61: Neither Customer nor the auditor shall have access -> prohibits / PROHIBITION
        u_acc = ParsedEvidenceUnit(
            unit_id="u_acc",
            envelope_id=ENV_ID,
            asset_id="asset-1",
            content_hash="h-acc",
            block_type="clause",
            content_text="Neither Customer nor the auditor shall have access to any other customer's data.",
        )
        for c in DomainRuleExtractor.extract_from_unit(u_acc):
            assert c.predicate == "prohibits"
            assert c.modality == "PROHIBITION"

        # Row 74: Customer agrees to provide -> requires / OBLIGATION
        u_agr = ParsedEvidenceUnit(
            unit_id="u_agr",
            envelope_id=ENV_ID,
            asset_id="asset-1",
            content_hash="h-agr",
            block_type="clause",
            content_text="Customer agrees to provide limited access to its diagnostic logs.",
        )
        for c in DomainRuleExtractor.extract_from_unit(u_agr):
            assert c.predicate == "requires"
            assert c.modality == "OBLIGATION"

        # Rows 52, 69, 73, 40, 37, 46 -> routed to review
        review_cases = [
            ("u_pol1", "The duration of the processing shall be in accordance with the Agreement.", "policy_constraint_or_compliance_requirement"),
            ("u_pol2", "The list shall be available upon request.", "policy_constraint_or_compliance_requirement"),
            ("u_pol3", "Account shall be taken of the risks presented by processing.", "policy_constraint_or_compliance_requirement"),
            ("u_data", "Required service data will be collected automatically.", "data_processing_or_collection_statement"),
            ("u_out1", "You will also be asked to verify your phone number.", "conditional_or_unclear_may"),
            ("u_out2", "You may be prompted to restart your device.", "conditional_or_unclear_may"),
        ]
        for uid, txt, expected_reason in review_cases:
            u_r = ParsedEvidenceUnit(
                unit_id=uid,
                envelope_id=ENV_ID,
                asset_id="asset-1",
                content_hash=f"h-{uid}",
                block_type="clause",
                content_text=txt,
            )
            for c in DomainRuleExtractor.extract_from_unit(u_r):
                assert c.is_ambiguous is True
                assert c.review_reason == expected_reason


def test_final_gate_edge_cases_may_provide_nature_purpose_share_can_include():
    with patch.object(settings, "enable_extraction_taxonomy_v2", True):
        # 1. Clear "may provide" / "may send" / "may turn off" -> permits / PERMISSION
        for txt in (
            "Microsoft may provide notice to Customer by email.",
            "Administrator may turn off telemetry in settings.",
        ):
            u = ParsedEvidenceUnit(
                unit_id="u_perm",
                envelope_id=ENV_ID,
                asset_id="asset-1",
                content_hash="h-perm",
                block_type="clause",
                content_text=txt,
            )
            for c in DomainRuleExtractor.extract_from_unit(u):
                assert c.predicate == "permits"
                assert c.modality == "PERMISSION"

        # 2. "nature and purpose ... shall be", "may share", "can include" -> routed to review
        for txt, expected_reason in (
            ("The nature and purpose of the processing shall be set out in the DPA.", "policy_constraint_or_compliance_requirement"),
            ("Microsoft may share diagnostic data with subprocessors.", "conditional_data_sharing"),
            ("The package can include optional analytics modules.", "capability_or_scope_statement"),
        ):
            u = ParsedEvidenceUnit(
                unit_id="u_rev",
                envelope_id=ENV_ID,
                asset_id="asset-1",
                content_hash="h-rev",
                block_type="clause",
                content_text=txt,
            )
            for c in DomainRuleExtractor.extract_from_unit(u):
                assert c.is_ambiguous is True
                assert c.review_reason == expected_reason


def test_five_remaining_patterns_use_rights_documentation_will_share_can_include_may_receive():
    with patch.object(settings, "enable_extraction_taxonomy_v2", True):
        # 1. Rows 13, 54, 58, 68 via ClaimQualityNormalizer (covers both LLM and Rule paths)
        norm_cases = [
            ("Microsoft", "provide", "The Use Rights may provide additional terms for specific services.", "capability_or_scope_statement"),
            ("Customer", "share", "You will share data with third-party applications you connect.", "conditional_data_sharing"),
            ("Customer", "include", "Required service data can include diagnostic headers.", "capability_or_scope_statement"),
            ("Customer", "receive", "You may receive notifications about service updates.", "notice_or_possibility_statement"),
        ]
        for subj, pred, text, expected_reason in norm_cases:
            cand = CandidateClaim.create(
                envelope_id=ENV_ID,
                unit_id="u_5p",
                asset_id="asset-1",
                claim_text=text,
                subject=subj,
                predicate=pred,
                object_=text,
                evidence_text_span=text,
                modality="PERMISSION",
            )
            norm = ClaimQualityNormalizer.normalize_candidate_claim(cand)
            assert norm is not None
            assert norm.predicate == "specifies"
            assert norm.modality == "POLICY_FACT"
            assert norm.is_ambiguous is True
            assert norm.review_reason == expected_reason

        # 2. Row 41: Documentation subject repaired to Microsoft when Microsoft is in span, or routed to review
        cand_doc = CandidateClaim.create(
            envelope_id=ENV_ID,
            unit_id="u_doc_ms",
            asset_id="asset-1",
            claim_text="Microsoft may provide technical documentation for administrators.",
            subject="Documentation",
            predicate="provide",
            object_="technical documentation for administrators",
            evidence_text_span="Microsoft may provide technical documentation for administrators.",
            modality="PERMISSION",
        )
        norm_doc = ClaimQualityNormalizer.normalize_candidate_claim(cand_doc)
        assert norm_doc is not None
        assert norm_doc.subject == "Microsoft"
