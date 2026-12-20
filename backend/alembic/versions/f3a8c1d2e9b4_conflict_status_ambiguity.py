"""Allow existing ConflictStatus ambiguity labels on PostgreSQL."""

from alembic import op

revision = "f3a8c1d2e9b4"
down_revision = "e29b7d4a1c8f"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TYPE conflict_status ADD VALUE IF NOT EXISTS 'UNRESOLVED_AMBIGUITY'")
    op.execute("ALTER TYPE conflict_status ADD VALUE IF NOT EXISTS 'unresolved_ambiguity'")


def downgrade():
    # PostgreSQL cannot remove single enum labels without rebuilding the type.
    # Preserve existing conflict rows rather than remapping statuses.
    pass
