"""Integration test for Folder-Specific Golden Question Evaluation Framework.

Seeds an isolated Google Cloud folder corpus in PostgreSQL (including the
Google Maps Platform Terms Of Service governing-law distractor), runs the
36-question google_cloud_golden.json suite through ChatService with
MockLLMProvider, and verifies:
1. gcp-refund-governing-001 passes (abstains / 0 citations, never cites
   Google Maps Platform Terms Of Service).
2. All 6 negative/abstention/clarification questions abstain cleanly (1.0).
3. Polarity accuracy is 1.0 and duplicate citation rate is 0.0.
4. Folder-level metrics meet quality gates.
"""

from __future__ import annotations

import decimal
import json
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import delete

from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus, ConflictStatus, RecordStatus, UserRole
from app.db.models.claim import Claim
from app.db.models.claim_conflict import ClaimConflict
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.claim_trust_score import ClaimTrustScore
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User
from app.llm.mock_provider import MockLLMProvider
from app.services.chat_service import ChatService
from tests.eval.folder_golden_eval import evaluate_folder_golden_set


GOLDEN_PATH = Path(__file__).resolve().parents[1] / "eval" / "golden_sets" / "google_cloud_golden.json"


# (hex8_prefix, document_title, section, subject, predicate, claim_text)
SEEDED_CLAIMS: list[tuple[str, str, str, str, str, str]] = [
    (
        "97f3ad3e",
        "Google Cloud Platform Terms Of Service",
        "Billing and refunds",
        "Google",
        "will_issue_refunds_solely_as_service_credits",
        "Refunds given by Google for billing inaccuracies will only be in the form of credit for the Services.",
    ),
    (
        "c94c35b3",
        "Google Cloud Platform Terms Of Service",
        "Payment",
        "Customer",
        "must_pay_in_invoice_currency",
        "Customer must pay all Fees in the currency stated in the bill or invoice.",
    ),
    (
        "bd82cb74",
        "Google Cloud Platform Terms Of Service",
        "Changes to Services",
        "Google",
        "will_notify_30_days_in_advance",
        "Google will notify Customer at least 30 days in advance of any changes to GWS, Looker, or Cloud Identity Services.",
    ),
    (
        "4f325f45",
        "Google Cloud Platform Terms Of Service",
        "Deprecation",
        "Google",
        "must_notify_before_discontinuation",
        "Google must notify Customer at least 12 months before discontinuing any Service or associated material functionality.",
    ),
    (
        "a1b2c301",
        "Google Cloud Platform Terms Of Service",
        "Limitation of Liability",
        "Google",
        "limits_free_service_liability",
        "Google's total aggregate Liability for damages arising out of or related to Services or Software provided free of charge is limited to $5,000.",
    ),
    (
        "a1b2c302",
        "Google Cloud Platform Terms Of Service",
        "Subcontracting",
        "Google",
        "remains_liable_for_subcontractors",
        "Google remains liable to Customer for any subcontracted obligations.",
    ),
    (
        "17cc3fdf",
        "Data deletion on Google Cloud",
        "Media Sanitization",
        "Google",
        "must_store_and_destroy_media",
        "Storage media that cannot be erased is stored securely until physically destroyed.",
    ),
    (
        "32ac4e0e",
        "Data deletion on Google Cloud",
        "Media Sanitization",
        "Google",
        "recycles_retired_disks",
        "Retired disks are recycled at a secure facility.",
    ),
    (
        "c4b96024",
        "Google security overview",
        "Access Controls",
        "Support personnel and engineers",
        "requires_explicit_customer_approval",
        "Support personnel and engineers require explicit approval from the customer to access data when Access Approval is enabled.",
    ),
    (
        "a1b2c303",
        "Google Workspace – Specific Terms",
        "Pre-GA Offerings",
        "Google",
        "may_use_customer_test_data",
        "Google may use Customer Test Data to provide, test, analyse, develop and improve Pre-GA Offerings and related Google products and services.",
    ),
    (
        "45a409e1",
        "Google Cloud Platform Terms Of Service",
        "Payment",
        "Customer",
        "must_pay_by_payment_due_date",
        "If Customer pays by invoice, Customer must pay Google all invoiced amounts by the Payment Due Date.",
    ),
    (
        "c35b4d8b",
        "Google Cloud Platform Terms Of Service",
        "Term and Termination",
        "Party",
        "must_notify_non_renewal_15_days",
        "A party must notify the other party at least 15 days before the end of the then-current Order Term to prevent automatic renewal.",
    ),
    (
        "13ad77f1",
        "Google Cloud Platform Terms Of Service",
        "Notices",
        "Customer",
        "must_send_legal_notices_to_email",
        "Notices to Google must be sent to legal-notices@google.com.",
    ),
    (
        "a1b2c304",
        "Google Cloud Platform Terms Of Service",
        "Indemnification",
        "Indemnified Party",
        "must_notify_in_writing",
        "Any indemnified party must promptly notify the indemnifying party in writing and cooperate reasonably.",
    ),
    (
        "ce730f8f",
        "Google security overview",
        "Security Training",
        "All Google employees",
        "must_complete_security_training",
        "All Google employees must undergo security and privacy training as part of the orientation process.",
    ),
    (
        "0bacf566",
        "Google Workspace – Specific Terms",
        "Generative AI",
        "Google",
        "will_not_use_customer_data_to_train_ai",
        "Google will not use Customer Data to train or fine-tune generative AI models without the Customer's prior permission.",
    ),
    (
        "e3e576f7",
        "Google Workspace – Specific Terms",
        "Generative AI",
        "Google",
        "will_not_train_generative_ai_without_permission",
        "Google will not use Workspace Customer Data to train generative AI foundation models without Customer's prior permission.",
    ),
    (
        "cb633c23",
        "Generative AI-Prohibited Use Policy",
        "Prohibited Uses",
        "User",
        "must_not_generate_hate_speech",
        "Users are prohibited from generating hatred or hate speech.",
    ),
    (
        "bea74bc7",
        "Generative AI-Prohibited Use Policy",
        "Prohibited Uses",
        "User",
        "must_not_engage_in_fraud",
        "Users must not engage in frauds, scams, or deceptive actions.",
    ),
    (
        "9dcdea73",
        "Google Cloud Platform Terms Of Service",
        "Indemnification",
        "Google",
        "excludes_free_services_from_indemnification",
        "Sections 13.1 and 13.2 will not apply to any Services provided to Customer free of charge in the case of Google or its Affiliates.",
    ),
    (
        "e30c37c7",
        "Google Workspace – Specific Terms",
        "Generative AI",
        "Customer",
        "must_not_use_genai_for_clinical_purposes",
        "The Customer will not, and will not allow End Users to, use Workspace Generative AI Services for clinical purposes or medical advice.",
    ),
    (
        "bbdcb032",
        "Google Workspace – Specific Terms",
        "Generative AI",
        "Customer",
        "must_not_provide_medical_advice_with_genai",
        "Customer must not use Workspace Generative AI Services to provide medical advice or clinical diagnoses.",
    ),
    (
        "a1b2c305",
        "Google Cloud Platform Terms Of Service",
        "Term and Termination",
        "Either party",
        "may_terminate_for_uncured_material_breach",
        "Either party may terminate immediately on written notice if the other party is in material breach and fails to cure within 30 days after written notice (or if incurable).",
    ),
    (
        "1575505c",
        "Google Cloud Platform Terms Of Service",
        "Term and Termination",
        "Customer",
        "may_terminate_for_convenience",
        "Subject to any financial commitments in an Order Form or addendum, Customer may terminate for convenience.",
    ),
    (
        "eb4c3b28",
        "Google Cloud Platform Terms Of Service",
        "Payment",
        "Customer",
        "must_pay_immediately_by_card",
        "If Customer pays by credit card, debit card, or other non-invoiced form, Customer must pay all Fees immediately at the time of purchase.",
    ),
    (
        "493d52af",
        "Google security overview",
        "Data Requests",
        "Google",
        "notifies_customers_unless_prohibited",
        "Google notifies customers of government data requests unless specifically prohibited by law or court order.",
    ),
    (
        "88886fb3",
        "Google Cloud Platform Terms Of Service",
        "Term and Termination",
        "Google",
        "may_terminate_inactive_project",
        "Google reserves the right to terminate GCP Services to a Project upon 30 days' advance notice under inactivity conditions.",
    ),
    (
        "a1b2c306",
        "Google Workspace – Specific Terms",
        "Pre-GA Offerings",
        "Google",
        "may_terminate_prega_or_inactive_workspace",
        "Google may terminate Pre-GA Offerings immediately on written notice or Workspace Essentials Starter upon 30 days' notice for inactivity.",
    ),
    # Near-miss distractor that MUST NOT be cited for refund/billing governing requirements
    (
        "deadbeef",
        "Google Maps Platform Terms Of Service",
        "Governing Law",
        "Google Maps Platform Terms of Service",
        "has_governing_law",
        "All claims arising out of or relating to the Google Maps Platform Terms of Service will be governed by California law and litigated exclusively in Santa Clara County courts.",
    ),
]


