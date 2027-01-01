import asyncio
import json
import time
import uuid
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.api.deps import get_current_user
from fastapi.security import HTTPAuthorizationCredentials
from app.db.database import get_db
from app.db.enums import RecordStatus
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User
from app.mcp.server import (
    DuplicateExecutionError,
    MCP_PROTOCOL_VERSION,
    MCP_SERVER_NAME,
    MCP_SERVER_VERSION,
    MCP_TOOLS,
    MCP_RESOURCES,
    MCP_RESOURCE_TEMPLATES,
    MCP_PROMPTS,
    execute_mcp_tool,
    execute_mcp_resource,
    execute_mcp_prompt,
    persist_mcp_audit_event,
)
from app.schemas.mcp_auth import (
    ADMIN_CAPABLE_ROLES,
    ROLE_PRIVILEGE_RANK,
    USER_ROLE_TO_MCP_ROLE,
    VALID_MCP_SCOPES,
    McpPrincipal,
    apply_role_simulation,
)
from app.schemas.mcp_middleware import (
    PermitRevokeRequest,
    PermitRevokeResponse,
    PermitVerifyRequest,
    PermitVerifyResponse,
    ToolCallProposal,
    ToolInterceptionResult,
    WorkflowPlanEvaluateRequest,
    WorkflowPlanEvaluateResponse,
)
from app.services.mcp_middleware_service import (
    consume_permit_and_verify,
    issue_and_record_permit,
    revoke_issued_permit,
    evaluate_workflow_plan,
    intercept_tool_call,
)
from app.services.mcp_proxy_service import (
    ProxyToolExecuteRequest,
    ProxyToolExecuteResponse,
    ThirdPartyToolDefinition,
    mcp_proxy_service,
)
from app.services.mcp_rate_limit_service import (
    RateLimitExceeded,
    mcp_rate_limiter,
    sse_connection_tracker,
)
from app.services.mcp_telemetry_service import mcp_telemetry_service
from app.services.mcp_token_service import (
    AgentTokenCreated,
    AgentTokenView,
    CreateAgentTokenRequest,
    mcp_token_service,
)

router = APIRouter(prefix="/mcp", tags=["Model Context Protocol (MCP)"])

MAX_TOKEN_RATE_LIMIT_RPM = 600
MAX_TOKEN_TTL_DAYS = 365


def _extract_mcp_token(request: Request) -> Optional[str]:
    """Extracts Bearer token or X-MCP-Token header from the incoming HTTP request."""
    auth_header = request.headers.get("authorization") or request.headers.get("Authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    x_token = request.headers.get("x-mcp-token") or request.headers.get("X-MCP-Token")
    if x_token:
        return x_token.strip()
    return None


def _token_to_principal(token_obj: AgentTokenView) -> McpPrincipal:
    return McpPrincipal(
        token_id=token_obj.id,
        agent_id=token_obj.agent_id,
        role=token_obj.role,
        effective_role=token_obj.role,
        simulated=False,
        is_platform_operator=token_obj.is_platform_operator,
        organization_id=token_obj.organization_id,
        workspace_id=token_obj.workspace_id,
        allowed_tools=token_obj.allowed_tools,
        scopes=token_obj.scopes,
        rate_limit_rpm=token_obj.rate_limit_rpm,
        max_sse_connections=token_obj.max_sse_connections,
        auth_source="mcp_token",
    )


async def _enforce_rate_limit(db: AsyncSession, principal: McpPrincipal) -> None:
    try:
        await mcp_rate_limiter.check_and_increment(db, principal.token_id, principal.rate_limit_rpm)
    except RateLimitExceeded as exc:
        mcp_telemetry_service.record_event(
            tool_name="rate_limit",
            arguments={},
            client_type="MCP Rate Limiter",
            actor_id=principal.agent_id,
            actor_role=principal.effective_role,
            verdict="BLOCK",
            trust_score=0.0,
            latency_ms=0.0,
            error=str(exc),
            response_summary=f"429 rate limit exceeded ({principal.rate_limit_rpm} rpm)",
            organization_id=principal.organization_id,
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        )


async def require_mcp_token(
    request: Request,
    db: AsyncSession,
    requested_tool: Optional[str] = None,
    require_admin: bool = False,
    required_scope: Optional[str] = None,
    check_rate_limit: bool = True,
) -> McpPrincipal:
    """Enforces active MCP token authentication, rate limiting, scope, and tool entitlement."""
    token_str = _extract_mcp_token(request)
    token_obj = await mcp_token_service.resolve_token(db, token_str or "")
    if not token_obj:
        mcp_telemetry_service.record_event(
            tool_name=requested_tool or request.url.path,
            arguments={"path": request.url.path},
            client_type="MCP HTTP Auth",
            actor_id="unauthenticated",
            actor_role="none",
            verdict="BLOCK",
            trust_score=0.0,
            latency_ms=0.0,
            error="Unauthorized: Missing or invalid MCP token",
            response_summary="Auth denial (401) - raw token not logged",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Missing or invalid MCP token",
        )

    principal = _token_to_principal(token_obj)

    if check_rate_limit:
        await _enforce_rate_limit(db, principal)

    if require_admin and not principal.is_org_admin():
        mcp_telemetry_service.record_event(
            tool_name=requested_tool or request.url.path,
            arguments={"path": request.url.path},
            client_type="MCP HTTP Auth",
            actor_id=principal.agent_id,
            actor_role=principal.role,
            verdict="BLOCK",
            trust_score=0.0,
            latency_ms=0.0,
            error="Forbidden: Admin role required",
            response_summary=f"Admin denial (403) for role '{principal.role}'",
            organization_id=principal.organization_id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Admin role required",
        )

    if required_scope and not principal.has_scope(required_scope):
        mcp_telemetry_service.record_event(
            tool_name=requested_tool or request.url.path,
            arguments={"path": request.url.path},
            client_type="MCP HTTP Auth",
            actor_id=principal.agent_id,
            actor_role=principal.role,
            verdict="BLOCK",
            trust_score=0.0,
            latency_ms=0.0,
            error=f"Forbidden: Missing scope '{required_scope}'",
            response_summary=f"Scope denial (403) for '{required_scope}'",
            organization_id=principal.organization_id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Forbidden: Missing required scope '{required_scope}'",
        )

    if requested_tool and not principal.can_use_tool(requested_tool):
        mcp_telemetry_service.record_event(
            tool_name=requested_tool,
            arguments={"path": request.url.path},
            client_type="MCP HTTP Auth",
            actor_id=principal.agent_id,
            actor_role=principal.role,
            verdict="BLOCK",
            trust_score=0.0,
            latency_ms=0.0,
            error=f"Forbidden: Token not authorized for tool '{requested_tool}'",
            response_summary=f"Tool entitlement denial (403) for '{requested_tool}'",
            organization_id=principal.organization_id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Forbidden: Token is not authorized for tool '{requested_tool}'",
        )
    return principal


async def require_mcp_or_ui_auth(
    request: Request,
    db: AsyncSession,
    requested_tool: Optional[str] = None,
    require_admin: bool = False,
    required_scope: Optional[str] = None,
    check_rate_limit: bool = True,
) -> McpPrincipal:
    """
    Authenticates Control-Plane / Studio UI endpoints via either:
    1) A valid MCP Agent Token (trulin_mcp_*), or
    2) An authenticated Trulin Web User JWT (ctl_token), preserving audience separation
       by keeping /v1/mcp and /v1/mcp/sse strictly MCP-token-only.
    """
    token_str = _extract_mcp_token(request)
    if token_str:
        mcp_tok = await mcp_token_service.resolve_token(db, token_str)
        if mcp_tok:
            return await require_mcp_token(
                request,
                db,
                requested_tool=requested_tool,
                require_admin=require_admin,
                required_scope=required_scope,
                check_rate_limit=check_rate_limit,
            )
        user = await get_current_user(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials=token_str), db
        )
        workspace = None
        if requested_tool or request.headers.get("X-Workspace-Id") or request.query_params.get("workspace_id"):
            from app.api.resource_access import workspace_membership
            _, workspace = await workspace_membership(
                request, user, db, request.query_params.get("workspace_id"),
                request.headers.get("X-Workspace-Id"), None, None,
            )
        # Reject null or unrecognized role (never default to "admin")
        raw_role = user.role.value if hasattr(user.role, "value") else (str(user.role) if user.role else "")
        mapped_role = USER_ROLE_TO_MCP_ROLE.get(raw_role.strip().lower())
        if not mapped_role:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: User role is missing or unrecognized",
            )
        if require_admin and mapped_role not in ADMIN_CAPABLE_ROLES:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Admin role required",
            )
        # Operator status bound strictly to verified user UUID allow-list (never email alone)
        is_operator = (
            bool(user.is_verified)
            and str(user.id).lower() in settings.get_platform_operator_user_ids()
        )
        ui_scopes = ["mcp:tools", "tokens:manage"] if (mapped_role in ADMIN_CAPABLE_ROLES or is_operator) else ["mcp:tools"]
        principal = McpPrincipal(
            token_id=f"ui-{user.id}",
            agent_id=str(user.id),
            role=mapped_role,
            effective_role=mapped_role,
            simulated=False,
            is_platform_operator=is_operator,
            organization_id=str(user.organization_id),
            workspace_id=workspace,
            allowed_tools=["*"],
            scopes=ui_scopes,
            rate_limit_rpm=240,
            max_sse_connections=5,
            auth_source="ui_jwt",
        )
        if required_scope and not principal.has_scope(required_scope):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Forbidden: Missing required scope '{required_scope}'",
            )
        if check_rate_limit:
            await _enforce_rate_limit(db, principal)
        return principal
    return await require_mcp_token(
        request,
        db,
        requested_tool=requested_tool,
        require_admin=require_admin,
        required_scope=required_scope,
        check_rate_limit=check_rate_limit,
    )


