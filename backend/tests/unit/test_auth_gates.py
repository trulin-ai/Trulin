import os
import subprocess
import sys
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
    viewer_session_id = str(uuid.uuid4())
    admin_session_id = str(uuid.uuid4())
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
                active_session_id=viewer_session_id,
            ))
            db.add(User(
                id=admin_id,
                organization_id=org_a_id,
                email=f"wiza-{admin_id.hex[:6]}@example.com",
                name="Admin",
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
                active_session_id=admin_session_id,
            ))
            await db.commit()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            payload = {"name": "New Name", "organization_id": str(org_a_id)}
            # 1. Unauthenticated -> 401
            assert (await client.post("/v1/organizations/setup-wizard", json=payload)).status_code == 401

            # 2. Viewer in own org -> 403
            v_jwt = create_access_token(subject=str(viewer_id), claims={"session_id": viewer_session_id})
            assert (
                await client.post(
                    "/v1/organizations/setup-wizard",
                    headers={"Authorization": f"Bearer {v_jwt}"},
                    json=payload,
                )
            ).status_code == 403

            # 3. Admin targeting another org -> 403
            a_jwt = create_access_token(subject=str(admin_id), claims={"session_id": admin_session_id})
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


@pytest.mark.asyncio
async def test_sso_sandbox_login_disabled_outside_dev(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post(
            "/v1/auth/sso/sandbox-login",
            json={"provider": "google", "corporate_email": "demo@example.com", "full_name": "Demo"},
        )
        assert res.status_code == 403


def test_jwt_secret_required_outside_dev_subprocess():
    base_env = os.environ.copy()
    base_env["APP_ENV"] = "production"
    base_env["TRULIN_MCP_PERMIT_SECRET"] = "p" * 40
    backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

    for bad_secret in ("", "short", "ctl_enterprise_secret_key_super_secure_928471029481"):
        env = base_env.copy()
        if bad_secret:
            env["JWT_SECRET_KEY"] = bad_secret
        else:
            env.pop("JWT_SECRET_KEY", None)
        proc = subprocess.run(
            [sys.executable, "-c", "import app.core.security"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        assert "JWT_SECRET_KEY" in (proc.stderr + proc.stdout)


@pytest.mark.asyncio
async def test_mcp_routes_require_auth_in_production(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    public_allowlist = {
        ("GET", "/v1/mcp/manifest"),
        ("GET", "/v1/mcp/tools"),
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        from fastapi.routing import APIRoute

        def routes(router, prefix=""):
            for route in router.routes:
                if isinstance(route, APIRoute):
                    yield prefix + route.path_format, route
                elif hasattr(route, "original_router"):
                    yield from routes(route.original_router, prefix + route.include_context.prefix)

        operations = [(method, path) for path, route in routes(app) for method in route.methods]
        schema = {(method.upper(), path) for path, methods in app.openapi()["paths"].items()
                  for method in methods}
        assert len(operations) == len(set(operations))
        assert set(operations) == schema
        assert {("POST", "/v1/mcp"), ("GET", "/v1/mcp/sse"), ("POST", "/v1/mcp/invoke")} <= schema
        for path, route in routes(app):
            if not path.startswith("/v1/mcp"):
                continue
            methods = getattr(route, "methods", set()) - {"HEAD", "OPTIONS"}
            # Substitute dummy path param if present
            concrete_path = path.replace("{token_id}", "00000000-0000-0000-0000-000000000000").replace("{prompt_name}", "governed_financial_decision")
            for method in methods:
                if (method, path) in public_allowlist:
                    continue
                if method == "GET":
                    if path == "/v1/mcp/sse":
                        async with client.stream("GET", concrete_path) as resp:
                            assert resp.status_code in (401, 403), f"Unauth {method} {path} returned {resp.status_code}"
                    else:
                        resp = await client.get(concrete_path)
                        if path == "/v1/mcp/resources/read":
                            assert resp.status_code in (401, 403, 422)
                        else:
                            assert resp.status_code in (401, 403), f"Unauth {method} {path} returned {resp.status_code}"
                elif method == "POST":
                    resp = await client.post(concrete_path, json={"jsonrpc": "2.0", "method": "tools/list", "id": 1})
                    if path in ("/v1/mcp", "/v1/mcp/messages"):
                        assert resp.status_code == 200
                        assert resp.json().get("error", {}).get("code") == -32001
                    else:
                        assert resp.status_code in (401, 403, 422), f"Unauth {method} {path} returned {resp.status_code}"
                elif method == "DELETE":
                    resp = await client.delete(concrete_path)
                    assert resp.status_code in (401, 403), f"Unauth {method} {path} returned {resp.status_code}"