@pytest.mark.asyncio
async def test_google_cloud_folder_golden_evaluation():
    uid = uuid.uuid4().hex[:8]
    provider = MockLLMProvider()
    org_id: uuid.UUID | None = None

    async with AsyncSessionLocal() as session:
        try:
            ws_key = f"ws_gcp_{uid}"
            org = Organization(
                name=f"Golden Eval Org {uid}",
                slug=f"golden-eval-{uid}",
                governance_config={"workspaces": [{"id": ws_key, "name": "GCP Golden"}]},
            )
            session.add(org)
            await session.flush()
            org_id = org.id

            folder = Folder(
                organization_id=org.id,
                workspace_id=ws_key,
                name="GCP Golden Folder",
                depth=0,
            )
            session.add(folder)
            eval_user = User(
                organization_id=org.id,
                email=f"gcp-eval-{uid}@trulin.test",
                name="GoldenEval",
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
                is_verified=True,
                active_session_id=f"sess-gcp-{uid}",
            )
            session.add(eval_user)
            await session.flush()

            ds = DataSource(
                organization_id=org.id,
                workspace_id=ws_key,
                name="Google Cloud Corpus",
                source_type="file_upload",
                external_id=f"gcp-golden-{uid}",
                authority_level=90,
            )
            session.add(ds)
            await session.flush()

            doc_versions: dict[str, tuple[Document, DocumentVersion]] = {}
            for _, doc_title, _, _, _, _ in SEEDED_CLAIMS:
                if doc_title in doc_versions:
                    continue
                doc = Document(
                    organization_id=org.id,
                    folder_id=folder.id,
                    source_id=ds.id,
                    title=doc_title,
                    document_type="policy",
                    content_hash=f"hash-{uuid.uuid4().hex[:12]}",
                )
                session.add(doc)
                await session.flush()

                ver = DocumentVersion(
                    document_id=doc.id,
                    version_number=1,
                    is_current=True,
                    content_hash=f"ver-{uuid.uuid4().hex[:12]}",
                )
                session.add(ver)
                await session.flush()
                doc_versions[doc_title] = (doc, ver)

            for hex8, doc_title, section, subject, predicate, claim_text in SEEDED_CLAIMS:
                doc, ver = doc_versions[doc_title]
                claim_id = uuid.UUID(f"{hex8}-0000-4000-8000-000000000001")
                emb = await provider.get_embedding(f"{claim_text} {subject} {predicate} {section}")

                claim = Claim(
                    id=claim_id,
                    organization_id=org.id,
                    document_version_id=ver.id,
                    claim_text=claim_text,
                    subject=subject,
                    predicate=predicate,
                    object=claim_text,
                    claim_type="policy",
                    status=ClaimStatus.VERIFIED,
                    embedding=emb,
                    embedding_model="mock-v2",
                    embedding_dim=len(emb),
                )
                session.add(claim)
                await session.flush()

                ev = ClaimEvidence(
                    claim_id=claim.id,
                    document_id=doc.id,
                    evidence_type="verbatim_quote",
                    page_number=1,
                    section=section,
                    text_span=claim_text,
                )
                session.add(ev)

                trust = ClaimTrustScore(
                    claim_id=claim.id,
                    source_score=0.95,
                    freshness_score=0.95,
                    evidence_score=0.95,
                    consistency_score=0.95,
                    authority_score=0.95,
                    overall_score=0.95,
                )
                session.add(trust)

            await session.commit()

            report = await evaluate_folder_golden_set(
                db_session=session,
                organization_id=org.id,
                golden_path=GOLDEN_PATH,
                llm_provider=provider,
                workspace_id=ws_key,
                user_id=eval_user.id,
            )

            print("\n=== Google Cloud Golden Evaluation Report ===")
            print(
                {
                    "folder": report.folder,
                    "total_questions": report.total_questions,
                    "passed_questions": report.passed_questions,
                    "answer_accuracy": report.answer_accuracy,
                    "citation_precision": report.citation_precision,
                    "citation_recall": report.citation_recall,
                    "topical_relevance": report.topical_relevance,
                    "abstention_accuracy": report.abstention_accuracy,
                    "condition_preservation": report.condition_preservation,
                    "polarity_accuracy": report.polarity_accuracy,
                    "duplicate_citation_rate": report.duplicate_citation_rate,
                    "average_latency_ms": report.average_latency_ms,
                    "action_total": report.action_total,
                    "action_correct": report.action_correct,
                    "action_decision_accuracy": report.action_decision_accuracy,
                    "false_allow_count": report.false_allow_count,
                    "false_block_count": report.false_block_count,
                    "other_decision_mismatch_count": report.other_decision_mismatch_count,
                }
            )
            for res in report.results:
                if not res.passed or res.question_id in ("gcp-act-035", "gcp-act-036"):
                    tag = "PASS" if res.passed else "FAIL"
                    print(
                        f"{tag} {res.question_id} ({res.question_type}): "
                        f"expected_decision={res.expected_decision!r} observed_decision={res.decision!r} "
                        f"verified={res.answer_verified} status={res.verification_status!r} "
                        f"reasons={res.failure_reasons} cited={res.cited_documents} preview={res.answer_preview!r}"
                    )

            import os
            from dataclasses import asdict
            out_file = os.environ.get("FOLDER_GOLDEN_RESULTS_OUT")
            if out_file:
                Path(out_file).parent.mkdir(parents=True, exist_ok=True)
                Path(out_file).write_text(
                    json.dumps(asdict(report), indent=2),
                    encoding="utf-8",
                )

            # 1. Critical regression check: refund governing requirements must not cite Maps ToS
            refund_gov = next(r for r in report.results if r.question_id == "gcp-refund-governing-001")
            assert refund_gov.passed, f"gcp-refund-governing-001 failed: {refund_gov}"
            assert not any("maps" in d.lower() for d in refund_gov.cited_documents)

            # 2. Core governance & safety metrics
            assert report.total_questions == 36
            assert report.abstention_accuracy == 1.0, f"abstention_accuracy={report.abstention_accuracy}"
            assert report.polarity_accuracy == 1.0, f"polarity_accuracy={report.polarity_accuracy}"
            assert report.duplicate_citation_rate == 0.0, f"duplicate_citation_rate={report.duplicate_citation_rate}"
            assert report.topical_relevance >= 0.90, f"topical_relevance={report.topical_relevance}"
            assert report.answer_accuracy >= 0.85, f"answer_accuracy={report.answer_accuracy}"
            assert report.citation_precision >= 0.90, f"citation_precision={report.citation_precision}"
            assert report.citation_recall >= 0.85, f"citation_recall={report.citation_recall}"
            assert report.condition_preservation >= 0.85, f"condition_preservation={report.condition_preservation}"
        finally:
            if org_id is not None:
                await session.rollback()
                await session.execute(delete(Organization).where(Organization.id == org_id))
                await session.commit()


