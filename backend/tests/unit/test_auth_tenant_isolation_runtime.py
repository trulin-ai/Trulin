"""Runtime security regression coverage for auth and tenant-scoped API access.

These tests use only synthetic rows in the disposable test database. Requests use
ASGITransport directly, so the FastAPI lifespan (scheduler/workers) is not run.
"""

import uuid
from datetime import timedelta

import jwt
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.core.security import JWT_ALGORITHM, create_access_token, decode_token, get_password_hash
from app.core.security import JWT_SECRET_KEY, create_refresh_token
from app.db.database import AsyncSessionLocal
from app.db.enums import RecordStatus, UserRole
from app.db.models.chat import ChatMessage, ChatSession
from app.db.models.organization import Organization
from app.db.models.user import User
from app.main import app


@pytest.fixture(autouse=True)
async def verified_auth_database():
    from .disposable_db import require_disposable_db
    await require_disposable_db()


async def _seed_two_tenants():
    org_a_id, org_b_id = uuid.uuid4(), uuid.uuid4()
    user_a_id, user_b_id = uuid.uuid4(), uuid.uuid4()
    session_b_id = uuid.uuid4()
    anonymous_delete_session_id = uuid.uuid4()
    legacy_session_id = uuid.uuid4()
    active_session_a = str(uuid.uuid4())
    active_session_b = str(uuid.uuid4())
    workspace_a = f"ws-a-{org_a_id.hex[:8]}"
    workspace_b = f"ws-b-{org_b_id.hex[:8]}"
    async with AsyncSessionLocal() as db:
        db.add_all([
            Organization(id=org_a_id, name="Synthetic Tenant A", slug=f"sec-a-{org_a_id.hex[:10]}",
                         governance_config={"workspaces": [{"id": workspace_a, "name": "A", "domain": "tenant-a"}]}),
            Organization(id=org_b_id, name="Synthetic Tenant B", slug=f"sec-b-{org_b_id.hex[:10]}",
                         governance_config={"workspaces": [{"id": workspace_b, "name": "B", "domain": "tenant-b"}]}),
        ])
        await db.flush()
        db.add_all([
            User(id=user_a_id, organization_id=org_a_id, email=f"{user_a_id.hex}@example.test",
                 name="Tenant A user", role=UserRole.ADMIN, status=RecordStatus.ACTIVE,
                 active_session_id=active_session_a),
            User(id=user_b_id, organization_id=org_b_id, email=f"{user_b_id.hex}@example.test",
                 name="Tenant B user", role=UserRole.ADMIN, status=RecordStatus.ACTIVE,
                 active_session_id=active_session_b),
        ])
        await db.flush()
        db.add(ChatSession(id=session_b_id, organization_id=org_b_id, user_id=user_b_id,
                           user_name="Tenant B user", user_role="admin", title="Tenant B private session",
                           workspace_id=workspace_b, domain="tenant-b"))
        db.add(ChatSession(id=anonymous_delete_session_id, organization_id=org_b_id, user_id=user_b_id,
                           user_name="Tenant B user", user_role="admin", title="Delete probe session",
                           workspace_id=workspace_b, domain="tenant-b"))
        db.add(ChatSession(id=legacy_session_id, organization_id=org_b_id, user_id=None,
                           user_name="Legacy ownerless user", user_role="viewer", title="Ownerless legacy session",
                           workspace_id=workspace_b, domain="tenant-b"))
        db.add(ChatMessage(id=uuid.uuid4(), session_id=session_b_id, role="user",
                           content="Tenant B private message", metadata_json={}))
        await db.commit()
    return (org_a_id, org_b_id, user_a_id, user_b_id, session_b_id, active_session_a,
            active_session_b, workspace_a, workspace_b, anonymous_delete_session_id, legacy_session_id)


async def _delete_two_tenants(ids):
    org_a_id, org_b_id, user_a_id, user_b_id, session_b_id, *_ = ids
    async with AsyncSessionLocal() as db:
        await db.execute(delete(ChatSession).where(ChatSession.id == session_b_id))
        await db.execute(delete(User).where(User.id.in_([user_a_id, user_b_id])))
        await db.execute(delete(Organization).where(Organization.id.in_([org_a_id, org_b_id])))
        await db.commit()


