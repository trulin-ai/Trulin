import decimal
from types import SimpleNamespace
import uuid
import pytest
from unittest.mock import AsyncMock, MagicMock

from app.db.enums import ClaimStatus
from app.llm.ollama_provider import OllamaProvider, _hash_emb
from app.retrieval.engine import ContextRetrievalEngine, _extract_domain_entities
from app.schemas.chat import QuestionType
from app.schemas.context import ContextQueryRequest
from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer
from app.services.response_planner import ResponsePlanner


def _make_claim(claim_text: str, subject: str = "Refund Policy", doc_title: str = "Microsoft Store Terms"):
    doc_id = uuid.uuid4()
    doc = SimpleNamespace(
        id=doc_id,
        title=doc_title,
        folder=None,
        source_type="pdf",
        workspace_id=None,
    )
    ev = SimpleNamespace(
        document_id=doc_id,
        section="Returns",
        page=1,
        page_number=1,
        text_span=claim_text,
        verbatim_quote=claim_text,
        document=doc,
    )
    return SimpleNamespace(
        id=uuid.uuid4(),
        claim_text=claim_text,
        canonical_text=claim_text,
        subject=subject,
        predicate="must",
        object=claim_text,
        object_value=claim_text,
        modality="MUST",
        polarity="positive",
        condition=None,
        exception_clause=None,
        scope=None,
        content_role="rule",
        domain="retail",
        claim_type="rule",
        is_canonical=True,
        trust_score=0.95,
        status=ClaimStatus.ACTIVE,
        review_status="approved",
        certification_tier="AUTOMATED_CERTIFIED",
        human_approved=True,
        valid_from=None,
        valid_until=None,
        validity_records=[],
        trust_scores=[SimpleNamespace(overall_score=decimal.Decimal("0.9500"))],
        embedding=[1.0, 0.0, 0.0, 0.0],
        embedding_model="nomic-embed-text",
        embedding_dim=4,
        evidence=[ev],
    )


def _make_mock_session(claims):
    session = AsyncMock()
    session.add = MagicMock()
    agent_res = MagicMock()
    agent_res.scalar_one_or_none.return_value = uuid.uuid4()
    claims_result = MagicMock()
    claims_result.scalars.return_value.all.return_value = claims
    empty_result = MagicMock()
    empty_result.scalar_one_or_none.return_value = None
    empty_result.scalars.return_value.all.return_value = []
    empty_result.all.return_value = []
    # Call 1: Agent lookup -> valid UUID; Call 2: Claims query -> claims; Calls 3+: Conflicts/etc -> empty
    session.execute = AsyncMock(side_effect=[agent_res, claims_result, empty_result, empty_result])
    return session


@pytest.mark.asyncio
async def test_cross_domain_firewall_vs_refund_abstains_in_retrieval():
    refund_claim = _make_claim(
        "Customers may request a refund for Microsoft Store digital purchases within 14 days."
    )
    session = _make_mock_session([refund_claim])

    llm = MagicMock()
    llm.emb_model = "nomic-embed-text"
    llm.last_embedding_source = "provider_embedding"
    # Even if cosine similarity is 1.0, domain-entity overlap is zero -> must abstain!
    llm.get_embedding = AsyncMock(return_value=[1.0, 0.0, 0.0, 0.0])
    llm.get_embeddings = AsyncMock(return_value=[[1.0, 0.0, 0.0, 0.0]])

    engine = ContextRetrievalEngine(session=session, llm_provider=llm)
    req = ContextQueryRequest(
        organization_id=uuid.uuid4(),
        agent_id=uuid.uuid4(),
        query="who can approve a production ingress firewall exception",
    )
    res = await engine.query_context(req)
    assert res.context == []
    assert res.relevance_metadata["abstained"] is True
    assert res.relevance_metadata["topical_match"] is False
    assert res.relevance_metadata["abstention_reason"] == "no_relevant_authorized_policy"


def test_cross_domain_firewall_vs_refund_abstains_in_synthesizer():
    citations = [
        {
            "claim_id": "cl_refund_1",
            "claim_text": "Microsoft Store digital goods refunds require proof of purchase within 14 days.",
            "source_title": "Microsoft Store Refund Policy",
            "document_id": str(uuid.uuid4()),
            "trust_score": 0.96,
        }
    ]
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="who can approve a production ingress firewall exception",
        citations=citations,
    )
    assert contract.status == "ABSTAINED"
    assert contract.verification_status == "NO_VERIFIED_RULE"
    assert contract.verified_claims_used == []
    assert contract.relevance is not None
    assert contract.relevance.topical_match is False
    assert contract.relevance.qa_alignment == "unrelated"
    md = PolicyAnswerSynthesizer.render_markdown(contract)
    assert "SUPPORTED BY VERIFIED RULES" not in md
    assert "No policy determination made" in md


