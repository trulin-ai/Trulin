import uuid
from datetime import datetime
from typing import List, Optional

from sqlalchemy import Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class McpAgentToken(Base):
    """Scoped, hashed MCP agent credential persisted in PostgreSQL."""

    __tablename__ = "mcp_agent_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_mcp_agent_tokens_hash"),
        Index("idx_mcp_agent_tokens_org", "organization_id"),
        Index("idx_mcp_agent_tokens_created_by_tok", "created_by_token_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    token_prefix: Mapped[str] = mapped_column(String(40), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(50), nullable=False, default="developer")
    is_platform_operator: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    allowed_tools: Mapped[List[str]] = mapped_column(JSONB, nullable=False, default=list)
    scopes: Mapped[List[str]] = mapped_column(JSONB, nullable=False, default=list)
    rate_limit_rpm: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    max_sse_connections: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    workspace_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("folders.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_by_token_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    revoked_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class McpConsumedPermit(Base):
    """Single-use permit jti ledger for atomic replay protection across workers."""

    __tablename__ = "mcp_consumed_permits"
    __table_args__ = (
        Index("idx_mcp_consumed_permits_exp", "expires_at"),
        Index("idx_mcp_consumed_permits_org", "organization_id"),
    )

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(255), nullable=False)
    consumed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class McpRateLimitWindow(Base):
    """Fixed-window per-token request counter for rate limiting."""

    __tablename__ = "mcp_rate_limit_windows"

    token_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __table_args__ = (
        Index("idx_mcp_rate_limit_window_start", "window_start"),
    )


class McpTelemetryEventRow(Base):
    """Durable, org-scoped MCP invocation telemetry persisted in PostgreSQL."""

    __tablename__ = "mcp_telemetry_events"
    __table_args__ = (
        Index("idx_mcp_telemetry_created_at", "created_at"),
        Index("idx_mcp_telemetry_org", "organization_id"),
        Index("idx_mcp_telemetry_tool", "tool_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    tool_name: Mapped[str] = mapped_column(String(255), nullable=False)
    client_type: Mapped[str] = mapped_column(String(120), nullable=False, default="REST Client")
    actor_id: Mapped[str] = mapped_column(String(255), nullable=False, default="mcp-agent")
    actor_role: Mapped[str] = mapped_column(String(64), nullable=False, default="support")
    simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    args_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    verdict: Mapped[str] = mapped_column(String(64), nullable=False, default="ALLOW")
    trust_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.90)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    response_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class McpExecutionRecord(Base):
    """Durable pre-dispatch intent and outcome ledger for governed MCP tool execution."""

    __tablename__ = "mcp_execution_records"
    __table_args__ = (
        Index("idx_mcp_exec_org_created", "organization_id", "created_at"),
        Index("idx_mcp_exec_status", "status"),
        Index(
            "uq_mcp_exec_org_idempotency",
            "organization_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        Index(
            "uq_mcp_exec_permit_jti",
            "permit_jti",
            unique=True,
            postgresql_where=text("permit_jti IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    workspace_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    token_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    actor_id: Mapped[str] = mapped_column(String(255), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(255), nullable=False)
    risk_tier: Mapped[str] = mapped_column(String(32), nullable=False, default="LOW")
    permit_jti: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    args_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="PREPARED")
    simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    verdict: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    dispatched_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class McpIssuedPermit(Base):
    """Authoritative durable registry of issued execution permits, revocation, and approval linkage."""

    __tablename__ = "mcp_issued_permits"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ISSUED', 'CONSUMED', 'REVOKED', 'EXPIRED')",
            name="chk_mcp_issued_permit_status",
        ),
        CheckConstraint(
            "scope_mode IN ('workspace', 'org_wide') AND "
            "((scope_mode = 'workspace' AND workspace_id IS NOT NULL) OR "
            "(scope_mode = 'org_wide' AND workspace_id IS NULL))",
            name="chk_mcp_issued_permit_scope_mode",
        ),
        CheckConstraint(
            "expires_at > issued_at",
            name="chk_mcp_issued_permit_expiry",
        ),
        Index("idx_mcp_issued_permits_org_status", "organization_id", "status"),
        Index("idx_mcp_issued_permits_approval", "approval_id"),
        Index("idx_mcp_issued_permits_token", "requesting_token_id"),
        Index("idx_mcp_issued_permits_exp", "expires_at"),
    )

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    kid: Mapped[str] = mapped_column(String(64), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", name="fk_mcp_issued_permits_org", ondelete="CASCADE"), nullable=False
    )
    workspace_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    scope_mode: Mapped[str] = mapped_column(String(32), nullable=False)  # "workspace" | "org_wide"
    agent_id: Mapped[str] = mapped_column(String(255), nullable=False)
    requesting_token_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("mcp_agent_tokens.id", name="fk_mcp_issued_permits_token", ondelete="SET NULL"), nullable=True
    )
    tool_name: Mapped[str] = mapped_column(String(255), nullable=False)
    target_resource: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    args_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_digest: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    evidence_digest: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    decision_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    approval_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("hitl_escalations.id", name="fk_mcp_issued_permits_approval", ondelete="RESTRICT"), nullable=True
    )
    simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ISSUED", server_default=text("'ISSUED'"))
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("NOW()"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    revocation_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
