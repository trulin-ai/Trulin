"""PQ2 durable cleanup intent table surviving hard document deletion.

Revision ID: k8f4a5b6c7d9
Revises: j7e3f4a5b6c8
Create Date: 2026-12-29
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "k8f4a5b6c7d9"
down_revision = "j7e3f4a5b6c8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "document_storage_cleanups",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("storage_scopes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column(
            "attempt_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("document_id", name="uq_doc_storage_cleanups_document_id"),
    )
    op.create_index(
        "idx_doc_storage_cleanups_status_created",
        "document_storage_cleanups",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "idx_doc_storage_cleanups_org",
        "document_storage_cleanups",
        ["organization_id"],
        unique=False,
    )


def downgrade() -> None:
    bind = op.get_bind()
    pending_count = bind.execute(
        sa.text("SELECT count(*) FROM document_storage_cleanups WHERE status = 'pending'")
    ).scalar_one()
    if pending_count > 0:
        raise RuntimeError(
            f"Refusing downgrade of k8f4a5b6c7d9: {pending_count} pending document_storage_cleanups "
            "obligation(s) exist. Drain or recover pending cleanups before downgrading."
        )
    op.drop_index("idx_doc_storage_cleanups_org", table_name="document_storage_cleanups")
    op.drop_index("idx_doc_storage_cleanups_status_created", table_name="document_storage_cleanups")
    op.drop_table("document_storage_cleanups")
