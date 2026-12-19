"""Phase 3B.3E: MCP security verification (proxy gates, token lifecycle, rate limit, audit fail-closed)."""
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.models.folder import Folder
from app.db.models.mcp import McpAgentToken, McpConsumedPermit, McpRateLimitWindow, McpTelemetryEventRow
from app.db.models.organization import Organization
from app.db.models.user_activity import UserActivityLog
from app.mcp.server import execute_mcp_tool
from app.services.mcp_middleware_service import ToolInterceptionResult
from app.services.mcp_proxy_service import ThirdPartyToolDefinition, mcp_proxy_service
from app.services.mcp_token_service import CreateAgentTokenRequest, mcp_token_service
from .disposable_db import require_disposable_db
from .test_auth_tenant_isolation_runtime import _delete_two_tenants, _seed_two_tenants


@pytest.fixture
async def client():
    await require_disposable_db()
    from app.main import app
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
async def mcp_sec_env(client):
    ids = await _seed_two_tenants()
    org, other, uid, other_uid, _, sid = ids[:6]
    other_sid = ids[6] if len(ids) > 6 else None
    try:
        async with AsyncSessionLocal() as db:
            org_row = await db.get(Organization, org)
            org_row.governance_config = {
                "workspaces": [{"id": "shared", "name": "Shared", "member_ids": [str(uid)]}]
            }
            await db.flush()
            f_shared = Folder(organization_id=org, name="Shared3E", workspace_id="shared")
            db.add(f_shared)
            await db.flush()

            dev_tok = await mcp_token_service.create_token(
                db=db,
                req=CreateAgentTokenRequest(
                    name="Dev Proxy Agent 3E",
                    agent_id="dev-proxy-3e",
                    organization_id=str(org),
                    workspace_id=str(f_shared.id),
                    role="developer",
                    allowed_tools=["context_trust_search_claims", "proxy_tool_3e"],
                    scopes=["tools:read", "tools:execute"],
                    rate_limit_rpm=20,
                ),
                created_by_user_id=str(uid),
            )
            admin_tok = await mcp_token_service.create_token(
                db=db,
                req=CreateAgentTokenRequest(
                    name="Admin Token 3E",
                    agent_id="admin-3e",
                    organization_id=str(org),
                    workspace_id=str(f_shared.id),
                    role="admin",
                    allowed_tools=["context_trust_search_claims"],
                    scopes=["tools:read", "tools:execute", "tokens:manage"],
                ),
                created_by_user_id=str(uid),
            )
            other_tok = await mcp_token_service.create_token(
                db=db,
                req=CreateAgentTokenRequest(
                    name="Other Tenant Token 3E",
                    agent_id="other-3e",
                    organization_id=str(other),
                    role="admin",
                    allowed_tools=["context_trust_search_claims"],
                    scopes=["tools:read", "tools:execute", "tokens:manage"],
                ),
                created_by_user_id=str(other_uid),
            )
            await db.commit()

        mcp_proxy_service.register_tool(
            ThirdPartyToolDefinition(
                id="proxy_tool_3e",
                name="proxy_tool_3e",
                provider="Stripe",
                description="Test proxy tool",
                icon="credit-card",
                category="Billing",
                risk_level="high",
            ),
            organization_id=str(org),
        )
        mcp_proxy_service.register_tool(
            ThirdPartyToolDefinition(
                id="other_proxy_3e",
                name="other_proxy_3e",
                provider="GitHub",
                description="Other tenant proxy tool",
                icon="git-pull-request",
                category="Engineering",
                risk_level="high",
            ),
            organization_id=str(other),
        )

        ui_jwt = create_access_token(subject=str(uid), claims={"session_id": sid})
        yield org, other, uid, ui_jwt, dev_tok, admin_tok, other_tok
    finally:
        mcp_proxy_service._tools.pop("proxy_tool_3e", None)
        mcp_proxy_service._tools.pop("other_proxy_3e", None)
        async with AsyncSessionLocal() as db:
            await db.execute(delete(McpTelemetryEventRow).where(McpTelemetryEventRow.organization_id.in_([org, other])))
            await db.execute(delete(McpRateLimitWindow))
            await db.execute(delete(McpConsumedPermit).where(McpConsumedPermit.organization_id.in_([org, other])))
            await db.execute(delete(McpAgentToken).where(McpAgentToken.organization_id.in_([org, other])))
            await db.execute(delete(UserActivityLog).where(UserActivityLog.organization_id.in_([org, other])))
            await db.commit()
        await _delete_two_tenants(ids)


