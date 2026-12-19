"""Non-Docker regression coverage for the Selenium fixture's real login contract."""

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.core.security import decode_token, get_password_hash
from app.core.workspace_scope import visible_workspaces
from app.db.database import get_db
from app.db.enums import OrganizationStatus, RecordStatus, UserRole
from app.db.models.organization import Organization
from app.db.models.user import User
from app.main import app
from app.schemas.auth import UserLoginRequest
from tests.e2e.conftest import (
    _build_selenium_email,
    _build_selenium_login_payload,
    _summarize_auth_validation_errors,
)


class _Result:
    def __init__(self, *, user=None, users=None):
        self._user = user
        self._users = users or []

    def scalar_one_or_none(self):
        return self._user

    def scalars(self):
        return self

    def all(self):
        return self._users


class _LoginDatabase:
    def __init__(self, results, user):
        self._results = iter(results)
        self._user = user
        self.commits = 0
        self.persisted_active_session_id = None

    async def execute(self, _statement):
        return next(self._results)

    async def commit(self):
        self.commits += 1
        self.persisted_active_session_id = self._user.active_session_id
        return None

    async def refresh(self, _instance):
        return None


@pytest.mark.asyncio
async def test_fixture_login_payload_matches_endpoint_and_session_authorizes_auth_me():
    org_id, user_id = uuid.uuid4(), uuid.uuid4()
    email = _build_selenium_email(user_id.hex[:8])
    password = "synthetic-selenium-password"
    org = Organization(
        id=org_id,
        name="Synthetic Selenium Login Org",
        slug=f"selenium-{org_id.hex[:12]}",
        status=OrganizationStatus.ACTIVE,
        setup_completed=True,
        governance_config={"workspaces": [{"id": "ws_selenium_contract", "name": "Selenium"}]},
    )
    user = User(
        id=user_id,
        organization_id=org_id,
        email=email,
        name="Synthetic Selenium User",
        role=UserRole.ADMIN,
        status=RecordStatus.ACTIVE,
        hashed_password=get_password_hash(password),
    )
    user.organization = org
    db = _LoginDatabase([_Result(user=user), _Result(users=[user]), _Result(user=user)], user=user)
    payload = _build_selenium_login_payload(email, password)
    request = UserLoginRequest(**payload)

    assert email.endswith("@example.com")
    with pytest.raises(ValidationError):
        UserLoginRequest(email=f"e2e_{user_id.hex[:8]}@trulin.test", password=password)
    assert request.email == email
    assert request.password == password
    assert request.device_id == "selenium-e2e"
    assert user.organization_id == org.id
    assert user.role == UserRole.ADMIN
    assert user.status == RecordStatus.ACTIVE
    assert org.status == OrganizationStatus.ACTIVE
    assert org.setup_completed is True
    assert org.governance_config["workspaces"][0]["id"] == "ws_selenium_contract"
    assert "ws_selenium_contract" in visible_workspaces(org.governance_config, user_id)

    async def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/v1/auth/login", json=payload)
            assert response.status_code == 200
            body = response.json()
            access_token = body["access_token"]
            claims = decode_token(access_token)
            assert claims["sub"] == str(user_id)
            assert claims["session_id"]
            assert user.active_session_id == claims["session_id"]
            assert db.commits >= 1
            assert db.persisted_active_session_id == claims["session_id"], "login did not commit the active session"
            assert body["user"]["role"] == UserRole.ADMIN.value
            assert body["user"]["status"] == RecordStatus.ACTIVE.value
            assert body["organizations"] == [{
                "id": str(org_id),
                "name": org.name,
                "slug": org.slug,
                "role": UserRole.ADMIN.value,
                "setup_completed": True,
                "governance_config": {},
                "domain_whitelist": [],
            }]

            profile = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {access_token}"})
            assert profile.status_code == 200
            assert profile.json()["id"] == str(user_id)
            assert profile.json()["organization_id"] == str(org_id)
            assert profile.json()["role"] == UserRole.ADMIN.value
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_validation_summary_includes_location_and_type_without_submitted_values():
    class FakeResponse:
        def json(self):
            return {
                "detail": [{
                    "loc": ["body", "email"],
                    "type": "value_error",
                    "input": "synthetic-invalid@example.test",
                    "ctx": {"rejected": "secret-value"},
                }]
            }

    summary = _summarize_auth_validation_errors(FakeResponse())
    assert summary == [{"loc": ["body", "email"], "type": "value_error"}]
    assert "synthetic-invalid@example.test" not in str(summary)
    assert "secret-value" not in str(summary)
