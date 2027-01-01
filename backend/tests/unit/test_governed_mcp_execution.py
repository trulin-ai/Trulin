"""Phase 3B.3D: End-to-end governed MCP execution tests on disposable PostgreSQL."""
import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus
from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.mcp import McpAgentToken, McpConsumedPermit, McpIssuedPermit, McpTelemetryEventRow
from app.db.models.organization import Organization
from app.db.models.user_activity import UserActivityLog
from app.mcp.server import execute_mcp_resource, execute_mcp_tool
from app.services.mcp_middleware_service import issue_and_record_permit, issue_permit_token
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
async def mcp_env(client):
    ids = await _seed_two_tenants()
    org, other, uid, _, _, _ = ids[:6]
    created_token_ids = []
    try:
        async with AsyncSessionLocal() as db:
            org_row = await db.get(Organization, org)
            org_row.governance_config = {
                "workspaces": [
                    {"id": "shared", "name": "Shared", "member_ids": [str(uid)]},
                    {"id": "private", "name": "Private", "member_ids": []},
                ]
            }
            await db.flush()

            folders_by_ws = {}
            for tenant, ws_key, marker in [
                (org, "shared", "Shared3D"),
                (org, "private", "Private3D"),
                (other, ids[8], "Foreign3D"),
            ]:
                folder = Folder(organization_id=tenant, name=marker, workspace_id=ws_key)
                src = DataSource(organization_id=tenant, source_type="slack", name=marker)
                db.add_all([folder, src])
                await db.flush()
                folders_by_ws[(tenant, ws_key)] = folder.id
                doc = Document(organization_id=tenant, folder_id=folder.id, source_id=src.id, title=marker)
                db.add(doc)
                await db.flush()
                ver = DocumentVersion(document_id=doc.id, version_number=1, is_current=True)
                db.add(ver)
                await db.flush()
                claim = Claim(
                    organization_id=tenant,
                    document_version_id=ver.id,
                    subject="Refunds",
                    predicate="have_threshold",
                    object="$500",
                    claim_text=f"{marker} refund policy threshold $500",
                    claim_type="rule",
                    status=ClaimStatus.VERIFIED,
                )
                db.add(claim)
                await db.flush()
                db.add(ClaimEvidence(claim_id=claim.id, document_id=doc.id, evidence_type="text", text_span=claim.claim_text))

            shared_folder_id = str(folders_by_ws[(org, "shared")])
            private_folder_id = str(folders_by_ws[(org, "private")])

            shared_created = await mcp_token_service.create_token(
                db=db,
                req=CreateAgentTokenRequest(
                    name="Shared Agent 3D",
                    agent_id="shared-agent-3d",
                    organization_id=str(org),
                    workspace_id=shared_folder_id,
                    role="developer",
                    allowed_tools=[
                        "context_trust_search_claims",
                        "context_trust_evaluate_decision",
                        "context_trust_get_trusted_context",
                    ],
                    scopes=["tools:read", "tools:execute"],
                ),
                created_by_user_id=str(uid),
            )
            verifier_created = await mcp_token_service.create_token(
                db=db,
                req=CreateAgentTokenRequest(
                    name="Gateway Verifier 3D",
                    agent_id="gateway-verifier-3d",
                    organization_id=str(org),
                    workspace_id=shared_folder_id,
                    role="admin",
                    allowed_tools=[],
                    scopes=["permits:verify"],
                ),
                created_by_user_id=str(uid),
            )
            shared_raw = shared_created.token
            verifier_raw = verifier_created.token
            await db.commit()

        yield org, other, uid, shared_folder_id, private_folder_id, shared_raw, verifier_raw
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(McpTelemetryEventRow).where(McpTelemetryEventRow.organization_id.in_([org, other])))
            await db.execute(delete(McpConsumedPermit).where(McpConsumedPermit.organization_id == org))
            await db.execute(delete(McpAgentToken).where(McpAgentToken.organization_id.in_([org, other])))
            await db.execute(delete(UserActivityLog).where(UserActivityLog.organization_id.in_([org, other])))
            await db.commit()
        await _delete_two_tenants(ids)