async def test_proxy_tool_decision_gate_and_tenant_isolation(client, mcp_sec_env, monkeypatch):
    org, _, _, _, dev_tok, _, _ = mcp_sec_env
    headers = {"X-MCP-Token": dev_tok.token}

    # Cross-org proxy tool is rejected
    cross = await client.post(
        "/v1/mcp/proxies/execute",
        headers=headers,
        json={"tool_id": "other_proxy_3e", "arguments": {}},
    )
    assert cross.status_code == 403

    # BLOCK decision gate prevents execution and permit issuance
    async def mock_block(proposal, simulated=False):
        return ToolInterceptionResult(
            verdict="BLOCK",
            risk_score=0.95,
            risk_tier="TIER_3_MUTATING_HIGH",
            reasons=["Policy denied"],
            liability_prevented_usd=5000.0,
            simulated=simulated,
            execution_ms=2.0,
        )

    monkeypatch.setattr("app.services.mcp_proxy_service.intercept_tool_call", mock_block)
    blocked = await client.post(
        "/v1/mcp/proxies/execute",
        headers=headers,
        json={"tool_id": "proxy_tool_3e", "arguments": {"amount_cents": 50000}},
    )
    assert blocked.status_code == 200, blocked.text
    assert blocked.json()["success"] is False
    assert blocked.json()["guardrail_verdict"] == "BLOCK"
    assert blocked.json()["permit_token"] is None
    assert blocked.json()["simulated_output"] is None

    # PERMIT decision gate allows execution and records telemetry in DB
    async def mock_permit(proposal, simulated=False):
        return ToolInterceptionResult(
            verdict="PERMIT",
            risk_score=0.1,
            risk_tier="TIER_1_READ_ONLY",
            reasons=["Allowed"],
            permit_token="signed-permit-placeholder",
            simulated=simulated,
            execution_ms=2.0,
        )

    monkeypatch.setattr("app.services.mcp_proxy_service.intercept_tool_call", mock_permit)
    # IA-03: Even when guardrail permits, non-simulated real external execution fails closed
    # without fabricating provider output or issuing a live permit token.
    permitted = await client.post(
        "/v1/mcp/proxies/execute",
        headers=headers,
        json={"tool_id": "proxy_tool_3e", "arguments": {"amount_cents": 100}},
    )
    assert permitted.status_code == 200
    assert permitted.json()["guardrail_verdict"] == "PERMIT"
    assert permitted.json()["success"] is False
    assert permitted.json()["simulated"] is False
    assert permitted.json()["permit_token"] is None
    assert permitted.json()["simulated_output"] is None

    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(McpTelemetryEventRow).where(
                    McpTelemetryEventRow.organization_id == org,
                    McpTelemetryEventRow.tool_name == "proxy_tool_3e",
                )
            )
        ).scalars().all()
        assert len(rows) >= 2


