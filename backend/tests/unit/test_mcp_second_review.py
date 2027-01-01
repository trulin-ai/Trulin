import asyncio
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, update

from app.core.config import Settings
from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import RecordStatus, UserRole
from app.db.models.folder import Folder
from app.db.models.mcp import McpAgentToken, McpConsumedPermit, McpIssuedPermit, McpRateLimitWindow
from app.db.models.organization import Organization
from app.db.models.user import User
from app.main import app
from app.mcp.server import _resolve_org_uuid
from app.schemas.mcp_auth import McpPrincipal
from app.services.mcp_middleware_service import (
    issue_and_record_permit,
    issue_permit_token,
    verify_permit_token,
)
from app.services.mcp_token_service import CreateAgentTokenRequest, mcp_token_service

DEMO_ORG_ID = "11111111-1111-1111-1111-111111111111"
ADMIN_MCP_HEADERS = {"Authorization": "Bearer trulin_mcp_claude_live_9a8b7c6d5e4f"}
VERIFIER_MCP_HEADERS = {"Authorization": "Bearer trulin_mcp_verifier_dev_88aa12cc34ee"}


@pytest.fixture(autouse=True)
async def _seed_demo_mcp():
    from ._mcp_seed import ensure_demo_mcp_seed
    await ensure_demo_mcp_seed()


@pytest.mark.asyncio
async def test_empty_allowed_tools_denies_all_endpoints():
    tok_id = None
    try:
        async with AsyncSessionLocal() as db:
            created = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Empty Tools Token",
                    agent_id="deny-all-bot",
                    role="support",
                    allowed_tools=[],
                    scopes=["mcp:tools"],
                ),
            )
            tok_id = created.id
            headers = {"Authorization": f"Bearer {created.token}"}

        assert mcp_token_service.is_tool_allowed(created, "context_trust_search_claims") is False

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. JSON-RPC tools/call
            rpc = await client.post(
                "/v1/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "method": "tools/call",
                    "params": {"name": "context_trust_search_claims", "arguments": {"search_text": "refund"}},
                    "id": 1,
                },
            )
            assert rpc.status_code == 200
            assert rpc.json()["error"]["code"] == -32003

            # 2. REST /invoke
            inv = await client.post(
                "/v1/mcp/invoke",
                headers=headers,
                json={"tool": "context_trust_search_claims", "arguments": {"search_text": "refund"}},
            )
            assert inv.status_code == 403

            # 3. /intercept-tool
            inc = await client.post(
                "/v1/mcp/intercept-tool",
                headers=headers,
                json={"tool_name": "execute_sql", "arguments": {"query": "SELECT 1"}},
            )
            assert inc.status_code == 403

            # 4. /proxies/execute
            prx = await client.post(
                "/v1/mcp/proxies/execute",
                headers=headers,
                json={"tool_id": "tool-postgres-query", "arguments": {"query": "SELECT 1"}},
            )
            assert prx.status_code == 403
    finally:
        if tok_id:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == tok_id))
                await db.execute(delete(McpAgentToken).where(McpAgentToken.id == uuid.UUID(tok_id)))
                await db.commit()