async def test_mcp_unauthenticated_and_missing_principal_fail_closed(client, mcp_env):
    assert (await client.post("/v1/mcp/invoke", json={"tool": "context_trust_search_claims", "arguments": {}})).status_code == 401
    assert (await client.post("/v1/mcp/proxies/execute", json={"tool_id": "stripe_refund", "arguments": {}})).status_code == 401
    rpc = await client.post("/v1/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "context_trust_search_claims", "arguments": {}}})
    assert rpc.status_code == 200
    assert rpc.json()["error"]["code"] == -32001

    async with AsyncSessionLocal() as db:
        with pytest.raises(PermissionError):
            await execute_mcp_tool("context_trust_search_claims", {}, db, principal=None)
        with pytest.raises(PermissionError):
            await execute_mcp_resource("context://claims/verified", db, principal=None)


async def test_mcp_workspace_scope_and_durable_audit_across_transports(client, mcp_env):
    org, _, _, _, private_ws, shared_raw, _ = mcp_env
    headers = {"X-MCP-Token": shared_raw}

    # REST invoke scoped to 'shared'
    r_invoke = await client.post(
        "/v1/mcp/invoke",
        headers=headers,
        json={"tool": "context_trust_search_claims", "arguments": {"search_text": "refund", "limit": 20}},
    )
    assert r_invoke.status_code == 200
    assert "Shared3D" in r_invoke.text
    assert "Private3D" not in r_invoke.text
    assert "Foreign3D" not in r_invoke.text

    # Cross-workspace override attempt is denied
    r_mismatch = await client.post(
        "/v1/mcp/invoke",
        headers=headers,
        json={"tool": "context_trust_search_claims", "arguments": {"workspace_id": private_ws, "search_text": "refund"}},
    )
    assert r_mismatch.status_code == 403

    # JSON-RPC tools/call scoped to 'shared'
    r_rpc = await client.post(
        "/v1/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 42,
            "method": "tools/call",
            "params": {"name": "context_trust_search_claims", "arguments": {"search_text": "refund", "limit": 20}},
        },
    )
    assert r_rpc.status_code == 200
    rpc_text = r_rpc.json()["result"]["content"][0]["text"]
    assert "Shared3D" in rpc_text
    assert "Private3D" not in rpc_text
    assert "Foreign3D" not in rpc_text

    # Resource read scoped to 'shared'
    r_res = await client.get("/v1/mcp/resources/read", headers=headers, params={"uri": "context://claims/verified"})
    assert r_res.status_code == 200
    assert "Shared3D" in r_res.text
    assert "Private3D" not in r_res.text
    assert "Foreign3D" not in r_res.text

    # Evaluate decision scoped to 'shared'
    r_dec = await client.post(
        "/v1/mcp/invoke",
        headers=headers,
        json={"tool": "context_trust_evaluate_decision", "arguments": {"action_type": "refund threshold"}},
    )
    assert r_dec.status_code == 200
    assert "Private3D" not in r_dec.text
    assert "Foreign3D" not in r_dec.text

    # Durable DB audit persisted
    async with AsyncSessionLocal() as db:
        logs = (
            await db.execute(
                select(UserActivityLog).where(
                    UserActivityLog.organization_id == org,
                    UserActivityLog.action_type == "mcp_tool:context_trust_search_claims",
                )
            )
        ).scalars().all()
        assert len(logs) >= 2


async def test_mcp_permit_binding_expiry_tamper_and_concurrent_replay(client, mcp_env):
    org, _, uid, shared_ws, private_ws, shared_raw, verifier_raw = mcp_env
    args = {"amount_cents": 5000, "currency": "usd"}

    # Missing permits:verify scope is rejected
    bad_scope = await client.post(
        "/v1/mcp/permits/verify",
        headers={"X-MCP-Token": shared_raw},
        json={"permit_token": "x", "tool_name": "stripe_refund", "arguments": args, "organization_id": str(org)},
    )
    assert bad_scope.status_code == 403

    async with AsyncSessionLocal() as db:
        # PQ4-C D05: /v1/mcp/permits/verify enforces durable issued-permit registry
        permit, _ = await issue_and_record_permit(
            db=db,
            tool_name="stripe_refund",
            arguments=args,
            organization_id=str(org),
            actor_id=str(uid),
            workspace_id=shared_ws,
            policy_decision_id=str(uuid4()),
        )

    # Tampered arguments / wrong tool / wrong workspace rejected
    tampered = await client.post(
        "/v1/mcp/permits/verify",
        headers={"X-MCP-Token": verifier_raw},
        json={"permit_token": permit, "tool_name": "stripe_refund", "arguments": {"amount_cents": 99999}, "organization_id": str(org), "workspace_id": shared_ws},
    )
    assert tampered.status_code == 200 and tampered.json()["valid"] is False

    wrong_ws = await client.post(
        "/v1/mcp/permits/verify",
        headers={"X-MCP-Token": verifier_raw},
        json={"permit_token": permit, "tool_name": "stripe_refund", "arguments": args, "organization_id": str(org), "workspace_id": private_ws},
    )
    assert wrong_ws.status_code == 200 and wrong_ws.json()["valid"] is False

    # Concurrent replay: only ONE verification may succeed
    r1, r2 = await asyncio.gather(
        client.post(
            "/v1/mcp/permits/verify",
            headers={"X-MCP-Token": verifier_raw},
            json={"permit_token": permit, "tool_name": "stripe_refund", "arguments": args, "organization_id": str(org), "workspace_id": shared_ws},
        ),
        client.post(
            "/v1/mcp/permits/verify",
            headers={"X-MCP-Token": verifier_raw},
            json={"permit_token": permit, "tool_name": "stripe_refund", "arguments": args, "organization_id": str(org), "workspace_id": shared_ws},
        ),
    )
    assert r1.status_code == 200 and r2.status_code == 200
    valids = [r.json()["valid"] for r in (r1, r2)]
    assert valids.count(True) == 1
    assert valids.count(False) == 1

    # Expired permit rejected
    async with AsyncSessionLocal() as db:
        expired_permit, _ = await issue_and_record_permit(
            db=db,
            tool_name="stripe_refund",
            arguments=args,
            organization_id=str(org),
            actor_id=str(uid),
            workspace_id=shared_ws,
            policy_decision_id=str(uuid4()),
            ttl_seconds=-10,
        )
    expired_res = await client.post(
        "/v1/mcp/permits/verify",
        headers={"X-MCP-Token": verifier_raw},
        json={"permit_token": expired_permit, "tool_name": "stripe_refund", "arguments": args, "organization_id": str(org), "workspace_id": shared_ws},
    )
    assert expired_res.status_code == 200 and expired_res.json()["valid"] is False