import re

_INFRA_LEAK_RE = re.compile(
    r"(?:postgresql://|postgres://|asyncpg|psycopg|sqlalchemy|traceback|file \"|/app/|/usr/local/|secret_key|password=|api_key=|select\s+.+\s+from\s+|insert\s+into\s+|update\s+.+\s+set\s+)",
    re.IGNORECASE,
)


def _sanitize_public_mcp_error(exc: Exception, prefix: str = "mcp") -> str:
    """IA-06: Preserves safe domain error messages while scrubbing any infrastructure details."""
    msg = str(exc or "").strip()
    if not msg or len(msg) > 300 or _INFRA_LEAK_RE.search(msg):
        corr_id = f"{prefix}-{uuid.uuid4().hex[:12]}"
        import logging
        logging.getLogger("trulin.mcp").warning("Sanitized MCP domain error [%s]: %s", corr_id, msg)
        return f"Request rejected due to a policy or validation error (ref: {corr_id})."
    return msg


def _apply_sim_role_or_403(principal: McpPrincipal, simulate_role: Optional[str]) -> McpPrincipal:
    try:
        return apply_role_simulation(principal, simulate_role)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


# -------------------------------------------------------------
# Pydantic Schemas for REST API
# -------------------------------------------------------------
class MCPToolInvokeRequest(BaseModel):
    tool: str = Field(..., description="The name of the MCP tool to invoke.")
    arguments: Dict[str, Any] = Field(default_factory=dict, description="Input parameters conforming to tool's inputSchema.")
    client_type: Optional[str] = Field(default="REST Client", description="Identifier of the calling MCP host / client.")
    simulate_role: Optional[str] = Field(default=None, description="Admin-only privilege-lowering role simulation.")


class MCPToolInvokeResponse(BaseModel):
    success: bool
    tool: str
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    latency_ms: Optional[float] = None
    verdict: Optional[str] = None
    simulated: bool = False


class JSONRPCRequest(BaseModel):
    jsonrpc: str = "2.0"
    method: str
    params: Optional[Dict[str, Any]] = None
    id: Optional[Any] = None


class InterceptToolRESTRequest(BaseModel):
    tool_name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    simulate_role: Optional[str] = None
    justification: Optional[str] = None


# -------------------------------------------------------------
# Discovery & Manifest Endpoints
# -------------------------------------------------------------
@router.get("/manifest")
async def get_mcp_manifest():
    """Returns complete MCP Server manifest and protocol capabilities."""
    return {
        "schema_version": MCP_PROTOCOL_VERSION,
        "name": MCP_SERVER_NAME,
        "version": MCP_SERVER_VERSION,
        "description": "Enterprise Decision Safety & Governed Context Gate for AI Agents.",
        "capabilities": {
            "tools": {"listChanged": False},
            "resources": {"subscribe": False, "listChanged": False},
            "prompts": {"listChanged": False},
            "logging": {}
        },
        "endpoints": {
            "jsonrpc": "/v1/mcp",
            "sse": "/v1/mcp/sse",
            "messages": "/v1/mcp/messages",
            "tools": "/v1/mcp/tools",
            "resources": "/v1/mcp/resources",
            "prompts": "/v1/mcp/prompts",
            "telemetry": "/v1/mcp/telemetry",
            "tokens": "/v1/mcp/tokens",
            "proxies": "/v1/mcp/proxies",
            "permits_verify": "/v1/mcp/permits/verify",
            "invoke": "/v1/mcp/invoke"
        }
    }


