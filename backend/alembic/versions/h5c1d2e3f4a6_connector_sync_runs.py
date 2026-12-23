"""Add durable connector sync runs, operational events, and external asset tracking."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "h5c1d2e3f4a6"
down_revision = "g4b9d2e3f0c5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "connector_sync_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE", name="fk_connector_sync_runs_org"), nullable=False),
        sa.Column("workspace_id", sa.String(length=255), nullable=True),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("data_sources.id", ondelete="CASCADE", name="fk_connector_sync_runs_source"), nullable=False),
        sa.Column("initiated_by_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL", name="fk_connector_sync_runs_user"), nullable=True),
        sa.Column("retry_of_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("connector_sync_runs.id", ondelete="SET NULL", name="fk_connector_sync_runs_retry_of"), nullable=True),
        sa.Column("trigger_type", sa.String(length=32), nullable=False, server_default=sa.text("'manual'")),
        sa.Column("status", sa.String(length=32), nullable=False, server_default=sa.text("'QUEUED'")),
        sa.Column("stage", sa.String(length=64), nullable=False, server_default=sa.text("'QUEUED'")),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_retries", sa.Integer(), nullable=False, server_default=sa.text("3")),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("extraction_provider", sa.String(length=64), nullable=True),
        sa.Column("use_mock_llm", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("documents_discovered", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("documents_synced", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("documents_created", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("documents_updated", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("documents_skipped", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("documents_deleted", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("claims_extracted", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("conflicts_detected", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("execution_time_ms", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("checkpoint_before", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("checkpoint_after", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')",
            name="chk_connector_sync_run_status",
        ),
        sa.CheckConstraint(
            "trigger_type IN ('manual', 'scheduled', 'retry')",
            name="chk_connector_sync_run_trigger",
        ),
    )
    op.create_index("idx_connector_sync_runs_org_created", "connector_sync_runs", ["organization_id", "created_at"])
    op.create_index("idx_connector_sync_runs_source_created", "connector_sync_runs", ["source_id", "created_at"])
    op.create_index("idx_connector_sync_runs_status_lease", "connector_sync_runs", ["status", "lease_expires_at"])
    op.create_index(
        "uq_connector_sync_active_source",
        "connector_sync_runs",
        ["source_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('QUEUED', 'RUNNING')"),
    )
    op.create_index(
        "uq_connector_sync_org_idempotency",
        "connector_sync_runs",
        ["organization_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )

    op.create_table(
        "connector_sync_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("connector_sync_runs.id", ondelete="CASCADE", name="fk_connector_sync_events_run"), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE", name="fk_connector_sync_events_org"), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("data_sources.id", ondelete="CASCADE", name="fk_connector_sync_events_source"), nullable=False),
        sa.Column("level", sa.String(length=16), nullable=False, server_default=sa.text("'INFO'")),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("level IN ('INFO', 'WARNING', 'ERROR')", name="chk_connector_sync_event_level"),
    )
    op.create_index("idx_connector_sync_events_run_created", "connector_sync_events", ["run_id", "created_at"])
    op.create_index("idx_connector_sync_events_source_created", "connector_sync_events", ["source_id", "created_at"])

    op.create_table(
        "connector_assets",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE", name="fk_connector_assets_org"), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("data_sources.id", ondelete="CASCADE", name="fk_connector_assets_source"), nullable=False),
        sa.Column("external_asset_id", sa.String(length=512), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("documents.id", ondelete="SET NULL", name="fk_connector_assets_document"), nullable=True),
        sa.Column("asset_type", sa.String(length=64), nullable=False, server_default=sa.text("'document'")),
        sa.Column("source_version", sa.String(length=255), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default=sa.text("'active'")),
        sa.Column("last_seen_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("connector_sync_runs.id", ondelete="SET NULL", name="fk_connector_assets_run"), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("asset_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("source_id", "external_asset_id", name="uq_connector_assets_source_external"),
        sa.CheckConstraint(
            "status IN ('active', 'deleted', 'revoked', 'quarantined')",
            name="chk_connector_asset_status",
        ),
    )
    op.create_index("idx_connector_assets_org_source", "connector_assets", ["organization_id", "source_id"])
    op.create_index("idx_connector_assets_document", "connector_assets", ["document_id"])


def downgrade() -> None:
    op.drop_index("idx_connector_assets_document", table_name="connector_assets")
    op.drop_index("idx_connector_assets_org_source", table_name="connector_assets")
    op.drop_table("connector_assets")

    op.drop_index("idx_connector_sync_events_source_created", table_name="connector_sync_events")
    op.drop_index("idx_connector_sync_events_run_created", table_name="connector_sync_events")
    op.drop_table("connector_sync_events")

    op.drop_index("uq_connector_sync_org_idempotency", table_name="connector_sync_runs")
    op.drop_index("uq_connector_sync_active_source", table_name="connector_sync_runs")
    op.drop_index("idx_connector_sync_runs_status_lease", table_name="connector_sync_runs")
    op.drop_index("idx_connector_sync_runs_source_created", table_name="connector_sync_runs")
    op.drop_index("idx_connector_sync_runs_org_created", table_name="connector_sync_runs")
    op.drop_table("connector_sync_runs")
