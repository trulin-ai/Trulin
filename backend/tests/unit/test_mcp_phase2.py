import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.db.database import AsyncSessionLocal
from app.db.models.mcp import McpTelemetryEventRow
from app.main import app
from app.mcp.server import (
    MCP_PROMPTS,
    MCP_RESOURCES,
    MCP_RESOURCE_TEMPLATES,
    MCP_TOOLS,
    TOOL_HANDLERS,
    execute_mcp_prompt,
    execute_mcp_resource,
)
from app.schemas.mcp_auth import McpPrincipal
from app.services.mcp_telemetry_service import mcp_telemetry_service

DEMO_ORG_ID = "11111111-1111-1111-1111-111111111111"
ADMIN_MCP_HEADERS = {"Authorization": "Bearer trulin_mcp_claude_live_9a8b7c6d5e4f"}


def test_every_advertised_tool_has_handler():
    advertised = {t["name"] for t in MCP_TOOLS}
    handlers = set(TOOL_HANDLERS.keys())
    missing = advertised - handlers
    assert not missing, f"Advertised tools missing handlers: {missing}"


@pytest.mark.asyncio
async def test_every_advertised_resource_and_prompt_resolves():
    principal = McpPrincipal(
        token_id="tok-reg",
        agent_id="reg-bot",
        workspace_id=str(uuid.uuid4()),
        role="admin",
        effective_role="admin",
        organization_id=DEMO_ORG_ID,
        allowed_tools=["*"],
        scopes=["mcp:tools"],
    )
    async with AsyncSessionLocal() as db:
        for res in MCP_RESOURCES:
            out = await execute_mcp_resource(res["uri"], db, principal=principal)
            assert out["uri"] == res["uri"]
            assert "not found" not in out["text"].lower()

        for p in MCP_PROMPTS:
            out_p = await execute_mcp_prompt(p["name"], {}, db)
            assert "messages" in out_p and len(out_p["messages"]) >= 1

        # Verify context://documents/{document_id} template resolves cleanly (missing UUID -> JSON error, no crash)
        fake_id = str(uuid.uuid4())
        doc_out = await execute_mcp_resource(f"context://documents/{fake_id}", db, principal=principal)
        parsed = json.loads(doc_out["text"])
        assert "error" in parsed


@pytest.mark.asyncio
async def test_telemetry_persists_in_postgres_and_org_admin_cannot_delete():
    tool_tag = f"phase2_persist_{uuid.uuid4().hex[:8]}"
    try:
        async with AsyncSessionLocal() as db:
            await mcp_telemetry_service.record_event_db(
                db=db,
                tool_name=tool_tag,
                arguments={"secret": "should-only-be-hashed"},
                client_type="Phase2 Test",
                actor_id="p2-bot",
                actor_role="support",
                verdict="ALLOW",
                trust_score=0.95,
                latency_ms=12.5,
                response_summary="Persisted in Postgres",
                organization_id=DEMO_ORG_ID,
            )

        # Wipe in-memory ring buffer to prove GET reads from Postgres
        mcp_telemetry_service.clear(DEMO_ORG_ID)

        from unittest.mock import AsyncMock, patch
        admin_principal = McpPrincipal(
            token_id="tok-p2-admin",
            agent_id="p2-admin",
            workspace_id=str(uuid.uuid4()),
            role="admin",
            effective_role="admin",
            organization_id=DEMO_ORG_ID,
            allowed_tools=["*"],
            scopes=["mcp:tools"],
            is_platform_operator=False,
        )
        transport = ASGITransport(app=app)
        with patch("app.api.v1.mcp.require_mcp_or_ui_auth", AsyncMock(return_value=admin_principal)):
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                res = await client.get(f"/v1/mcp/telemetry?filter={tool_tag}", headers=ADMIN_MCP_HEADERS)
                assert res.status_code == 200
                events = res.json()["events"]
                assert len(events) == 1
                assert events[0]["tool_name"] == tool_tag
                assert "secret" not in str(events[0]["arguments"])
                assert "args_hash" in events[0]["arguments"]

                # Org admin (non-platform-operator) cannot delete telemetry
                res_del = await client.delete("/v1/mcp/telemetry", headers=ADMIN_MCP_HEADERS)
                assert res_del.status_code == 403
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(McpTelemetryEventRow).where(McpTelemetryEventRow.tool_name == tool_tag))
            await db.commit()
