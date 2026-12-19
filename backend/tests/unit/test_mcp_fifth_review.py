import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import OrganizationStatus, RecordStatus, UserRole
from app.db.models.mcp import McpAgentToken, McpRateLimitWindow
from app.db.models.organization import Organization
from app.db.models.user import User
from app.db.models.user_activity import UserActivityLog
from app.main import app
from app.mcp.server import execute_mcp_tool
from app.schemas.mcp_auth import ADMIN_CAPABLE_ROLES, McpPrincipal
from app.services.mcp_token_service import CreateAgentTokenRequest, mcp_token_service

DEMO_ORG_ID = "11111111-1111-1111-1111-111111111111"
ADMIN_MCP_HEADERS = {"Authorization": "Bearer trulin_mcp_claude_live_9a8b7c6d5e4f"}


@pytest.fixture(autouse=True)
async def _seed_demo_mcp():
    from ._mcp_seed import ensure_demo_mcp_seed
    await ensure_demo_mcp_seed()


def test_admin_capable_roles_is_strictly_admin_only():
    assert ADMIN_CAPABLE_ROLES == frozenset({"admin"})
    assert "data_owner" not in ADMIN_CAPABLE_ROLES


@pytest.mark.asyncio
async def test_data_owner_does_not_get_tokens_manage():
    owner_id = uuid.uuid4()
    try:
        async with AsyncSessionLocal() as db:
            sid_owner = f"sess-{owner_id.hex[:12]}"
            db.add(User(
                id=owner_id,
                organization_id=uuid.UUID(DEMO_ORG_ID),
                email=f"do-{owner_id.hex[:6]}@trulin.test",
                name="Data Owner",
                role=UserRole.DATA_OWNER,
                status=RecordStatus.ACTIVE,
                active_session_id=sid_owner,
            ))
            await db.commit()

        jwt_tok = create_access_token(subject=str(owner_id), claims={"session_id": sid_owner})
        headers = {"Authorization": f"Bearer {jwt_tok}"}
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.get("/v1/mcp/tokens", headers=headers)).status_code == 403
            assert (
                await client.post(
                    "/v1/mcp/tokens",
                    headers=headers,
                    json={"name": "Nope", "agent_id": "nope", "role": "support"},
                )
            ).status_code == 403
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == f"ui-{owner_id}"))
            await db.execute(delete(User).where(User.id == owner_id))
            await db.commit()


@pytest.mark.asyncio
async def test_register_cannot_join_existing_org_or_spoof_role():
    email = f"attacker-{uuid.uuid4().hex[:8]}@example.com"
    created_org_id = None
    created_user_id = None
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post(
                "/v1/auth/register",
                json={
                    "name": "Attacker",
                    "email": email,
                    "password": "StrongPassword123!",
                    "organization_name": "Acme Corp",
                    "role": "admin",
                },
            )
            assert res.status_code == 201
            user_data = res.json()["user"]
            created_user_id = uuid.UUID(user_data["id"])
            created_org_id = uuid.UUID(user_data["organization_id"])
            # Must NOT have joined the demo org
            assert str(created_org_id) != DEMO_ORG_ID
    finally:
        async with AsyncSessionLocal() as db:
            if created_user_id:
                await db.execute(delete(User).where(User.id == created_user_id))
            if created_org_id:
                await db.execute(delete(Organization).where(Organization.id == created_org_id))
            await db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "role",
    [r for r in UserRole if r != UserRole.ADMIN],
)
async def test_non_admin_user_roles_cannot_call_steward_audit(role):
    uid = uuid.uuid4()
    sid = f"sess-{uid.hex[:12]}"
    try:
        async with AsyncSessionLocal() as db:
            db.add(User(
                id=uid,
                organization_id=uuid.UUID(DEMO_ORG_ID),
                email=f"{role.value}-{uid.hex[:6]}@trulin.test",
                name=f"User {role.value}",
                role=role,
                status=RecordStatus.ACTIVE,
                active_session_id=sid,
            ))
            await db.commit()

        jwt_tok = create_access_token(subject=str(uid), claims={"session_id": sid})
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post(
                "/v1/mcp/invoke",
                headers={"Authorization": f"Bearer {jwt_tok}", "X-Workspace-Id": "default"},
                json={"tool": "context_trust_steward_audit", "arguments": {}},
            )
            assert res.status_code == 403
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == f"ui-{uid}"))
            await db.execute(delete(User).where(User.id == uid))
            await db.commit()


@pytest.mark.asyncio
async def test_execute_mcp_tool_choke_point_blocks_simulated_viewer_steward_audit():
    principal = McpPrincipal(
        token_id="tok-sim",
        agent_id="admin-sim",
        role="admin",
        effective_role="viewer",
        simulated=True,
        organization_id=DEMO_ORG_ID,
        allowed_tools=["*"],
        scopes=["mcp:tools"],
    )
    async with AsyncSessionLocal() as db:
        with pytest.raises(PermissionError, match="requires admin role"):
            await execute_mcp_tool("context_trust_steward_audit", {}, db, principal=principal)


