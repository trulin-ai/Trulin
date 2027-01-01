"""Consolidated PostgreSQL-backed regressions for TR-014, TR-015, TR-018, and TR-019."""
from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import pkgutil
import uuid
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from sqlalchemy import delete
from starlette.routing import Route

from app.api import deps as api_deps
from app.api import resource_access
from app.api.v1 import __path__ as v1_api_path
from app.core.config import settings
from app.core.security import create_access_token, get_password_hash
from app.db.database import AsyncSessionLocal
from app.db.enums import (
    ClaimStatus,
    OrganizationStatus,
    RecordStatus,
    UserRole,
)
from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.mcp import McpConsumedPermit, McpIssuedPermit
from app.db.models.organization import Organization
from app.db.models.user import User
from app.main import app
from app.mcp.server import DuplicateExecutionError, execute_mcp_resource
from app.schemas.mcp_auth import McpPrincipal
from app.services.mcp_middleware_service import (
    consume_permit_and_verify,
    issue_and_record_permit,
    issue_permit_token,
)
from app.services.mcp_proxy_service import (
    ProxyToolExecuteRequest,
    ThirdPartyToolDefinition,
    mcp_proxy_service,
)
from app.services.mcp_token_service import AgentTokenView
from tests.unit.disposable_db import require_disposable_db


# Explicit policy inventory for /v1 routes that intentionally do not declare
# a strict FastAPI Depends(...) auth guard (either public, dev-gated,
# optional-auth, or handler-authenticated MCP routes).
_NON_DEPENDS_STRICT_ALLOWLIST: frozenset[tuple[str, str]] = frozenset({
    # Health
    ("GET", "/v1/health"),
    # Public authentication / OIDC onboarding
    ("POST", "/v1/auth/login"),
    ("POST", "/v1/auth/register"),
    ("POST", "/v1/auth/refresh"),
    ("GET", "/v1/auth/sso/providers"),
    ("GET", "/v1/auth/sso/authorize/{provider}"),
    ("POST", "/v1/auth/sso/callback"),
    # Dev-only endpoints (fail closed with 403 outside dev+enable_dev_identities)
    ("GET", "/v1/auth/personas"),
    ("POST", "/v1/auth/persona-login"),
    ("POST", "/v1/auth/sso/sandbox-login"),
    # Optional-auth permissions catalog (rejects invalid supplied Bearer token with 401)
    ("GET", "/v1/auth/permissions/matrix"),
    # Public token-bearing organization invitation endpoints
    ("GET", "/v1/organizations/invites/inspect"),
    ("POST", "/v1/organizations/invites/accept"),
    # MCP static discovery
    ("GET", "/v1/mcp/manifest"),
    ("GET", "/v1/mcp/tools"),
    # MCP handler-authenticated routes (require_mcp_token / require_mcp_or_ui_auth)
    ("GET", "/v1/mcp/sse"),
    ("POST", "/v1/mcp/messages"),
    ("POST", "/v1/mcp"),
    ("GET", "/v1/mcp/resources"),
    ("GET", "/v1/mcp/resources/read"),
    ("GET", "/v1/mcp/prompts"),
    ("POST", "/v1/mcp/prompts/{prompt_name}"),
    ("POST", "/v1/mcp/invoke"),
    ("GET", "/v1/mcp/telemetry"),
    ("DELETE", "/v1/mcp/telemetry"),
    ("GET", "/v1/mcp/tokens"),
    ("POST", "/v1/mcp/tokens"),
    ("DELETE", "/v1/mcp/tokens/{token_id}"),
    ("GET", "/v1/mcp/proxies"),
    ("POST", "/v1/mcp/proxies"),
    ("POST", "/v1/mcp/proxies/execute"),
    ("POST", "/v1/mcp/permits/verify"),
    # PQ4-C D05: handler-authenticated permit revocation (require_mcp_or_ui_auth + role/scope check)
    ("POST", "/v1/mcp/permits/{jti}/revoke"),
    ("POST", "/v1/mcp/intercept-tool"),
    ("POST", "/v1/mcp/workflow/evaluate"),
    # Pure stateless cryptographic proof verifier (zero DB/tenant access)
    ("POST", "/v1/merkle/verify"),
})


