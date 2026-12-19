import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text

from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import RecordStatus, UserRole
from app.db.models.mcp import McpAgentToken, McpConsumedPermit, McpRateLimitWindow
from app.db.models.organization import Organization
from app.db.models.user import User
from app.db.models.user_activity import UserActivityLog
from app.main import app
from app.schemas.mcp_auth import McpPrincipal, apply_role_simulation, is_tool_allowed_for_list
from app.services.mcp_token_service import CreateAgentTokenRequest, mcp_token_service

DEMO_ORG_ID = "11111111-1111-1111-1111-111111111111"
ADMIN_MCP_HEADERS = {"Authorization": "Bearer trulin_mcp_claude_live_9a8b7c6d5e4f"}


@pytest.fixture(autouse=True)
async def _seed_demo_mcp():
    from ._mcp_seed import ensure_demo_mcp_seed
    await ensure_demo_mcp_seed()


@pytest.mark.asyncio
async def test_mcp_token_cannot_grant_tokens_manage_and_cascade_revoke():
    child_id = None
    grandchild_id = None
    parent_id = None
    try:
        async with AsyncSessionLocal() as db:
            # Parent MCP token with tokens:manage scope (simulating a delegated manager token)
            parent = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Parent Manager",
                    agent_id="parent-mgr",
                    role="admin",
                    allowed_tools=["*"],
                    scopes=["mcp:tools", "tokens:manage"],
                ),
            )
            parent_id = parent.id
            parent_headers = {"Authorization": f"Bearer {parent.token}"}

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Parent MCP token CANNOT grant tokens:manage to a child
            r_escalate = await client.post(
                "/v1/mcp/tokens",
                headers=parent_headers,
                json={
                    "name": "Child Escalate",
                    "agent_id": "child-esc",
                    "role": "admin",
                    "allowed_tools": ["context_trust_search_claims"],
                    "scopes": ["mcp:tools", "tokens:manage"],
                },
            )
            assert r_escalate.status_code == 403

            # 2. Parent mints a normal child token (typed created_by_token_id stored)
            r_child = await client.post(
                "/v1/mcp/tokens",
                headers=parent_headers,
                json={
                    "name": "Child Worker",
                    "agent_id": "spoofed-alice-admin",
                    "role": "support",
                    "allowed_tools": ["context_trust_search_claims"],
                    "scopes": ["mcp:tools"],
                    "expires_in_days": 30,
                },
            )
            assert r_child.status_code == 200
            child_data = r_child.json()
            child_id = child_data["id"]
            assert child_data["created_by_token_id"] == parent_id
            assert child_data["created_by_user_id"] is None

            # 3. Verify audit log exists for token creation
            async with AsyncSessionLocal() as db:
                res_log = await db.execute(
                    select(UserActivityLog).where(
                        UserActivityLog.action_type == "mcp_token:created",
                        UserActivityLog.target_id == child_id,
                    )
                )
                assert res_log.scalar_one_or_none() is not None

            # 4. Revoking parent cascades and revokes child
            r_rev = await client.delete(f"/v1/mcp/tokens/{parent_id}", headers=ADMIN_MCP_HEADERS)
            assert r_rev.status_code == 200
            assert r_rev.json()["revoked_count"] >= 2

            # Child token must now be rejected (401)
            r_child_use = await client.get(
                "/v1/mcp/prompts",
                headers={"Authorization": f"Bearer {child_data['token']}"},
            )
            assert r_child_use.status_code == 401

            # Verify audit log exists for token revocation
            async with AsyncSessionLocal() as db:
                res_rev_log = await db.execute(
                    select(UserActivityLog).where(
                        UserActivityLog.action_type == "mcp_token:revoked",
                        UserActivityLog.target_id == parent_id,
                    )
                )
                assert res_rev_log.scalar_one_or_none() is not None
    finally:
        async with AsyncSessionLocal() as db:
            for tid in (grandchild_id, child_id, parent_id):
                if tid:
                    await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == tid))
                    await db.execute(delete(UserActivityLog).where(UserActivityLog.target_id == tid))
                    await db.execute(delete(McpAgentToken).where(McpAgentToken.id == uuid.UUID(tid)))
            await db.commit()


