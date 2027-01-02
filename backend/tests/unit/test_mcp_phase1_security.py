import asyncio
import base64
import json
import uuid
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.core.config import DEV_PERMIT_KEYRING_SECRET, Settings
from app.db.database import AsyncSessionLocal
from app.db.enums import RecordStatus, UserRole
from app.db.models.folder import Folder
from app.db.models.mcp import McpAgentToken, McpConsumedPermit, McpIssuedPermit, McpRateLimitWindow
from app.db.models.organization import Organization
from app.main import app
from app.mcp.server import _strip_reserved_keys
from app.services.mcp_middleware_service import (
    issue_and_record_permit,
    issue_permit_token,
    verify_permit_token,
)
from app.services.mcp_telemetry_service import mcp_telemetry_service
from app.services.mcp_token_service import CreateAgentTokenRequest, mcp_token_service


DEMO_ORG_ID = "11111111-1111-1111-1111-111111111111"
ADMIN_MCP_HEADERS = {"Authorization": "Bearer trulin_mcp_claude_live_9a8b7c6d5e4f"}
SUPPORT_MCP_HEADERS = {"Authorization": "Bearer trulin_mcp_support_read_33cd1982b5fa"}
VERIFIER_MCP_HEADERS = {"Authorization": "Bearer trulin_mcp_verifier_dev_88aa12cc34ee"}


@pytest.fixture(autouse=True)
async def _seed_demo_mcp():
    from ._mcp_seed import ensure_demo_mcp_seed
    await ensure_demo_mcp_seed()


def test_non_dev_startup_requires_permit_secret(monkeypatch):
    monkeypatch.delenv("TRULIN_MCP_PERMIT_SECRET", raising=False)
    monkeypatch.delenv("MCP_PERMIT_SECRET", raising=False)
    monkeypatch.delenv("MCP_PERMIT_KEYS", raising=False)
    monkeypatch.delenv("TRULIN_MCP_PERMIT_KEYS", raising=False)
    with pytest.raises(RuntimeError, match="MCP permit signing key must be configured"):
        Settings(app_env="production", _env_file=None)


def test_non_dev_rejects_dev_fallback_and_short_secrets(monkeypatch):
    monkeypatch.delenv("MCP_PERMIT_KEYS", raising=False)
    monkeypatch.delenv("TRULIN_MCP_PERMIT_KEYS", raising=False)

    # Reject explicit dev fallback secret outside dev
    monkeypatch.setenv("TRULIN_MCP_PERMIT_SECRET", DEV_PERMIT_KEYRING_SECRET)
    with pytest.raises(RuntimeError, match="dev fallback secret"):
        Settings(app_env="production", _env_file=None)

    # Reject short secrets (< 32 chars) outside dev
    monkeypatch.setenv("TRULIN_MCP_PERMIT_SECRET", "too-short-secret")
    with pytest.raises(RuntimeError, match="at least 32 characters"):
        Settings(app_env="production", _env_file=None)

    # Accept strong >= 32 char secret outside dev
    monkeypatch.setenv("TRULIN_MCP_PERMIT_SECRET", "a" * 32)
    s = Settings(app_env="production", _env_file=None)
    kid, keyring = s.get_permit_keyring()
    assert keyring[kid] == "a" * 32


def test_strip_reserved_keys():
    cleaned = _strip_reserved_keys({
        "query": "refund",
        "_auth_organization_id": "evil-org",
        "_auth_workspace_id": "evil-ws",
        "_custom": 123,
    })
    assert cleaned == {"query": "refund"}