def _iter_dependant_calls(dependant: Dependant):
    for dep in dependant.dependencies:
        if dep.call is not None:
            yield dep.call
        yield from _iter_dependant_calls(dep)


def _is_strict_auth_callable(call) -> bool:
    if call in (
        api_deps.get_current_user,
        api_deps.get_current_admin_user,
        resource_access.active_member,
        resource_access.workspace_membership,
        resource_access.folder_scope,
        resource_access.workspace_claim_ids,
    ):
        return True
    name = getattr(call, "__name__", "")
    qual = getattr(call, "__qualname__", "")
    if any(
        k in qual
        for k in (
            "get_current_user",
            "get_current_admin_user",
            "active_member",
            "organization_access",
            "workspace_membership",
            "folder_scope",
            "workspace_access",
            "workspace_claim_ids",
            "governance_claim_ids",
            "require_authenticated_permission",
        )
    ):
        return True
    if "require_admin" in name or "require_platform_operator" in name:
        return True
    return False


async def _seed_user(role: UserRole = UserRole.VIEWER):
    await require_disposable_db()
    suffix = uuid.uuid4().hex[:8]
    org_id = uuid.uuid4()
    user_id = uuid.uuid4()
    sid = str(uuid.uuid4())
    async with AsyncSessionLocal() as db:
        db.add(
            Organization(
                id=org_id,
                name=f"TRSec Org {suffix}",
                slug=f"trsec-{suffix}",
                status=OrganizationStatus.ACTIVE,
                setup_completed=True,
            )
        )
        await db.flush()
        db.add(
            User(
                id=user_id,
                organization_id=org_id,
                name=f"TRSec {role.value}",
                email=f"trsec-{role.value}-{suffix}@example.com",
                hashed_password=get_password_hash("TestPass-TRSec-123!"),
                role=role,
                status=RecordStatus.ACTIVE,
                is_verified=True,
                active_session_id=sid,
            )
        )
        await db.commit()
    token = create_access_token(
        subject=str(user_id),
        claims={
            "email": f"trsec-{role.value}-{suffix}@example.com",
            "role": role.value,
            "org_id": str(org_id),
            "name": f"TRSec {role.value}",
            "session_id": sid,
        },
    )
    return org_id, user_id, token


# ---------------------------------------------------------------------------
# TR-014: No dev-identity fallback or caller-supplied role escalation
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tr014_claims_extract_ignores_user_role_query_and_requires_auth():
    org_id, user_id, viewer_token = await _seed_user(UserRole.VIEWER)
    fake_doc_id = uuid.uuid4()
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Anonymous request with ?user_role=admin must return 401
            r_anon = await client.post(f"/v1/claims/extract/{fake_doc_id}?user_role=admin")
            assert r_anon.status_code == 401, r_anon.text

            # Authenticated VIEWER with ?user_role=admin must return 403
            r_viewer = await client.post(
                f"/v1/claims/extract/{fake_doc_id}?user_role=admin",
                headers={"Authorization": f"Bearer {viewer_token}"},
            )
            assert r_viewer.status_code == 403, r_viewer.text

        # Confirm route signature no longer accepts user_role query param
        from app.api.v1.claims import extract_and_score_claims
        assert "user_role" not in inspect.signature(extract_and_score_claims).parameters
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()


@pytest.mark.asyncio
async def test_tr014_dev_identity_endpoints_fail_closed_outside_dev(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "enable_dev_identities", True)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/v1/auth/personas")).status_code == 403
        assert (
            await client.post("/v1/auth/persona-login", json={"persona_id": "admin"})
        ).status_code == 403
        assert (
            await client.post(
                "/v1/auth/sso/sandbox-login",
                json={"provider": "google", "corporate_email": "attacker@example.com"},
            )
        ).status_code == 403


# ---------------------------------------------------------------------------
# TR-015: Complete /v1 route auth policy matrix & zero legacy require_permission
# ---------------------------------------------------------------------------

_FASTAPI_DOC_ROUTES: frozenset[str] = frozenset({
    "/openapi.json",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
})