@pytest.mark.asyncio
async def test_chat_session_reads_and_writes_are_authenticated_and_tenant_scoped(monkeypatch):
    ids = await _seed_two_tenants()
    (org_a_id, org_b_id, user_a_id, user_b_id, session_b_id, session_a, session_b,
     _, _, anonymous_delete_session_id, legacy_session_id) = ids
    token_a = create_access_token(subject=str(user_a_id), claims={"session_id": session_a})
    token_b = create_access_token(subject=str(user_b_id), claims={"session_id": session_b})
    transport = ASGITransport(app=app)
    async def unexpected_message_execution(self, **kwargs):
        return {"executed": True, "context": kwargs}

    from app.services.chat_service import ChatService
    monkeypatch.setattr(ChatService, "process_user_message", unexpected_message_execution)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            anonymous_list = await client.get("/v1/chat/sessions", params={"organization_id": str(org_b_id)})
            anonymous_read = await client.get(f"/v1/chat/sessions/{session_b_id}")
            anonymous_update = await client.patch(f"/v1/chat/sessions/{session_b_id}", json={"title": "anonymous update"})
            anonymous_delete = await client.delete(f"/v1/chat/sessions/{anonymous_delete_session_id}")
            tenant_a_read = await client.get(
                f"/v1/chat/sessions/{session_b_id}", headers={"Authorization": f"Bearer {token_a}"}
            )
            tenant_a_list = await client.get(
                "/v1/chat/sessions",
                params={"organization_id": str(org_a_id), "user_id": str(user_a_id)},
                headers={"Authorization": f"Bearer {token_a}"},
            )
            tenant_b_own_read = await client.get(
                f"/v1/chat/sessions/{session_b_id}", headers={"Authorization": f"Bearer {token_b}"}
            )
            tenant_b_legacy_read = await client.get(
                f"/v1/chat/sessions/{legacy_session_id}", headers={"Authorization": f"Bearer {token_b}"}
            )
            tenant_a_update = await client.patch(
                f"/v1/chat/sessions/{session_b_id}",
                headers={"Authorization": f"Bearer {token_a}"},
                json={"title": "attempted cross-tenant update"},
            )
            tenant_a_delete = await client.delete(
                f"/v1/chat/sessions/{session_b_id}", headers={"Authorization": f"Bearer {token_a}"}
            )
            message_payload = {"organization_id": str(org_b_id), "content": "synthetic", "user_id": str(user_b_id)}
            tenant_a_message = await client.post(
                f"/v1/chat/sessions/{session_b_id}/messages",
                headers={"Authorization": f"Bearer {token_a}"}, json=message_payload,
            )
            tenant_a_stream = await client.post(
                f"/v1/chat/sessions/{session_b_id}/messages/stream",
                headers={"Authorization": f"Bearer {token_a}"}, json=message_payload,
            )
            anonymous_message = await client.post(
                f"/v1/chat/sessions/{session_b_id}/messages", json=message_payload,
            )
            anonymous_feedback = await client.post(
                f"/v1/chat/sessions/{session_b_id}/messages/00000000-0000-0000-0000-000000000001/feedback",
                json={"message_id": "00000000-0000-0000-0000-000000000001",
                      "session_id": str(session_b_id), "rating": "thumbs_down"},
            )
            anonymous_telemetry = await client.get("/v1/chat/telemetry/pilot-feedback")
            anonymous_create = await client.post(
                "/v1/chat/sessions",
                json={"organization_id": str(org_b_id), "user_id": str(user_a_id),
                      "title": "unauthorized synthetic session", "workspace_id": "caller-selected"},
            )

        async with AsyncSessionLocal() as db:
            existing_session = await db.get(ChatSession, session_b_id)
            mutation_unchanged = bool(
                existing_session and existing_session.title == "Tenant B private session"
            )
            anonymous_delete_unchanged = await db.get(ChatSession, anonymous_delete_session_id) is not None

        outcomes = {
            "anonymous list": anonymous_list.status_code,
            "anonymous object read": anonymous_read.status_code,
            "anonymous object update": anonymous_update.status_code,
            "anonymous object delete": anonymous_delete.status_code,
            "tenant A object read": tenant_a_read.status_code,
            "tenant A list contains no Tenant B session": session_b_id not in {item["id"] for item in tenant_a_list.json()},
            "tenant B own object read": tenant_b_own_read.status_code,
            "legacy ownerless session concealed": tenant_b_legacy_read.status_code,
            "tenant A object update": tenant_a_update.status_code,
            "tenant A object delete": tenant_a_delete.status_code,
            "tenant A nested message denied": tenant_a_message.status_code,
            "tenant A stream denied": tenant_a_stream.status_code,
            "anonymous nested message denied": anonymous_message.status_code,
            "anonymous nested feedback denied": anonymous_feedback.status_code,
            "anonymous telemetry denied": anonymous_telemetry.status_code,
            "anonymous create": anonymous_create.status_code,
            "unauthorized mutation left session unchanged": mutation_unchanged,
            "anonymous delete left separate session unchanged": anonymous_delete_unchanged,
        }
        unauthorized_codes = [
            outcomes[key]
            for key in (
                "anonymous list",
                "anonymous object read",
                "anonymous object update",
                "anonymous object delete",
                "tenant A object read",
                "tenant A object update",
                "tenant A object delete",
                "tenant A nested message denied",
                "tenant A stream denied",
                "anonymous nested message denied",
                "anonymous nested feedback denied",
                "anonymous telemetry denied",
                "anonymous create",
            )
        ]
        assert all(code in (401, 403, 404) for code in unauthorized_codes), outcomes
        assert outcomes["tenant A list contains no Tenant B session"] is True, outcomes
        assert outcomes["tenant B own object read"] == 200, outcomes
        assert outcomes["legacy ownerless session concealed"] == 404, outcomes
        assert outcomes["unauthorized mutation left session unchanged"] is True, outcomes
        assert outcomes["anonymous delete left separate session unchanged"] is True, outcomes
    finally:
        await _delete_two_tenants(ids)


