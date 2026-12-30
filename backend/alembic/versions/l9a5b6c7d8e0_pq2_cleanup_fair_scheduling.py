"""PQ2 fair scheduling columns for durable document storage cleanup recovery.

Revision ID: l9a5b6c7d8e0
Revises: k8f4a5b6c7d9
Create Date: 2026-12-29

Downgrade note: dropping next_attempt_at discards backoff scheduling state while preserving
all pending cleanup intent rows in document_storage_cleanups.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "l9a5b6c7d8e0"
down_revision = "k8f4a5b6c7d9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "document_storage_cleanups",
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "idx_doc_storage_cleanups_status_next_attempt",
        "document_storage_cleanups",
        ["status", "next_attempt_at", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "idx_doc_storage_cleanups_status_next_attempt",
        table_name="document_storage_cleanups",
    )
    op.drop_column("document_storage_cleanups", "next_attempt_at")