@pytest.mark.asyncio
async def test_tokens_manage_scope_required_for_mcp_tokens():
    no_scope_tok_id = None
    user_id = uuid.uuid4()
    created_by_ui_id = None
    try:
        sid = f"sess-{user_id.hex[:12]}"
        async with AsyncSessionLocal() as db:
            # Admin MCP token WITHOUT tokens:manage scope
            created = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Admin No Token Scope",
                    agent_id="admin-no-manage",
                    role="admin",
                    allowed_tools=["*"],
                    scopes=["mcp:tools"],
                ),
            )
            no_scope_tok_id = created.id
            no_scope_headers = {"Authorization": f"Bearer {created.token}"}

            # Create a DB UI admin user
            user = User(
                id=user_id,
                organization_id=uuid.UUID(DEMO_ORG_ID),
                email=f"ui-admin-{user_id.hex[:6]}@trulin.test",
                name="UI Admin",
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
                active_session_id=sid,
            )
            db.add(user)
            await db.commit()

        ui_jwt = create_access_token(subject=str(user_id), claims={"session_id": sid})
        ui_headers = {"Authorization": f"Bearer {ui_jwt}"}

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # MCP token without tokens:manage is denied on GET/POST/DELETE /tokens
            assert (await client.get("/v1/mcp/tokens", headers=no_scope_headers)).status_code == 403
            assert (
                await client.post(
                    "/v1/mcp/tokens",
                    headers=no_scope_headers,
                    json={"name": "Rogue", "agent_id": "rogue", "role": "support"},
                )
            ).status_code == 403
            assert (
                await client.delete(f"/v1/mcp/tokens/{no_scope_tok_id}", headers=no_scope_headers)
            ).status_code == 403

            # UI JWT admin IS allowed to create & list & revoke
            r_create = await client.post(
                "/v1/mcp/tokens",
                headers=ui_headers,
                json={"name": "Created By UI", "agent_id": "ui-bot", "role": "support", "allowed_tools": []},
            )
            assert r_create.status_code == 200
            created_by_ui_id = r_create.json()["id"]
            assert (await client.get("/v1/mcp/tokens", headers=ui_headers)).status_code == 200
            assert (await client.delete(f"/v1/mcp/tokens/{created_by_ui_id}", headers=ui_headers)).status_code == 200
    finally:
        async with AsyncSessionLocal() as db:
            if created_by_ui_id:
                await db.execute(delete(McpAgentToken).where(McpAgentToken.id == uuid.UUID(created_by_ui_id)))
            if no_scope_tok_id:
                await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == no_scope_tok_id))
                await db.execute(delete(McpAgentToken).where(McpAgentToken.id == uuid.UUID(no_scope_tok_id)))
            await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == f"ui-{user_id}"))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()


def test_null_principal_org_fails_closed():
    principal = McpPrincipal(
        token_id="tok-null-org",
        agent_id="bot",
        role="admin",
        effective_role="admin",
        is_platform_operator=False,
        organization_id="",
        allowed_tools=["*"],
        scopes=["mcp:tools"],
    )
    with pytest.raises(PermissionError, match="fail-closed"):
        _resolve_org_uuid({"organization_id": DEMO_ORG_ID}, principal=principal)


def test_keyring_validates_every_key_not_just_active(monkeypatch):
    monkeypatch.setenv("MCP_PERMIT_KEYS", '{"v1":"' + ("a" * 32) + '","v2":"short"}')
    monkeypatch.setenv("MCP_PERMIT_ACTIVE_KID", "v1")
    with pytest.raises(RuntimeError, match="at least 32 characters"):
        Settings(app_env="production", _env_file=None)