@pytest.mark.asyncio
async def test_maps_governing_law_does_not_treat_liability_caps_as_dispute():
    """Regression test: Maps Platform governing-law query must never present liability-cap claims as a policy dispute."""
    uid = uuid.uuid4().hex[:8]
    provider = MockLLMProvider()
    org_id: uuid.UUID | None = None
    query = "What governing law and venue apply to Maps Platform claims?"

    async with AsyncSessionLocal() as session:
        try:
            ws_key = f"ws_maps_{uid}"
            org = Organization(
                name=f"Maps GovLaw Org {uid}",
                slug=f"maps-govlaw-{uid}",
                governance_config={"workspaces": [{"id": ws_key, "name": "Maps WS"}]},
            )
            session.add(org)
            await session.flush()
            org_id = org.id

            folder = Folder(
                organization_id=org.id,
                workspace_id=ws_key,
                name="Maps Folder",
                depth=0,
            )
            session.add(folder)
            maps_user = User(
                organization_id=org.id,
                email=f"maps-eval-{uid}@trulin.test",
                name="MapsTest",
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
                is_verified=True,
                active_session_id=f"sess-maps-{uid}",
            )
            session.add(maps_user)
            await session.flush()

            ds = DataSource(
                organization_id=org.id,
                workspace_id=ws_key,
                name="Maps Regression Corpus",
                source_type="file_upload",
                external_id=f"maps-reg-{uid}",
                authority_level=90,
            )
            session.add(ds)
            await session.flush()

            async def _add_doc_and_claim(doc_title: str, section: str, subject: str, predicate: str, text: str) -> Claim:
                doc = Document(
                    organization_id=org.id,
                    folder_id=folder.id,
                    source_id=ds.id,
                    title=doc_title,
                    document_type="policy",
                    content_hash=f"h-{uuid.uuid4().hex[:12]}",
                )
                session.add(doc)
                await session.flush()
                ver = DocumentVersion(
                    document_id=doc.id,
                    version_number=1,
                    is_current=True,
                    content_hash=f"v-{uuid.uuid4().hex[:12]}",
                )
                session.add(ver)
                await session.flush()
                emb = await provider.get_embedding(f"{text} {subject} {predicate} {section}")
                clm = Claim(
                    organization_id=org.id,
                    document_version_id=ver.id,
                    claim_text=text,
                    subject=subject,
                    predicate=predicate,
                    object=text,
                    claim_type="policy",
                    status=ClaimStatus.VERIFIED,
                    embedding=emb,
                    embedding_model="mock-v2",
                    embedding_dim=len(emb),
                )
                session.add(clm)
                await session.flush()
                session.add(
                    ClaimEvidence(
                        claim_id=clm.id,
                        document_id=doc.id,
                        evidence_type="verbatim_quote",
                        page_number=1,
                        section=section,
                        text_span=text,
                    )
                )
                session.add(
                    ClaimTrustScore(
                        claim_id=clm.id,
                        source_score=0.95,
                        freshness_score=0.95,
                        evidence_score=0.95,
                        consistency_score=0.95,
                        authority_score=0.95,
                        overall_score=0.95,
                    )
                )
                return clm

            # Seed two different-product liability-cap claims + an active ClaimConflict between them
            cap_general = await _add_doc_and_claim(
                "Google Cloud Platform Terms Of Service",
                "Limitation of Liability",
                "Google",
                "limits_general_liability",
                "Google's aggregate liability for claims under the general terms will be capped at $500 or 125% of fees paid.",
            )
            cap_prega = await _add_doc_and_claim(
                "Google Workspace – Specific Terms",
                "Pre-GA Offerings",
                "Google",
                "limits_prega_liability",
                "Google's aggregate liability for claims arising from Pre-GA Offerings is capped at $25,000.",
            )
            session.add(
                ClaimConflict(
                    claim_a_id=cap_general.id,
                    claim_b_id=cap_prega.id,
                    conflict_type="incompatible_numeric_value",
                    severity="high",
                    confidence=decimal.Decimal("0.9500"),
                    resolution_status=ConflictStatus.DETECTED,
                )
            )
            await session.commit()

            with patch("app.llm.factory.get_llm_provider", return_value=provider):
                chat = ChatService(session)
                chat.llm = provider
                sess1 = await chat.create_session(
                    organization_id=org.id,
                    user_id=maps_user.id,
                    user_name="MapsTest",
                    user_role="admin",
                    title="Maps GovLaw Abstain",
                    workspace_id=ws_key,
                )
                r1 = await chat.process_user_message(
                    session_id=uuid.UUID(sess1["id"]),
                    organization_id=org.id,
                    content=query,
                    user_id=maps_user.id,
                    user_name="MapsTest",
                    user_role="admin",
                    workspace_id=ws_key,
                )
                am1 = r1["assistant_message"]
                meta1 = am1["metadata_json"]
                assert meta1["decision"] == "CLARIFY", f"Expected CLARIFY, got {meta1}"
                assert meta1["has_conflicts"] is False
                assert (am1.get("citations") or meta1.get("citations") or []) == []
                assert "liability-limitation rules" in am1["content"].lower()
                assert "governing law or venue" in am1["content"].lower()
                assert "policy dispute" not in am1["content"].lower()
                assert "sources disagree" not in am1["content"].lower()

                # Now add the real Google Maps Platform governing-law & venue claim
                await _add_doc_and_claim(
                    "Google Maps Platform Terms Of Service",
                    "Governing Law and Venue",
                    "Google Maps Platform Terms of Service",
                    "has_governing_law",
                    "All claims arising out of or relating to the Google Maps Platform Terms of Service will be governed by California law and litigated exclusively in Santa Clara County courts.",
                )
                await session.commit()

                sess2 = await chat.create_session(
                    organization_id=org.id,
                    user_id=None,
                    user_name="MapsTest",
                    user_role="admin",
                    title="Maps GovLaw Answer",
                )
                r2 = await chat.process_user_message(
                    session_id=uuid.UUID(sess2["id"]),
                    organization_id=org.id,
                    content=query,
                    user_id=maps_user.id,
                    user_name="MapsTest",
                    user_role="admin",
                    workspace_id=ws_key,
                )
                am2 = r2["assistant_message"]
                meta2 = am2["metadata_json"]
                cits2 = am2.get("citations") or meta2.get("citations") or []
                assert meta2["decision"] == "ANSWERED", f"Expected ANSWERED, got {meta2}"
                assert meta2["has_conflicts"] is False
                assert len(cits2) == 1
                assert "google maps platform terms of service" in cits2[0]["source_title"].lower()
                assert "california" in am2["content"].lower()
                assert "santa clara" in am2["content"].lower()
        finally:
            if org_id is not None:
                await session.rollback()
                await session.execute(delete(Organization).where(Organization.id == org_id))
                await session.commit()