async def test_token_lifecycle_cross_tenant_boundaries_and_revocation(client, mcp_sec_env):
    org, other, _, _, dev_tok, admin_tok, other_tok = mcp_sec_env

    # Non-admin without tokens:manage cannot list, mint, or revoke
    assert (await client.get("/v1/mcp/tokens", headers={"X-MCP-Token": dev_tok.token})).status_code == 403
    assert (
        await client.post(
            "/v1/mcp/tokens",
            headers={"X-MCP-Token": dev_tok.token},
            json={"name": "Escalate", "agent_id": "x", "role": "developer"},
        )
    ).status_code == 403

    # Admin cannot mint for another org or revoke another org's token
    cross_mint = await client.post(
        "/v1/mcp/tokens",
        headers={"X-MCP-Token": admin_tok.token},
        json={"name": "Cross", "agent_id": "x", "role": "developer", "organization_id": str(other)},
    )
    assert cross_mint.status_code == 403

    cross_rev = await client.delete(
        f"/v1/mcp/tokens/{other_tok.id}",
        headers={"X-MCP-Token": admin_tok.token},
    )
    assert cross_rev.status_code == 404

    # Revoking own dev_tok immediately invalidates it across REST and JSON-RPC
    rev = await client.delete(
        f"/v1/mcp/tokens/{dev_tok.id}",
        headers={"X-MCP-Token": admin_tok.token},
    )
    assert rev.status_code == 200
    assert (
        await client.post(
            "/v1/mcp/invoke",
            headers={"X-MCP-Token": dev_tok.token},
            json={"tool": "context_trust_search_claims", "arguments": {}},
        )
    ).status_code == 401
    rpc = await client.post(
        "/v1/mcp",
        headers={"X-MCP-Token": dev_tok.token},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    )
    assert rpc.json()["error"]["code"] == -32001


async def test_mcp_rate_limit_and_audit_failure_fail_closed(client, mcp_sec_env, monkeypatch):
    org, _, uid, _, _, admin_tok, _ = mcp_sec_env

    async with AsyncSessionLocal() as db:
        f_shared_id = await db.scalar(
            select(Folder.id).where(Folder.organization_id == org, Folder.workspace_id == "shared")
        )
        limited_tok = await mcp_token_service.create_token(
            db=db,
            req=CreateAgentTokenRequest(
                name="Rate Limited Agent 3E",
                agent_id="rate-limited-3e",
                workspace_id=str(f_shared_id),
                organization_id=str(org),
                role="developer",
                allowed_tools=["context_trust_search_claims"],
                scopes=["tools:read", "tools:execute"],
                rate_limit_rpm=2,
            ),
            created_by_user_id=str(uid),
        )
        await db.commit()

    # Rate limit: limited_tok has rate_limit_rpm=2
    r1 = await client.post("/v1/mcp/invoke", headers={"X-MCP-Token": limited_tok.token}, json={"tool": "context_trust_search_claims", "arguments": {"search_text": "a"}})
    r2 = await client.post("/v1/mcp/invoke", headers={"X-MCP-Token": limited_tok.token}, json={"tool": "context_trust_search_claims", "arguments": {"search_text": "b"}})
    r3 = await client.post("/v1/mcp/invoke", headers={"X-MCP-Token": limited_tok.token}, json={"tool": "context_trust_search_claims", "arguments": {"search_text": "c"}})
    assert r1.status_code == 200 and r2.status_code == 200
    assert r3.status_code == 429

    # Audit failure fails closed: execute_mcp_tool & /v1/mcp/invoke cannot succeed if audit persistence fails
    async def broken_audit(*args, **kwargs):
        raise RuntimeError("audit-db-unavailable")

    monkeypatch.setattr("app.mcp.server.persist_mcp_audit_event", broken_audit)
    res = await client.post(
        "/v1/mcp/invoke",
        headers={"X-MCP-Token": admin_tok.token},
        json={"tool": "context_trust_search_claims", "arguments": {"search_text": "a"}},
    )
    assert res.status_code == 200
    assert res.json()["success"] is False
    assert "audit-db-unavailable" in (res.json().get("error") or "")

    async with AsyncSessionLocal() as db:
        principal = await mcp_token_service.resolve_token(db, admin_tok.token)
        assert principal is not None
        from app.api.v1.mcp import _token_to_principal
        with pytest.raises(RuntimeError, match="audit-db-unavailable"):
            await execute_mcp_tool("context_trust_search_claims", {"search_text": "a"}, db, principal=_token_to_principal(principal))