@pytest.mark.asyncio
async def test_authorized_chat_lifecycle_uses_authenticated_identity_and_scoped_workspace(monkeypatch):
    ids = await _seed_two_tenants()
    org_a_id, org_b_id, user_a_id, user_b_id, _, _, session_b, _, workspace_b, *_ = ids
    token_b = create_access_token(subject=str(user_b_id), claims={"session_id": session_b})
    transport = ASGITransport(app=app)
    captured = {}

    async def fake_process(self, **kwargs):
        captured.update(kwargs)
        return {"accepted": True, "assistant_message": {"content": "synthetic response"}}

    from app.services.chat_service import ChatService
    monkeypatch.setattr(ChatService, "process_user_message", fake_process)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            headers = {"Authorization": f"Bearer {token_b}"}
            created = await client.post(
                "/v1/chat/sessions",
                headers=headers,
                json={"organization_id": str(org_b_id), "user_id": str(user_a_id),
                      "user_name": "forged user", "user_role": "viewer", "title": "Owned session",
                      "workspace_id": workspace_b, "domain": "forged-domain"},
            )
            assert created.status_code == 200, created.text
            created_session = created.json()
            assert created_session["user_id"] == str(user_b_id)
            assert created_session["user_name"] == "Tenant B user"
            assert created_session["user_role"] == "admin"
            assert created_session["domain"] == "tenant-b"

            list_response = await client.get(
                "/v1/chat/sessions",
                params={"organization_id": str(org_b_id), "user_id": str(user_a_id), "workspace_id": workspace_b},
                headers=headers,
            )
            assert list_response.status_code == 200
            assert created_session["id"] in {item["id"] for item in list_response.json()}
            assert str(user_a_id) not in {item["user_id"] for item in list_response.json()}
            assert (await client.get(
                f"/v1/chat/sessions/{created_session['id']}", headers=headers
            )).status_code == 200

            update_response = await client.patch(
                f"/v1/chat/sessions/{created_session['id']}",
                headers=headers,
                json={"title": "Owner updated title"},
            )
            assert update_response.status_code == 200
            assert update_response.json()["title"] == "Owner updated title"

            wrong_org_message = await client.post(
                f"/v1/chat/sessions/{created_session['id']}/messages",
                headers=headers,
                json={"organization_id": str(org_a_id), "content": "synthetic", "workspace_id": workspace_b},
            )
            assert wrong_org_message.status_code == 403

            message_response = await client.post(
                f"/v1/chat/sessions/{created_session['id']}/messages",
                headers=headers,
                json={"organization_id": str(org_b_id), "content": "safe synthetic prompt",
                      "user_id": str(user_a_id), "user_name": "forged name", "user_role": "viewer",
                      "workspace_id": workspace_b},
            )
            assert message_response.status_code == 200, message_response.text
            assert captured["organization_id"] == org_b_id
            assert captured["user_id"] == user_b_id
            assert captured["user_name"] == "Tenant B user"
            assert captured["user_role"] == "admin"
            assert captured["workspace_id"] == workspace_b
            assert captured["domain"] == "tenant-b"

            async with AsyncSessionLocal() as db:
                message = ChatMessage(session_id=uuid.UUID(created_session["id"]), role="assistant",
                                      content="synthetic response", metadata_json={})
                db.add(message)
                await db.commit()
                await db.refresh(message)
                message_id = str(message.id)

            feedback_response = await client.post(
                f"/v1/chat/sessions/{created_session['id']}/messages/{message_id}/feedback",
                headers=headers,
                json={"message_id": message_id, "session_id": "caller-selected", "rating": "thumbs_down",
                      "user_id": str(user_a_id), "user_role": "viewer"},
            )
            assert feedback_response.status_code == 200, feedback_response.text
            assert feedback_response.json()["user_id"] == str(user_b_id)

            own_telemetry = await client.get(
                "/v1/chat/telemetry/pilot-feedback", params={"session_id": created_session["id"]}, headers=headers
            )
            assert own_telemetry.status_code == 200
            foreign_workspace = await client.post(
                "/v1/chat/sessions",
                headers=headers,
                json={"organization_id": str(org_b_id), "title": "bad workspace", "workspace_id": "ws-other-tenant"},
            )
            assert foreign_workspace.status_code == 404

            delete_response = await client.delete(f"/v1/chat/sessions/{created_session['id']}", headers=headers)
            assert delete_response.status_code == 200
            deleted_read = await client.get(f"/v1/chat/sessions/{created_session['id']}", headers=headers)
            assert deleted_read.status_code == 404
    finally:
        await _delete_two_tenants(ids)


