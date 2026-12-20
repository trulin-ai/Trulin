"""Phase 3B.3B: Historical context revocation tests on disposable PostgreSQL."""
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.models.chat import ChatMessage, ChatSession
from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.data_source import DataSource
from app.db.models.decision_evaluation import DecisionEvaluation
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.services.chat_service import ChatService
from .disposable_db import require_disposable_db
from .test_auth_tenant_isolation_runtime import _delete_two_tenants, _seed_two_tenants


@pytest.fixture
async def client():
    await require_disposable_db()
    async with AsyncClient(transport=ASGITransport(app=app_ref()), base_url="http://test/v1/") as c:
        yield c


def app_ref():
    from app.main import app
    return app


@pytest.fixture
async def historical_env(client):
    ids = await _seed_two_tenants()
    org, other, uid, _, _, sid = ids[:6]
    try:
        async with AsyncSessionLocal() as db:
            org_row = await db.get(Organization, org)
            org_row.governance_config = {
                "workspaces": [
                    {"id": "shared", "name": "Shared", "member_ids": [str(uid)]},
                    {"id": "private", "name": "Private", "member_ids": [str(uid)]},
                ]
            }
            await db.flush()

            seeded = {}
            for ws_key, marker in [("shared", "Shared3B"), ("private", "SecretPrivate3B")]:
                folder = Folder(organization_id=org, name=marker, workspace_id=ws_key)
                src = DataSource(organization_id=org, source_type="slack", name=marker)
                db.add_all([folder, src])
                await db.flush()
                doc = Document(organization_id=org, folder_id=folder.id, source_id=src.id, title=marker)
                db.add(doc)
                await db.flush()
                ver = DocumentVersion(document_id=doc.id, version_number=1)
                db.add(ver)
                await db.flush()
                claim = Claim(
                    organization_id=org,
                    document_version_id=ver.id,
                    claim_text=f"{marker} policy clause",
                    claim_type="rule",
                    status="active",
                )
                db.add(claim)
                await db.flush()
                db.add(ClaimEvidence(claim_id=claim.id, document_id=doc.id, evidence_type="text", text_span=claim.claim_text))
                audit_id = str(uuid4())
                decision = DecisionEvaluation(
                    organization_id=org,
                    audit_id=audit_id,
                    actor_id=str(uid),
                    actor_role="admin",
                    decision_prompt=marker,
                    verdict="ALLOW",
                    risk_level="LOW",
                    reasons=[],
                    context_items=[{"claim_id": str(claim.id), "claim": marker}],
                    audit_token=uuid4().hex,
                    execution_ms=1,
                )
                db.add(decision)
                seeded[ws_key] = {"folder": folder, "doc": doc, "claim": claim, "audit_id": audit_id}

            all_session = ChatSession(
                organization_id=org,
                user_id=uid,
                user_name="Tenant A user",
                user_role="admin",
                title="Mixed History",
                workspace_id="all",
            )
            shared_session = ChatSession(
                organization_id=org,
                user_id=uid,
                user_name="Tenant A user",
                user_role="admin",
                title="Shared History",
                workspace_id="shared",
            )
            private_session = ChatSession(
                organization_id=org,
                user_id=uid,
                user_name="Tenant A user",
                user_role="admin",
                title="Private History",
                workspace_id="private",
            )
            db.add_all([all_session, shared_session, private_session])
            await db.flush()

            for ws_key, marker in [("shared", "Shared3B"), ("private", "SecretPrivate3B")]:
                info = seeded[ws_key]
                db.add(ChatMessage(
                    session_id=all_session.id,
                    role="user",
                    content=f"Question about {marker}",
                    metadata_json={"workspace_id": ws_key},
                ))
                db.add(ChatMessage(
                    session_id=all_session.id,
                    role="assistant",
                    content=f"Answer citing {marker}",
                    metadata_json={
                        "mode": "qa",
                        "workspace_id": ws_key,
                        "audit_id": info["audit_id"],
                        "retrieved_claim_ids": [str(info["claim"].id)],
                        "selected_sources": [marker],
                        "citations": [{
                            "claim_id": str(info["claim"].id),
                            "document_id": str(info["doc"].id),
                            "source_title": marker,
                        }],
                    },
                ))

            db.add(ChatMessage(
                session_id=shared_session.id,
                role="assistant",
                content="Shared answer citing SecretPrivate3B",
                metadata_json={
                    "mode": "qa",
                    "workspace_id": "shared",
                    "retrieved_claim_ids": [str(seeded["private"]["claim"].id)],
                    "citations": [{
                        "claim_id": str(seeded["private"]["claim"].id),
                        "document_id": str(seeded["private"]["doc"].id),
                        "source_title": "SecretPrivate3B",
                    }],
                },
            ))
            await db.commit()

        token = create_access_token(subject=str(uid), claims={"session_id": sid})
        client.headers.update({"Authorization": f"Bearer {token}"})
        yield org, uid, seeded, all_session.id, shared_session.id, private_session.id
    finally:
        await _delete_two_tenants(ids)