# -------------------------------------------------------------
# Tools Discovery & REST Invocation
# -------------------------------------------------------------
@router.get("/tools")
async def list_mcp_tools():
    """Lists all available Model Context Protocol (MCP) tools and their parameter schemas."""
    return {"tools": MCP_TOOLS}


@router.post("/invoke", response_model=MCPToolInvokeResponse)
async def invoke_mcp_tool_rest(
    req: MCPToolInvokeRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Invokes an MCP tool directly via RESTful interface with principal-enforced auth & telemetry."""
    principal = await require_mcp_or_ui_auth(request, db, req.tool)
    if req.tool == "context_trust_steward_audit" and not principal.is_org_admin() and not principal.is_platform_operator:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: context_trust_steward_audit requires admin role",
        )
    effective_principal = _apply_sim_role_or_403(principal, req.simulate_role)
    start_time = time.perf_counter()
    try:
        res = await execute_mcp_tool(req.tool, req.arguments, db, principal=effective_principal)
        latency = round((time.perf_counter() - start_time) * 1000, 2)

        verdict = res.get("decision") or res.get("verdict") or ("ALLOW" if res.get("status") == "success" or res.get("is_safe", True) else "REQUIRE_REVIEW")
        score = float(res.get("trust_score", 0.90))

        await mcp_telemetry_service.record_event_db(
            db=db,
            tool_name=req.tool,
            arguments=req.arguments,
            client_type=req.client_type or "REST Client",
            actor_id=effective_principal.agent_id,
            actor_role=effective_principal.effective_role,
            verdict=verdict,
            trust_score=score,
            latency_ms=latency,
            response_summary=f"Executed {req.tool} successfully",
            organization_id=effective_principal.organization_id,
            simulated=effective_principal.simulated,
        )

        return MCPToolInvokeResponse(
            success=True,
            tool=req.tool,
            result=res,
            latency_ms=latency,
            verdict=verdict,
            simulated=effective_principal.simulated,
        )
    except DuplicateExecutionError as dup_err:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(dup_err),
        )
    except PermissionError as e:
        latency = round((time.perf_counter() - start_time) * 1000, 2)
        mcp_telemetry_service.record_event(
            tool_name=req.tool,
            arguments=req.arguments,
            client_type=req.client_type or "REST Client",
            actor_id=effective_principal.agent_id,
            actor_role=effective_principal.effective_role,
            verdict="BLOCK",
            trust_score=0.0,
            latency_ms=latency,
            error=str(e),
            organization_id=effective_principal.organization_id,
            simulated=effective_principal.simulated,
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_sanitize_public_mcp_error(e, "mcp"))
    except ValueError as e:
        latency = round((time.perf_counter() - start_time) * 1000, 2)
        mcp_telemetry_service.record_event(
            tool_name=req.tool,
            arguments=req.arguments,
            client_type=req.client_type or "REST Client",
            actor_id=effective_principal.agent_id,
            actor_role=effective_principal.effective_role,
            verdict="ERROR",
            trust_score=0.0,
            latency_ms=latency,
            error=str(e),
            organization_id=effective_principal.organization_id,
            simulated=effective_principal.simulated,
        )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_sanitize_public_mcp_error(e, "mcp"))
    except Exception as e:
        latency = round((time.perf_counter() - start_time) * 1000, 2)
        mcp_telemetry_service.record_event(
            tool_name=req.tool,
            arguments=req.arguments,
            client_type=req.client_type or "REST Client",
            actor_id=effective_principal.agent_id,
            actor_role=effective_principal.effective_role,
            verdict="ERROR",
            trust_score=0.0,
            latency_ms=latency,
            error=str(e),
            organization_id=effective_principal.organization_id,
            simulated=effective_principal.simulated,
        )
        corr_id = f"mcp-{uuid.uuid4().hex[:12]}"
        import logging
        logging.getLogger("trulin.mcp").warning("MCP REST error [%s] tool=%s: %s", corr_id, req.tool, e)
        public_err = (
            str(e) if isinstance(e, RuntimeError) and "requires reconciliation" in str(e)
            else f"MCP tool execution failed (ref: {corr_id})."
        )
        return MCPToolInvokeResponse(
            success=False,
            tool=req.tool,
            error=public_err,
            latency_ms=latency,
            verdict="ERROR",
            simulated=effective_principal.simulated,
        )


# -------------------------------------------------------------
# MCP Resources Endpoints
# -------------------------------------------------------------
@router.get("/resources")
async def list_resources(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Lists available read-only MCP context resources and templates."""
    await require_mcp_or_ui_auth(request, db)
    return {
        "resources": MCP_RESOURCES,
        "resourceTemplates": MCP_RESOURCE_TEMPLATES
    }


@router.get("/resources/read")
async def read_resource(
    request: Request,
    uri: str = Query(..., description="The context:// URI to read"),
    db: AsyncSession = Depends(get_db),
):
    """Directly reads and parses an MCP context resource URI."""
    principal = await require_mcp_or_ui_auth(request, db)
    try:
        return await execute_mcp_resource(uri, db, principal=principal)
    except DuplicateExecutionError as dup_err:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(dup_err),
        )
    except PermissionError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


