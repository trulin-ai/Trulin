"""Durable PostgreSQL models for connector sync runs, events, and external asset lifecycle."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

ACTIVE_CONNECTOR_RUN_STATUSES = ("QUEUED", "RUNNING")
TERMINAL_CONNECTOR_RUN_STATUSES = ("SUCCEEDED", "PARTIAL", "FAILED", "CANCELLED")
ALL_CONNECTOR_RUN_STATUSES = ACTIVE_CONNECTOR_RUN_STATUSES + TERMINAL_CONNECTOR_RUN_STATUSES


class ConnectorSyncRun(Base):
    __tablename__ = "connector_sync_runs"

    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "source_id",
            "id",
            name="uq_connector_sync_runs_org_source_id",
        ),
        ForeignKeyConstraint(
            ["organization_id", "source_id"],
            ["data_sources.organization_id", "data_sources.id"],
            ondelete="RESTRICT",
            name="fk_connector_sync_runs_org_source",
        ),
        CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')",
            name="chk_connector_sync_run_status",
        ),
        CheckConstraint(
            "trigger_type IN ('manual', 'scheduled', 'retry')",
            name="chk_connector_sync_run_trigger",
        ),
        Index("idx_connector_sync_runs_org_created", "organization_id", "created_at"),
        Index("idx_connector_sync_runs_source_created", "source_id", "created_at"),
        Index("idx_connector_sync_runs_status_lease", "status", "lease_expires_at"),
        Index(
            "uq_connector_sync_active_source",
            "source_id",
            unique=True,
            postgresql_where=text("status IN ('QUEUED', 'RUNNING')"),
        ),
        Index(
            "uq_connector_sync_source_idempotency",
            "organization_id",
            "source_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE", name="fk_connector_sync_runs_org"),
        nullable=False,
    )
    workspace_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    initiated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL", name="fk_connector_sync_runs_user"),
        nullable=True,
    )
    delegated_actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL", name="fk_connector_sync_runs_delegated_actor"),
        nullable=True,
    )
    retry_of_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("connector_sync_runs.id", ondelete="SET NULL", name="fk_connector_sync_runs_retry_of"),
        nullable=True,
    )
    trigger_type: Mapped[str] = mapped_column(String(32), nullable=False, server_default=text("'manual'"))
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default=text("'QUEUED'"))
    stage: Mapped[str] = mapped_column(String(64), nullable=False, server_default=text("'QUEUED'"))
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    fencing_token: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default=text("0"))
    config_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=3, server_default=text("3"))
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    request_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    inventory_complete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    scope_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    extraction_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    use_mock_llm: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))

    documents_discovered: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    documents_synced: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    documents_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    documents_updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    documents_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    documents_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    claims_extracted: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    conflicts_detected: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    execution_time_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))

    checkpoint_before: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    checkpoint_after: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class ConnectorSyncEvent(Base):
    __tablename__ = "connector_sync_events"

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "source_id", "run_id"],
            ["connector_sync_runs.organization_id", "connector_sync_runs.source_id", "connector_sync_runs.id"],
            ondelete="CASCADE",
            name="fk_connector_sync_events_org_source_run",
        ),
        CheckConstraint("level IN ('INFO', 'WARNING', 'ERROR')", name="chk_connector_sync_event_level"),
        Index("idx_connector_sync_events_run_created", "run_id", "created_at"),
        Index("idx_connector_sync_events_source_created", "source_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE", name="fk_connector_sync_events_org"),
        nullable=False,
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    level: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'INFO'"))
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class ConnectorAsset(Base):
    __tablename__ = "connector_assets"

    __table_args__ = (
        UniqueConstraint("source_id", "external_asset_id", name="uq_connector_assets_source_external"),
        ForeignKeyConstraint(
            ["organization_id", "source_id"],
            ["data_sources.organization_id", "data_sources.id"],
            ondelete="CASCADE",
            name="fk_connector_assets_org_source",
        ),
        CheckConstraint(
            "status IN ('active', 'deleted', 'revoked', 'quarantined')",
            name="chk_connector_asset_status",
        ),
        Index("idx_connector_assets_org_source", "organization_id", "source_id"),
        Index("idx_connector_assets_document", "document_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE", name="fk_connector_assets_org"),
        nullable=False,
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    external_asset_id: Mapped[str] = mapped_column(String(512), nullable=False)
    branch_or_partition: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_revision: Mapped[str | None] = mapped_column(String(255), nullable=True)
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="SET NULL", name="fk_connector_assets_document"),
        nullable=True,
    )
    asset_type: Mapped[str] = mapped_column(String(64), nullable=False, server_default=text("'document'"))
    source_version: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default=text("'active'"))
    last_seen_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("connector_sync_runs.id", ondelete="SET NULL", name="fk_connector_assets_run"),
        nullable=True,
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    asset_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
