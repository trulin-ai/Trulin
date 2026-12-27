"""Durable multi-organization synthetic fixture seeder for PB1-F02 / PB1-F03 E2E.

Creates ONE user identity with legitimate active membership in TWO isolated
organizations (Org A and Org B), each with distinct workspace, document, claim,
and DecisionEvaluation audit sentinel strings. Generates random credentials at
runtime. Refuses to run against any non-disposable database.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import uuid

from app.core.security import get_password_hash
from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus, RecordStatus, UserRole
from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.claim_trust_score import ClaimTrustScore
from app.db.models.data_source import DataSource
from app.db.models.decision_evaluation import DecisionEvaluation
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User

_SAFE_DB_RE = re.compile(r"^trulin_test_(?:cp|local|ci|fresh)_[0-9]{6,12}$")


async def seed() -> dict:
    db_name = os.getenv("POSTGRES_DB") or os.getenv("TRULIN_DISPOSABLE_DB") or ""
    if not _SAFE_DB_RE.match(db_name):
        raise RuntimeError(f"Refusing to seed non-disposable database '{db_name}'.")

    uid = uuid.uuid4().hex[:8]
    email = f"pb1-multiorg-{uid}@example.com"
    password = secrets.token_urlsafe(18)
    pw_hash = get_password_hash(password)

    ws_a1 = f"ws_pb1_a1_{uid}"
    ws_a2 = f"ws_pb1_a2_{uid}"
    ws_b1 = f"ws_pb1_b1_{uid}"

    async with AsyncSessionLocal() as db:
        org_a = Organization(
            name=f"PB1 Alpha Tenant {uid}",
            slug=f"pb1-alpha-{uid}",
            setup_completed=True,
            governance_config={
                "workspaces": [
                    {"id": ws_a1, "name": "Alpha Policy"},
                    {"id": ws_a2, "name": "Beta Engineering"},
                ]
            },
        )
        org_b = Organization(
            name=f"PB1 Bravo Tenant {uid}",
            slug=f"pb1-bravo-{uid}",
            setup_completed=True,
            governance_config={
                "workspaces": [
                    {"id": ws_b1, "name": "Bravo Operations"},
                ]
            },
        )
        db.add_all([org_a, org_b])
        await db.flush()

        # Same email in both orgs establishes legitimate multi-org membership in Trulin.
        user_a = User(
            organization_id=org_a.id,
            name="PB1 MultiOrg Admin",
            email=email,
            role=UserRole.ADMIN,
            status=RecordStatus.ACTIVE,
            hashed_password=pw_hash,
            is_verified=True,
        )
        user_b = User(
            organization_id=org_b.id,
            name="PB1 MultiOrg Admin",
            email=email,
            role=UserRole.ADMIN,
            status=RecordStatus.ACTIVE,
            hashed_password=pw_hash,
            is_verified=True,
        )
        db.add_all([user_a, user_b])
        await db.flush()

        async def _populate(org, user, ws_id, folder_name, src_name, doc_title, claim_text, audit_id, audit_prompt):
            folder = Folder(organization_id=org.id, workspace_id=ws_id, name=folder_name, depth=0, is_system=True, folder_type="inbox", created_by=user.id)
            db.add(folder)
            await db.flush()

            src = DataSource(
                organization_id=org.id,
                workspace_id=ws_id,
                owner_id=user.id,
                name=src_name,
                source_type="file_upload",
                external_id=f"pb1-src-{ws_id}",
                authority_level=90,
            )
            db.add(src)
            await db.flush()

            h = hashlib.sha256(claim_text.encode("utf-8")).hexdigest()
            doc = Document(
                organization_id=org.id,
                folder_id=folder.id,
                source_id=src.id,
                owner_id=user.id,
                title=doc_title,
                document_type="policy",
                content_hash=h,
                status=RecordStatus.ACTIVE,
            )
            db.add(doc)
            await db.flush()

            ver = DocumentVersion(document_id=doc.id, version_number=1, is_current=True, content_hash=h)
            db.add(ver)
            await db.flush()

            claim = Claim(
                organization_id=org.id,
                document_version_id=ver.id,
                claim_text=claim_text,
                claim_type="obligation",
                status=ClaimStatus.VERIFIED,
            )
            db.add(claim)
            await db.flush()

            db.add(ClaimEvidence(claim_id=claim.id, document_id=doc.id, evidence_type="exact_quote", page_number=1, text_span=claim_text))
            db.add(ClaimTrustScore(claim_id=claim.id, source_score=0.95, freshness_score=0.95, evidence_score=0.95, consistency_score=0.95, authority_score=0.95, overall_score=0.95))
            db.add(DecisionEvaluation(
                audit_id=audit_id,
                organization_id=org.id,
                actor_id=str(user.id),
                actor_role="admin",
                decision_prompt=audit_prompt,
                verdict="ALLOW",
                risk_level="LOW",
                reasons=["PB1 synthetic audit record"],
                context_items=[{"claim_id": str(claim.id), "score": 0.95}],
                audit_token=f"tok-{uuid.uuid4().hex}",
                execution_ms=12,
            ))
            return doc

        doc_a = await _populate(
            org_a, user_a, ws_a1, "Alpha Policy", "Alpha Source",
            "PB1_ORG_A_DOC_SENTINEL",
            "PB1_ORG_A_CLAIM_SENTINEL: refunds within 30 days.",
            f"PB1-AUD-A-{uid}",
            "PB1_ORG_A_AUDIT_SENTINEL prompt",
        )
        # Also create second workspace folder in Org A for workspace-switch revalidation.
        db.add(Folder(organization_id=org_a.id, workspace_id=ws_a2, name="Beta Engineering", depth=0, is_system=True, folder_type="inbox", created_by=user_a.id))

        doc_b = await _populate(
            org_b, user_b, ws_b1, "Bravo Operations", "Bravo Source",
            "PB1_ORG_B_DOC_SENTINEL",
            "PB1_ORG_B_CLAIM_SENTINEL: approvals within 7 days.",
            f"PB1-AUD-B-{uid}",
            "PB1_ORG_B_AUDIT_SENTINEL prompt",
        )
        await db.commit()

        return {
            "email": email,
            "password": password,
            "org_a_id": str(org_a.id),
            "org_a_name": org_a.name,
            "org_b_id": str(org_b.id),
            "org_b_name": org_b.name,
            "ws_a1": ws_a1,
            "ws_a2": ws_a2,
            "ws_b1": ws_b1,
            "doc_a_id": str(doc_a.id),
            "doc_b_id": str(doc_b.id),
            "audit_a_id": f"PB1-AUD-A-{uid}",
            "audit_b_id": f"PB1-AUD-B-{uid}",
        }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(seed())))
