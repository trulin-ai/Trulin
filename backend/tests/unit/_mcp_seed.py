"""Test-only helper to ensure the demo org and MCP test tokens exist on a fresh disposable DB."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import select, text

from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import RecordStatus, UserRole
from app.db.models.organization import Organization
from app.db.models.user import User
from app.services.mcp_token_service import build_token_prefix, hash_mcp_token

DEMO_ORG_ID = "11111111-1111-1111-1111-111111111111"

_TEST_TOKENS = [
    ("Claude Desktop Global Assistant", "claude-desktop-01", "admin", ["*"], ["mcp:tools", "tokens:manage", "permits:verify"], 120, "trulin_mcp_claude_live_9a8b7c6d5e4f"),
    ("Zendesk Support Copilot", "support-bot-primary", "support", ["context_trust_get_trusted_context", "context_trust_search_claims"], ["mcp:tools"], 90, "trulin_mcp_support_read_33cd1982b5fa"),
    ("Sandbox Enforcement Gateway", "sandbox-gateway-01", "developer", [], ["permits:verify"], 240, "trulin_mcp_verifier_dev_88aa12cc34ee"),
]


async def ensure_demo_mcp_seed() -> None:
    """Idempotently seed the demo organization and hashed MCP tokens on a validated disposable DB."""
    from .disposable_db import require_disposable_db

    await require_disposable_db()
    demo_org_uuid = uuid.UUID(DEMO_ORG_ID)
    async with AsyncSessionLocal() as db:
        demo_org = await db.get(Organization, demo_org_uuid)
        if demo_org is None:
            demo_org = Organization(
                id=demo_org_uuid,
                name="Trulin Test Demo Org",
                slug="trulin-test-demo-org",
                governance_config={"workspaces": [{"id": "default", "name": "Default"}]},
            )
            db.add(demo_org)
        else:
            # seed_demo_knowledge creates this synthetic test organization before
            # the MCP tests, but leaves governance_config unset. Ensure the test
            # workspace exists before folder-scope triggers and membership checks.
            config = dict(demo_org.governance_config or {})
            workspaces = config.get("workspaces")
            if not isinstance(workspaces, list):
                workspaces = []
            default_count = sum(
                1 for item in workspaces
                if isinstance(item, dict) and item.get("id") == "default"
            )
            if default_count != 1:
                workspaces = [
                    item for item in workspaces
                    if not (isinstance(item, dict) and item.get("id") == "default")
                ]
                workspaces.append({"id": "default", "name": "Default"})
            config["workspaces"] = workspaces
            demo_org.governance_config = config
        await db.flush()

        now = datetime.now(timezone.utc)
        for name, agent_id, role, tools, scopes, rpm, raw_tok in _TEST_TOKENS:
            await db.execute(
                text(
                    """
                    INSERT INTO mcp_agent_tokens (
                        id, name, token_hash, token_prefix, agent_id, role,
                        is_platform_operator, allowed_tools, scopes, rate_limit_rpm,
                        max_sse_connections, organization_id, status, created_at
                    )
                    VALUES (
                        :id, :name, :token_hash, :token_prefix, :agent_id, :role,
                        FALSE, CAST(:allowed_tools AS jsonb), CAST(:scopes AS jsonb), :rate_limit_rpm,
                        3, :organization_id, 'active', :created_at
                    )
                    ON CONFLICT (token_hash) DO UPDATE
                    SET scopes = EXCLUDED.scopes,
                        allowed_tools = EXCLUDED.allowed_tools,
                        role = EXCLUDED.role,
                        status = 'active'
                    """
                ),
                {
                    "id": uuid.uuid4(),
                    "name": name,
                    "token_hash": hash_mcp_token(raw_tok),
                    "token_prefix": build_token_prefix(raw_tok),
                    "agent_id": agent_id,
                    "role": role,
                    "allowed_tools": json.dumps(tools),
                    "scopes": json.dumps(scopes),
                    "rate_limit_rpm": rpm,
                    "organization_id": demo_org_uuid,
                    "created_at": now,
                },
            )
        await db.commit()


async def create_test_auth_headers(
    organization_id: uuid.UUID | None = None,
    role: UserRole = UserRole.ADMIN,
    workspace_id: str = "default",
) -> tuple[dict[str, str], uuid.UUID]:
    """Create an active user with a bound session in a disposable test DB and return headers + user_id."""
    await ensure_demo_mcp_seed()
    org_id = organization_id or uuid.UUID(DEMO_ORG_ID)
    uid = uuid.uuid4()
    sid = f"sess-{uid.hex[:12]}"
    async with AsyncSessionLocal() as db:
        db.add(
            User(
                id=uid,
                organization_id=org_id,
                email=f"test-{uid.hex[:8]}@trulin.test",
                name=f"Test {role.value}",
                role=role,
                status=RecordStatus.ACTIVE,
                is_verified=True,
                active_session_id=sid,
            )
        )
        await db.commit()
    token = create_access_token(subject=str(uid), claims={"session_id": sid})
    headers = {"Authorization": f"Bearer {token}", "X-Workspace-Id": workspace_id}
    return headers, uid


async def create_workspace_mcp_headers(
    workspace_key: str = "default",
    role: str = "admin",
) -> tuple[dict[str, str], str]:
    """Create a real workspace-bound MCP token (folder UUID) on the demo org and return auth headers + token_id."""
    from app.db.models.folder import Folder
    from app.services.mcp_token_service import CreateAgentTokenRequest, mcp_token_service

    await ensure_demo_mcp_seed()
    org_uuid = uuid.UUID(DEMO_ORG_ID)
    async with AsyncSessionLocal() as db:
        folder_id = await db.scalar(
            select(Folder.id).where(
                Folder.organization_id == org_uuid,
                Folder.workspace_id == workspace_key,
                Folder.parent_id.is_(None),
            ).limit(1)
        )
        if folder_id is None:
            folder = Folder(
                organization_id=org_uuid,
                workspace_id=workspace_key,
                name="Default MCP Root",
                depth=0,
            )
            db.add(folder)
            await db.flush()
            folder_id = folder.id
            await db.commit()
        created = await mcp_token_service.create_token(
            db,
            CreateAgentTokenRequest(
                name=f"WS MCP {uuid.uuid4().hex[:6]}",
                agent_id=f"ws-bot-{uuid.uuid4().hex[:6]}",
                role=role,
                allowed_tools=["*"],
                scopes=["mcp:tools", "permits:verify"],
                organization_id=DEMO_ORG_ID,
                workspace_id=str(folder_id),
            ),
        )
    return {"Authorization": f"Bearer {created.token}", "X-Workspace-Id": workspace_key}, created.id