@pytest.mark.asyncio
async def test_token_caps_cross_org_revoke_and_workspace_root():
    org_b_id = uuid.uuid4()
    root_folder_id = uuid.uuid4()
    child_folder_id = uuid.uuid4()
    tok_b_id = None
    try:
        async with AsyncSessionLocal() as db:
            db.add(Organization(
                id=org_b_id,
                name="Org B Caps",
                slug=f"org-b-caps-{org_b_id.hex[:6]}",
                status=RecordStatus.ACTIVE,
            ))
            await db.flush()
            db.add(Folder(id=root_folder_id, organization_id=uuid.UUID(DEMO_ORG_ID), name="Root WS", depth=0))
            await db.flush()
            db.add(Folder(
                id=child_folder_id,
                organization_id=uuid.UUID(DEMO_ORG_ID),
                parent_id=root_folder_id,
                name="Child Folder",
                depth=1,
            ))
            await db.flush()
            created_b = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Org B Token",
                    agent_id="org-b-bot",
                    role="support",
                    organization_id=str(org_b_id),
                ),
            )
            tok_b_id = created_b.id

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Cross-org revoke returns 404
            res_del = await client.delete(f"/v1/mcp/tokens/{tok_b_id}", headers=ADMIN_MCP_HEADERS)
            assert res_del.status_code == 404

            # rate_limit_rpm cap > 600 -> 400
            res_rpm = await client.post(
                "/v1/mcp/tokens",
                headers=ADMIN_MCP_HEADERS,
                json={"name": "Too Fast", "agent_id": "fast-bot", "role": "support", "rate_limit_rpm": 5000},
            )
            assert res_rpm.status_code == 400

            # expires_in_days cap > 365 -> 400
            res_ttl = await client.post(
                "/v1/mcp/tokens",
                headers=ADMIN_MCP_HEADERS,
                json={"name": "Forever", "agent_id": "old-bot", "role": "support", "expires_in_days": 9999},
            )
            assert res_ttl.status_code == 400

            # Non-root workspace_id rejected -> 400
            res_ws = await client.post(
                "/v1/mcp/tokens",
                headers=ADMIN_MCP_HEADERS,
                json={"name": "Subfolder", "agent_id": "sub-bot", "role": "support", "workspace_id": str(child_folder_id)},
            )
            assert res_ws.status_code == 400
    finally:
        async with AsyncSessionLocal() as db:
            if tok_b_id:
                await db.execute(delete(McpAgentToken).where(McpAgentToken.id == uuid.UUID(tok_b_id)))
            await db.execute(delete(Folder).where(Folder.id == child_folder_id))
            await db.execute(delete(Folder).where(Folder.id == root_folder_id))
            await db.execute(delete(Organization).where(Organization.id == org_b_id))
            await db.commit()


@pytest.mark.asyncio
async def test_revoked_and_expired_tokens_rejected_immediately():
    rev_tok_id = None
    exp_tok_id = None
    try:
        async with AsyncSessionLocal() as db:
            rev = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Soon Revoked",
                    agent_id="rev-bot",
                    role="support",
                    allowed_tools=["context_trust_search_claims"],
                ),
            )
            rev_tok_id = rev.id
            rev_headers = {"Authorization": f"Bearer {rev.token}"}

            exp = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Already Expired",
                    agent_id="exp-bot",
                    role="support",
                    allowed_tools=["context_trust_search_claims"],
                ),
            )
            exp_tok_id = exp.id
            exp_headers = {"Authorization": f"Bearer {exp.token}"}
            await db.execute(
                update(McpAgentToken)
                .where(McpAgentToken.id == uuid.UUID(exp_tok_id))
                .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=10))
            )
            await db.commit()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Active token works, then revoked -> next request 401
            assert (await client.get("/v1/mcp/prompts", headers=rev_headers)).status_code == 200
            assert (await client.delete(f"/v1/mcp/tokens/{rev_tok_id}", headers=ADMIN_MCP_HEADERS)).status_code == 200
            assert (await client.get("/v1/mcp/prompts", headers=rev_headers)).status_code == 401

            # Expired token -> 401
            assert (await client.get("/v1/mcp/prompts", headers=exp_headers)).status_code == 401
    finally:
        async with AsyncSessionLocal() as db:
            for tid in (rev_tok_id, exp_tok_id):
                if tid:
                    await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == tid))
                    await db.execute(delete(McpAgentToken).where(McpAgentToken.id == uuid.UUID(tid)))
            await db.commit()


