"""Bind new sources to workspaces and reconcile nullable legacy data."""
from alembic import op
import sqlalchemy as sa

revision = "d18a6c3f907b"
down_revision = "c9d4e8f1a2b3"
branch_labels = depends_on = None

_FIELDS = (
    ("organizations", "setup_completed", "FALSE"),
    ("users", "is_verified", "FALSE"),
    ("documents", "domain", "'General'"),
    ("data_sources", "domain", "'General'"),
)


def upgrade():
    # Keep unassigned sources quarantined until an owner reviews the binding.
    op.add_column("data_sources", sa.Column("workspace_id", sa.String(255), nullable=True))
    for label in ("invited", "suspended", "deactivated"):
        op.execute(f"ALTER TYPE record_status ADD VALUE IF NOT EXISTS '{label}'")
    for table, column, default in _FIELDS:
        op.execute(f"UPDATE {table} SET {column} = {default} WHERE {column} IS NULL")
        op.alter_column(table, column, nullable=False)


def downgrade():
    # A downgrade would discard ownership and expose unassigned sources to older code.
    raise RuntimeError("Restore the pre-upgrade backup to reverse workspace ownership.")