_EXPECTED_ROOT_ROUTES: frozenset[tuple[str, str]] = frozenset({
    ("GET", "/"),
    ("GET", "/health"),
    ("GET", "/ready"),
})


def _iter_composed_app_routes(fastapi_app):
    """Yield (method, path, dependant) for every HTTP route on the composed FastAPI app."""
    doc_routes: set[str] = set()
    unexpected_entries: list[str] = []

    for route in fastapi_app.routes:
        if isinstance(route, APIRoute):
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                yield method, route.path, route.dependant
        elif hasattr(route, "effective_route_contexts"):
            for ctx in route.effective_route_contexts():
                if not hasattr(ctx, "path") or not hasattr(ctx, "methods") or not hasattr(ctx, "dependant"):
                    unexpected_entries.append(f"{type(ctx).__name__}: {ctx!r}")
                    continue
                for method in sorted(ctx.methods - {"HEAD", "OPTIONS"}):
                    yield method, ctx.path, ctx.dependant
        elif isinstance(route, Route) and route.path in _FASTAPI_DOC_ROUTES:
            doc_routes.add(route.path)
        else:
            unexpected_entries.append(f"{type(route).__name__}: {getattr(route, 'path', route)!r}")

    assert not unexpected_entries, (
        f"Unclassified route entries registered on composed FastAPI app: {unexpected_entries}"
    )
    assert doc_routes == _FASTAPI_DOC_ROUTES, (
        f"Unexpected FastAPI docs routes set: {sorted(doc_routes)}"
    )


def test_tr015_all_v1_routes_have_strict_auth_or_explicit_allowlist():
    v1_discovered: set[tuple[str, str]] = set()
    root_discovered: set[tuple[str, str]] = set()
    strict_v1: set[tuple[str, str]] = set()
    allowlisted_v1: set[tuple[str, str]] = set()
    missing_auth: list[tuple[str, str]] = []
    unexpected_prefix: list[tuple[str, str]] = []
    legacy_require_permission_callers: list[str] = []

    for module_info in pkgutil.iter_modules(v1_api_path):
        if module_info.name in ("__init__", "router"):
            continue
        mod = importlib.import_module(f"app.api.v1.{module_info.name}")
        mod_source = inspect.getsource(mod)
        if "require_permission(" in mod_source:
            legacy_require_permission_callers.append(module_info.name)

    for method, full_path, dependant in _iter_composed_app_routes(app):
        key = (method, full_path)
        if key in _EXPECTED_ROOT_ROUTES:
            root_discovered.add(key)
            continue
        if not full_path.startswith("/v1"):
            unexpected_prefix.append(key)
            continue
        v1_discovered.add(key)
        calls = list(_iter_dependant_calls(dependant))
        has_strict = any(_is_strict_auth_callable(c) for c in calls)
        if has_strict:
            strict_v1.add(key)
        elif key in _NON_DEPENDS_STRICT_ALLOWLIST:
            allowlisted_v1.add(key)
        else:
            missing_auth.append(key)

    assert not legacy_require_permission_callers, (
        f"Legacy require_permission callers remain: {legacy_require_permission_callers}"
    )
    assert not unexpected_prefix, (
        f"Unexpected non-/v1 HTTP routes registered on composed app: {unexpected_prefix}"
    )
    assert not missing_auth, (
        f"Routes lacking strict auth dependency and not in explicit allowlist: {missing_auth}"
    )
    # Ensure no stale allowlist entries remain
    stale = _NON_DEPENDS_STRICT_ALLOWLIST - v1_discovered
    assert not stale, f"Stale allowlist entries not found on composed app: {stale}"
    # Ensure no strict-authenticated route is unnecessarily allowlisted
    overlap = strict_v1 & _NON_DEPENDS_STRICT_ALLOWLIST
    assert not overlap, f"Strict-authenticated routes duplicated in allowlist: {overlap}"

    # Verify exact composed route counts including documents.batch_router
    batch_key = ("GET", "/v1/document-batches/{batch_id}/ingestion-status")
    assert batch_key in strict_v1, (
        "Expected documents.batch_router ingestion-status route to be discovered and strict-authenticated"
    )
    assert root_discovered == _EXPECTED_ROOT_ROUTES
    # PQ4-C added 3 routes: 2 strict-auth HITL routes (revoke, issue-permit)
    # and 1 handler-authenticated MCP route (POST /v1/mcp/permits/{jti}/revoke).
    assert len(v1_discovered) == 201, f"Expected 201 /v1 routes, got {len(v1_discovered)}"
    assert len(strict_v1) == 165, f"Expected 165 strict /v1 routes, got {len(strict_v1)}"
    assert len(allowlisted_v1) == 36, f"Expected 36 allowlisted /v1 routes, got {len(allowlisted_v1)}"
    assert len(root_discovered) == 3, f"Expected 3 root routes, got {len(root_discovered)}"
    assert len(v1_discovered) + len(root_discovered) == 204


