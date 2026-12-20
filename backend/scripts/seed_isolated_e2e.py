"""Deterministic, isolated E2E fixture seeder for local Playwright verification.

Generates runtime random credentials (never hardcoded) and prints a single JSON
payload to stdout consumed by scripts/run_e2e_isolated.ps1. Never run against
development or production databases.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import uuid
from datetime import datetime, timezone

from app.core.security import get_password_hash
from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus, ConflictStatus, RecordStatus, UserRole
from app.db.models.chat import ChatMessage, ChatSession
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

_SAFE_DB_RE = re.compile(r"^trulin_test_(?:cp|local|ci|fresh)_[0-9]{6,12}$")


async def seed() -> dict:
    db_name = os.getenv("POSTGRES_DB") or os.getenv("TRULIN_DISPOSABLE_DB") or ""
    if not _SAFE_DB_RE.match(db_name):
        raise RuntimeError(f"Refusing to seed non-disposable database '{db_name}'.")

    uid = uuid.uuid4().hex[:8]
    password_a = secrets.token_urlsafe(16)
    password_b = secrets.token_urlsafe(16)
    password_viewer = secrets.token_urlsafe(16)

    ws_a1 = f"ws_alpha_{uid}"
    ws_a2 = f"ws_beta_{uid}"
    ws_b1 = f"ws_orgb_{uid}"

    provider = MockLLMProvider()

    async with AsyncSessionLocal() as db:
        # Organizations
        org_a = Organization(
            name=f"E2E Alpha Org {uid}",
            slug=f"e2e-alpha-{uid}",
            setup_completed=True,
            governance_config={
                "workspaces": [
                    {"id": ws_a1, "name": "Alpha Policy"},
                    {"id": ws_a2, "name": "Beta Engineering"},
                ]
            },
        )
        org_b = Organization(
            name=f"E2E Bravo Org {uid}",
            slug=f"e2e-bravo-{uid}",
            setup_completed=True,
            governance_config={"workspaces": [{"id": ws_b1, "name": "Bravo Private"}]},
        )
        db.add_all([org_a, org_b])
        await db.flush()

        # Users
        admin_a = User(
            organization_id=org_a.id,
            name="E2E Alpha Admin",
            email=f"alpha-admin-{uid}@example.com",
            role=UserRole.ADMIN,
            status=RecordStatus.ACTIVE,
            hashed_password=get_password_hash(password_a),
            is_verified=True,
        )
        viewer_a = User(
            organization_id=org_a.id,
            name="E2E Alpha Viewer",
            email=f"alpha-viewer-{uid}@example.com",
            role=UserRole.VIEWER,
            status=RecordStatus.ACTIVE,
            hashed_password=get_password_hash(password_viewer),
            is_verified=True,
        )
        admin_b = User(
            organization_id=org_b.id,
            name="E2E Bravo Admin",
            email=f"bravo-admin-{uid}@example.com",
            role=UserRole.ADMIN,
            status=RecordStatus.ACTIVE,
            hashed_password=get_password_hash(password_b),
            is_verified=True,
        )
        db.add_all([admin_a, viewer_a, admin_b])
        await db.flush()

        # Folders (workspaces)
        folder_a1 = Folder(organization_id=org_a.id, workspace_id=ws_a1, name="Alpha Policy", depth=0)
        folder_a2 = Folder(organization_id=org_a.id, workspace_id=ws_a2, name="Beta Engineering", depth=0)
        folder_b1 = Folder(organization_id=org_b.id, workspace_id=ws_b1, name="Bravo Private", depth=0)
        db.add_all([folder_a1, folder_a2, folder_b1])
        await db.flush()

        # Data Sources
        ds_a1 = DataSource(
            organization_id=org_a.id,
            workspace_id=ws_a1,
            name="E2E Alpha Upload Source",
            source_type="file_upload",
            external_id=f"e2e-ds-a1-{uid}",
            authority_level=90,
        )
        ds_a2 = DataSource(
            organization_id=org_a.id,
            workspace_id=ws_a2,
            name="E2E Beta Upload Source",
            source_type="file_upload",
            external_id=f"e2e-ds-a2-{uid}",
            authority_level=85,
        )
        ds_b1 = DataSource(
            organization_id=org_b.id,
            workspace_id=ws_b1,
            name="E2E Bravo Source",
            source_type="file_upload",
            external_id=f"e2e-ds-b1-{uid}",
            authority_level=90,
        )
        db.add_all([ds_a1, ds_a2, ds_b1])
        await db.flush()

        async def _add_doc(org_id, folder_id, ds_id, title, body):
            h = hashlib.sha256(body.encode("utf-8")).hexdigest()
            doc = Document(
                organization_id=org_id,
                folder_id=folder_id,
                source_id=ds_id,
                title=title,
                document_type="policy",
                content_hash=h,
            )
            db.add(doc)
            await db.flush()
            ver = DocumentVersion(
                document_id=doc.id,
                version_number=1,
                is_current=True,
                content_hash=h,
            )
            db.add(ver)
            await db.flush()
            return doc, ver

        doc_a1, ver_a1 = await _add_doc(
            org_a.id,
            folder_a1.id,
            ds_a1.id,
            "Refund Policy A",
            "Billing and refunds: Google Cloud billing inaccuracy refunds are issued only as service credit for the Services within 30 days. "
            "Customer Data retained after account cancellation is deleted within 30 days under Standard Terms. "
            "Customer Data retained after account cancellation is kept for 90 days under Archive Policy.",
        )
        doc_a2, ver_a2 = await _add_doc(
            org_a.id,
            folder_a2.id,
            ds_a2.id,
            "Engineering Runbook B",
            "Engineering deployments require peer review and CI validation before release.",
        )
        doc_b1, ver_b1 = await _add_doc(
            org_b.id,
            folder_b1.id,
            ds_b1.id,
            "Bravo Confidential Policy",
            "Bravo organization internal confidential policy — must never leak to Alpha.",
        )

        async def _add_claim(org_id, doc, ver, text, subj, pred, status, section="General"):
            emb = await provider.get_embedding(f"{text} {subj} {pred} {section}")
            c = Claim(
                organization_id=org_id,
                document_version_id=ver.id,
                claim_text=text,
                subject=subj,
                predicate=pred,
                object=text,
                claim_type="policy",
                status=status,
                embedding=emb,
                embedding_model="mock-v2",
                embedding_dim=len(emb),
            )
            db.add(c)
            await db.flush()
            db.add(
                ClaimEvidence(
                    claim_id=c.id,
                    document_id=doc.id,
                    evidence_type="verbatim_quote",
                    page_number=1,
                    section=section,
                    text_span=text,
                )
            )
            db.add(
                ClaimTrustScore(
                    claim_id=c.id,
                    source_score=0.95,
                    freshness_score=0.95,
                    evidence_score=0.95,
                    consistency_score=0.95,
                    authority_score=0.95,
                    overall_score=0.95,
                )
            )
            return c

        refund_claim = await _add_claim(
            org_a.id,
            doc_a1,
            ver_a1,
            "Google Cloud billing inaccuracy refunds are issued only as service credit for the Services within 30 days.",
            "Google Cloud",
            "issues_billing_refund_as_credit",
            ClaimStatus.VERIFIED,
            section="Billing and refunds",
        )
        ret_30 = await _add_claim(
            org_a.id,
            doc_a1,
            ver_a1,
            "Customer Data is retained for 30 days after account cancellation.",
            "Customer Data",
            "retention_after_cancellation",
            ClaimStatus.VERIFIED,
            section="Data Retention",
        )
        ret_90 = await _add_claim(
            org_a.id,
            doc_a1,
            ver_a1,
            "Customer Data is retained for 90 days after account cancellation.",
            "Customer Data",
            "retention_after_cancellation",
            ClaimStatus.VERIFIED,
            section="Data Retention",
        )
        candidate_only = await _add_claim(
            org_a.id,
            doc_a1,
            ver_a1,
            "Google grants Customer a license to use Google Maps Core Services.",
            "Google",
            "grants_maps_license",
            ClaimStatus.CANDIDATE,
            section="Maps License",
        )
        pending_approve = await _add_claim(
            org_a.id,
            doc_a1,
            ver_a1,
            "Standard support responds to priority incidents within 4 hours.",
            "Standard Support",
            "incident_response_sla",
            ClaimStatus.CANDIDATE,
            section="Support SLA",
        )
        pending_reject = await _add_claim(
            org_a.id,
            doc_a1,
            ver_a1,
            "Contractors may skip peer review for emergency patches.",
            "Contractors",
            "skip_peer_review",
            ClaimStatus.CANDIDATE,
            section="Change Management",
        )
        await _add_claim(
            org_b.id,
            doc_b1,
            ver_b1,
            "Bravo confidential retention period is 180 days.",
            "Bravo Data",
            "confidential_retention",
            ClaimStatus.VERIFIED,
            section="Bravo Secret",
        )

        # Single detected conflict (matching Curator Card 2 & Card 4 consistency)
        conflict = ClaimConflict(
            claim_a_id=ret_30.id,
            claim_b_id=ret_90.id,
            conflict_type="numeric_conflict",
            severity="HIGH",
            confidence=0.95,
            resolution_status=ConflictStatus.DETECTED,
        )
        db.add(conflict)
        await db.flush()

        # Historical chat session with MISSING verification metadata (IA-05 end-to-end test!)
        hist_session = ChatSession(
            organization_id=org_a.id,
            user_id=admin_a.id,
            user_name=admin_a.name,
            user_role="admin",
            title="Legacy Historical Policy Chat",
            workspace_id=ws_a1,
            domain="policy",
        )
        db.add(hist_session)
        await db.flush()
        db.add(
            ChatMessage(
                session_id=hist_session.id,
                role="user",
                content="What was the legacy refund policy?",
                metadata_json={},
            )
        )
        db.add(
            ChatMessage(
                session_id=hist_session.id,
                role="assistant",
                content="Legacy response generated before verification metadata existed.",
                metadata_json={"decision": "ANSWERED"},
                created_at=datetime.now(timezone.utc),
            )
        )

        await db.commit()

        return {
            "org_a_id": str(org_a.id),
            "org_b_id": str(org_b.id),
            "ws_a1": ws_a1,
            "ws_a2": ws_a2,
            "ws_b1": ws_b1,
            "email_a": admin_a.email,
            "password_a": password_a,
            "email_viewer_a": viewer_a.email,
            "password_viewer_a": password_viewer,
            "email_b": admin_b.email,
            "password_b": password_b,
            "doc_a1_id": str(doc_a1.id),
            "doc_a2_id": str(doc_a2.id),
            "doc_b1_id": str(doc_b1.id),
            "refund_claim_id": str(refund_claim.id),
            "candidate_only_id": str(candidate_only.id),
            "pending_approve_id": str(pending_approve.id),
            "pending_reject_id": str(pending_reject.id),
            "conflict_id": str(conflict.id),
            "hist_session_id": str(hist_session.id),
            "source_a1_id": str(ds_a1.id),
        }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(seed())))
