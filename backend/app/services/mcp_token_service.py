import hashlib
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from pydantic import BaseModel, Field
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.enums import OrganizationStatus, RecordStatus
from app.db.models.folder import Folder
from app.db.models.mcp import McpAgentToken, McpIssuedPermit
from app.db.models.organization import Organization
from app.db.models.user import User
from app.db.models.user_activity import UserActivityLog
from app.schemas.mcp_auth import is_tool_allowed_for_list


DEFAULT_DEMO_ORG_ID = "11111111-1111-1111-1111-111111111111"
LAST_USED_THROTTLE_SECONDS = 60


def hash_mcp_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def build_token_prefix(raw_token: str) -> str:
    return raw_token[:18] + "..." if len(raw_token) > 18 else raw_token


class AgentTokenView(BaseModel):
    """Public/control-plane representation of an Agent MCP token (never includes raw secret)."""

    id: str
    name: str
    token_prefix: str
    agent_id: str
    role: str = "developer"
    is_platform_operator: bool = False
    allowed_tools: List[str] = Field(default_factory=lambda: ["*"])
    scopes: List[str] = Field(default_factory=lambda: ["mcp:tools"])
    rate_limit_rpm: int = 60
    max_sse_connections: int = 3
    created_at: datetime
    last_used_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    status: str = "active"
    organization_id: str
    workspace_id: Optional[str] = None
    workspace_slug: Optional[str] = None
    workspace_name: Optional[str] = None
    created_by: Optional[str] = None
    created_by_token_id: Optional[str] = None
    created_by_user_id: Optional[str] = None
    revoked_by: Optional[str] = None


class AgentTokenCreated(AgentTokenView):
    """Returned ONCE upon creation with the plaintext token secret."""

    token: str


class CreateAgentTokenRequest(BaseModel):
    name: str
    agent_id: str
    role: str = "developer"
    allowed_tools: List[str] = Field(default_factory=list)
    scopes: List[str] = Field(default_factory=lambda: ["mcp:tools"])
    rate_limit_rpm: int = 60
    max_sse_connections: int = 3
    expires_in_days: int = 90
    organization_id: Optional[str] = None
    workspace_id: Optional[str] = None


def _row_to_view(row: McpAgentToken) -> AgentTokenView:
    return AgentTokenView(
        id=str(row.id),
        name=row.name,
        token_prefix=row.token_prefix,
        agent_id=row.agent_id,
        role=row.role,
        is_platform_operator=bool(row.is_platform_operator),
        allowed_tools=list(row.allowed_tools or []),
        scopes=list(row.scopes or []),
        rate_limit_rpm=row.rate_limit_rpm,
        max_sse_connections=row.max_sse_connections,
        created_at=row.created_at,
        last_used_at=row.last_used_at,
        expires_at=row.expires_at,
        status=row.status,
        organization_id=str(row.organization_id),
        workspace_id=str(row.workspace_id) if row.workspace_id else None,
        created_by=str(row.created_by) if row.created_by else None,
        created_by_token_id=str(row.created_by_token_id) if row.created_by_token_id else None,
        created_by_user_id=str(row.created_by_user_id) if row.created_by_user_id else None,
        revoked_by=str(row.revoked_by) if row.revoked_by else None,
    )