@pytest.mark.asyncio
async def test_tr015_permissions_matrix_rejects_invalid_token_and_defaults_viewer():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r_anon = await client.get("/v1/auth/permissions/matrix")
        assert r_anon.status_code == 200
        assert r_anon.json()["active_role"] == "viewer"

        r_bad = await client.get(
            "/v1/auth/permissions/matrix",
            headers={"Authorization": "Bearer not-a-real-jwt"},
        )
        assert r_bad.status_code == 401


# ---------------------------------------------------------------------------
# TR-018: MCP resource tenant/workspace isolation (documents + audit health)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tr018_mcp_document_and_audit_resources_enforce_workspace_and_role_scope():
    await require_disposable_db()
    suffix = uuid.uuid4().hex[:8]
    org_id = uuid.uuid4()
    ws1_id = uuid.uuid4()
    ws2_id = uuid.uuid4()
    src_id = uuid.uuid4()
    doc1_id = uuid.uuid4()
    doc2_id = uuid.uuid4()
    ver1_id = uuid.uuid4()
    ver2_id = uuid.uuid4()
    claim_ws1_id = uuid.uuid4()
    claim_ws2_cross_id = uuid.uuid4()

    try:
        async with AsyncSessionLocal() as db:
            db.add(
                Organization(
                    id=org_id,
                    name=f"TR18 Org {suffix}",
                    slug=f"tr18-{suffix}",
                    status=OrganizationStatus.ACTIVE,
                    setup_completed=True,
                )
            )
            await db.flush()
            db.add_all([
                Folder(id=ws1_id, organization_id=org_id, name=f"WS1-{suffix}", depth=0),
                Folder(id=ws2_id, organization_id=org_id, name=f"WS2-{suffix}", depth=0),
                DataSource(
                    id=src_id,
                    organization_id=org_id,
                    name=f"Src-{suffix}",
                    source_type="manual_upload",
                    authority_level=80,
                ),
            ])
            await db.flush()
            db.add_all([
                Document(
                    id=doc1_id,
                    organization_id=org_id,
                    folder_id=ws1_id,
                    source_id=src_id,
                    title="WS1 Shared Policy",
                    document_type="policy",
                    status=RecordStatus.ACTIVE,
                ),
                Document(
                    id=doc2_id,
                    organization_id=org_id,
                    folder_id=ws2_id,
                    source_id=src_id,
                    title="WS2 Restricted Policy",
                    document_type="policy",
                    status=RecordStatus.ACTIVE,
                ),
            ])
            await db.flush()
            db.add_all([
                DocumentVersion(id=ver1_id, document_id=doc1_id, version_number=1, is_current=True),
                DocumentVersion(id=ver2_id, document_id=doc2_id, version_number=1, is_current=True),
            ])
            await db.flush()
            db.add_all([
                Claim(
                    id=claim_ws1_id,
                    organization_id=org_id,
                    document_version_id=ver1_id,
                    claim_text="WS1_VISIBLE_CLAIM_CANARY",
                    status=ClaimStatus.ACTIVE,
                ),
                Claim(
                    id=claim_ws2_cross_id,
                    organization_id=org_id,
                    document_version_id=ver2_id,
                    claim_text="WS2_SECRET_CLAIM_CANARY",
                    status=ClaimStatus.ACTIVE,
                ),
            ])
            await db.flush()
            db.add_all([
                ClaimEvidence(
                    claim_id=claim_ws1_id,
                    document_id=doc1_id,
                    evidence_type="quote",
                    text_span="WS1 span",
                ),
                # Cross-workspace claim citing doc1 in WS1 (and its own doc2 in WS2)
                ClaimEvidence(
                    claim_id=claim_ws2_cross_id,
                    document_id=doc1_id,
                    evidence_type="quote",
                    text_span="WS2 cross-ref to doc1",
                ),
                ClaimEvidence(
                    claim_id=claim_ws2_cross_id,
                    document_id=doc2_id,
                    evidence_type="quote",
                    text_span="WS2 private span",
                ),
            ])
            await db.commit()

        ws1_viewer = McpPrincipal(
            token_id="tok-ws1-viewer",
            agent_id="ws1-viewer",
            organization_id=str(org_id),
            workspace_id=str(ws1_id),
            role="viewer",
            effective_role="viewer",
            allowed_tools=["*"],
            scopes=["mcp:tools"],
        )
        ws1_admin = McpPrincipal(
            token_id="tok-ws1-admin",
            agent_id="ws1-admin",
            organization_id=str(org_id),
            workspace_id=str(ws1_id),
            role="admin",
            effective_role="admin",
            allowed_tools=["*"],
            scopes=["mcp:tools"],
        )

        async with AsyncSessionLocal() as db:
            # 1. context://documents/{doc1_id} returns WS1 claim + source_type, NEVER WS2 claim
            res_doc = await execute_mcp_resource(f"context://documents/{doc1_id}", db, principal=ws1_viewer)
            payload_doc = json.loads(res_doc["text"])
            assert "error" not in payload_doc, payload_doc
            assert payload_doc["source_type"] == "manual_upload"
            returned_texts = [c["claim_text"] for c in payload_doc["claims"]]
            assert "WS1_VISIBLE_CLAIM_CANARY" in returned_texts
            assert "WS2_SECRET_CLAIM_CANARY" not in returned_texts

            # 2. context://documents/active returns doc1 with source_type and NEVER doc2
            res_active = await execute_mcp_resource("context://documents/active", db, principal=ws1_viewer)
            active_docs = json.loads(res_active["text"])
            active_ids = {d["id"] for d in active_docs}
            assert str(doc1_id) in active_ids
            assert str(doc2_id) not in active_ids
            assert all(d["source_type"] == "manual_upload" for d in active_docs)

            # 3. context://audit/health rejects non-admin principal
            with pytest.raises(PermissionError, match="requires admin role"):
                await execute_mcp_resource("context://audit/health", db, principal=ws1_viewer)

            # 4. context://audit/health succeeds for admin and scopes strictly to WS1
            res_audit = await execute_mcp_resource("context://audit/health", db, principal=ws1_admin)
            audit_text = res_audit["text"]
            audit_json = json.loads(audit_text)
            assert audit_json["health_scorecard"]["total_documents"] == 1
            assert audit_json["health_scorecard"]["total_claims"] == 1
            assert "WS2_SECRET_CLAIM_CANARY" not in audit_text
            assert "WS2 Restricted Policy" not in audit_text
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()