def test_generic_words_cannot_satisfy_domain_entity_overlap():
    q_entities = _extract_domain_entities("who can approve a production ingress firewall exception")
    c_entities = _extract_domain_entities("A user can approve an exception in production for refund")
    assert q_entities == {"ingress", "firewall"}
    assert "approve" not in q_entities
    assert "exception" not in q_entities
    assert "production" not in q_entities
    assert (q_entities & c_entities) == set()


@pytest.mark.asyncio
async def test_hash_fallback_is_non_semantic_and_marks_degraded(monkeypatch):
    provider = OllamaProvider()
    provider._embeddings_unavailable = True
    emb = await provider.get_embedding("firewall exception")
    assert len(emb) == provider.embedding_dim
    assert provider.last_embedding_source == "hash_fallback"

    # When hash_fallback is used in retrieval, unrelated queries abstain and degraded flag is set
    refund_claim = _make_claim("Refunds apply to digital subscriptions.")
    refund_claim.embedding = _hash_emb(refund_claim.claim_text, provider.embedding_dim)
    session = _make_mock_session([refund_claim])
    engine = ContextRetrievalEngine(session=session, llm_provider=provider)
    req = ContextQueryRequest(
        organization_id=uuid.uuid4(),
        agent_id=uuid.uuid4(),
        query="who can approve a production ingress firewall exception",
    )
    res = await engine.query_context(req)
    assert res.context == []
    assert res.relevance_metadata["retrieval_degraded"] is True
    assert res.relevance_metadata["embedding_source"] == "hash_fallback"

    # Under degraded retrieval without full concept-anchor coverage, abstain completely (never leak operative rules)
    contract_abstain = PolicyAnswerSynthesizer.synthesize_structured(
        query="What is the SLA uptime guarantee for enterprise cloud?",
        citations=[{
            "claim_id": "cl_ref_2",
            "claim_text": "Enterprise cloud tiers include 24/7 support.",
            "source_title": "Cloud Policy",
            "document_id": str(uuid.uuid4()),
            "trust_score": 0.95,
        }],
        retrieval_relevance={"retrieval_degraded": True, "embedding_source": "hash_fallback"},
    )
    assert contract_abstain.status == "ABSTAINED"
    assert contract_abstain.verified_claims_used == []

    # When all concept anchors are present under degraded retrieval, mark PARTIAL / PARTIALLY_GROUNDED
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="What is the refund window for digital subscriptions?",
        citations=[{
            "claim_id": "cl_ref_3",
            "claim_text": "The refund window for digital subscriptions is 30 days from purchase.",
            "source_title": "Subscription Policy",
            "document_id": str(uuid.uuid4()),
            "trust_score": 0.95,
        }],
        retrieval_relevance={"retrieval_degraded": True, "embedding_source": "hash_fallback"},
    )
    assert contract.status == "PARTIAL"
    assert contract.verification_status == "PARTIALLY_GROUNDED"


@pytest.mark.asyncio
async def test_one_word_generic_query_does_not_bypass_relevance():
    refund_claim = _make_claim("Customers may request a refund within 14 days.")
    session = _make_mock_session([refund_claim])
    llm = MagicMock()
    llm.emb_model = "nomic-embed-text"
    llm.last_embedding_source = "provider_embedding"
    llm.get_embedding = AsyncMock(return_value=[1.0, 0.0, 0.0, 0.0])
    llm.get_embeddings = AsyncMock(return_value=[[1.0, 0.0, 0.0, 0.0]])

    engine = ContextRetrievalEngine(session=session, llm_provider=llm)
    for one_word in ["policy", "approve", "firewall"]:
        session_i = _make_mock_session([refund_claim])
        engine_i = ContextRetrievalEngine(session=session_i, llm_provider=llm)
        req = ContextQueryRequest(
            organization_id=uuid.uuid4(),
            agent_id=uuid.uuid4(),
            query=one_word,
        )
        res = await engine_i.query_context(req)
        assert res.context == [], f"1-word query '{one_word}' should not bypass relevance"


