import uuid

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.api.deps import require_permission
from app.core.config import settings
from app.core.permissions import Permission
from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import RecordStatus, UserRole
from app.db.models.organization import Organization
from app.db.models.user import User
from app.main import app


@pytest.mark.asyncio
async def test_persona_login_disabled_outside_dev(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post("/v1/auth/persona-login", json={"role": "admin"})
        assert res.status_code == 403


@pytest.mark.asyncio
async def test_require_permission_rejects_impersonation_and_fallback_outside_dev(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    dep = require_permission(list(Permission)[0])
    with pytest.raises(HTTPException) as exc:
        await dep(credentials=None, user_role="admin", db=None)
    assert exc.value.status_code == 401

    with pytest.raises(HTTPException) as exc2:
        await dep(credentials=None, user_role=None, db=None)
    assert exc2.value.status_code == 401


@pytest.mark.asyncio
async def test_setup_wizard_requires_strict_admin_and_own_org():
    org_a_id = uuid.uuid4()
    org_b_id = uuid.uuid4()
    viewer_id = uuid.uuid4()
    admin_id = uuid.uuid4()
    try:
        async with AsyncSessionLocal() as db:
            db.add(Organization(id=org_a_id, name="Wizard Org A", slug=f"wiza-{org_a_id.hex[:6]}"))
            db.add(Organization(id=org_b_id, name="Wizard Org B", slug=f"wizb-{org_b_id.hex[:6]}"))
            await db.flush()
            db.add(User(
                id=viewer_id,
                organization_id=org_a_id,
                email=f"wizv-{viewer_id.hex[:6]}@example.com",
                name="Viewer",
                role=UserRole.VIEWER,
                status=RecordStatus.ACTIVE,
            ))
            db.add(User(
                id=admin_id,
                organization_id=org_a_id,
                email=f"wiza-{admin_id.hex[:6]}@example.com",
                name="Admin",
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
            ))
            await db.commit()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            payload = {"name": "New Name", "organization_id": str(org_a_id)}
            # 1. Unauthenticated -> 401
            assert (await client.post("/v1/organizations/setup-wizard", json=payload)).status_code == 401

            # 2. Viewer in own org -> 403
            v_jwt = create_access_token(subject=str(viewer_id))
            assert (
                await client.post(
                    "/v1/organizations/setup-wizard",
                    headers={"Authorization": f"Bearer {v_jwt}"},
                    json=payload,
                )
            ).status_code == 403

            # 3. Admin targeting another org -> 403
            a_jwt = create_access_token(subject=str(admin_id))
            assert (
                await client.post(
                    "/v1/organizations/setup-wizard",
                    headers={"Authorization": f"Bearer {a_jwt}"},
                    json={"name": "Hijack", "organization_id": str(org_b_id)},
                )
            ).status_code == 403
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(User).where(User.id.in_([viewer_id, admin_id])))
            await db.execute(delete(Organization).where(Organization.id.in_([org_a_id, org_b_id])))
            await db.commit()