def test_permit_keyring_kid_and_simulated_rejection(monkeypatch):
    monkeypatch.setattr(
        "app.core.config.settings.mcp_permit_keys",
        '{"v1":"secret-one","v2":"secret-two"}',
    )
    monkeypatch.setattr("app.core.config.settings.mcp_permit_active_kid", "v2")

    tok = issue_permit_token(
        tool_name="execute_sql",
        arguments={"query": "SELECT 1"},
        organization_id=DEMO_ORG_ID,
        actor_id="agent-1",
    )
    # PQ4-C D05: org-wide permits (workspace_id=None) require explicit allow_org_wide=True
    ok, reason, claims = verify_permit_token(
        tok, "execute_sql", {"query": "SELECT 1"}, DEMO_ORG_ID, allow_org_wide=True
    )
    assert ok is True
    assert claims["kid"] == "v2"

    # Simulated permit must be rejected by real enforcement points
    sim_tok = issue_permit_token(
        tool_name="execute_sql",
        arguments={"query": "SELECT 1"},
        organization_id=DEMO_ORG_ID,
        actor_id="agent-1",
        simulated=True,
    )
    ok_sim, reason_sim, _ = verify_permit_token(
        sim_tok, "execute_sql", {"query": "SELECT 1"}, DEMO_ORG_ID, reject_simulated=True
    )
    assert ok_sim is False
    assert "Simulated" in reason_sim


def _permit_jti(permit_token: str | None) -> str | None:
    if not permit_token or not permit_token.startswith("permit_"):
        return None
    encoded = permit_token[len("permit_"):].split(".", 1)[0]
    return json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))).get("jti")


@pytest.mark.asyncio
async def test_role_simulation_and_spoof_prevention():
    issued_jti = None
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Non-admin support token cannot simulate finance role
            res_escalate = await client.post(
                "/v1/mcp/intercept-tool",
                headers=SUPPORT_MCP_HEADERS,
                json={
                    "tool_name": "issue_customer_refund",
                    "arguments": {"amount": 5000},
                    "simulate_role": "finance",
                },
            )
            assert res_escalate.status_code == 403

            # Admin token can lower privilege to support, producing a simulated=True permit
            res_sim = await client.post(
                "/v1/mcp/intercept-tool",
                headers=ADMIN_MCP_HEADERS,
                json={
                    "tool_name": "execute_sql",
                    "arguments": {"query": "SELECT 1"},
                    "simulate_role": "support",
                },
            )
            assert res_sim.status_code == 200
            body = res_sim.json()
            assert body["simulated"] is True
            assert body["verdict"] == "PERMIT"
            assert body["permit_token"] is not None
            issued_jti = _permit_jti(body["permit_token"])

            # Simulated permit must be rejected by /permits/verify
            res_verify = await client.post(
                "/v1/mcp/permits/verify",
                headers=VERIFIER_MCP_HEADERS,
                json={
                    "permit_token": body["permit_token"],
                    "tool_name": "execute_sql",
                    "arguments": {"query": "SELECT 1"},
                    "organization_id": DEMO_ORG_ID,
                },
            )
            assert res_verify.status_code == 200
            assert res_verify.json()["valid"] is False
    finally:
        if issued_jti:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(McpIssuedPermit).where(McpIssuedPermit.jti == issued_jti))
                await db.commit()