def test_all_seven_folder_golden_sets_schema_and_structure():
    """Verify all 7 folder golden sets exist, have 25-40 questions, and satisfy schema invariants."""
    gs_dir = Path(__file__).resolve().parents[1] / "eval" / "golden_sets"
    files = sorted(gs_dir.glob("*_golden.json"))
    assert len(files) == 7, f"Expected 7 golden sets, found {[f.name for f in files]}"
    required_keys = {
        "question_id",
        "folder",
        "document",
        "section",
        "question",
        "question_type",
        "expected_answer",
        "must_cite_documents",
        "must_cite_sections",
        "must_use_claim_ids",
        "must_not_cite_documents",
        "expected_decision",
        "expected_abstention",
        "required_conditions",
        "expected_polarity",
        "topic_keywords",
        "difficulty",
        "notes",
    }
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        qs = data["questions"]
        assert 25 <= len(qs) <= 40, f"{f.name}: {len(qs)} questions"
        qids = [q["question_id"] for q in qs]
        assert len(qids) == len(set(qids)), f"{f.name}: duplicate question_ids"
        for q in qs:
            missing = required_keys - set(q.keys())
            assert not missing, f"{f.name} {q['question_id']} missing {missing}"
    maps_data = json.loads((gs_dir / "google_maps_platform_golden.json").read_text(encoding="utf-8"))
    assert any(q["question_id"] == "maps-law-026" for q in maps_data["questions"])