# ---------------------------------------------------------------------------
# TR-019: JSON-RPC DuplicateExecutionError mapping, proxy fail-closed, permit replay
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tr019_jsonrpc_duplicate_execution_maps_to_32009():
    org_id = str(uuid.uuid4())
    fake_token = AgentTokenView(
        id="tok-tr19",
        token_prefix="trulin_mcp_",
        agent_id="tr19-agent",
        name="TR19 Test Token",
        organization_id=org_id,
        workspace_id=str(uuid.uuid4()),
        role="admin",
        allowed_tools=["*"],
        scopes=["mcp:tools"],
        rate_limit_rpm=120,
        max_sse_connections=5,
        is_platform_operator=False,
        status="active",
        created_at="2026-12-27T00:00:00Z",
    )
    transport = httpx.ASGITransport(app=app)
    with (
        patch("app.api.v1.mcp.mcp_token_service.resolve_token", AsyncMock(return_value=fake_token)),
        patch("app.api.v1.mcp.mcp_rate_limiter.check_and_increment", AsyncMock(return_value=None)),
        patch(
            "app.api.v1.mcp.execute_mcp_tool",
            AsyncMock(side_effect=DuplicateExecutionError("Duplicate execution idempotency key")),
        ),
    ):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post(
                "/v1/mcp",
                headers={"Authorization": "Bearer trulin_mcp_test_dummy"},
                json={
                    "jsonrpc": "2.0",
                    "id": 77,
                    "method": "tools/call",
                    "params": {"name": "context_trust_query", "arguments": {"query": "test"}},
                },
            )
    assert res.status_code == 200
    body = res.json()
    assert body["id"] == 77
    assert body["error"]["code"] == -32009
    assert "duplicate" in body["error"]["message"].lower()