@pytest.mark.asyncio
async def test_permit_verify_scope_and_atomic_replay_protection():
    issued_jti = None
    jti = None
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Support token lacks permits:verify scope -> 403
            res_forbidden = await client.post(
                "/v1/mcp/permits/verify",
                headers=SUPPORT_MCP_HEADERS,
                json={
                    "permit_token": "permit_invalid.sig",
                    "tool_name": "execute_sql",
                    "arguments": {},
                    "organization_id": DEMO_ORG_ID,
                },
            )
            assert res_forbidden.status_code == 403

            # Issue real (non-simulated) permit as admin
            res_int = await client.post(
                "/v1/mcp/intercept-tool",
                headers=ADMIN_MCP_HEADERS,
                json={
                    "tool_name": "execute_sql",
                    "arguments": {"query": "SELECT id FROM users LIMIT 1"},
                },
            )
            assert res_int.status_code == 200
            permit_tok = res_int.json()["permit_token"]
            assert res_int.json()["simulated"] is False
            issued_jti = _permit_jti(permit_tok)

            # First verify succeeds and consumes jti
            res_v1 = await client.post(
                "/v1/mcp/permits/verify",
                headers=VERIFIER_MCP_HEADERS,
                json={
                    "permit_token": permit_tok,
                    "tool_name": "execute_sql",
                    "arguments": {"query": "SELECT id FROM users LIMIT 1"},
                    "organization_id": DEMO_ORG_ID,
                },
            )
            assert res_v1.status_code == 200
            assert res_v1.json()["valid"] is True
            jti = res_v1.json()["jti"]

            # Second verify with same permit_token must fail (replay blocked)
            res_v2 = await client.post(
                "/v1/mcp/permits/verify",
                headers=VERIFIER_MCP_HEADERS,
                json={
                    "permit_token": permit_tok,
                    "tool_name": "execute_sql",
                    "arguments": {"query": "SELECT id FROM users LIMIT 1"},
                    "organization_id": DEMO_ORG_ID,
                },
            )
            assert res_v2.status_code == 200
            assert res_v2.json()["valid"] is False
    finally:
        if jti or issued_jti:
            async with AsyncSessionLocal() as db:
                if jti:
                    await db.execute(delete(McpConsumedPermit).where(McpConsumedPermit.jti == jti))
                if issued_jti:
                    await db.execute(delete(McpIssuedPermit).where(McpIssuedPermit.jti == issued_jti))
                await db.commit()


