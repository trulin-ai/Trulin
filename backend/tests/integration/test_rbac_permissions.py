"""Exercise the real authentication and permission dependencies with no live server."""
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import httpx
import pytest

from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.models.data_source import DataSource
from app.db.models.user import User
from app.ingestion.sync_engine import SyncEngine, SyncResult
from app.main import app
from tests.unit.disposable_db import require_disposable_db
from tests.unit.test_auth_tenant_isolation_runtime import _seed_two_tenants, _delete_two_tenants


@pytest.fixture
async def authenticated(monkeypatch):
    await require_disposable_db()
    ids = await _seed_two_tenants()
    org, _, uid, _, _, sid = ids[:6]
    try:
        async with AsyncSessionLocal() as db:
            source = DataSource(organization_id=org, workspace_id=ids[7], source_type="file", name="Synthetic")
            db.add(source)
            await db.commit()
        sync = AsyncMock(return_value=SyncResult(
            source_id=source.id, source_name=source.name, source_type="file", documents_synced=0,
            claims_extracted=0, conflicts_detected=0, synced_at=datetime.now(timezone.utc), message="mock"))
        monkeypatch.setattr(SyncEngine, "sync_data_source", sync)
        token = create_access_token(subject=str(uid), claims={"session_id": sid})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                headers={"Authorization": f"Bearer {token}", "X-Workspace-Id": ids[7]}) as client:
            async def as_role(role):
                async with AsyncSessionLocal() as db:
                    (await db.get(User, uid)).role = role
                    await db.commit()
                return client

            yield as_role, f"/v1/sources/{source.id}/sync", sync
    finally:
        await _delete_two_tenants(ids)


@pytest.mark.asyncio
async def test_rbac_matrix_endpoint():
    """Verify that GET /v1/auth/permissions/matrix exposes complete Atlan-grade RBAC schema."""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/v1/auth/permissions/matrix")
        assert resp.status_code == 200, f"Matrix fetch failed: {resp.text}"
        data = resp.json()

        # Validate schema
        assert "roles" in data
        assert "all_permissions" in data
        assert len(data["all_permissions"]) >= 15

        roles = data["roles"]
        assert "admin" in roles
        assert "data_owner" in roles
        assert "reviewer" in roles
        assert "developer" in roles
        assert "viewer" in roles

        # Verify Separation of Duties in matrix definitions:
        # Data Owner has source sync & claim extract, but lacks conflict resolve
        assert "sources:sync" in roles["data_owner"]["permissions"]
        assert "claims:extract" in roles["data_owner"]["permissions"]
        assert "conflicts:resolve" not in roles["data_owner"]["permissions"]

        # Reviewer has conflict resolve, but lacks source sync & source manage
        assert "conflicts:resolve" in roles["reviewer"]["permissions"]
        assert "sources:sync" not in roles["reviewer"]["permissions"]
        assert "sources:manage" not in roles["reviewer"]["permissions"]
        assert "claims:extract" not in roles["reviewer"]["permissions"]

        # ML Operator has read access and runtime decisions evaluate only
        assert "decisions:evaluate" in roles["developer"]["permissions"]
        assert "conflicts:resolve" not in roles["developer"]["permissions"]
        assert "sources:sync" not in roles["developer"]["permissions"]



@pytest.mark.parametrize("role,expected", [("data_owner", 403), ("developer", 403),
                                            ("reviewer", 200), ("admin", 200)])
async def test_sod_conflict_resolution_enforcement(authenticated, role, expected):
    login, _, _ = authenticated
    client = await login(role)
    result = await client.post("/v1/conflicts/re-evaluate?user_role=admin")
    assert result.status_code == expected
    if expected == 200:
        assert result.json()["status"] == "success"
    else:
        assert "permissions" in result.json()["detail"]


@pytest.mark.parametrize("role,expected", [("reviewer", 403), ("developer", 403),
                                            ("data_owner", 200), ("admin", 200)])
async def test_sod_source_sync_enforcement(authenticated, role, expected):
    login, url, sync = authenticated
    client = await login(role)
    result = await client.post(url + "?user_role=admin")
    assert result.status_code == expected
    assert sync.await_count == int(expected == 200)
    if expected == 403:
        assert "Separation of Duties" in result.json()["detail"]


async def test_jwt_bearer_token_sod_enforcement(authenticated):
    login, url, sync = authenticated
    owner = await login("data_owner")
    assert (await owner.get("/v1/auth/permissions/matrix")).json()["active_role"] == "data_owner"
    assert (await owner.post("/v1/conflicts/re-evaluate")).status_code == 403
    reviewer = await login("reviewer")
    assert (await reviewer.get("/v1/auth/permissions/matrix")).json()["active_role"] == "reviewer"
    assert (await reviewer.post(url)).status_code == 403
    sync.assert_not_awaited()
    reviewer.headers.pop("Authorization")
    assert (await reviewer.post("/v1/conflicts/re-evaluate?user_role=admin")).status_code == 401
