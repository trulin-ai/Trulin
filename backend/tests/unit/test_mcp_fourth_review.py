import base64
import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import RecordStatus, UserRole
from app.db.models.mcp import McpAgentToken, McpIssuedPermit, McpRateLimitWindow
from app.db.models.organization import Organization
from app.db.models.user import User
from app.db.models.user_activity import UserActivityLog
from app.main import app
from app.schemas.mcp_auth import McpPrincipal, USER_ROLE_TO_MCP_ROLE
from app.services.mcp_token_service import CreateAgentTokenRequest, mcp_token_service

DEMO_ORG_ID = "11111111-1111-1111-1111-111111111111"
ADMIN_MCP_HEADERS = {"Authorization": "Bearer trulin_mcp_claude_live_9a8b7c6d5e4f"}


@pytest.fixture(autouse=True)
async def _seed_demo_mcp():
    from ._mcp_seed import ensure_demo_mcp_seed
    await ensure_demo_mcp_seed()


def test_every_user_role_enum_maps_to_mcp_role():
    for member in UserRole:
        assert member.value in USER_ROLE_TO_MCP_ROLE


def test_has_scope_has_no_wildcard_semantics():
    p = McpPrincipal(
        token_id="t1",
        agent_id="a1",
        role="admin",
        effective_role="admin",
        organization_id=DEMO_ORG_ID,
        scopes=["*"],
    )
    assert p.has_scope("permits:verify") is False
    assert p.has_scope("tokens:manage") is False
    assert p.has_scope("mcp:tools") is False


def test_explicit_grant_map_blocks_lateral_grant():
    secops = McpPrincipal(
        token_id="t-sec",
        agent_id="sec-bot",
        role="secops",
        effective_role="secops",
        organization_id=DEMO_ORG_ID,
        scopes=["mcp:tools", "tokens:manage"],
    )
    assert secops.can_grant_role("secops") is True
    assert secops.can_grant_role("finance") is False


@pytest.mark.asyncio
async def test_inactive_user_and_unverified_operator_rejected(monkeypatch):
    inactive_id = uuid.uuid4()
    unverified_op_id = uuid.uuid4()
    other_org_id = uuid.uuid4()
    monkeypatch.setattr("app.core.config.settings.platform_operator_user_ids", str(unverified_op_id))
    try:
        async with AsyncSessionLocal() as db:
            db.add(Organization(
                id=other_org_id,
                name="Other Op Test",
                slug=f"other-op-{other_org_id.hex[:6]}",
                status=RecordStatus.ACTIVE,
            ))
            sid_inact = f"sess-{inactive_id.hex[:12]}"
            sid_unver = f"sess-{unverified_op_id.hex[:12]}"
            db.add(User(
                id=inactive_id,
                organization_id=uuid.UUID(DEMO_ORG_ID),
                email=f"inactive-{inactive_id.hex[:6]}@trulin.test",
                name="Inactive User",
                role=UserRole.ADMIN,
                status=RecordStatus.SUSPENDED,
                active_session_id=sid_inact,
            ))
            db.add(User(
                id=unverified_op_id,
                organization_id=uuid.UUID(DEMO_ORG_ID),
                email=f"unver-{unverified_op_id.hex[:6]}@trulin.test",
                name="Unverified Op",
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
                is_verified=False,
                active_session_id=sid_unver,
            ))
            await db.commit()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Suspended user JWT -> 403 (per app/api/deps.py active-status check)
            jwt_inactive = create_access_token(subject=str(inactive_id), claims={"session_id": sid_inact})
            r_inact = await client.get(
                "/v1/mcp/prompts", headers={"Authorization": f"Bearer {jwt_inactive}"}
            )
            assert r_inact.status_code == 403

            # 2. Unverified user UUID in operator allow-list is NOT granted platform operator
            jwt_unver = create_access_token(subject=str(unverified_op_id), claims={"session_id": sid_unver})
            r_unver = await client.post(
                "/v1/mcp/tokens",
                headers={"Authorization": f"Bearer {jwt_unver}"},
                json={"name": "CrossOrg", "agent_id": "co", "role": "support", "organization_id": str(other_org_id)},
            )
            assert r_unver.status_code == 403
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == f"ui-{unverified_op_id}"))
            await db.execute(delete(User).where(User.id.in_([inactive_id, unverified_op_id])))
            await db.execute(delete(Organization).where(Organization.id == other_org_id))
            await db.commit()