@pytest.mark.asyncio
async def test_unknown_scope_and_tool_rejected_and_tenant_owner_not_operator(monkeypatch):
    monkeypatch.setattr("app.core.config.settings.platform_operator_emails", "ops@trulin-platform.internal")
    owner_id = uuid.uuid4()
    other_org_id = uuid.uuid4()
    try:
        async with AsyncSessionLocal() as db:
            db.add(Organization(
                id=other_org_id,
                name="Other Org",
                slug=f"other-{other_org_id.hex[:6]}",
                status=RecordStatus.ACTIVE,
            ))
            sid = f"sess-{owner_id.hex[:12]}"
            db.add(User(
                id=owner_id,
                organization_id=uuid.UUID(DEMO_ORG_ID),
                email=f"owner-{owner_id.hex[:6]}@customer.com",
                name="Customer Org Admin",
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
                active_session_id=sid,
            ))
            await db.commit()

        jwt_tok = create_access_token(subject=str(owner_id), claims={"session_id": sid})
        headers = {"Authorization": f"Bearer {jwt_tok}"}

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Tenant admin is NOT a platform operator -> cannot mint token for other org
            r_xorg = await client.post(
                "/v1/mcp/tokens",
                headers=headers,
                json={"name": "XOrg", "agent_id": "xorg", "role": "support", "organization_id": str(other_org_id)},
            )
            assert r_xorg.status_code == 403

            # Unknown scope rejected with 400
            r_scope = await client.post(
                "/v1/mcp/tokens",
                headers=headers,
                json={"name": "BadScope", "agent_id": "bs", "role": "support", "scopes": ["totally:fake"]},
            )
            assert r_scope.status_code == 400

            # Unknown tool rejected with 400
            r_tool = await client.post(
                "/v1/mcp/tokens",
                headers=headers,
                json={"name": "BadTool", "agent_id": "bt", "role": "support", "allowed_tools": ["not_a_real_tool"]},
            )
            assert r_tool.status_code == 400
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == f"ui-{owner_id}"))
            await db.execute(delete(User).where(User.id == owner_id))
            await db.execute(delete(Organization).where(Organization.id == other_org_id))
            await db.commit()


def test_unknown_caller_role_fails_closed():
    principal = McpPrincipal(
        token_id="tok-weird-role",
        agent_id="bot",
        role="mystery_role",
        effective_role="mystery_role",
        is_platform_operator=False,
        organization_id=DEMO_ORG_ID,
        allowed_tools=["*"],
        scopes=["mcp:tools"],
    )
    with pytest.raises(PermissionError):
        apply_role_simulation(principal, "support")


@pytest.mark.asyncio
async def test_tools_list_filtered_by_allowed_tools():
    tok_id = None
    try:
        async with AsyncSessionLocal() as db:
            tok = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Single Tool Token",
                    agent_id="single-tool-bot",
                    role="support",
                    allowed_tools=["context_trust_search_claims"],
                    scopes=["mcp:tools"],
                ),
            )
            tok_id = tok.id
            headers = {"Authorization": f"Bearer {tok.token}"}

        assert is_tool_allowed_for_list(tok.allowed_tools, "context_trust_search_claims") is True
        assert is_tool_allowed_for_list(tok.allowed_tools, "context_trust_steward_audit") is False

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.post(
                "/v1/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "method": "tools/list", "id": 1},
            )
            assert r.status_code == 200
            names = [t["name"] for t in r.json()["result"]["tools"]]
            assert names == ["context_trust_search_claims"]
    finally:
        if tok_id:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == tok_id))
                await db.execute(delete(McpAgentToken).where(McpAgentToken.id == uuid.UUID(tok_id)))
                await db.commit()


@pytest.mark.asyncio
async def test_direct_15_separate_db_connections_permit_replay():
    jti = f"jti_race_{uuid.uuid4().hex}"
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=2)
    org_uuid = uuid.UUID(DEMO_ORG_ID)

    async def _consume_on_own_connection():
        async with AsyncSessionLocal() as session:
            res = await session.execute(
                text(
                    """
                    INSERT INTO mcp_consumed_permits (jti, organization_id, tool_name, expires_at)
                    VALUES (:jti, :org_id, :tool_name, :expires_at)
                    ON CONFLICT (jti) DO NOTHING
                    RETURNING jti
                    """
                ),
                {"jti": jti, "org_id": org_uuid, "tool_name": "execute_sql", "expires_at": expires_at},
            )
            inserted = res.scalar_one_or_none()
            await session.commit()
            return inserted is not None

    try:
        outcomes = await asyncio.gather(*[_consume_on_own_connection() for _ in range(15)])
        assert outcomes.count(True) == 1
        assert outcomes.count(False) == 14
    finally:
        async with AsyncSessionLocal() as session:
            await session.execute(delete(McpConsumedPermit).where(McpConsumedPermit.jti == jti))
            await session.commit()