class MCPTokenService:
    """PostgreSQL-backed MCP token service with SHA-256 hashing and throttled last_used_at."""

    _dev_seeded: bool = False

    async def ensure_dev_seed_tokens(self, db: AsyncSession) -> None:
        """Seeds development tokens ONLY when settings.is_dev_env() is True."""
        if not settings.is_dev_env() or self._dev_seeded:
            return
        self._dev_seeded = True

        try:
            demo_org_uuid = uuid.UUID(DEFAULT_DEMO_ORG_ID)
            org_res = await db.execute(select(Organization.id).where(Organization.id == demo_org_uuid))
            if not org_res.scalar_one_or_none():
                return
        except Exception:
            return

        seed_data = [
            ("Claude Desktop Global Assistant", "claude-desktop-01", "admin", ["*"], ["mcp:tools", "tokens:manage", "permits:verify"], 120, "trulin_mcp_claude_live_9a8b7c6d5e4f"),
            ("SecOps Compliance Sentinel", "secops-sentinel", "secops", ["context_trust_get_trusted_context", "context_trust_evaluate_decision", "context_trust_intercept_tool_call"], ["mcp:tools"], 60, "trulin_mcp_secops_live_21f98a3b04c8"),
            ("Autonomous Billing Reconciler", "billing-reconciler", "finance", ["context_trust_get_trusted_context", "context_trust_evaluate_decision"], ["mcp:tools"], 45, "trulin_mcp_finance_gate_77ea418290bc"),
            ("Zendesk Support Copilot", "support-bot-primary", "support", ["context_trust_get_trusted_context", "context_trust_search_claims"], ["mcp:tools"], 90, "trulin_mcp_support_read_33cd1982b5fa"),
            ("Sandbox Enforcement Gateway", "sandbox-gateway-01", "developer", [], ["permits:verify"], 240, "trulin_mcp_verifier_dev_88aa12cc34ee"),
        ]
        now = datetime.now(timezone.utc)
        for name, agent_id, role, tools, scopes, rpm, raw_tok in seed_data:
            tok_hash = hash_mcp_token(raw_tok)
            stmt = text(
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
                SET scopes = EXCLUDED.scopes
                """
            )
            async with db.begin_nested():
                await db.execute(
                    stmt,
                    {
                        "id": uuid.uuid4(),
                        "name": name,
                        "token_hash": tok_hash,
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

    async def _enrich_views(self, db: AsyncSession, org_uuid: uuid.UUID, rows: List[McpAgentToken]) -> List[AgentTokenView]:
        views = [_row_to_view(r) for r in rows]
        ws_uuids = [r.workspace_id for r in rows if r.workspace_id]
        if not ws_uuids:
            return views
        folder_rows = (
            await db.execute(
                select(Folder.id, Folder.workspace_id, Folder.name).where(
                    Folder.organization_id == org_uuid,
                    Folder.id.in_(set(ws_uuids)),
                )
            )
        ).all()
        folder_map = {str(fid): (ws_slug, fname) for fid, ws_slug, fname in folder_rows}
        gov_cfg = await db.scalar(
            select(Organization.governance_config).where(Organization.id == org_uuid)
        )
        ws_name_map = {}
        if isinstance(gov_cfg, dict) and isinstance(gov_cfg.get("workspaces"), list):
            for entry in gov_cfg["workspaces"]:
                if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                    ws_name_map[entry["id"]] = str(entry.get("name") or entry["id"])
        for v in views:
            if v.workspace_id and v.workspace_id in folder_map:
                ws_slug, fname = folder_map[v.workspace_id]
                v.workspace_slug = ws_slug or None
                v.workspace_name = ws_name_map.get(ws_slug, fname) if ws_slug else fname
        return views

    async def list_tokens(self, db: AsyncSession, organization_id: str) -> List[AgentTokenView]:
        await self.ensure_dev_seed_tokens(db)
        org_uuid = uuid.UUID(str(organization_id))
        res = await db.execute(
            select(McpAgentToken)
            .where(McpAgentToken.organization_id == org_uuid)
            .order_by(McpAgentToken.created_at.desc())
        )
        rows = res.scalars().all()
        return await self._enrich_views(db, org_uuid, list(rows))

    async def create_token(
        self,
        db: AsyncSession,
        req: CreateAgentTokenRequest,
        created_by: Optional[str] = None,
        created_by_token_id: Optional[str] = None,
        created_by_user_id: Optional[str] = None,
        audit_actor_id: Optional[str] = None,
        audit_actor_role: Optional[str] = None,
        audit_auth_source: Optional[str] = None,
        audit_platform_operator: bool = False,
    ) -> AgentTokenCreated:
        raw_secret = f"trulin_mcp_{req.role}_{secrets.token_hex(16)}"
        now = datetime.now(timezone.utc)
        expires_at = (
            now + timedelta(days=req.expires_in_days)
            if req.expires_in_days and req.expires_in_days > 0
            else None
        )
        org_uuid = uuid.UUID(str(req.organization_id or DEFAULT_DEMO_ORG_ID))
        ws_uuid = uuid.UUID(str(req.workspace_id)) if req.workspace_id else None

        def _parse_uuid(val: Optional[str]) -> Optional[uuid.UUID]:
            if not val:
                return None
            try:
                return uuid.UUID(str(val))
            except Exception:
                return None

        creator_uuid = _parse_uuid(created_by)
        creator_tok_uuid = _parse_uuid(created_by_token_id)
        creator_usr_uuid = _parse_uuid(created_by_user_id)

        row = McpAgentToken(
            id=uuid.uuid4(),
            name=req.name,
            token_hash=hash_mcp_token(raw_secret),
            token_prefix=build_token_prefix(raw_secret),
            agent_id=req.agent_id,
            role=req.role,
            is_platform_operator=False,
            allowed_tools=list(req.allowed_tools),
            scopes=list(req.scopes) if req.scopes else ["mcp:tools"],
            rate_limit_rpm=req.rate_limit_rpm,
            max_sse_connections=req.max_sse_connections,
            organization_id=org_uuid,
            workspace_id=ws_uuid,
            status="active",
            expires_at=expires_at,
            created_by=creator_uuid,
            created_by_token_id=creator_tok_uuid,
            created_by_user_id=creator_usr_uuid,
            created_at=now,
        )
        db.add(row)
        # Atomic audit row in the exact same transaction as token creation
        if audit_actor_id:
            db.add(
                UserActivityLog(
                    organization_id=org_uuid,
                    user_id=creator_usr_uuid,
                    user_name=str(audit_actor_id)[:255],
                    user_role=str(audit_actor_role or "admin")[:50],
                    action_type="mcp_token:created",
                    target_type="mcp_token",
                    target_id=str(row.id),
                    target_title=f"MCP Token Created: {row.name}"[:500],
                    domain="MCP",
                    details={
                        "token_id": str(row.id),
                        "role": row.role,
                        "scopes": list(row.scopes or []),
                        "allowed_tools": list(row.allowed_tools or []),
                        "workspace_id": str(ws_uuid) if ws_uuid else None,
                        "rate_limit_rpm": row.rate_limit_rpm,
                        "expires_at": expires_at.isoformat() if expires_at else None,
                        "auth_source": audit_auth_source,
                        "platform_operator": bool(audit_platform_operator),
                        "created_by_token_id": str(creator_tok_uuid) if creator_tok_uuid else None,
                        "created_by_user_id": str(creator_usr_uuid) if creator_usr_uuid else None,
                    },
                )
            )
        await db.commit()
        await db.refresh(row)
        enriched = await self._enrich_views(db, org_uuid, [row])
        return AgentTokenCreated(**enriched[0].model_dump(), token=raw_secret)

    async def get_token_by_id(
        self,
        db: AsyncSession,
        token_id: str,
        organization_id: str,
    ) -> Optional[AgentTokenView]:
        try:
            tok_uuid = uuid.UUID(str(token_id))
            org_uuid = uuid.UUID(str(organization_id))
        except Exception:
            return None
        res = await db.execute(
            select(McpAgentToken).where(
                McpAgentToken.id == tok_uuid,
                McpAgentToken.organization_id == org_uuid,
            )
        )
        row = res.scalar_one_or_none()
        return _row_to_view(row) if row else None

    async def revoke_token(
        self,
        db: AsyncSession,
        token_id: str,
        organization_id: str,
        revoked_by: Optional[str] = None,
    ) -> int:
        """
        Revokes the specified token AND cascades revocation to all descendant tokens
        minted by it (within the same organization). Returns number of revoked rows (0 if root not found).
        """
        try:
            tok_uuid = uuid.UUID(str(token_id))
            org_uuid = uuid.UUID(str(organization_id))
        except Exception:
            return 0

        revoker_uuid = None
        if revoked_by:
            try:
                revoker_uuid = uuid.UUID(str(revoked_by))
            except Exception:
                revoker_uuid = None

        now = datetime.now(timezone.utc)
        cascade_sql = text(
            """
            WITH RECURSIVE descendants AS (
                SELECT id FROM mcp_agent_tokens
                WHERE id = :root_id AND organization_id = :org_id
                UNION
                SELECT t.id FROM mcp_agent_tokens t
                INNER JOIN descendants d ON t.created_by_token_id = d.id
                WHERE t.organization_id = :org_id
            )
            UPDATE mcp_agent_tokens
            SET status = 'revoked', revoked_by = :revoked_by, revoked_at = :revoked_at
            WHERE id IN (SELECT id FROM descendants)
            RETURNING id
            """
        )
        res = await db.execute(
            cascade_sql,
            {
                "root_id": tok_uuid,
                "org_id": org_uuid,
                "revoked_by": revoker_uuid,
                "revoked_at": now,
            },
        )
        revoked_ids = res.scalars().all()
        if revoked_ids:
            await db.execute(
                update(McpIssuedPermit)
                .where(
                    McpIssuedPermit.organization_id == org_uuid,
                    McpIssuedPermit.requesting_token_id.in_(revoked_ids),
                    McpIssuedPermit.status == "ISSUED",
                )
                .values(
                    status="REVOKED",
                    revoked_at=now,
                    revoked_by_user_id=revoker_uuid,
                    revocation_reason="Requesting agent token revoked",
                )
            )
        await db.commit()
        return len(revoked_ids)

    async def resolve_token(self, db: AsyncSession, raw_token: str) -> Optional[AgentTokenView]:
        if not raw_token:
            return None
        await self.ensure_dev_seed_tokens(db)
        tok_hash = hash_mcp_token(raw_token)
        res = await db.execute(
            select(McpAgentToken).where(McpAgentToken.token_hash == tok_hash)
        )
        row = res.scalar_one_or_none()
        if not row:
            return None

        now = datetime.now(timezone.utc)
        if row.status != "active":
            return None
        if not row.organization_id and not row.is_platform_operator:
            return None
        if row.expires_at and row.expires_at <= now:
            return None

        # Reject tokens belonging to suspended/deleted organizations
        if row.organization_id:
            org_res = await db.execute(
                select(Organization.status).where(Organization.id == row.organization_id)
            )
            org_status = org_res.scalar_one_or_none()
            org_status_val = org_status.value if hasattr(org_status, "value") else str(org_status or "")
            if org_status_val.lower() != OrganizationStatus.ACTIVE.value:
                return None

        # Reject tokens whose creator user has been deactivated/suspended
        if row.created_by_user_id:
            usr_res = await db.execute(
                select(User.status).where(User.id == row.created_by_user_id)
            )
            usr_status = usr_res.scalar_one_or_none()
            usr_status_val = usr_status.value if hasattr(usr_status, "value") else str(usr_status or "")
            if usr_status_val.lower() != RecordStatus.ACTIVE.value:
                return None

        # Throttle last_used_at writes to at most once per 60 seconds per token
        should_update_last_used = (
            row.last_used_at is None
            or (now - row.last_used_at).total_seconds() >= LAST_USED_THROTTLE_SECONDS
        )
        if should_update_last_used:
            try:
                await db.execute(
                    update(McpAgentToken)
                    .where(McpAgentToken.id == row.id)
                    .values(last_used_at=now)
                )
                await db.commit()
                row.last_used_at = now
            except Exception:
                await db.rollback()

        return _row_to_view(row)

    @staticmethod
    def is_tool_allowed(token_obj: AgentTokenView, requested_tool: str) -> bool:
        return is_tool_allowed_for_list(token_obj.allowed_tools, requested_tool)


mcp_token_service = MCPTokenService()