def test_approval_authority_without_approver_role_abstains():
    qtype = ResponsePlanner.classify_question_type(
        query="who can approve a production ingress firewall exception",
        citations=[{"claim_text": "Production ingress firewall exceptions require justification."}],
    )
    assert qtype == QuestionType.APPROVAL_AUTHORITY

    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="who can approve a production ingress firewall exception",
        citations=[
            {
                "claim_id": "cl_fw_1",
                "claim_text": "Production ingress firewall exceptions require a documented business justification.",
                "source_title": "Network Security Standard",
                "document_id": str(uuid.uuid4()),
                "trust_score": 0.94,
            }
        ],
    )
    assert contract.status == "ABSTAINED"
    assert contract.verification_status == "NO_VERIFIED_RULE"
    assert contract.relevance is not None
    assert contract.relevance.abstention_reason == "approval_authority_not_established"


def test_approval_authority_with_approver_role_answers():
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="who can approve a production ingress firewall exception",
        citations=[
            {
                "claim_id": "cl_fw_2",
                "claim_text": "Production ingress firewall exceptions must be approved by the CISO or Security Team prior to deployment.",
                "source_title": "Network Security Standard",
                "document_id": str(uuid.uuid4()),
                "trust_score": 0.97,
            }
        ],
    )
    assert contract.status == "ANSWERED"
    assert contract.verification_status == "VERIFIED"
    assert contract.relevance is not None
    assert contract.relevance.qa_alignment == "aligned"
    assert len(contract.verified_claims_used) == 1


def test_valid_in_domain_refund_query_still_succeeds():
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="What is the return window for Microsoft Store digital purchases?",
        citations=[
            {
                "claim_id": "cl_ref_ok",
                "claim_text": "Microsoft Store digital purchases may be returned within 14 days from purchase.",
                "source_title": "Microsoft Store Terms",
                "document_id": str(uuid.uuid4()),
                "trust_score": 0.98,
            }
        ],
    )
    assert contract.status == "ANSWERED"
    assert contract.verification_status == "VERIFIED"
    assert contract.relevance is not None
    assert contract.relevance.topical_match is True


def test_p1_wording_safeguards_duplicate_words_and_fragments():
    cleaned = PolicyAnswerSynthesizer.clean_claim_text("You'll refund refund need {{USER_NAME}} [TBD] to submit.")
    assert "refund refund" not in cleaned
    assert "{{USER_NAME}}" not in cleaned
    assert "[TBD]" not in cleaned

    repaired = PolicyAnswerSynthesizer.validate_and_sanitize_wording(
        'and "unclosed quote and.',
        fallback_excerpt="Customers must submit a valid refund request within 14 days.",
    )
    assert repaired == "Customers must submit a valid refund request within 14 days."


def test_p1_render_markdown_abstention_never_renders_verified_or_operative():
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="who can approve a production ingress firewall exception",
        citations=[],
    )
    md = PolicyAnswerSynthesizer.render_markdown(contract)
    assert "No policy determination made" in md
    assert "SUPPORTED BY VERIFIED RULES" not in md
    assert "Conditions & Exceptions" not in md


@pytest.mark.asyncio
async def test_vpn_public_wifi_vs_human_rights_licensing_outsourcing_abstains():
    hr_claim = _make_claim(
        "Employees can report compliance concerns through managers or HR Business Partners.",
        subject="Human Rights Policy",
        doc_title="Global Human Rights Report",
    )
    outsourcing_claim = _make_claim(
        "Remote workers and external service providers must follow general IT outsourcing agreements.",
        subject="IT Outsourcing",
        doc_title="IT Outsourcing Policy",
    )
    session = _make_mock_session([hr_claim, outsourcing_claim])

    llm = MagicMock()
    llm.emb_model = "nomic-embed-text"
    llm.last_embedding_source = "provider_embedding"
    llm.get_embedding = AsyncMock(return_value=[1.0, 0.0, 0.0, 0.0])
    llm.get_embeddings = AsyncMock(return_value=[[1.0, 0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]])

    engine = ContextRetrievalEngine(session=session, llm_provider=llm)
    req = ContextQueryRequest(
        organization_id=uuid.uuid4(),
        agent_id=uuid.uuid4(),
        query="Can remote employees work from public Wi-Fi without VPN?",
    )
    res = await engine.query_context(req)
    assert res.context == []
    assert res.relevance_metadata["abstained"] is True
    assert res.relevance_metadata["topical_match"] is False