@pytest.mark.asyncio
async def test_viewer_cannot_call_steward_audit_and_ui_permit_is_simulated():
    viewer_id = uuid.uuid4()
    issued_jti = None
    try:
        async with AsyncSessionLocal() as db:
            sid_viewer = f"sess-{viewer_id.hex[:12]}"
            db.add(User(
                id=viewer_id,
                organization_id=uuid.UUID(DEMO_ORG_ID),
                email=f"viewer-{viewer_id.hex[:6]}@trulin.test",
                name="Viewer User",
                role=UserRole.VIEWER,
                status=RecordStatus.ACTIVE,
                active_session_id=sid_viewer,
            ))
            await db.commit()

        jwt_viewer = create_access_token(subject=str(viewer_id), claims={"session_id": sid_viewer})
        headers = {"Authorization": f"Bearer {jwt_viewer}", "X-Workspace-Id": "default"}
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Viewer cannot call steward_audit
            r_audit = await client.post(
                "/v1/mcp/invoke",
                headers=headers,
                json={"tool": "context_trust_steward_audit", "arguments": {}},
            )
            assert r_audit.status_code == 403

            # 2. Studio UI permit is always simulated=True
            r_int = await client.post(
                "/v1/mcp/intercept-tool",
                headers=headers,
                json={"tool_name": "execute_sql", "arguments": {"query": "SELECT 1"}},
            )
            assert r_int.status_code == 200
            body = r_int.json()
            assert body["simulated"] is True
            tok = body.get("permit_token")
            if tok and tok.startswith("permit_"):
                encoded = tok[len("permit_"):].split(".", 1)[0]
                issued_jti = json.loads(
                    base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
                ).get("jti")
    finally:
        async with AsyncSessionLocal() as db:
            if issued_jti:
                await db.execute(delete(McpIssuedPermit).where(McpIssuedPermit.jti == issued_jti))
            await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == f"ui-{viewer_id}"))
            await db.execute(delete(User).where(User.id == viewer_id))
            await db.commit()


@pytest.mark.asyncio
async def test_child_expiry_capped_by_parent_and_denied_mint_audited():
    parent_id = None
    try:
        async with AsyncSessionLocal() as db:
            parent = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Short Parent",
                    agent_id="short-parent",
                    role="admin",
                    allowed_tools=["*"],
                    scopes=["mcp:tools", "tokens:manage"],
                    expires_in_days=5,
                ),
            )
            parent_id = parent.id
            headers = {"Authorization": f"Bearer {parent.token}"}

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Child with expires_in_days=30 > parent's 5 -> 400
            r_exp = await client.post(
                "/v1/mcp/tokens",
                headers=headers,
                json={"name": "TooLong", "agent_id": "tl", "role": "support", "expires_in_days": 30},
            )
            assert r_exp.status_code == 400

            # Denied permits:verify grant writes mcp_token:create_denied audit row
            r_deny = await client.post(
                "/v1/mcp/tokens",
                headers=headers,
                json={"name": "VerifyAttempt", "agent_id": "va", "role": "support", "scopes": ["permits:verify"], "expires_in_days": 1},
            )
            assert r_deny.status_code == 403

            async with AsyncSessionLocal() as db:
                res = await db.execute(
                    select(UserActivityLog).where(
                        UserActivityLog.action_type == "mcp_token:create_denied",
                        UserActivityLog.user_name == "short-parent",
                    )
                )
                assert res.scalars().first() is not None
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(
                delete(UserActivityLog).where(
                    UserActivityLog.action_type == "mcp_token:create_denied",
                    UserActivityLog.user_name == "short-parent",
                )
            )
            if parent_id:
                await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == parent_id))
                await db.execute(delete(McpAgentToken).where(McpAgentToken.id == uuid.UUID(parent_id)))
            await db.commit()