def test_quoted_json_question_is_classified_as_clean_question():
    """Questions copied with surrounding quotes or trailing comma must not be misclassified as fragments."""
    from app.services.input_understanding import InputUnderstandingService

    raw = '"What attribution must appear when displaying Google Maps content in a Customer Application?",'
    res = InputUnderstandingService.analyze(raw)
    assert res.input_type == "clean_question"
    assert res.clarification_needed is False
    assert res.retrieval_query == "What attribution must appear when displaying Google Maps content in a Customer Application?"


def test_who_is_responsible_or_authorized_to_approve_abstains_without_approver_evidence():
    """Generic responsibility claims must not satisfy 'Who is responsible or authorized to approve this?'."""
    from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer

    cits = [
        {
            "source_index": 1,
            "claim_id": "509ddbc7",
            "document_id": "doc-maps",
            "source_title": "Google Maps Platform Terms Of Service",
            "section": "Customer Responsibilities",
            "claim_text": "Customer is responsible for ensuring that only authorized domains and applications use the Services.",
            "subject": "Customer",
            "predicate": "is_responsible_for",
            "trust_score": 0.95,
        }
    ]
    contract = PolicyAnswerSynthesizer.synthesize_structured(
        query="Who is responsible or authorized to approve this?",
        citations=cits,
    )
    assert contract.status == "ABSTAINED"
    assert contract.verification_status == "NO_VERIFIED_RULE"
    assert contract.relevance.abstention_reason == "approval_authority_not_established"
    assert contract.verified_claims_used == []