@pytest.mark.asyncio
async def test_tr019_proxy_execute_fails_closed_when_not_simulated():
    org_id = str(uuid.uuid4())
    tool_id = f"tr19-proxy-{uuid.uuid4().hex[:8]}"
    mcp_proxy_service.register_tool(
        ThirdPartyToolDefinition(
            id=tool_id,
            organization_id=org_id,
            name="read_status",
            provider="Custom",
            description="Read-only test tool",
            icon="🔧",
            category="Test",
            default_role="developer",
            risk_level="LOW",
        ),
        organization_id=org_id,
    )
    try:
        res = await mcp_proxy_service.execute_proxy_tool(
            ProxyToolExecuteRequest(tool_id=tool_id, arguments={"target": "health"}),
            organization_id=org_id,
            actor_id="tr19-agent",
            actor_role="developer",
            workspace_id=None,
            simulated=False,
        )
        assert res.success is False
        assert res.permit_token is None
        assert res.simulated_output is None
    finally:
        mcp_proxy_service._tools.pop(tool_id, None)


@pytest.mark.asyncio
async def test_tr019_permit_consume_blocks_concurrent_replay():
    await require_disposable_db()
    org_uuid = uuid.uuid4()
    org_id = str(org_uuid)
    ws_id = str(uuid.uuid4())
    args = {"doc": "policy-1"}
    used_jti: list[str] = []
    issued_jti = None

    async with AsyncSessionLocal() as db:
        db.add(
            Organization(
                id=org_uuid,
                name=f"TR19 Org {org_uuid.hex[:8]}",
                slug=f"tr19-{org_uuid.hex[:8]}",
                status=OrganizationStatus.ACTIVE,
                setup_completed=True,
            )
        )
        await db.flush()
        # PQ4-C D05: durable permit consumption writes same-tx audit log referencing real org
        permit, issued_row = await issue_and_record_permit(
            db=db,
            tool_name="context_trust_query",
            arguments=args,
            organization_id=org_id,
            actor_id="tr19-agent",
            workspace_id=ws_id,
            simulated=False,
        )
        issued_jti = issued_row.jti
        await db.commit()

    async def _attempt():
        async with AsyncSessionLocal() as db:
            ok, reason, claims = await consume_permit_and_verify(
                db=db,
                permit_token=permit,
                tool_name="context_trust_query",
                arguments=args,
                organization_id=org_id,
                workspace_id=ws_id,
                expected_agent_id="tr19-agent",
                reject_simulated=True,
                require_durable_record=True,
            )
            if claims and claims.get("jti"):
                used_jti.append(str(claims["jti"]))
            return ok, reason

    try:
        results = await asyncio.gather(_attempt(), _attempt())
        outcomes = sorted([ok for ok, _ in results])
        assert outcomes == [False, True], results
        replay_reasons = [reason for ok, reason in results if not ok]
        assert any("replay" in r.lower() or "consumed" in r.lower() for r in replay_reasons)
    finally:
        async with AsyncSessionLocal() as db:
            if used_jti:
                await db.execute(delete(McpConsumedPermit).where(McpConsumedPermit.jti.in_(used_jti)))
            if issued_jti:
                await db.execute(delete(McpIssuedPermit).where(McpIssuedPermit.jti == issued_jti))
            await db.execute(delete(Organization).where(Organization.id == org_uuid))
            await db.commit()