@pytest.mark.asyncio
async def test_suspended_org_and_deactivated_creator_invalidate_token():
    org_id = uuid.uuid4()
    creator_id = uuid.uuid4()
    tok_id = None
    try:
        async with AsyncSessionLocal() as db:
            db.add(Organization(
                id=org_id,
                name="Suspend Test Org",
                slug=f"susp-{org_id.hex[:6]}",
                status=OrganizationStatus.ACTIVE,
            ))
            await db.flush()
            db.add(User(
                id=creator_id,
                organization_id=org_id,
                email=f"creator-{creator_id.hex[:6]}@trulin.test",
                name="Creator Admin",
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
            ))
            await db.flush()
            created = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Org Active Token",
                    agent_id="org-active-bot",
                    role="support",
                    allowed_tools=["context_trust_search_claims"],
                    organization_id=str(org_id),
                ),
                created_by_user_id=str(creator_id),
            )
            tok_id = created.id
            tok_raw = created.token

        headers = {"Authorization": f"Bearer {tok_raw}"}
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Active org + active creator -> 200
            assert (await client.get("/v1/mcp/prompts", headers=headers)).status_code == 200

            # Deactivate creator -> token immediately rejected (401)
            async with AsyncSessionLocal() as db:
                u = await db.get(User, creator_id)
                u.status = RecordStatus.DEACTIVATED
                await db.commit()
            assert (await client.get("/v1/mcp/prompts", headers=headers)).status_code == 401

            # Restore creator, suspend org -> token immediately rejected (401)
            async with AsyncSessionLocal() as db:
                u = await db.get(User, creator_id)
                u.status = RecordStatus.ACTIVE
                o = await db.get(Organization, org_id)
                o.status = OrganizationStatus.SUSPENDED
                await db.commit()
            assert (await client.get("/v1/mcp/prompts", headers=headers)).status_code == 401
    finally:
        async with AsyncSessionLocal() as db:
            if tok_id:
                await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == tok_id))
                await db.execute(delete(McpAgentToken).where(McpAgentToken.id == uuid.UUID(tok_id)))
            await db.execute(delete(User).where(User.id == creator_id))
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()


@pytest.mark.asyncio
async def test_verified_platform_operator_positive_case_and_audit_flag(monkeypatch):
    op_id = uuid.uuid4()
    other_org_id = uuid.uuid4()
    created_tok_id = None
    monkeypatch.setattr("app.core.config.settings.platform_operator_user_ids", str(op_id))
    try:
        async with AsyncSessionLocal() as db:
            db.add(Organization(
                id=other_org_id,
                name="Op Target Org",
                slug=f"op-target-{other_org_id.hex[:6]}",
                status=OrganizationStatus.ACTIVE,
            ))
            sid_op = f"sess-{op_id.hex[:12]}"
            db.add(User(
                id=op_id,
                organization_id=uuid.UUID(DEMO_ORG_ID),
                email=f"op-{op_id.hex[:6]}@trulin.internal",
                name="Verified Operator",
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
                is_verified=True,
                active_session_id=sid_op,
            ))
            await db.commit()

        jwt_op = create_access_token(subject=str(op_id), claims={"session_id": sid_op})
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Operator CAN mint token in another org
            res = await client.post(
                "/v1/mcp/tokens",
                headers={"Authorization": f"Bearer {jwt_op}"},
                json={
                    "name": "Op Created",
                    "agent_id": "op-bot",
                    "role": "support",
                    "allowed_tools": ["context_trust_search_claims"],
                    "organization_id": str(other_org_id),
                },
            )
            assert res.status_code == 200
            created_tok_id = res.json()["id"]

            # Operator-created audit row carries platform_operator=True
            async with AsyncSessionLocal() as db:
                res_log = await db.execute(
                    select(UserActivityLog).where(
                        UserActivityLog.action_type == "mcp_token:created",
                        UserActivityLog.target_id == created_tok_id,
                    )
                )
                log_row = res_log.scalar_one()
                assert log_row.details.get("platform_operator") is True
    finally:
        async with AsyncSessionLocal() as db:
            if created_tok_id:
                await db.execute(delete(UserActivityLog).where(UserActivityLog.target_id == created_tok_id))
                await db.execute(delete(McpAgentToken).where(McpAgentToken.id == uuid.UUID(created_tok_id)))
            await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == f"ui-{op_id}"))
            await db.execute(delete(User).where(User.id == op_id))
            await db.execute(delete(Organization).where(Organization.id == other_org_id))
            await db.commit()
