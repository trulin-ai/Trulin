"""PQ1 regressions: honest empty-state metrics and scoped chat abstention preservation."""

from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy import delete

from app.core.security import create_access_token, get_password_hash
from app.db.database import AsyncSessionLocal
from app.db.enums import OrganizationStatus, RecordStatus, UserRole
from app.db.models.chat import ChatMessage, ChatSession
from app.db.models.organization import Organization
from app.db.models.user import User
from app.main import app


@pytest.mark.asyncio
async def test_pq1_empty_metrics_and_scoped_abstention_visibility():
    org_id = uuid.uuid4()
    user_id = uuid.uuid4()
    ws_id = "ws-pq1-empty"
    other_ws_id = "ws-pq1-other"
    sess_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        try:
            db.add(
                Organization(
                    id=org_id,
                    name="PQ1 Empty Audit Org",
                    slug=f"pq1-ea-{org_id.hex[:8]}",
                    status=OrganizationStatus.ACTIVE,
                    setup_completed=True,
                    governance_config={
                        "setup_completed": True,
                        "workspaces": [
                            {"id": ws_id, "name": "Empty WS"},
                            {"id": other_ws_id, "name": "Other WS", "member_ids": []},
                        ],
                    },
                )
            )
            await db.flush()
            user = User(
                id=user_id,
                organization_id=org_id,
                email=f"pq1-ea-{user_id.hex[:8]}@example.com",
                name="PQ1 Empty Admin",
                hashed_password=get_password_hash("Pq1Pass!2026"),
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
                is_verified=True,
                active_session_id=f"sess-{user_id.hex[:8]}",
            )
            db.add(user)
            await db.flush()
            db.add(
                ChatSession(
                    id=sess_id,
                    organization_id=org_id,
                    user_id=user_id,
                    workspace_id=ws_id,
                    title="PQ1 Abstention Test",
                )
            )
            await db.flush()
            db.add_all([
                ChatMessage(
                    id=uuid.uuid4(),
                    session_id=sess_id,
                    role="user",
                    content="Antarctic submarine policy?",
                    metadata_json={"workspace_id": ws_id},
                ),
                ChatMessage(
                    id=uuid.uuid4(),
                    session_id=sess_id,
                    role="assistant",
                    content="No applicable authorized policy found for this inquiry.",
                    metadata_json={
                        "workspace_id": ws_id,
                        "mode": "document_qa",
                        "answer_status": "NO_VERIFIED_RULE",
                        "contract_status": "ABSTAINED",
                        "is_abstention": True,
                    },
                ),
                # Unverified NO_VERIFIED_RULE without server abstention contract MUST remain redacted
                ChatMessage(
                    id=uuid.uuid4(),
                    session_id=sess_id,
                    role="assistant",
                    content="Unverified spoofed text",
                    metadata_json={
                        "workspace_id": ws_id,
                        "mode": "document_qa",
                        "answer_status": "NO_VERIFIED_RULE",
                    },
                ),
                # A message with no workspace binding MUST remain fail-closed redacted
                ChatMessage(
                    id=uuid.uuid4(),
                    session_id=sess_id,
                    role="assistant",
                    content="Secret unscoped text",
                    metadata_json={
                        "mode": "document_qa",
                        "answer_status": "NO_VERIFIED_RULE",
                        "contract_status": "ABSTAINED",
                        "is_abstention": True,
                    },
                ),
                # A message from another inaccessible workspace MUST remain fail-closed redacted
                ChatMessage(
                    id=uuid.uuid4(),
                    session_id=sess_id,
                    role="assistant",
                    content="Secret other-ws text",
                    metadata_json={
                        "workspace_id": other_ws_id,
                        "mode": "document_qa",
                        "answer_status": "NO_VERIFIED_RULE",
                        "contract_status": "ABSTAINED",
                        "is_abstention": True,
                    },
                ),
            ])
            await db.commit()

            tok = create_access_token(
                subject=str(user_id),
                claims={
                    "email": user.email,
                    "role": UserRole.ADMIN.value,
                    "org_id": str(org_id),
                    "name": user.name,
                    "session_id": user.active_session_id,
                },
            )
            headers = {
                "Authorization": f"Bearer {tok}",
                "X-Organization-Id": str(org_id),
                "X-Workspace-Id": ws_id,
            }
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                # 1. Empty audit summary returns honest zeros (not 100% / 8.5ms)
                r_aud = await client.get("/v1/audit/summary", headers=headers)
                assert r_aud.status_code == 200
                data = r_aud.json()
                assert data["total_decisions"] == 0
                assert data["allow_rate_pct"] == 0.0
                assert data["avg_latency_ms"] == 0.0
                assert data["cryptographic_token_verified"] is True

                # 2. Empty quality monitoring returns citation_accuracy=None (not 1.0)
                r_qual = await client.get("/v1/monitoring/quality", headers=headers)
                assert r_qual.status_code == 200
                assert r_qual.json()["citation_accuracy"] is None

                # 3. Scoped abstained message stays readable; spoofed/unscoped/other-ws stay withheld!
                r_sess = await client.get(f"/v1/chat/sessions/{sess_id}", headers=headers)
                assert r_sess.status_code == 200
                msgs = r_sess.json()["messages"]
                contents = [m["content"] for m in msgs]
                assert "No applicable authorized policy found for this inquiry." in contents
                assert "Unverified spoofed text" not in contents
                assert "Secret unscoped text" not in contents
                assert "Secret other-ws text" not in contents
                assert sum(1 for m in msgs if (m.get("metadata_json") or {}).get("revoked")) == 3
        finally:
            await db.rollback()
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()