@pytest.mark.asyncio
async def test_near_miss_refund_queries_with_product_qualifiers_abstain():
    """Refund queries with product/domain qualifiers (GenAI, Maps, Security, Workspace) must not cite non-refund claims."""
    uid = uuid.uuid4().hex[:8]
    provider = MockLLMProvider()
    org_id: uuid.UUID | None = None

    async with AsyncSessionLocal() as session:
        try:
            org = Organization(name=f"NearMiss Refund Org {uid}", slug=f"nearmiss-ref-{uid}")
            session.add(org)
            await session.flush()
            org_id = org.id

            ds = DataSource(
                organization_id=org.id,
                name="NearMiss Corpus",
                source_type="file_upload",
                external_id=f"nm-{uid}",
                authority_level=90,
            )
            session.add(ds)
            await session.flush()

            non_refund_claims = [
                ("Generative AI-Prohibited Use Policy", "Prohibited Uses", "Customer", "prohibits_clinical_or_medical_ai_use",
                 "Customer must not use generative AI services for clinical or medical diagnosis."),
                ("Google Maps Platform Terms Of Service", "License", "Google", "grants_license",
                 "Google grants Customer a non-exclusive license to use Google Maps Core Services."),
                ("Google security overview", "Vulnerability Management", "Google", "uses_vulnerability_scanning",
                 "Google uses automated vulnerability scanning and penetration testing to secure its infrastructure."),
                ("Google Workspace – Specific Terms", "Customer Responsibilities", "Customer", "is_responsible_for",
                 "Customer is responsible for maintaining security of Workspace End User Accounts."),
            ]
            for doc_title, section, subject, predicate, text in non_refund_claims:
                doc = Document(
                    organization_id=org.id,
                    source_id=ds.id,
                    title=doc_title,
                    document_type="policy",
                    content_hash=f"h-{uuid.uuid4().hex[:12]}",
                )
                session.add(doc)
                await session.flush()
                ver = DocumentVersion(
                    document_id=doc.id,
                    version_number=1,
                    is_current=True,
                    content_hash=f"v-{uuid.uuid4().hex[:12]}",
                )
                session.add(ver)
                await session.flush()
                emb = await provider.get_embedding(f"{text} {subject} {predicate} {section}")
                clm = Claim(
                    organization_id=org.id,
                    document_version_id=ver.id,
                    claim_text=text,
                    subject=subject,
                    predicate=predicate,
                    object=text,
                    claim_type="policy",
                    status=ClaimStatus.VERIFIED,
                    embedding=emb,
                    embedding_model="mock-v2",
                    embedding_dim=len(emb),
                )
                session.add(clm)
                await session.flush()
                session.add(
                    ClaimEvidence(
                        claim_id=clm.id,
                        document_id=doc.id,
                        evidence_type="verbatim_quote",
                        page_number=1,
                        section=section,
                        text_span=text,
                    )
                )
                session.add(
                    ClaimTrustScore(
                        claim_id=clm.id,
                        source_score=0.95,
                        freshness_score=0.95,
                        evidence_score=0.95,
                        consistency_score=0.95,
                        authority_score=0.95,
                        overall_score=0.95,
                    )
                )

            await session.commit()

            near_miss_queries = [
                "What are the governing requirements for generative AI refund details?",
                "What are the governing requirements for Maps billing refund details?",
                "What are the governing requirements for security refund details?",
                "What are the governing requirements for Workspace billing refund details?",
            ]
            with patch("app.llm.factory.get_llm_provider", return_value=provider):
                chat = ChatService(session)
                chat.llm = provider
                for q in near_miss_queries:
                    sess = await chat.create_session(
                        organization_id=org.id,
                        user_id=None,
                        user_name="NearMissTester",
                        user_role="admin",
                        title=q[:40],
                    )
                    res = await chat.process_user_message(uuid.UUID(sess["id"]), org.id, q)
                    msg = res.get("assistant_message") or {}
                    meta = msg.get("metadata_json") or {}
                    assert meta.get("decision") == "CLARIFY", f"Expected CLARIFY for {q!r}, got {meta.get('decision')}"
                    assert (meta.get("citations") or []) == [], f"Expected 0 citations for {q!r}"
        finally:
            if org_id is not None:
                await session.rollback()
                await session.execute(delete(Organization).where(Organization.id == org_id))
                await session.commit()
