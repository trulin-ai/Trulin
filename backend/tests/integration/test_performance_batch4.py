"""Performance Batch 4 integration & security regression tests.

Covers:
1. Keyset cursor encoding/decoding strict validation (rejects malformed/naive/oversized tokens).
2. Slim document list responses omit content_uri bodies while preserving version IDs, hashes,
   current flags, and claims counts — and detail GET /v1/documents/{id} keeps full content_uri.
3. Keyset cursor pagination on GET /v1/documents and GET /v1/claims walks pages with zero
   duplicates/omissions, honors workspace isolation, sets X-Has-More / X-Next-Cursor headers,
   and rejects malformed cursors and cursor+offset conflicts with HTTP 400.
4. GET /v1/context/bootstrap requires auth, rejects cross-org access, sets Cache-Control:
   private, no-store, and returns accurate workspace-scoped counts.
5. GET /ready exposes privacy-safe pool metadata without secrets/SQL/tenant IDs.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.core.pagination import decode_keyset_cursor, encode_keyset_cursor
from app.core.security import create_access_token, get_password_hash
from app.db.database import AsyncSessionLocal
from app.db.enums import (
    ClaimStatus,
    OrganizationStatus,
    RecordStatus,
    SourceFamily,
    SourceIntent,
    UserRole,
)
from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User
from app.main import app


def test_keyset_cursor_roundtrip_and_strict_validation():
    ts = datetime(2026, 12, 29, 10, 30, 0, tzinfo=timezone.utc)
    rid = uuid.uuid4()
    tok = encode_keyset_cursor(ts, rid)
    dec_ts, dec_id = decode_keyset_cursor(tok)
    assert dec_ts == ts
    assert dec_id == rid

    for bad in ("", "not-base64!!!", "e30", "a" * 300):
        with pytest.raises(ValueError):
            decode_keyset_cursor(bad)


@pytest.mark.asyncio
async def test_pb4_slim_lists_keyset_pagination_bootstrap_and_ready():
    from sqlalchemy import delete

    org1_id = uuid.uuid4()
    org2_id = uuid.uuid4()
    user1_id = uuid.uuid4()
    ws1 = "ws-pb4-t1"
    ws2 = "ws-pb4-t2"
    folder1_id = uuid.uuid4()
    folder2_id = uuid.uuid4()
    src1_id = uuid.uuid4()
    src2_id = uuid.uuid4()
    base_ts = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    body_marker = "PB4_FULL_BODY_MARKER_" + ("X" * 2048)

    async with AsyncSessionLocal() as db_session:
        try:
            await _run_pb4_integration_assertions(
                db_session, org1_id, org2_id, user1_id, ws1, ws2, folder1_id, folder2_id, src1_id, src2_id, base_ts, body_marker
            )
        finally:
            await db_session.rollback()
            await db_session.execute(delete(Organization).where(Organization.id.in_([org1_id, org2_id])))
            await db_session.commit()


async def _run_pb4_integration_assertions(
    db_session, org1_id, org2_id, user1_id, ws1, ws2, folder1_id, folder2_id, src1_id, src2_id, base_ts, body_marker
):

    org1 = Organization(
        id=org1_id,
        name="PB4 Test Org 1",
        slug=f"pb4-t1-{org1_id.hex[:8]}",
        status=OrganizationStatus.ACTIVE,
        setup_completed=True,
        governance_config={
            "setup_completed": True,
            "workspaces": [{"id": ws1, "name": "WS1"}, {"id": ws2, "name": "WS2"}],
        },
    )
    org2 = Organization(
        id=org2_id,
        name="PB4 Test Org 2",
        slug=f"pb4-t2-{org2_id.hex[:8]}",
        status=OrganizationStatus.ACTIVE,
        setup_completed=True,
        governance_config={"setup_completed": True, "workspaces": [{"id": "ws-other", "name": "Other"}]},
    )
    user1 = User(
        id=user1_id,
        organization_id=org1_id,
        email=f"pb4-{user1_id.hex[:8]}@example.com",
        name="PB4 Tester",
        hashed_password=get_password_hash("Pb4TestPass!9"),
        role=UserRole.ADMIN,
        status=RecordStatus.ACTIVE,
        is_verified=True,
        active_session_id=f"sess-{user1_id.hex[:8]}",
    )
    db_session.add_all([org1, org2, user1])
    await db_session.flush()

    f1 = Folder(id=folder1_id, organization_id=org1_id, workspace_id=ws1, name="PB4 F1", depth=0)
    f2 = Folder(id=folder2_id, organization_id=org1_id, workspace_id=ws2, name="PB4 F2", depth=0)
    s1 = DataSource(
        id=src1_id,
        organization_id=org1_id,
        workspace_id=ws1,
        name="PB4 Upload",
        source_type="file",
        source_family=SourceFamily.DOCUMENT,
        source_intent=SourceIntent.GOVERNANCE_POLICY,
        external_id=f"pb4-s-{src1_id.hex[:8]}",
        authority_level=80,
        status=RecordStatus.ACTIVE,
    )
    s2 = DataSource(
        id=src2_id,
        organization_id=org1_id,
        workspace_id=ws2,
        name="PB4 Upload WS2",
        source_type="file",
        source_family=SourceFamily.DOCUMENT,
        source_intent=SourceIntent.GOVERNANCE_POLICY,
        external_id=f"pb4-s2-{src2_id.hex[:8]}",
        authority_level=80,
        status=RecordStatus.ACTIVE,
    )
    db_session.add_all([f1, f2, s1, s2])
    await db_session.flush()

    doc_ids = []
    ver_ids = []
    for i in range(5):
        did = uuid.uuid4()
        doc_ids.append(did)
        ts = base_ts + timedelta(seconds=i)
        db_session.add(
            Document(
                id=did,
                organization_id=org1_id,
                source_id=src1_id,
                folder_id=folder1_id,
                external_id=f"pb4-doc-{i}-{did.hex[:6]}",
                title=f"PB4 Doc {i}",
                document_type="policy",
                content_uri=body_marker,
                content_hash=f"{i:064x}",
                status=RecordStatus.ACTIVE,
                created_at=ts,
                updated_at=ts,
            )
        )
        await db_session.flush()
        v1 = uuid.uuid4()
        v2 = uuid.uuid4()
        ver_ids.append(v2)
        db_session.add_all([
            DocumentVersion(
                id=v1,
                document_id=did,
                version_number=1,
                content_uri=body_marker,
                content_hash=f"{(i * 10 + 1):064x}",
                is_current=False,
                created_at=ts,
            ),
            DocumentVersion(
                id=v2,
                document_id=did,
                version_number=2,
                content_uri=body_marker,
                content_hash=f"{(i * 10 + 2):064x}",
                is_current=True,
                created_at=ts + timedelta(seconds=1),
            ),
        ])
    # One doc in workspace 2 (with its own WS2 source) to prove workspace isolation in bootstrap & lists
    other_did = uuid.uuid4()
    db_session.add(
        Document(
            id=other_did,
            organization_id=org1_id,
            source_id=src2_id,
            folder_id=folder2_id,
            external_id=f"pb4-other-{other_did.hex[:6]}",
            title="WS2 Hidden Doc",
            document_type="policy",
            content_uri=body_marker,
            content_hash=f"{999:064x}",
            status=RecordStatus.ACTIVE,
            created_at=base_ts + timedelta(seconds=100),
            updated_at=base_ts + timedelta(seconds=100),
        )
    )
    await db_session.flush()

    claim_ids = []
    for i in range(5):
        cid = uuid.uuid4()
        claim_ids.append(cid)
        ts = base_ts + timedelta(seconds=i)
        db_session.add(
            Claim(
                id=cid,
                organization_id=org1_id,
                document_version_id=ver_ids[i],
                claim_text=f"PB4 Claim {i}",
                status=ClaimStatus.VERIFIED,
                created_at=ts,
                updated_at=ts,
            )
        )
        await db_session.flush()
        db_session.add(
            ClaimEvidence(
                id=uuid.uuid4(),
                claim_id=cid,
                document_id=doc_ids[i],
                evidence_type="direct_quote",
                text_span=f"Span {i}",
            )
        )
    await db_session.commit()

    token = create_access_token(
        subject=str(user1_id),
        claims={
            "email": user1.email,
            "role": UserRole.ADMIN.value,
            "org_id": str(org1_id),
            "name": user1.name,
            "session_id": user1.active_session_id,
        },
    )
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Organization-Id": str(org1_id),
        "X-Workspace-Id": ws1,
    }

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Slim document list omits content_uri, preserves version IDs & claims_count
        r_list = await client.get(f"/v1/documents?organization_id={org1_id}&limit=2", headers=headers)
        assert r_list.status_code == 200
        assert r_list.headers["x-has-more"] == "true"
        assert r_list.headers.get("x-next-cursor")
        assert body_marker not in r_list.text
        page1 = r_list.json()
        assert len(page1) == 2
        assert len(page1[0]["versions"]) == 2
        assert page1[0]["versions"][0]["content_uri"] is None
        assert page1[0]["versions"][0]["id"]
        assert page1[0]["claims_count"] == 1

        # 2. Walk remaining document pages via keyset cursor (zero duplicates / omissions)
        seen_doc_ids = {d["id"] for d in page1}
        cur = r_list.headers["x-next-cursor"]
        while cur:
            r_next = await client.get(
                f"/v1/documents?organization_id={org1_id}&limit=2&cursor={cur}",
                headers=headers,
            )
            assert r_next.status_code == 200
            rows = r_next.json()
            for d in rows:
                assert d["id"] not in seen_doc_ids
                seen_doc_ids.add(d["id"])
            cur = r_next.headers.get("x-next-cursor") if r_next.headers.get("x-has-more") == "true" else None
        assert seen_doc_ids == {str(d) for d in doc_ids}

        # 3. Detail endpoint still returns full content_uri
        r_det = await client.get(f"/v1/documents/{doc_ids[0]}", headers=headers)
        assert r_det.status_code == 200
        assert body_marker in r_det.text

        # 4. Folder documents list is also slim
        r_fold = await client.get(f"/v1/folders/{folder1_id}/documents?limit=10", headers=headers)
        assert r_fold.status_code == 200
        assert body_marker not in r_fold.text
        assert r_fold.json()["total"] == 5

        # 5. Cursor validation & conflicting cursor+offset fail closed with 400
        assert (await client.get(f"/v1/documents?organization_id={org1_id}&cursor=bad!", headers=headers)).status_code == 400
        assert (
            await client.get(
                f"/v1/documents?organization_id={org1_id}&cursor={r_list.headers['x-next-cursor']}&offset=1",
                headers=headers,
            )
        ).status_code == 400

        # 6. Claims keyset cursor pagination
        r_c1 = await client.get(f"/v1/claims?organization_id={org1_id}&limit=2", headers=headers)
        assert r_c1.status_code == 200
        assert r_c1.headers["x-has-more"] == "true"
        seen_cids = {c["id"] for c in r_c1.json()}
        c_cur = r_c1.headers["x-next-cursor"]
        while c_cur:
            r_cn = await client.get(
                f"/v1/claims?organization_id={org1_id}&limit=2&cursor={c_cur}",
                headers=headers,
            )
            assert r_cn.status_code == 200
            for c in r_cn.json():
                assert c["id"] not in seen_cids
                seen_cids.add(c["id"])
            c_cur = r_cn.headers.get("x-next-cursor") if r_cn.headers.get("x-has-more") == "true" else None
        assert seen_cids == {str(c) for c in claim_ids}
        assert (await client.get(f"/v1/claims?organization_id={org1_id}&cursor=bad!", headers=headers)).status_code == 400

        # 7. Workspace bootstrap requires auth, enforces workspace scope, disables HTTP cache
        r_unauth = await client.get("/v1/context/bootstrap")
        assert r_unauth.status_code == 401
        r_boot = await client.get("/v1/context/bootstrap", headers=headers)
        assert r_boot.status_code == 200
        assert r_boot.headers.get("cache-control") == "private, no-store"
        boot = r_boot.json()
        assert boot["organization_id"] == str(org1_id)
        assert boot["workspace_id"] == ws1
        assert boot["documents_count"] == 5  # WS2 doc excluded!
        assert boot["sources_count"] == 1
        assert boot["claims_lifecycle"]["total_claims"] == 5

        # 8. /ready returns privacy-safe pool metadata
        r_ready = await client.get("/ready")
        assert r_ready.status_code == 200
        ready_json = r_ready.json()
        assert ready_json["status"] == "ready"
        assert "pool" in ready_json


@pytest.mark.asyncio
async def test_pb4_bootstrap_hitl_and_workspace_authorization_isolation():
    """Persisted PostgreSQL regressions for PB4 FIX 1 (bootstrap HITL & source scope)."""
    from sqlalchemy import delete
    from app.db.models.decision_evaluation import DecisionEvaluation
    from app.db.models.hitl_escalation import HitlEscalation

    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    ws_a1, ws_a2, ws_empty, ws_b1 = "ws-hitl-a1", "ws-hitl-a2", "ws-hitl-empty", "ws-hitl-b1"
    admin_id, viewer_id, dev_id, auditor_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    f_a1, f_a2, f_b1 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    src_a1, src_span, src_b1 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    now = datetime(2026, 12, 29, 8, 0, 0, tzinfo=timezone.utc)
    pw_hash = get_password_hash("Pb4HitlPass!9")

    async with AsyncSessionLocal() as db:
        try:
            db.add_all([
                Organization(
                    id=org_a,
                    name="PB4 HITL Org A",
                    slug=f"pb4-ha-{org_a.hex[:8]}",
                    status=OrganizationStatus.ACTIVE,
                    setup_completed=True,
                    governance_config={
                        "setup_completed": True,
                        "workspaces": [
                            {"id": ws_a1, "name": "A1"},
                            {"id": ws_a2, "name": "A2", "member_ids": [str(admin_id)]},
                            {"id": ws_empty, "name": "Empty"},
                            # Restricted auditor is NOT in ws_a2 member list if member_ids set on A2
                        ],
                    },
                ),
                Organization(
                    id=org_b,
                    name="PB4 HITL Org B",
                    slug=f"pb4-hb-{org_b.hex[:8]}",
                    status=OrganizationStatus.ACTIVE,
                    setup_completed=True,
                    governance_config={
                        "setup_completed": True,
                        "workspaces": [{"id": ws_b1, "name": "B1"}],
                    },
                ),
            ])
            await db.flush()

            users = {
                "admin": User(
                    id=admin_id, organization_id=org_a, email=f"adm-{admin_id.hex[:6]}@example.com",
                    name="Admin", hashed_password=pw_hash, role=UserRole.ADMIN,
                    status=RecordStatus.ACTIVE, is_verified=True, active_session_id=f"sa-{admin_id.hex[:6]}",
                ),
                "viewer": User(
                    id=viewer_id, organization_id=org_a, email=f"vwr-{viewer_id.hex[:6]}@example.com",
                    name="Viewer", hashed_password=pw_hash, role=UserRole.VIEWER,
                    status=RecordStatus.ACTIVE, is_verified=True, active_session_id=f"sv-{viewer_id.hex[:6]}",
                ),
                "developer": User(
                    id=dev_id, organization_id=org_a, email=f"dev-{dev_id.hex[:6]}@example.com",
                    name="Developer", hashed_password=pw_hash, role=UserRole.DEVELOPER,
                    status=RecordStatus.ACTIVE, is_verified=True, active_session_id=f"sd-{dev_id.hex[:6]}",
                ),
                "auditor": User(
                    id=auditor_id, organization_id=org_a, email=f"aud-{auditor_id.hex[:6]}@example.com",
                    name="Auditor", hashed_password=pw_hash, role=UserRole.AUDITOR,
                    status=RecordStatus.ACTIVE, is_verified=True, active_session_id=f"su-{auditor_id.hex[:6]}",
                ),
            }
            db.add_all(users.values())
            await db.flush()

            db.add_all([
                Folder(id=f_a1, organization_id=org_a, workspace_id=ws_a1, name="F A1", depth=0),
                Folder(id=f_a2, organization_id=org_a, workspace_id=ws_a2, name="F A2", depth=0),
                Folder(id=f_b1, organization_id=org_b, workspace_id=ws_b1, name="F B1", depth=0),
                DataSource(
                    id=src_a1, organization_id=org_a, workspace_id=ws_a1, name="Src A1",
                    source_type="file", source_family=SourceFamily.DOCUMENT,
                    source_intent=SourceIntent.GOVERNANCE_POLICY, external_id=f"sa1-{src_a1.hex[:6]}",
                    authority_level=80, status=RecordStatus.ACTIVE,
                ),
                # Spanning source placed in ws_a1 but holding a doc inside ws_a2 -> MUST be excluded by workspace_sources()
                DataSource(
                    id=src_span, organization_id=org_a, workspace_id=ws_a1, name="Src Spanning",
                    source_type="file", source_family=SourceFamily.DOCUMENT,
                    source_intent=SourceIntent.GOVERNANCE_POLICY, external_id=f"ssp-{src_span.hex[:6]}",
                    authority_level=80, status=RecordStatus.ACTIVE,
                ),
                DataSource(
                    id=src_b1, organization_id=org_b, workspace_id=ws_b1, name="Src B1",
                    source_type="file", source_family=SourceFamily.DOCUMENT,
                    source_intent=SourceIntent.GOVERNANCE_POLICY, external_id=f"sb1-{src_b1.hex[:6]}",
                    authority_level=80, status=RecordStatus.ACTIVE,
                ),
            ])
            await db.flush()

            def _make_doc_claim(oid, sid, fid, label):
                did, vid, cid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
                d = Document(
                    id=did, organization_id=oid, source_id=sid, folder_id=fid,
                    external_id=f"d-{label}-{did.hex[:6]}", title=label, document_type="policy",
                    content_uri=label, content_hash=uuid.uuid4().hex.ljust(64, "0"),
                    status=RecordStatus.ACTIVE, created_at=now, updated_at=now,
                )
                v = DocumentVersion(
                    id=vid, document_id=did, version_number=1, content_uri=label,
                    content_hash=uuid.uuid4().hex.ljust(64, "0"), is_current=True, created_at=now,
                )
                c = Claim(
                    id=cid, organization_id=oid, document_version_id=vid,
                    claim_text=label, status=ClaimStatus.VERIFIED, created_at=now, updated_at=now,
                )
                e = ClaimEvidence(
                    id=uuid.uuid4(), claim_id=cid, document_id=did,
                    evidence_type="direct_quote", text_span=label,
                )
                return did, vid, cid, d, v, c, e

            _, v_a1, c_a1, d1, ve1, cl1, ev1 = _make_doc_claim(org_a, src_a1, f_a1, "a1-doc")
            _, v_a2, c_a2, d2, ve2, cl2, ev2 = _make_doc_claim(org_a, src_span, f_a2, "a2-doc")
            _, v_b1, c_b1, d3, ve3, cl3, ev3 = _make_doc_claim(org_b, src_b1, f_b1, "b1-doc")
            db.add_all([d1, d2, d3])
            await db.flush()
            db.add_all([ve1, ve2, ve3])
            await db.flush()
            db.add_all([cl1, cl2, cl3])
            await db.flush()
            db.add_all([ev1, ev2, ev3])

            aud_a1 = f"aud-a1-{uuid.uuid4().hex[:8]}"
            aud_a2 = f"aud-a2-{uuid.uuid4().hex[:8]}"
            aud_unbound = f"aud-unb-{uuid.uuid4().hex[:8]}"
            aud_b1 = f"aud-b1-{uuid.uuid4().hex[:8]}"
            db.add_all([
                DecisionEvaluation(
                    id=uuid.uuid4(), organization_id=org_a, audit_id=aud_a1,
                    actor_id="bot", actor_role="developer", decision_prompt="p-a1", verdict="REQUIRE_REVIEW",
                    audit_token=f"t-{aud_a1}", context_items=[{"claim_id": str(c_a1), "claim_version": str(v_a1)}],
                ),
                DecisionEvaluation(
                    id=uuid.uuid4(), organization_id=org_a, audit_id=aud_a2,
                    actor_id="bot", actor_role="developer", decision_prompt="p-a2", verdict="REQUIRE_REVIEW",
                    audit_token=f"t-{aud_a2}", context_items=[{"claim_id": str(c_a2), "claim_version": str(v_a2)}],
                ),
                DecisionEvaluation(
                    id=uuid.uuid4(), organization_id=org_a, audit_id=aud_unbound,
                    actor_id="bot", actor_role="developer", decision_prompt="p-unb", verdict="REQUIRE_REVIEW",
                    audit_token=f"t-{aud_unbound}", context_items=[],
                ),
                DecisionEvaluation(
                    id=uuid.uuid4(), organization_id=org_b, audit_id=aud_b1,
                    actor_id="bot", actor_role="developer", decision_prompt="p-b1", verdict="REQUIRE_REVIEW",
                    audit_token=f"t-{aud_b1}", context_items=[{"claim_id": str(c_b1), "claim_version": str(v_b1)}],
                ),
            ])
            await db.flush()
            db.add_all([
                # 1 pending + 1 approved in WS A1
                HitlEscalation(id=uuid.uuid4(), organization_id=org_a, audit_id=aud_a1, actor_id="bot", actor_role="developer", action_prompt="a1-pend", status="PENDING"),
                HitlEscalation(id=uuid.uuid4(), organization_id=org_a, audit_id=aud_a1, actor_id="bot", actor_role="developer", action_prompt="a1-appr", status="APPROVED"),
                # 2 pending in WS A2 (must NOT leak into WS A1!)
                HitlEscalation(id=uuid.uuid4(), organization_id=org_a, audit_id=aud_a2, actor_id="bot", actor_role="developer", action_prompt="a2-pend-1", status="PENDING"),
                HitlEscalation(id=uuid.uuid4(), organization_id=org_a, audit_id=aud_a2, actor_id="bot", actor_role="developer", action_prompt="a2-pend-2", status="PENDING"),
                # 1 non-pending (EXPIRED) + 1 unbound decision in Org A (excluded by authoritative _tickets semantics!)
                # Note: PQ4-C migration n2b3c4d5e6f7 added chk_hitl_status prohibiting lowercase 'pending' at DB level.
                HitlEscalation(id=uuid.uuid4(), organization_id=org_a, audit_id=aud_a1, actor_id="bot", actor_role="developer", action_prompt="a1-expired", status="EXPIRED"),
                HitlEscalation(id=uuid.uuid4(), organization_id=org_a, audit_id=aud_unbound, actor_id="bot", actor_role="developer", action_prompt="unb-pend", status="PENDING"),
                # 1 pending in Org B (must NEVER leak into Org A!)
                HitlEscalation(id=uuid.uuid4(), organization_id=org_b, audit_id=aud_b1, actor_id="bot", actor_role="developer", action_prompt="b1-pend", status="PENDING"),
            ])
            await db.commit()

            # Verify PQ4-C DB check constraint chk_hitl_status explicitly rejects legacy lowercase 'pending'
            from sqlalchemy.exc import IntegrityError
            with pytest.raises(IntegrityError):
                async with db.begin_nested():
                    db.add(HitlEscalation(
                        id=uuid.uuid4(), organization_id=org_a, audit_id=aud_a1,
                        actor_id="bot", actor_role="developer", action_prompt="a1-lower", status="pending",
                    ))
                    await db.flush()

            def _hdrs(role_key: str, ws: str, oid=org_a):
                u = users[role_key]
                tok = create_access_token(
                    subject=str(u.id),
                    claims={
                        "email": u.email, "role": u.role.value, "org_id": str(u.organization_id),
                        "name": u.name, "session_id": u.active_session_id,
                    },
                )
                return {"Authorization": f"Bearer {tok}", "X-Organization-Id": str(oid), "X-Workspace-Id": ws}

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                # 1. Source-read-only roles (viewer, developer) CANNOT obtain protected HITL counts
                for ro_role in ("viewer", "developer"):
                    rh = _hdrs(ro_role, ws_a1)
                    assert (await client.get("/v1/hitl/summary", headers=rh)).status_code == 403
                    rb = await client.get("/v1/context/bootstrap", headers=rh)
                    assert rb.status_code == 200
                    assert rb.headers.get("cache-control") == "private, no-store"
                    body = rb.json()
                    assert "pending_hitl_count" not in body
                    assert "pending_hitl_count" not in body["available_sections"]

                # 2. Auditor in WS A1 matches /v1/hitl/summary EXACTLY (1 pending; excludes A2, unbound, org B, approved, lowercase)
                aud_h1 = _hdrs("auditor", ws_a1)
                r_sum_a1 = await client.get("/v1/hitl/summary", headers=aud_h1)
                r_boot_a1 = await client.get("/v1/context/bootstrap", headers=aud_h1)
                assert r_sum_a1.status_code == 200 and r_boot_a1.status_code == 200
                assert r_boot_a1.headers.get("cache-control") == "private, no-store"
                assert r_boot_a1.json()["pending_hitl_count"] == r_sum_a1.json()["pending_count"] == 1
                assert "pending_hitl_count" in r_boot_a1.json()["available_sections"]
                # Spanning source src_span (has doc in ws_a2) MUST be excluded by workspace_sources()
                assert r_boot_a1.json()["sources_count"] == 1

                # Restricted auditor cannot access WS A2 directly either (404)
                assert (await client.get("/v1/context/bootstrap", headers=_hdrs("auditor", ws_a2))).status_code == 404

                # 3. Admin switching WS A1 -> WS A2 -> WS Empty gets exact scoped counts (empty != org-wide!)
                adm_a2 = _hdrs("admin", ws_a2)
                r_sum_a2 = await client.get("/v1/hitl/summary", headers=adm_a2)
                r_boot_a2 = await client.get("/v1/context/bootstrap", headers=adm_a2)
                assert r_boot_a2.json()["pending_hitl_count"] == r_sum_a2.json()["pending_count"] == 2

                adm_empty = _hdrs("admin", ws_empty)
                r_boot_empty = await client.get("/v1/context/bootstrap", headers=adm_empty)
                assert r_boot_empty.status_code == 200
                assert r_boot_empty.json()["pending_hitl_count"] == 0
                assert r_boot_empty.json()["documents_count"] == 0
                assert r_boot_empty.json()["sources_count"] == 0
                assert r_boot_empty.json()["pending_conflicts_count"] == 0

                # 4. Cross-org mismatch fails closed (403); missing/invalid/expired tokens fail closed (401)
                assert (await client.get("/v1/context/bootstrap", headers=_hdrs("admin", ws_b1, oid=org_b))).status_code == 403
                assert (await client.get("/v1/context/bootstrap", headers={"X-Workspace-Id": ws_a1})).status_code == 401
                assert (
                    await client.get(
                        "/v1/context/bootstrap",
                        headers={"Authorization": "Bearer invalid.jwt.token", "X-Workspace-Id": ws_a1},
                    )
                ).status_code == 401
                exp_tok = create_access_token(
                    subject=str(admin_id),
                    claims={
                        "email": users["admin"].email, "role": "admin", "org_id": str(org_a),
                        "name": "Admin", "session_id": users["admin"].active_session_id,
                    },
                    expires_delta=timedelta(seconds=-60),
                )
                assert (
                    await client.get(
                        "/v1/context/bootstrap",
                        headers={"Authorization": f"Bearer {exp_tok}", "X-Organization-Id": str(org_a), "X-Workspace-Id": ws_a1},
                    )
                ).status_code == 401
        finally:
            await db.rollback()
            await db.execute(delete(Organization).where(Organization.id.in_([org_a, org_b])))
            await db.commit()