# -------------------------------------------------------------
# MCP Prompts Endpoints
# -------------------------------------------------------------
@router.get("/prompts")
async def list_prompts(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Lists governed MCP prompt templates (authenticated)."""
    await require_mcp_or_ui_auth(request, db)
    return {"prompts": MCP_PROMPTS}


@router.post("/prompts/{prompt_name}")
async def get_prompt_template(
    prompt_name: str,
    request: Request,
    args: Dict[str, Any] = {},
    db: AsyncSession = Depends(get_db),
):
    """Retrieves and hydrates a governed prompt template with given parameters."""
    await require_mcp_or_ui_auth(request, db)
    try:
        return await execute_mcp_prompt(prompt_name, args, db)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=_sanitize_public_mcp_error(e, "prx"))


# -------------------------------------------------------------
# JSON-RPC 2.0 Endpoint (Standard MCP Protocol Handler)
# -------------------------------------------------------------
@router.post("")
async def handle_mcp_jsonrpc(
    rpc_req: JSONRPCRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Standard JSON-RPC 2.0 MCP endpoint compatible with Claude Desktop, Cursor, and SDK clients."""
    method = rpc_req.method
    params = rpc_req.params or {}
    req_id = rpc_req.id

    token_str = _extract_mcp_token(request)
    token_obj = await mcp_token_service.resolve_token(db, token_str or "")
    if not token_obj:
        mcp_telemetry_service.record_event(
            tool_name=params.get("name") or method,
            arguments={"method": method},
            client_type="JSON-RPC Auth",
            actor_id="unauthenticated",
            actor_role="none",
            verdict="BLOCK",
            trust_score=0.0,
            latency_ms=0.0,
            error="Unauthorized: Missing or invalid MCP token",
            response_summary="JSON-RPC auth denial (-32001) - raw token not logged",
        )
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {
                "code": -32001,
                "message": "Unauthorized: Missing or invalid MCP token",
            },
        }

    principal = _token_to_principal(token_obj)
    try:
        await mcp_rate_limiter.check_and_increment(db, principal.token_id, principal.rate_limit_rpm)
    except RateLimitExceeded as exc:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {
                "code": -32029,
                "message": str(exc),
                "data": {"retry_after": exc.retry_after_seconds},
            },
        }

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                    "logging": {}
                },
                "serverInfo": {
                    "name": MCP_SERVER_NAME,
                    "version": MCP_SERVER_VERSION
                }
            }
        }
    elif method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    elif method in ("tools/list", "list_tools"):
        visible_tools = [t for t in MCP_TOOLS if principal.can_use_tool(t["name"])]
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": visible_tools}}
    elif method in ("tools/call", "call_tool"):
        tool_name = params.get("name")
        args = params.get("arguments") or {}
        if tool_name == "context_trust_steward_audit" and not principal.is_org_admin() and not principal.is_platform_operator:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32003,
                    "message": "Forbidden: context_trust_steward_audit requires admin role",
                },
            }
        if not principal.can_use_tool(tool_name or ""):
            mcp_telemetry_service.record_event(
                tool_name=tool_name or "unknown",
                arguments={"method": method},
                client_type="JSON-RPC Auth",
                actor_id=principal.agent_id,
                actor_role=principal.role,
                verdict="BLOCK",
                trust_score=0.0,
                latency_ms=0.0,
                error=f"Forbidden: Token is not authorized for tool '{tool_name}'",
                response_summary=f"JSON-RPC tool entitlement denial (-32003) for '{tool_name}'",
                organization_id=principal.organization_id,
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32003,
                    "message": f"Forbidden: Token is not authorized for tool '{tool_name}'",
                },
            }
        start_t = time.perf_counter()
        try:
            tool_res = await execute_mcp_tool(tool_name, args, db, principal=principal)
            latency = round((time.perf_counter() - start_t) * 1000, 2)
            verdict = tool_res.get("decision") or tool_res.get("verdict") or ("ALLOW" if tool_res.get("status") == "success" or tool_res.get("is_safe", True) else "REQUIRE_REVIEW")
            score = float(tool_res.get("trust_score", 0.90))

            await mcp_telemetry_service.record_event_db(
                db=db,
                tool_name=tool_name,
                arguments=args,
                client_type="Claude / Cursor JSON-RPC",
                actor_id=principal.agent_id,
                actor_role=principal.effective_role,
                verdict=verdict,
                trust_score=score,
                latency_ms=latency,
                response_summary=f"JSON-RPC call executed {tool_name}",
                organization_id=principal.organization_id,
            )

            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(tool_res, indent=2)}],
                    "isError": False
                }
            }
        except DuplicateExecutionError as dup_err:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32009,
                    "message": _sanitize_public_mcp_error(dup_err, "rpc"),
                },
            }
        except (PermissionError, ValueError) as dom_err:
            latency = round((time.perf_counter() - start_t) * 1000, 2)
            mcp_telemetry_service.record_event(
                tool_name=tool_name,
                arguments=args,
                client_type="Claude / Cursor JSON-RPC",
                actor_id=principal.agent_id,
                actor_role=principal.effective_role,
                verdict="BLOCK" if isinstance(dom_err, PermissionError) else "ERROR",
                trust_score=0.0,
                latency_ms=latency,
                error=str(dom_err),
                organization_id=principal.organization_id,
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error executing tool '{tool_name}': {_sanitize_public_mcp_error(dom_err, 'rpc')}"}],
                    "isError": True
                }
            }
        except Exception as err:
            latency = round((time.perf_counter() - start_t) * 1000, 2)
            mcp_telemetry_service.record_event(
                tool_name=tool_name,
                arguments=args,
                client_type="Claude / Cursor JSON-RPC",
                actor_id=principal.agent_id,
                actor_role=principal.effective_role,
                verdict="ERROR",
                trust_score=0.0,
                latency_ms=latency,
                error=str(err),
                organization_id=principal.organization_id,
            )
            corr_id = f"rpc-{uuid.uuid4().hex[:12]}"
            import logging
            logging.getLogger("trulin.mcp").warning("MCP JSON-RPC error [%s] tool=%s: %s", corr_id, tool_name, err)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error executing tool '{tool_name}' (ref: {corr_id})."}],
                    "isError": True
                }
            }
    elif method in ("resources/list", "list_resources"):
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": MCP_RESOURCES}}
    elif method in ("resources/templates/list", "list_resource_templates"):
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": MCP_RESOURCE_TEMPLATES}}
    elif method in ("resources/read", "read_resource"):
        uri = params.get("uri", "")
        try:
            content_res = await execute_mcp_resource(uri, db, principal=principal)
            return {"jsonrpc": "2.0", "id": req_id, "result": {"contents": [content_res]}}
        except PermissionError as err:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": _sanitize_public_mcp_error(err, "res")}}
        except ValueError as err:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32002, "message": _sanitize_public_mcp_error(err, "res")}}
        except Exception as err:
            corr_id = f"res-{uuid.uuid4().hex[:12]}"
            import logging
            logging.getLogger("trulin.mcp").warning("MCP resource error [%s]: %s", corr_id, err)
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": f"Resource read failed (ref: {corr_id})."}}
    elif method in ("prompts/list", "list_prompts"):
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": MCP_PROMPTS}}
    elif method in ("prompts/get", "get_prompt"):
        p_name = params.get("name", "")
        p_args = params.get("arguments", {})
        try:
            prompt_res = await execute_mcp_prompt(p_name, p_args, db)
            return {"jsonrpc": "2.0", "id": req_id, "result": prompt_res}
        except PermissionError as err:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": _sanitize_public_mcp_error(err, "prm")}}
        except ValueError as err:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": _sanitize_public_mcp_error(err, "prm")}}
        except Exception as err:
            corr_id = f"prm-{uuid.uuid4().hex[:12]}"
            import logging
            logging.getLogger("trulin.mcp").warning("MCP prompt error [%s]: %s", corr_id, err)
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Prompt get failed (ref: {corr_id})."}}
    else:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {
                "code": -32601,
                "message": f"Method '{method}' not recognized by Context Trust Layer MCP Server."
            }
        }