@pytest.mark.asyncio
async def test_spoofed_actor_role_ignored_on_all_three_endpoints():
    sup_tok_id = None
    try:
        async with AsyncSessionLocal() as db:
            sup = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Support Spoof Test",
                    agent_id="spoof-bot",
                    role="support",
                    allowed_tools=["context_trust_intercept_tool_call", "context_trust_evaluate_decision", "tool-stripe-refund"],
                ),
            )
            sup_tok_id = sup.id
            headers = {"Authorization": f"Bearer {sup.token}"}

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. /invoke ignores spoofed actor_role in body/args (support stays support)
            r_inv = await client.post(
                "/v1/mcp/invoke",
                headers=headers,
                json={
                    "tool": "context_trust_intercept_tool_call",
                    "arguments": {
                        "tool_name": "issue_customer_refund",
                        "arguments": {"amount": 5000},
                        "actor_role": "finance",
                    },
                },
            )
            assert r_inv.status_code == 200
            assert r_inv.json()["result"]["verdict"] == "REQUIRE_REVIEW"

            # 2. /intercept-tool ignores spoofed actor_role inside arguments
            r_int = await client.post(
                "/v1/mcp/intercept-tool",
                headers=headers,
                json={"tool_name": "issue_customer_refund", "arguments": {"amount": 5000, "actor_role": "finance"}},
            )
            assert r_int.status_code == 200
            assert r_int.json()["verdict"] == "REQUIRE_REVIEW"

            # 3. /proxies/execute ignores spoofed actor_role inside arguments
            r_prx = await client.post(
                "/v1/mcp/proxies/execute",
                headers=headers,
                json={"tool_id": "tool-stripe-refund", "arguments": {"amount": 5000, "actor_role": "finance"}},
            )
            assert r_prx.status_code == 200
            assert r_prx.json()["guardrail_verdict"] == "REQUIRE_REVIEW"
    finally:
        if sup_tok_id:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == sup_tok_id))
                await db.execute(delete(McpAgentToken).where(McpAgentToken.id == uuid.UUID(sup_tok_id)))
                await db.commit()


def test_permit_invalid_tool_args_exp_and_unknown_kid():
    tok = issue_permit_token(
        tool_name="execute_sql",
        arguments={"query": "SELECT 1"},
        organization_id=DEMO_ORG_ID,
        actor_id="agent-1",
        ttl_seconds=60,
    )
    assert verify_permit_token(tok, "wrong_tool", {"query": "SELECT 1"}, DEMO_ORG_ID)[0] is False
    assert verify_permit_token(tok, "execute_sql", {"query": "SELECT 2"}, DEMO_ORG_ID)[0] is False

    exp_tok = issue_permit_token(
        tool_name="execute_sql",
        arguments={"query": "SELECT 1"},
        organization_id=DEMO_ORG_ID,
        actor_id="agent-1",
        ttl_seconds=-5,
    )
    assert verify_permit_token(exp_tok, "execute_sql", {"query": "SELECT 1"}, DEMO_ORG_ID)[0] is False

    # Forged unknown kid
    import base64, json
    bad_payload = base64.urlsafe_b64encode(
        json.dumps({"kid": "unknown-kid", "jti": "1", "exp": int(time.time()) + 60}).encode()
    ).decode().rstrip("=")
    assert verify_permit_token(f"permit_{bad_payload}.deadbeef", "execute_sql", {"query": "SELECT 1"}, DEMO_ORG_ID)[0] is False


@pytest.mark.asyncio
async def test_concurrent_permit_verify_15_callers_allows_only_one():
    # PQ4-C D05: /v1/mcp/permits/verify enforces durable issued-permit registry
    async with AsyncSessionLocal() as db:
        permit_tok, issued_row = await issue_and_record_permit(
            db=db,
            tool_name="execute_sql",
            arguments={"query": "SELECT 99"},
            organization_id=DEMO_ORG_ID,
            actor_id="race-agent",
        )
        issued_jti = issued_row.jti
    payload = {
        "permit_token": permit_tok,
        "tool_name": "execute_sql",
        "arguments": {"query": "SELECT 99"},
        "organization_id": DEMO_ORG_ID,
    }

    async def _attempt():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post("/v1/mcp/permits/verify", headers=VERIFIER_MCP_HEADERS, json=payload)

    jti = None
    try:
        responses = await asyncio.gather(*[_attempt() for _ in range(15)])
        assert all(r.status_code == 200 for r in responses)
        bodies = [r.json() for r in responses]
        valid_bodies = [b for b in bodies if b["valid"] is True]
        assert len(valid_bodies) == 1
        assert len([b for b in bodies if b["valid"] is False]) == 14
        jti = valid_bodies[0]["jti"]
    finally:
        async with AsyncSessionLocal() as db:
            if jti:
                await db.execute(delete(McpConsumedPermit).where(McpConsumedPermit.jti == jti))
            await db.execute(delete(McpIssuedPermit).where(McpIssuedPermit.jti == issued_jti))
            await db.commit()