def test_claim_quality_gate_rejects_malformed_interleaved_pdf_text():
    from app.services.claim_quality_gate import ClaimQualityGate

    malformed = (
        "Employees can also make a distributed to workers in a simple and report through "
        "managers, HR Business comprehensible language workers can Partners, the Global Compliance and understand."
    )
    res = ClaimQualityGate.validate(malformed)
    assert res.is_coherent is False
    assert res.reason == "interleaved_column_artifact"

    # Passing malformed text to PolicyAnswerSynthesizer must abstain with zero operative claims
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="Can remote employees work from public Wi-Fi without VPN?",
        citations=[
            {
                "claim_id": "cl_malformed_1",
                "claim_text": malformed,
                "source_title": "Human Rights Report",
                "document_id": str(uuid.uuid4()),
                "trust_score": 0.90,
            }
        ],
    )
    assert contract.status == "ABSTAINED"
    assert contract.verification_status == "NO_VERIFIED_RULE"
    assert contract.verified_claims_used == []
    assert contract.relevance is not None
    assert contract.relevance.abstention_reason == "malformed_claim_evidence"


def test_action_assessment_without_normative_rule_abstains():
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="Can remote employees work from public Wi-Fi without VPN?",
        citations=[
            {
                "claim_id": "cl_vpn_context_only",
                "claim_text": "The IT department maintains VPN and Wi-Fi infrastructure for corporate offices.",
                "source_title": "IT Overview",
                "document_id": str(uuid.uuid4()),
                "trust_score": 0.92,
            }
        ],
    )
    assert contract.status == "ABSTAINED"
    assert contract.verification_status == "NO_VERIFIED_RULE"
    assert contract.relevance is not None
    assert contract.relevance.abstention_reason == "behavior_permission_not_established"


def test_valid_in_domain_vpn_policy_passes_all_gates():
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="Can remote employees work from public Wi-Fi without VPN?",
        citations=[
            {
                "claim_id": "cl_vpn_ok",
                "claim_text": "Remote employees must not connect to public Wi-Fi without an active corporate VPN.",
                "source_title": "Remote Access Security Policy",
                "document_id": str(uuid.uuid4()),
                "trust_score": 0.98,
            }
        ],
    )
    assert contract.status == "ANSWERED"
    assert contract.verification_status == "VERIFIED"
    assert contract.relevance is not None
    assert contract.relevance.topical_match is True
    assert len(contract.verified_claims_used) == 1


@pytest.mark.asyncio
async def test_fragment_about_supplier_self_assessment_returns_clarification_needed():
    from app.services.input_understanding import InputUnderstandingService

    fragment = "suppliers required to complete self-assessment questionnaire qualified third [party] 555 improvement actions"
    analysis = InputUnderstandingService.analyze(fragment)
    assert analysis.input_type == "policy_fragment"
    assert "supplier_assessment" in analysis.detected_topics
    assert analysis.clarification_needed is True
    assert "555" not in analysis.retrieval_query
    assert "[" not in analysis.retrieval_query

    # Even with supplier claims in retrieval, fragment triggers CLARIFICATION_NEEDED (not blanket abstention or unsupported synthesis)
    supplier_claim = _make_claim(
        "Suppliers are required to complete a self-assessment questionnaire conducted by a qualified third party.",
        subject="Supplier Assessment",
        doc_title="Supplier Governance Policy",
    )
    session = _make_mock_session([supplier_claim])
    llm = MagicMock()
    llm.emb_model = "nomic-embed-text"
    llm.last_embedding_source = "provider_embedding"
    llm.get_embedding = AsyncMock(return_value=[1.0, 0.0, 0.0, 0.0])
    llm.get_embeddings = AsyncMock(return_value=[[1.0, 0.0, 0.0, 0.0]])

    engine = ContextRetrievalEngine(session=session, llm_provider=llm)
    res = await engine.query_context(
        ContextQueryRequest(
            organization_id=uuid.uuid4(),
            agent_id=uuid.uuid4(),
            query=analysis.retrieval_query,
        )
    )
    assert len(res.context) == 1
    assert "supplier_assessment" in res.relevance_metadata["detected_topics"]

    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query=fragment,
        citations=[{"claim_id": "cl_sup_1", "claim_text": supplier_claim.claim_text, "source_title": "Supplier Governance Policy", "document_id": str(uuid.uuid4()), "trust_score": 0.96}],
        retrieval_relevance=res.relevance_metadata,
        input_analysis=analysis,
    )
    assert contract.status == "CLARIFICATION_NEEDED"
    assert contract.verification_status == "CLARIFICATION_NEEDED"
    assert contract.verified_claims_used == []
    assert contract.conditions == []
    assert contract.exceptions == []
    assert len(contract.suggested_questions) >= 2
    md = PolicyAnswerSynthesizer.render_markdown(contract)
    assert "Clarification Needed" in md
    assert "SUPPORTED BY VERIFIED RULES" not in md