@pytest.mark.asyncio
async def test_cross_tenant_telemetry_isolation_and_rate_limit():
    org_b_id = uuid.uuid4()
    org_b_token_raw = None
    org_b_token_id = None
    try:
        async with AsyncSessionLocal() as db:
            org_b = Organization(
                id=org_b_id,
                name="Org B Isolated",
                slug=f"org-b-{org_b_id.hex[:8]}",
                status=RecordStatus.ACTIVE,
            )
            db.add(org_b)
            await db.commit()

            created = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Org B Admin",
                    agent_id="org-b-admin",
                    role="admin",
                    allowed_tools=["*"],
                    scopes=["mcp:tools"],
                    rate_limit_rpm=2,
                    organization_id=str(org_b_id),
                ),
            )
            org_b_token_raw = created.token
            org_b_token_id = created.id

        mcp_telemetry_service.record_event(
            tool_name="context_trust_search_claims",
            arguments={"search_text": "secret-org-a"},
            organization_id=DEMO_ORG_ID,
            response_summary="Org A private event",
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            headers_b = {"Authorization": f"Bearer {org_b_token_raw}"}

            # Org B admin cannot read Org A telemetry even if passing ?organization_id=DEMO_ORG_ID
            res_t = await client.get(
                f"/v1/mcp/telemetry?organization_id={DEMO_ORG_ID}",
                headers=headers_b,
            )
            assert res_t.status_code == 200
            assert all(e["organization_id"] == str(org_b_id) for e in res_t.json()["events"])

            # Second request within 60s hits rate_limit_rpm=2 -> third & fourth requests both get 429 + Retry-After
            res_2 = await client.get("/v1/mcp/telemetry", headers=headers_b)
            assert res_2.status_code == 200
            res_3 = await client.get("/v1/mcp/telemetry", headers=headers_b)
            assert res_3.status_code == 429
            assert "retry-after" in {k.lower() for k in res_3.headers.keys()}
            res_4 = await client.get("/v1/mcp/telemetry", headers=headers_b)
            assert res_4.status_code == 429
    finally:
        async with AsyncSessionLocal() as db:
            if org_b_token_id:
                await db.execute(delete(McpRateLimitWindow).where(McpRateLimitWindow.token_id == org_b_token_id))
                await db.execute(delete(McpAgentToken).where(McpAgentToken.id == uuid.UUID(org_b_token_id)))
            await db.execute(delete(Organization).where(Organization.id == org_b_id))
            await db.commit()


@pytest.mark.asyncio
async def test_token_creation_hardening_and_cache_control():
    org_b_id = uuid.uuid4()
    ws_b_id = uuid.uuid4()
    created_tok_ids = []
    try:
        async with AsyncSessionLocal() as db:
            db.add(Organization(
                id=org_b_id,
                name="Org B Token Test",
                slug=f"org-b-tok-{org_b_id.hex[:8]}",
                status=RecordStatus.ACTIVE,
            ))
            await db.flush()
            db.add(Folder(
                id=ws_b_id,
                organization_id=org_b_id,
                name="Org B Workspace",
                depth=0,
            ))
            await db.commit()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Org admin cannot mint token for another org
            res_other_org = await client.post(
                "/v1/mcp/tokens",
                headers=ADMIN_MCP_HEADERS,
                json={
                    "name": "Cross-org attempt",
                    "agent_id": "evil-agent",
                    "role": "support",
                    "organization_id": str(org_b_id),
                },
            )
            assert res_other_org.status_code == 403

            # 2. Org admin cannot bind workspace_id from another org
            res_other_ws = await client.post(
                "/v1/mcp/tokens",
                headers=ADMIN_MCP_HEADERS,
                json={
                    "name": "Cross-ws attempt",
                    "agent_id": "evil-agent",
                    "role": "support",
                    "workspace_id": str(ws_b_id),
                },
            )
            assert res_other_ws.status_code == 403

            # 3. Org admin cannot grant permits:verify scope
            res_verify_scope = await client.post(
                "/v1/mcp/tokens",
                headers=ADMIN_MCP_HEADERS,
                json={
                    "name": "Self-verify attempt",
                    "agent_id": "evil-verifier",
                    "role": "developer",
                    "scopes": ["mcp:tools", "permits:verify"],
                },
            )
            assert res_verify_scope.status_code == 403

            # 4. Valid least-privilege token creation includes Cache-Control: no-store
            res_ok = await client.post(
                "/v1/mcp/tokens",
                headers=ADMIN_MCP_HEADERS,
                json={
                    "name": "Valid Least Priv",
                    "agent_id": "good-agent",
                    "role": "support",
                    "allowed_tools": ["context_trust_search_claims"],
                },
            )
            assert res_ok.status_code == 200
            assert "no-store" in res_ok.headers.get("cache-control", "").lower()
            created_tok_ids.append(res_ok.json()["id"])
    finally:
        async with AsyncSessionLocal() as db:
            for tid in created_tok_ids:
                await db.execute(delete(McpAgentToken).where(McpAgentToken.id == uuid.UUID(tid)))
            await db.execute(delete(Folder).where(Folder.id == ws_b_id))
            await db.execute(delete(Organization).where(Organization.id == org_b_id))
            await db.commit()


@pytest.mark.asyncio
async def test_concurrent_permit_verify_allows_only_one():
    # PQ4-C D05: /v1/mcp/permits/verify enforces durable issued-permit registry
    async with AsyncSessionLocal() as db:
        permit_tok, issued_row = await issue_and_record_permit(
            db=db,
            tool_name="execute_sql",
            arguments={"query": "SELECT 42"},
            organization_id=DEMO_ORG_ID,
            actor_id="concurrent-agent",
        )
        issued_jti = issued_row.jti
    jti = None
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            payload = {
                "permit_token": permit_tok,
                "tool_name": "execute_sql",
                "arguments": {"query": "SELECT 42"},
                "organization_id": DEMO_ORG_ID,
            }
            r1, r2 = await asyncio.gather(
                client.post("/v1/mcp/permits/verify", headers=VERIFIER_MCP_HEADERS, json=payload),
                client.post("/v1/mcp/permits/verify", headers=VERIFIER_MCP_HEADERS, json=payload),
            )
            assert r1.status_code == 200
            assert r2.status_code == 200
            results = [r1.json(), r2.json()]
            valid_count = sum(1 for r in results if r["valid"] is True)
            assert valid_count == 1
            jti = next(r["jti"] for r in results if r["valid"] is True)
    finally:
        async with AsyncSessionLocal() as db:
            if jti:
                await db.execute(delete(McpConsumedPermit).where(McpConsumedPermit.jti == jti))
            await db.execute(delete(McpIssuedPermit).where(McpIssuedPermit.jti == issued_jti))
            await db.commit()
