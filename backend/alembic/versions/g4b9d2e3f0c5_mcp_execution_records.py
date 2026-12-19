"""Add durable MCP execution intent and outcome ledger."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "g4b9d2e3f0c5"
down_revision = "f3a8c1d2e9b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mcp_execution_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("token_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_id", sa.String(length=255), nullable=False),
        sa.Column("actor_role", sa.String(length=64), nullable=False),
        sa.Column("tool_name", sa.String(length=255), nullable=False),
        sa.Column("risk_tier", sa.String(length=32), nullable=False, server_default="LOW"),
        sa.Column("permit_jti", sa.String(length=64), nullable=True),
        sa.Column("args_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False, server_default="PREPARED"),
        sa.Column("simulated", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("verdict", sa.String(length=64), nullable=True),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("idx_mcp_exec_org_created", "mcp_execution_records", ["organization_id", "created_at"])
    op.create_index("idx_mcp_exec_status", "mcp_execution_records", ["status"])
    op.create_index(
        "uq_mcp_exec_org_idempotency",
        "mcp_execution_records",
        ["organization_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.create_index(
        "uq_mcp_exec_permit_jti",
        "mcp_execution_records",
        ["permit_jti"],
        unique=True,
        postgresql_where=sa.text("permit_jti IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_mcp_exec_permit_jti", table_name="mcp_execution_records")
    op.drop_index("uq_mcp_exec_org_idempotency", table_name="mcp_execution_records")
    op.drop_index("idx_mcp_exec_status", table_name="mcp_execution_records")
    op.drop_index("idx_mcp_exec_org_created", table_name="mcp_execution_records")
    op.drop_table("mcp_execution_records")
