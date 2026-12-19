"""Allow the existing auditor role on PostgreSQL."""

from alembic import op

revision = "e29b7d4a1c8f"
down_revision = "d18a6c3f907b"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TYPE user_role ADD VALUE IF NOT EXISTS 'auditor'")


def downgrade():
    # PostgreSQL cannot remove a single enum label without rebuilding the type.
    # Preserve existing role assignments instead of remapping users.
    pass