def test_clean_supplier_assessment_question_answers_from_verified_claims():
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="Are suppliers required to complete a self-assessment questionnaire?",
        citations=[
            {
                "claim_id": "cl_sup_2",
                "claim_text": "Suppliers must complete an annual self-assessment questionnaire conducted by a qualified third party.",
                "source_title": "Supplier Governance Policy",
                "document_id": str(uuid.uuid4()),
                "trust_score": 0.97,
            }
        ],
    )
    assert contract.status == "ANSWERED"
    assert contract.verification_status == "VERIFIED"
    assert len(contract.verified_claims_used) == 1


def test_supplier_question_with_no_supplier_policy_abstains():
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="Are suppliers required to complete a self-assessment questionnaire?",
        citations=[
            {
                "claim_id": "cl_ref_unrelated",
                "claim_text": "Microsoft Store digital purchases may be refunded within 14 days.",
                "source_title": "Microsoft Store Terms",
                "document_id": str(uuid.uuid4()),
                "trust_score": 0.96,
            }
        ],
    )
    assert contract.status == "ABSTAINED"
    assert contract.verification_status == "NO_VERIFIED_RULE"
    assert contract.verified_claims_used == []


@pytest.mark.asyncio
async def test_concept_group_coverage_matches_supplier_synonyms():
    vendor_claim = _make_claim(
        "All third-party vendors must submit an annual assessment questionnaire and track corrective action items.",
        subject="Vendor Risk",
        doc_title="Third-Party Risk Policy",
    )
    session = _make_mock_session([vendor_claim])
    llm = MagicMock()
    llm.emb_model = "nomic-embed-text"
    llm.last_embedding_source = "provider_embedding"
    llm.get_embedding = AsyncMock(return_value=[1.0, 0.0, 0.0, 0.0])
    llm.get_embeddings = AsyncMock(return_value=[[1.0, 0.0, 0.0, 0.0]])

    engine = ContextRetrievalEngine(session=session, llm_provider=llm)
    res = await engine.query_context(
        ContextQueryRequest(
            organization_id=uuid.uuid4(),
            agent_id=uuid.uuid4(),
            query="What remediation or improvement actions are required after a supplier self-assessment?",
        )
    )
    assert len(res.context) == 1
    assert "supplier_assessment" in res.relevance_metadata["detected_topics"]


def test_microsoft_365_question_is_clean_question_and_refund_conditions_answer():
    from app.services.input_understanding import InputUnderstandingService
    from app.services.claim_quality_gate import ClaimQualityGate

    q1 = "Am I eligible for a Microsoft 365 subscription refund?"
    analysis = InputUnderstandingService.analyze(q1)
    assert analysis.input_type == "clean_question"
    assert analysis.clarification_needed is False
    assert "365" in analysis.retrieval_query

    q2 = "What conditions apply to a refund request?"
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query=q2,
        citations=[
            {
                "claim_id": "cl_ref_cond",
                "claim_text": "You can cancel your subscription before your first recurring billing date to request a refund.",
                "source_title": "Microsoft Subscription Refund Policy",
                "document_id": str(uuid.uuid4()),
                "trust_score": 0.95,
            }
        ],
        retrieval_relevance={"retrieval_degraded": True, "embedding_source": "hash_fallback"},
    )
    assert contract.status == "PARTIAL"
    assert contract.verification_status == "PARTIALLY_GROUNDED"

    # Malformed heading-stitched claim "Status of a Items..." must be rejected by ClaimQualityGate
    bad_claim = "Status of a Items that may be eligible for a return, refund, or exchange include return and physical goods like a Surface."
    cq = ClaimQualityGate.validate(bad_claim)
    assert cq.is_coherent is False
    assert cq.reason == "interleaved_column_artifact"