@pytest.mark.asyncio
async def test_auth_me_rejects_unbound_revoked_and_malformed_tokens_without_crypto_details():
    org_id, user_id = uuid.uuid4(), uuid.uuid4()
    transport = ASGITransport(app=app)
    try:
        async with AsyncSessionLocal() as db:
            db.add(Organization(id=org_id, name="Synthetic Auth Tenant", slug=f"auth-{org_id.hex[:10]}"))
            await db.flush()
            user = User(id=user_id, organization_id=org_id, email=f"{user_id.hex}@example.test",
                        name="Synthetic auth user", role=UserRole.ADMIN, status=RecordStatus.ACTIVE,
                        active_session_id="active-session")
            db.add(user)
            await db.commit()

        missing_session = create_access_token(subject=str(user_id))
        active_session = create_access_token(subject=str(user_id), claims={"session_id": "active-session"})
        revoked_session = create_access_token(subject=str(user_id), claims={"session_id": "old-session"})
        active_refresh = create_refresh_token(subject=str(user_id), session_id="active-session")
        legacy_unbound_refresh = jwt.encode(
            {"sub": str(user_id), "type": "refresh"}, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM
        )
        expired = create_access_token(subject=str(user_id), expires_delta=timedelta(seconds=-1))
        invalid_signature = jwt.encode(
            {"sub": str(user_id), "type": "access"},
            "synthetic-invalid-signature-key-that-is-not-the-configured-secret",
            algorithm=JWT_ALGORITHM,
        )

        async with AsyncClient(transport=transport, base_url="http://test") as client:
            active_response = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {active_session}"})
            missing_response = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {missing_session}"})
            mismatched_response = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {revoked_session}"})
            refresh_response = await client.post("/v1/auth/refresh", json={"refresh_token": active_refresh})
            unbound_refresh_response = await client.post(
                "/v1/auth/refresh", json={"refresh_token": legacy_unbound_refresh}
            )
            async with AsyncSessionLocal() as db:
                user = await db.get(User, user_id)
                user.active_session_id = None
                await db.commit()
            revoked_response = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {revoked_session}"})
            revoked_refresh_response = await client.post("/v1/auth/refresh", json={"refresh_token": active_refresh})
            expired_response = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {expired}"})
            signature_response = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {invalid_signature}"})

        expiry_detail = expired_response.json().get("detail", "").lower()
        signature_detail = signature_response.json().get("detail", "").lower()
        exposed_expiry = "signature has expired" in expiry_detail or "expiredsignatureerror" in expiry_detail
        exposed_signature = "signature verification failed" in signature_detail or "invalidsignatureerror" in signature_detail
        outcomes = {
            "current bound session accepted": active_response.status_code,
            "active session refresh accepted": refresh_response.status_code,
            "legacy unbound refresh denied": unbound_refresh_response.status_code,
            "missing session binding denied": missing_response.status_code,
            "mismatched session binding denied": mismatched_response.status_code,
            "revoked session denied": revoked_response.status_code,
            "revoked session refresh denied": revoked_refresh_response.status_code,
            "expired token denied": expired_response.status_code,
            "invalid signature denied": signature_response.status_code,
            "expiry error leaks token validation detail": exposed_expiry,
            "signature error leaks token validation detail": exposed_signature,
        }
        assert active_response.status_code == 200, outcomes
        assert refresh_response.status_code == 200, outcomes
        assert unbound_refresh_response.status_code == 401, outcomes
        assert missing_response.status_code == 401, outcomes
        assert mismatched_response.status_code == 401, outcomes
        assert revoked_response.status_code == 401, outcomes
        assert revoked_refresh_response.status_code == 401, outcomes
        assert expired_response.status_code == 401, outcomes
        assert signature_response.status_code == 401, outcomes
        assert not exposed_expiry and not exposed_signature, outcomes
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(User).where(User.id == user_id))
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()


