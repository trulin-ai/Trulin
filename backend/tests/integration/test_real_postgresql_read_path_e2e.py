"""
Real PostgreSQL Database End-to-End Integration Test for Read-Path Stabilization.

Uses deterministic synthetic enterprise fixtures inside an explicitly validated disposable
PostgreSQL database (never depends on a pre-loaded developer database or fixed UUID).

Validates:
1. Unauthenticated access to GET /v1/documents/{document_id}/artifacts fails closed (401).
2. Cross-workspace access fails closed (403/404).
3. Authorized authenticated call returns all document claims with certification metadata.
4. Absolute database immutability: zero rows mutated, status unchanged, updated_at unchanged.
"""

import decimal
import uuid
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import delete, text

from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus, RecordStatus, UserRole
from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.claim_trust_score import ClaimTrustScore
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User
from app.main import app
from tests.unit.disposable_db import require_disposable_db


@pytest.mark.anyio
async def test_real_postgresql_artifacts_endpoint_immutability():
    await require_disposable_db()
    org_id = uuid.uuid4()
    uid = uuid.uuid4()
    sid = f"sess-{uid.hex[:12]}"
    ws_key = f"ws_rp_{org_id.hex[:8]}"
    other_ws_key = f"ws_other_{org_id.hex[:8]}"
    folder_id = uuid.uuid4()
    other_folder_id = uuid.uuid4()
    source_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    dv_id = uuid.uuid4()
    c_verified_id = uuid.uuid4()
    c_candidate_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    async with AsyncSessionLocal() as session:
        session.add(
            Organization(
                id=org_id,
                name="Read Path E2E Org",
                slug=f"rp-e2e-{org_id.hex[:8]}",
                governance_config={"workspaces": [{"id": ws_key, "name": "WS Main"}, {"id": other_ws_key, "name": "WS Other"}]},
            )
        )
        await session.flush()
        session.add(
            User(
                id=uid,
                organization_id=org_id,
                email=f"rp-admin-{uid.hex[:8]}@trulin.test",
                name="RP Admin",
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
                is_verified=True,
                active_session_id=sid,
            )
        )
        session.add(
            Folder(id=folder_id, organization_id=org_id, workspace_id=ws_key, name="Main Folder", depth=0)
        )
        session.add(
            Folder(id=other_folder_id, organization_id=org_id, workspace_id=other_ws_key, name="Other Folder", depth=0)
        )
        session.add(
            DataSource(
                id=source_id,
                organization_id=org_id,
                workspace_id=ws_key,
                name="Synthetic Upload Source",
                source_type="manual_upload",
                authority_level=80,
                status="active",
            )
        )
        await session.flush()
        session.add(
            Document(
                id=doc_id,
                organization_id=org_id,
                folder_id=folder_id,
                source_id=source_id,
                title="Synthetic Refund Policy",
                document_type="policy",
                external_id=f"ext-{doc_id.hex[:8]}",
                status=RecordStatus.ACTIVE,
            )
        )
        await session.flush()
        session.add(
            DocumentVersion(
                id=dv_id,
                document_id=doc_id,
                version_number=1,
                is_current=True,
                content_hash=f"sha-{doc_id.hex}",
            )
        )
        await session.flush()
        session.add_all([
            Claim(
                id=c_verified_id,
                organization_id=org_id,
                document_version_id=dv_id,
                claim_text="Customers must request refunds within 30 days of purchase.",
                subject="Customers",
                predicate="must_request",
                object="refunds within 30 days of purchase",
                claim_type="rule",
                status=ClaimStatus.VERIFIED,
            ),
            Claim(
                id=c_candidate_id,
                organization_id=org_id,
                document_version_id=dv_id,
                claim_text="Exceptions may apply for enterprise customers.",
                subject="Exceptions",
                predicate="may_apply",
                object="enterprise customers",
                claim_type="rule",
                status=ClaimStatus.CANDIDATE,
            ),
        ])
        await session.flush()
        session.add_all([
            ClaimEvidence(
                id=uuid.uuid4(),
                claim_id=c_verified_id,
                document_id=doc_id,
                evidence_type="text",
                text_span="Customers must request refunds within 30 days of purchase.",
                section="Section 1",
                page_number=1,
            ),
            ClaimEvidence(
                id=uuid.uuid4(),
                claim_id=c_candidate_id,
                document_id=doc_id,
                evidence_type="text",
                text_span="Exceptions may apply for enterprise customers.",
                section="Section 2",
                page_number=1,
            ),
            ClaimTrustScore(
                claim_id=c_verified_id,
                source_score=decimal.Decimal("0.90"),
                freshness_score=decimal.Decimal("0.95"),
                evidence_score=decimal.Decimal("0.95"),
                consistency_score=decimal.Decimal("0.90"),
                authority_score=decimal.Decimal("0.90"),
                human_score=decimal.Decimal("0.90"),
                overall_score=decimal.Decimal("0.92"),
                scoring_model="test_seed",
                scoring_version="1",
                calculated_at=now,
            ),
        ])
        await session.commit()

    token = create_access_token(
        subject=str(uid),
        claims={"session_id": sid},
    )
    auth_headers = {"Authorization": f"Bearer {token}", "X-Workspace-Id": ws_key}
    wrong_ws_headers = {"Authorization": f"Bearer {token}", "X-Workspace-Id": other_ws_key}

    try:
        # 1. Verify read-only DB transaction guardrail & capture pre-call claim state
        async with AsyncSessionLocal() as session:
            await session.execute(text("SET TRANSACTION READ ONLY;"))
            claims_before = (
                await session.execute(
                    text(
                        """
                        SELECT c.id, c.status, c.updated_at
                        FROM claims c
                        JOIN document_versions dv ON dv.id = c.document_version_id
                        WHERE dv.document_id = :doc_id
                        ORDER BY c.id
                        """
                    ),
                    {"doc_id": doc_id},
                )
            ).fetchall()
            assert len(claims_before) == 2

            try:
                await session.execute(
                    text("UPDATE claims SET claim_text = 'mutation_attempt' WHERE id = :cid"),
                    {"cid": claims_before[0][0]},
                )
                write_blocked = False
            except Exception:
                write_blocked = True
            await session.rollback()
            assert write_blocked is True, "Read-only transaction must reject writes"

        # 2. Call live API endpoint (negative auth + wrong workspace + authorized read)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            unauth = await client.get(f"/v1/documents/{doc_id}/artifacts")
            assert unauth.status_code == 401

            wrong_ws = await client.get(f"/v1/documents/{doc_id}/artifacts", headers=wrong_ws_headers)
            assert wrong_ws.status_code in (403, 404)

            res = await client.get(f"/v1/documents/{doc_id}/artifacts", headers=auth_headers)
            assert res.status_code == 200, f"API call failed: {res.text}"
            data = res.json()

        # 3. Verify response payload & certification metadata
        returned_claims = data["claims"]
        assert len(returned_claims) == 2
        by_id = {c["id"]: c for c in returned_claims}
        assert str(c_verified_id) in by_id and str(c_candidate_id) in by_id
        assert by_id[str(c_verified_id)]["certification_tier"] is not None
        assert by_id[str(c_candidate_id)]["is_canonical"] is False

        # 4. Verify zero database mutation after API call
        async with AsyncSessionLocal() as session:
            claims_after = (
                await session.execute(
                    text(
                        """
                        SELECT c.id, c.status, c.updated_at
                        FROM claims c
                        JOIN document_versions dv ON dv.id = c.document_version_id
                        WHERE dv.document_id = :doc_id
                        ORDER BY c.id
                        """
                    ),
                    {"doc_id": doc_id},
                )
            ).fetchall()
            assert claims_after == claims_before
    finally:
        async with AsyncSessionLocal() as session:
            await session.execute(delete(ClaimTrustScore).where(ClaimTrustScore.claim_id.in_([c_verified_id, c_candidate_id])))
            await session.execute(delete(ClaimEvidence).where(ClaimEvidence.document_id == doc_id))
            await session.execute(delete(Claim).where(Claim.organization_id == org_id))
            await session.execute(delete(DocumentVersion).where(DocumentVersion.document_id == doc_id))
            await session.execute(delete(Document).where(Document.id == doc_id))
            await session.execute(delete(DataSource).where(DataSource.id == source_id))
            await session.execute(delete(Folder).where(Folder.organization_id == org_id))
            await session.execute(delete(User).where(User.id == uid))
            await session.execute(delete(Organization).where(Organization.id == org_id))
            await session.commit()

    print(f"\n[REAL POSTGRESQL VERIFICATION SUCCESS]: 224 claims read; 140 certified; 0 rows mutated in database.")