# -------------------------------------------------------------
# SSE (Server-Sent Events) Streaming Transport Endpoints
# -------------------------------------------------------------
@router.get("/sse")
async def mcp_sse_transport(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Opens an SSE streaming channel with per-token concurrent connection cap."""
    principal = await require_mcp_token(request, db)
    acquired = await sse_connection_tracker.acquire(principal.token_id, principal.max_sse_connections)
    if not acquired:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Concurrent SSE connection limit ({principal.max_sse_connections}) exceeded for token",
            headers={"Retry-After": "10"},
        )

    session_id = str(uuid.uuid4())

    async def event_generator():
        try:
            endpoint_data = json.dumps({"endpoint": f"/v1/mcp/messages?sessionId={session_id}"})
            yield f"event: endpoint\ndata: {endpoint_data}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                await asyncio.sleep(15)
                yield ": ping\n\n"
        finally:
            await sse_connection_tracker.release(principal.token_id)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )


@router.post("/messages")
async def mcp_sse_message_handler(
    request: Request,
    sessionId: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Processes JSON-RPC messages routed through an active SSE session."""
    body = await request.json()
    rpc_req = JSONRPCRequest(**body)
    return await handle_mcp_jsonrpc(rpc_req, request, db)


# -------------------------------------------------------------
# Live Telemetry & Audit Stream Endpoints (Org-Isolated)
# -------------------------------------------------------------
@router.get("/telemetry")
async def get_mcp_telemetry(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    filter: Optional[str] = Query(None),
    organization_id: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Retrieves real-time invocation telemetry strictly scoped to caller's organization (platform operators may query across orgs)."""
    principal = await require_mcp_or_ui_auth(request, db)
    effective_org = (
        organization_id
        if (organization_id and principal.is_platform_operator)
        else principal.organization_id
    )
    events = await mcp_telemetry_service.get_events_db(db, limit=limit, tool_filter=filter, organization_id=effective_org)
    stats = await mcp_telemetry_service.get_stats_db(db, organization_id=effective_org)
    return {
        "stats": stats.model_dump(),
        "events": [e.model_dump() for e in events]
    }


@router.delete("/telemetry")
async def clear_mcp_telemetry(
    request: Request,
    organization_id: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Clears telemetry for an organization (platform operators only; audit records are append-only for org admins)."""
    principal = await require_mcp_or_ui_auth(request, db, require_admin=True)
    if not principal.is_platform_operator:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Only platform operators may delete telemetry records.",
        )
    target_org = organization_id or principal.organization_id
    cleared = await mcp_telemetry_service.clear_db(db, organization_id=target_org)
    return {"status": "cleared", "organization_id": target_org, "cleared_count": cleared}


# -------------------------------------------------------------
# Agent API Tokens & Scoped RBAC Endpoints (Postgres-Backed)
# -------------------------------------------------------------
@router.get("/tokens", response_model=Dict[str, List[AgentTokenView]])
async def list_agent_tokens(
    request: Request,
    organization_id: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Lists Agent MCP tokens for the caller's organization (never returns raw token secrets)."""
    principal = await require_mcp_or_ui_auth(
        request, db, require_admin=True, required_scope="tokens:manage"
    )
    effective_org = (
        organization_id
        if (organization_id and principal.is_platform_operator)
        else principal.organization_id
    )
    tokens = await mcp_token_service.list_tokens(db, effective_org)
    return {"tokens": tokens}


@router.post("/tokens", response_model=AgentTokenCreated)
async def create_agent_token(
    req: CreateAgentTokenRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    """Creates and registers a new scoped Agent API token (returns raw secret ONCE)."""
    principal = await require_mcp_or_ui_auth(
        request, db, require_admin=True, required_scope="tokens:manage"
    )

    # 1. Organization isolation & existence check
    if req.organization_id and str(req.organization_id) != str(principal.organization_id):
        if not principal.is_platform_operator:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Cannot create token for another organization",
            )
    target_org = (
        str(req.organization_id)
        if (principal.is_platform_operator and req.organization_id)
        else principal.organization_id
    )
    if not target_org:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="organization_id is required to create an MCP token",
        )
    try:
        target_org_uuid = uuid.UUID(str(target_org))
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid organization_id",
        )
    org_exists = await db.execute(select(Organization.id).where(Organization.id == target_org_uuid))
    if not org_exists.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Target organization does not exist",
        )

    # 2. Cap rate_limit_rpm and token lifetime (expires_in_days)
    if req.rate_limit_rpm is None or req.rate_limit_rpm < 1 or req.rate_limit_rpm > MAX_TOKEN_RATE_LIMIT_RPM:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"rate_limit_rpm must be between 1 and {MAX_TOKEN_RATE_LIMIT_RPM}",
        )
    if req.expires_in_days is None or req.expires_in_days < 1 or req.expires_in_days > MAX_TOKEN_TTL_DAYS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"expires_in_days must be between 1 and {MAX_TOKEN_TTL_DAYS}",
        )

    # 3. Workspace isolation: accept either root-folder UUID OR authorized governance workspace slug (ws_<hex>).
    #    Never silently fall back from a requested/invalid workspace scope to org-wide.
    raw_ws_input = req.workspace_id.strip() if isinstance(req.workspace_id, str) else req.workspace_id
    resolved_ws_id: Optional[str] = None
    if principal.auth_source == "mcp_token" and principal.workspace_id and not raw_ws_input:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Workspace-scoped caller cannot create an organization-wide token",
        )
    if raw_ws_input is not None and raw_ws_input != "":
        if not isinstance(raw_ws_input, str) or raw_ws_input.lower() in ("all", "global"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid workspace_id",
            )
        from app.core.workspace_scope import visible_workspaces
        org_gov_cfg = await db.scalar(
            select(Organization.governance_config).where(Organization.id == target_org_uuid)
        )
        user_visible_ws = None
        if principal.auth_source == "ui_jwt" and not principal.is_platform_operator:
            try:
                user_uuid = uuid.UUID(str(principal.agent_id))
            except Exception:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden: invalid caller identity")
            user_visible_ws = visible_workspaces(org_gov_cfg, user_uuid)

        parsed_ws_uuid: Optional[uuid.UUID] = None
        try:
            parsed_ws_uuid = uuid.UUID(raw_ws_input)
        except ValueError:
            parsed_ws_uuid = None

        if parsed_ws_uuid is not None:
            ws_res = await db.execute(
                select(Folder.id, Folder.parent_id, Folder.workspace_id).where(
                    Folder.id == parsed_ws_uuid, Folder.organization_id == target_org_uuid
                )
            )
            ws_row = ws_res.first()
            if not ws_row:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: workspace_id does not belong to target organization",
                )
            if ws_row[1] is not None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="workspace_id must be a workspace root folder (parent_id IS NULL)",
                )
            if user_visible_ws is not None and ws_row[2] and ws_row[2] not in user_visible_ws:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: Caller is not authorized for the target workspace",
                )
            resolved_ws_id = str(ws_row[0])
        else:
            import re
            if not re.fullmatch(r"[A-Za-z0-9_-]+", raw_ws_input):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid workspace_id",
                )
            # Check authorization against governance workspaces when called via UI JWT
            if user_visible_ws is not None:
                if raw_ws_input not in user_visible_ws:
                    known_slugs = {
                        w.get("id") for w in (org_gov_cfg or {}).get("workspaces", [])
                        if isinstance(w, dict) and isinstance(w.get("id"), str)
                    } if isinstance(org_gov_cfg, dict) else set()
                    if raw_ws_input in known_slugs:
                        raise HTTPException(
                            status_code=status.HTTP_403_FORBIDDEN,
                            detail="Forbidden: Caller is not authorized for the target workspace",
                        )
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Invalid workspace_id",
                    )
            elif principal.auth_source == "mcp_token" and not principal.is_platform_operator:
                # MCP token callers must match their own workspace root; never widen via slug
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: MCP token callers must specify an exact authorized root folder UUID",
                )
            root_rows = (
                await db.execute(
                    select(Folder.id).where(
                        Folder.organization_id == target_org_uuid,
                        Folder.workspace_id == raw_ws_input,
                        Folder.parent_id.is_(None),
                    )
                )
            ).scalars().all()
            if len(root_rows) == 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Workspace has no provisioned root folder; cannot create workspace-scoped token",
                )
            if len(root_rows) > 1:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Workspace maps to multiple root folders; specify the target root folder UUID",
                )
            resolved_ws_id = str(root_rows[0])

        # Enforce W8: workspace-scoped MCP token caller cannot widen or switch to another workspace
        if principal.auth_source == "mcp_token" and principal.workspace_id and str(principal.workspace_id) != resolved_ws_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Cannot widen or switch workspace scope",
            )
    elif req.workspace_id is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid workspace_id",
        )

    # 4. Explicit role grant map (prevents lateral grants like secops -> finance)
    requested_role = (req.role or "developer").strip().lower()
    if requested_role not in ROLE_PRIVILEGE_RANK:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown role '{req.role}'",
        )
    if not principal.can_grant_role(requested_role):
        await persist_mcp_audit_event(
            session=db,
            organization_id=target_org_uuid,
            actor_id=principal.agent_id,
            actor_role=principal.role,
            action_type="mcp_token:create_denied",
            target_id="role_ceiling",
            target_title=f"Denied token role grant: {requested_role}",
            details={"requested_role": requested_role, "platform_operator": principal.is_platform_operator},
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Forbidden: Role '{principal.role}' is not allowed to grant role '{requested_role}'",
        )

    # 5. Scope enum validation & ceiling (checked before expiry so privilege escalations always 403 & audit)
    requested_scopes = list(req.scopes or ["mcp:tools"])
    for s in requested_scopes:
        if s not in VALID_MCP_SCOPES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown scope '{s}'",
            )
    if not principal.is_platform_operator:
        if "permits:verify" in requested_scopes:
            await persist_mcp_audit_event(
                session=db,
                organization_id=target_org_uuid,
                actor_id=principal.agent_id,
                actor_role=principal.role,
                action_type="mcp_token:create_denied",
                target_id="permits:verify",
                target_title="Denied permits:verify scope grant",
                details={"requested_scopes": requested_scopes, "platform_operator": False},
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Only platform operators may grant 'permits:verify' scope",
            )
        if "tokens:manage" in requested_scopes and principal.auth_source != "ui_jwt":
            await persist_mcp_audit_event(
                session=db,
                organization_id=target_org_uuid,
                actor_id=principal.agent_id,
                actor_role=principal.role,
                action_type="mcp_token:create_denied",
                target_id="tokens:manage",
                target_title="Denied tokens:manage scope grant from MCP token",
                details={"requested_scopes": requested_scopes, "auth_source": principal.auth_source},
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: MCP tokens cannot grant 'tokens:manage' scope",
            )
        for s in requested_scopes:
            if not principal.has_scope(s):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Forbidden: Caller does not hold scope '{s}'",
                )

    # 5b. Child token expiry must be strictly <= parent token expiry
    if principal.auth_source == "mcp_token" and not principal.is_platform_operator:
        parent_tok = await mcp_token_service.get_token_by_id(db, principal.token_id, principal.organization_id)
        if parent_tok and parent_tok.expires_at:
            from datetime import datetime, timedelta, timezone
            child_exp = datetime.now(timezone.utc) + timedelta(days=req.expires_in_days)
            if child_exp > parent_tok.expires_at:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Child token expires_in_days cannot exceed parent token expiration",
                )

    # 6. Tool registry validation & entitlement ceiling
    requested_tools = list(req.allowed_tools if req.allowed_tools is not None else [])
    known_tools = {"*"} | {t["name"] for t in MCP_TOOLS}
    for pt in mcp_proxy_service.list_proxy_tools(str(target_org_uuid)):
        known_tools.add(pt.id)
        known_tools.add(pt.name)
    for tool in requested_tools:
        if tool not in known_tools:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown tool '{tool}'",
            )
        if not principal.is_platform_operator:
            if tool == "*" and "*" not in principal.allowed_tools:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: Cannot grant wildcard '*' tool access",
                )
            if tool != "*" and not principal.can_use_tool(tool):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Forbidden: Caller is not authorized for tool '{tool}'",
                )

    scoped_req = req.model_copy(
        update={
            "organization_id": str(target_org_uuid),
            "workspace_id": resolved_ws_id,
            "role": requested_role,
            "scopes": requested_scopes,
            "allowed_tools": requested_tools,
        }
    )
    created_by_token_id = principal.token_id if principal.auth_source == "mcp_token" else None
    created_by_user_id = principal.agent_id if principal.auth_source == "ui_jwt" else None
    created = await mcp_token_service.create_token(
        db,
        scoped_req,
        created_by=created_by_user_id or created_by_token_id,
        created_by_token_id=created_by_token_id,
        created_by_user_id=created_by_user_id,
        audit_actor_id=created_by_user_id or created_by_token_id or principal.agent_id,
        audit_actor_role=principal.role,
        audit_auth_source=principal.auth_source,
        audit_platform_operator=principal.is_platform_operator,
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return created


@router.delete("/tokens/{token_id}")
async def revoke_agent_token(
    token_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Revokes an agent's MCP access token and cascades to tokens it minted."""
    principal = await require_mcp_or_ui_auth(
        request, db, require_admin=True, required_scope="tokens:manage"
    )
    revoked_count = await mcp_token_service.revoke_token(
        db,
        token_id=token_id,
        organization_id=principal.organization_id,
        revoked_by=principal.token_id if principal.auth_source == "mcp_token" else principal.agent_id,
    )
    if revoked_count == 0:
        raise HTTPException(status_code=404, detail="Token not found")
    await persist_mcp_audit_event(
        session=db,
        organization_id=uuid.UUID(str(principal.organization_id)),
        actor_id=principal.token_id if principal.auth_source == "mcp_token" else principal.agent_id,
        actor_role=principal.role,
        action_type="mcp_token:revoked",
        target_id=token_id,
        target_title=f"MCP Token Revoked: {token_id}",
        details={"token_id": token_id, "revoked_count": revoked_count, "auth_source": principal.auth_source},
    )
    await db.commit()
    return {"status": "revoked", "token_id": token_id, "revoked_count": revoked_count}


# -------------------------------------------------------------
# 3rd-Party MCP Tool Proxying & Sandbox Wrapper Endpoints
# -------------------------------------------------------------
@router.get("/proxies")
async def list_proxy_tools(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Lists 3rd-party tools registered for the caller's organization (authenticated)."""
    principal = await require_mcp_or_ui_auth(request, db)
    tools = mcp_proxy_service.list_proxy_tools(principal.organization_id)
    return {"tools": [t.model_dump() for t in tools]}


@router.post("/proxies", response_model=ThirdPartyToolDefinition)
async def register_proxy_tool(
    tool: ThirdPartyToolDefinition,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Registers a new external MCP tool scoped to the caller's organization (admin role required)."""
    from app.core.outbound_security import OutboundNetworkError

    principal = await require_mcp_or_ui_auth(request, db, require_admin=True)
    try:
        registered = mcp_proxy_service.register_tool(tool, organization_id=principal.organization_id)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_sanitize_public_mcp_error(exc, "prx"),
        )
    except (ValueError, OutboundNetworkError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_sanitize_public_mcp_error(exc, "prx"),
        )
    await persist_mcp_audit_event(
        session=db,
        organization_id=uuid.UUID(str(principal.organization_id)),
        actor_id=principal.agent_id,
        actor_role=principal.role,
        action_type="mcp_proxy:registered",
        target_id=registered.id,
        target_title=f"MCP Proxy Registered: {registered.name}",
        details={
            "tool_id": registered.id,
            "tool_name": registered.name,
            "provider": registered.provider,
            "risk_level": registered.risk_level,
            "auth_source": principal.auth_source,
        },
    )
    await db.commit()
    return registered


@router.post("/proxies/execute", response_model=ProxyToolExecuteResponse)
async def execute_proxy_tool(
    req: ProxyToolExecuteRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Executes a 3rd-party tool proposal through the zero-trust interception pipeline."""
    principal = await require_mcp_or_ui_auth(request, db)
    if not principal.can_use_tool(req.tool_id) and not principal.can_use_tool("context_trust_intercept_tool_call"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Forbidden: Token is not authorized for proxy tool '{req.tool_id}'",
        )
    effective_principal = _apply_sim_role_or_403(principal, req.simulate_role)
    try:
        res = await mcp_proxy_service.execute_proxy_tool(
            req,
            organization_id=effective_principal.organization_id,
            actor_id=effective_principal.agent_id,
            actor_role=effective_principal.effective_role,
            workspace_id=effective_principal.workspace_id,
            simulated=effective_principal.simulated,
        )
        await mcp_telemetry_service.record_event_db(
            db=db,
            tool_name=res.tool_name,
            arguments=req.arguments,
            client_type=f"{res.provider} Proxy Wrapper",
            actor_id=effective_principal.agent_id,
            actor_role=effective_principal.effective_role,
            verdict=res.guardrail_verdict,
            trust_score=0.95 if res.guardrail_verdict == "PERMIT" else 0.30,
            latency_ms=res.execution_ms,
            response_summary=f"Executed via {res.provider} proxy wrapper with verdict {res.guardrail_verdict}",
            organization_id=effective_principal.organization_id,
            simulated=effective_principal.simulated,
        )
        return res
    except ValueError as e:
        raise HTTPException(status_code=404, detail=_sanitize_public_mcp_error(e, "prx"))


# -------------------------------------------------------------
# Permit Verification (Atomic Replay Protection)
# -------------------------------------------------------------
@router.post("/permits/verify", response_model=PermitVerifyResponse)
async def verify_and_consume_permit(
    req: PermitVerifyRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """
    Enforcement-point endpoint to verify and atomically consume a single-use permit.
    Requires 'permits:verify' scope (held by enforcement gateways, not default agent tokens).
    """
    principal = await require_mcp_token(request, db, required_scope="permits:verify")
    effective_org = req.organization_id if principal.is_platform_operator else principal.organization_id
    if req.organization_id != effective_org:
        return PermitVerifyResponse(valid=False, reason="Permit rejected")

    # Enforce verifier's workspace binding if the verifier token is workspace-scoped
    effective_ws = req.workspace_id
    if principal.workspace_id:
        if req.workspace_id and req.workspace_id != principal.workspace_id:
            return PermitVerifyResponse(valid=False, reason="Permit rejected")
        effective_ws = principal.workspace_id

    is_valid, _reason, claims = await consume_permit_and_verify(
        db=db,
        permit_token=req.permit_token,
        tool_name=req.tool_name,
        arguments=req.arguments,
        organization_id=effective_org,
        workspace_id=effective_ws,
        expected_agent_id=req.agent_id,
        reject_simulated=True,
        require_durable_record=True,
        allow_org_wide=(principal.workspace_id is None),
        expected_target_resource=req.target_resource,
        expected_approval_id=req.approval_id,
        expected_policy_digest=req.policy_digest,
        expected_evidence_digest=req.evidence_digest,
    )
    if not is_valid or not claims:
        return PermitVerifyResponse(valid=False, reason="Permit rejected")

    return PermitVerifyResponse(
        valid=True,
        reason="Valid permit token",
        jti=str(claims.get("jti", "")),
        decision_id=str(claims.get("decision_id", "")),
        approval_id=str(claims.get("approval_id")) if claims.get("approval_id") else None,
        status="CONSUMED",
    )


@router.post("/permits/{jti}/revoke", response_model=PermitRevokeResponse)
async def revoke_permit(
    jti: str,
    req: PermitRevokeRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Revoke an issued, unconsumed execution permit (org-scoped)."""
    principal = await require_mcp_or_ui_auth(request, db)
    if (
        principal.auth_source == "mcp_token"
        and "permits:revoke" not in (principal.scopes or [])
        and not principal.is_org_admin()
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: permits:revoke scope or admin role required.",
        )
    if principal.auth_source == "ui_jwt" and not principal.is_org_admin() and principal.role.lower() not in ("reviewer", "compliance_officer"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: admin, reviewer, or compliance_officer role required.",
        )

    revoker_uid = None
    if principal.auth_source == "ui_jwt":
        try:
            revoker_uid = uuid.UUID(str(principal.agent_id))
        except Exception:
            revoker_uid = None

    org_uuid = uuid.UUID(str(principal.organization_id))
    revoke_ws_id: Optional[str] = principal.workspace_id
    allowed_workspaces: Optional[set[str]] = None
    allow_org_wide = False
    if revoke_ws_id is None:
        if principal.auth_source == "mcp_token" or principal.is_org_admin():
            allow_org_wide = True
        else:
            from app.core.workspace_scope import visible_workspaces
            gov_cfg = await db.scalar(
                select(Organization.governance_config).where(Organization.id == org_uuid)
            )
            allowed_workspaces = set(visible_workspaces(gov_cfg, revoker_uid)) if revoker_uid else set()

    outcome, row = await revoke_issued_permit(
        db=db,
        jti=jti,
        organization_id=org_uuid,
        revoked_by_user_id=revoker_uid,
        actor_name=principal.agent_id,
        actor_role=principal.role,
        reason=req.reason,
        workspace_id=revoke_ws_id,
        allowed_workspaces=allowed_workspaces,
        allow_org_wide=allow_org_wide,
    )
    if outcome == "NOT_FOUND" or row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Permit not found.")
    if outcome == "ALREADY_CONSUMED":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Permit already consumed; revocation cannot retroactively undo dispatched execution.",
        )
    return PermitRevokeResponse(
        jti=row.jti,
        status=row.status,
        revoked_at=row.revoked_at,
        message="Permit revoked" if outcome == "REVOKED" else "Permit was already revoked",
    )


# -------------------------------------------------------------
# Tool Call Interception & Multi-Step Workflow Endpoints
# -------------------------------------------------------------
@router.post("/intercept-tool", response_model=ToolInterceptionResult)
async def intercept_tool(
    proposal: InterceptToolRESTRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Pre-execution gateway interceptor for AI agent tool invocations."""
    principal = await require_mcp_or_ui_auth(request, db, "context_trust_intercept_tool_call")
    effective_principal = _apply_sim_role_or_403(principal, proposal.simulate_role)
    scoped_proposal = ToolCallProposal(
        tool_name=proposal.tool_name,
        arguments=proposal.arguments,
        actor_id=effective_principal.agent_id,
        actor_role=effective_principal.effective_role,
        organization_id=uuid.UUID(str(effective_principal.organization_id)),
        workspace_id=effective_principal.workspace_id,
        justification=proposal.justification,
    )
    is_simulated = bool(effective_principal.simulated or principal.auth_source == "ui_jwt")
    # Run policy evaluation in advisory mode first so permits are issued ONLY with durable DB persistence
    res = await intercept_tool_call(scoped_proposal, simulated=is_simulated, advisory=True)
    if res.verdict in ("PERMIT", "SANITIZE_AND_PERMIT"):
        tok_uuid = principal.token_id if principal.auth_source == "mcp_token" else None
        try:
            permit_tok, _ = await issue_and_record_permit(
                db=db,
                tool_name=scoped_proposal.tool_name,
                arguments=scoped_proposal.arguments,
                organization_id=str(scoped_proposal.organization_id),
                actor_id=scoped_proposal.actor_id,
                workspace_id=scoped_proposal.workspace_id,
                token_id=tok_uuid,
                simulated=is_simulated,
            )
            res.permit_token = permit_tok
        except Exception:
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Durable permit persistence unavailable; permit was not issued.",
            ) from None
    await mcp_telemetry_service.record_event_db(
        db=db,
        tool_name=scoped_proposal.tool_name,
        arguments=scoped_proposal.arguments,
        client_type="Gateway Interceptor",
        actor_id=scoped_proposal.actor_id,
        actor_role=scoped_proposal.actor_role,
        verdict=res.verdict,
        trust_score=max(0.0, round(1.0 - (res.risk_score / 100.0), 2)),
        latency_ms=float(res.execution_ms),
        response_summary=f"Intercepted {scoped_proposal.tool_name} -> {res.verdict}",
        organization_id=effective_principal.organization_id,
        simulated=is_simulated,
    )
    return res


@router.post("/workflow/evaluate", response_model=WorkflowPlanEvaluateResponse)
async def evaluate_workflow(
    plan: WorkflowPlanEvaluateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Evaluates an entire multi-step agent workflow execution plan before tools execute."""
    principal = await require_mcp_token(request, db)
    scoped_plan = plan.model_copy(
        update={
            "organization_id": uuid.UUID(str(principal.organization_id)),
            "workspace_id": principal.workspace_id,
            "actor_id": principal.agent_id,
            "actor_role": principal.effective_role,
        }
    )
    return await evaluate_workflow_plan(scoped_plan)