@pytest.mark.asyncio
async def test_logout_revokes_access_and_refresh_session():
    org_id, user_id = uuid.uuid4(), uuid.uuid4()
    session_id = str(uuid.uuid4())
    transport = ASGITransport(app=app)
    try:
        async with AsyncSessionLocal() as db:
            db.add(Organization(id=org_id, name="Synthetic Logout Tenant", slug=f"logout-{org_id.hex[:10]}"))
            await db.flush()
            db.add(User(id=user_id, organization_id=org_id, email=f"{user_id.hex}@example.test",
                        name="Synthetic logout user", role=UserRole.ADMIN, status=RecordStatus.ACTIVE,
                        active_session_id=session_id))
            await db.commit()

        access_token = create_access_token(subject=str(user_id), claims={"session_id": session_id})
        refresh_token = create_refresh_token(subject=str(user_id), session_id=session_id)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            headers = {"Authorization": f"Bearer {access_token}"}
            assert (await client.get("/v1/mcp/prompts", headers=headers)).status_code == 200
            logout_response = await client.post(
                "/v1/auth/logout", headers={"Authorization": f"Bearer {access_token}"}
            )
            assert (await client.get("/v1/mcp/prompts", headers=headers)).status_code == 401
            access_after_logout = await client.get(
                "/v1/auth/me", headers={"Authorization": f"Bearer {access_token}"}
            )
            refresh_after_logout = await client.post(
                "/v1/auth/refresh", json={"refresh_token": refresh_token}
            )
        assert logout_response.status_code == 200
        assert access_after_logout.status_code == 401
        assert refresh_after_logout.status_code == 401
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(User).where(User.id == user_id))
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()


@pytest.mark.asyncio
async def test_login_refresh_and_login_rotation_keep_tokens_bound_to_active_session():
    org_id, user_id = uuid.uuid4(), uuid.uuid4()
    email = f"synthetic-{user_id.hex}@example.com"
    password = "synthetic-test-password"
    transport = ASGITransport(app=app)
    try:
        async with AsyncSessionLocal() as db:
            db.add(Organization(id=org_id, name="Synthetic Login Tenant", slug=f"login-{org_id.hex[:10]}"))
            await db.flush()
            db.add(User(id=user_id, organization_id=org_id, email=email, name="Synthetic login user",
                        role=UserRole.ADMIN, status=RecordStatus.ACTIVE, hashed_password=get_password_hash(password)))
            await db.commit()

        async with AsyncClient(transport=transport, base_url="http://test") as client:
            first_login = await client.post("/v1/auth/login", json={"email": email, "password": password})
            assert first_login.status_code == 200, first_login.text
            first_tokens = first_login.json()
            first_access_claims = decode_token(first_tokens["access_token"])
            first_refresh_claims = decode_token(first_tokens["refresh_token"])
            first_session = first_access_claims["session_id"]
            assert first_refresh_claims["session_id"] == first_session
            assert (await client.get("/v1/auth/me", headers={
                "Authorization": f"Bearer {first_tokens['access_token']}"
            })).status_code == 200

            refreshed = await client.post("/v1/auth/refresh", json={"refresh_token": first_tokens["refresh_token"]})
            assert refreshed.status_code == 200, refreshed.text
            refreshed_tokens = refreshed.json()
            assert decode_token(refreshed_tokens["access_token"])["session_id"] == first_session
            assert decode_token(refreshed_tokens["refresh_token"])["session_id"] == first_session

            second_login = await client.post("/v1/auth/login", json={"email": email, "password": password})
            assert second_login.status_code == 200, second_login.text
            second_tokens = second_login.json()
            second_session = decode_token(second_tokens["access_token"])["session_id"]
            assert second_session != first_session
            old_access = await client.get("/v1/auth/me", headers={
                "Authorization": f"Bearer {first_tokens['access_token']}"
            })
            old_refresh = await client.post("/v1/auth/refresh", json={"refresh_token": first_tokens["refresh_token"]})
            new_access = await client.get("/v1/auth/me", headers={
                "Authorization": f"Bearer {second_tokens['access_token']}"
            })
            assert old_access.status_code == 401
            assert old_refresh.status_code == 401
            assert new_access.status_code == 200
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(User).where(User.id == user_id))
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()