async def test_stored_chat_redacts_revoked_workspace_and_evidence(client, historical_env):
    org, uid, seeded, all_sid, shared_sid, private_sid = historical_env

    # Before revocation: all messages visible in 'all' session
    before = await client.get(f"chat/sessions/{all_sid}")
    assert before.status_code == 200
    assert "Shared3B" in before.text
    assert "SecretPrivate3B" in before.text

    # Revoke 'private' workspace membership from user
    async with AsyncSessionLocal() as db:
        org_row = await db.get(Organization, org)
        org_row.governance_config = {
            "workspaces": [
                {"id": "shared", "name": "Shared", "member_ids": [str(uid)]},
                {"id": "private", "name": "Private", "member_ids": []},
            ]
        }
        await db.commit()

    # Private session is now 404 and omitted from session list
    assert (await client.get(f"chat/sessions/{private_sid}")).status_code == 404
    listed = await client.get("chat/sessions")
    assert listed.status_code == 200
    listed_ids = {item["id"] for item in listed.json()}
    assert str(private_sid) not in listed_ids
    assert str(all_sid) in listed_ids

    # 'all' session keeps Shared3B but redacts SecretPrivate3B messages & metadata
    after = await client.get(f"chat/sessions/{all_sid}")
    assert after.status_code == 200
    assert "Shared3B" in after.text
    assert "SecretPrivate3B" not in after.text
    assert str(seeded["private"]["claim"].id) not in after.text
    revoked_msgs = [m for m in after.json()["messages"] if (m.get("metadata_json") or {}).get("revoked")]
    assert len(revoked_msgs) == 2

    # 'shared' session cannot leak citations/claims from 'private' even while session.workspace_id == 'shared'
    moved = await client.get(f"chat/sessions/{shared_sid}")
    assert moved.status_code == 200
    assert "SecretPrivate3B" not in moved.text
    assert moved.json()["messages"][0]["metadata_json"]["revoked"] is True


async def test_rewrite_history_excludes_revoked_workspace_questions(client, historical_env, monkeypatch):
    org, uid, _, all_sid, _, _ = historical_env

    # Revoke 'private' workspace membership from user
    async with AsyncSessionLocal() as db:
        org_row = await db.get(Organization, org)
        org_row.governance_config = {
            "workspaces": [
                {"id": "shared", "name": "Shared", "member_ids": [str(uid)]},
                {"id": "private", "name": "Private", "member_ids": []},
            ]
        }
        await db.commit()

    captured_history = []

    async def fake_resolve(query, history):
        captured_history.extend(history)
        return query

    async with AsyncSessionLocal() as db:
        svc = ChatService(db)
        monkeypatch.setattr(svc.resolver, "resolve_query", fake_resolve)
        monkeypatch.setattr(
            "app.services.chat_service.ContextRetrievalEngine.query_context",
            AsyncMock(side_effect=RuntimeError("stop-after-rewrite")),
        )
        with pytest.raises(RuntimeError, match="stop-after-rewrite"):
            await svc.process_user_message(
                session_id=all_sid,
                organization_id=org,
                content="Follow up question",
                user_id=uid,
                user_name="Tenant A user",
                user_role="admin",
                workspace_id="shared",
            )

    contents = [item["content"] for item in captured_history]
    assert any("Shared3B" in c for c in contents)
    assert not any("SecretPrivate3B" in c for c in contents)
