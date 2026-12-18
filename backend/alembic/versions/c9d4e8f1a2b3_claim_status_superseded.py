"""Allow the existing superseded claim status on PostgreSQL."""

from alembic import op

revision = "c9d4e8f1a2b3"
down_revision = "b32c921473ef"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TYPE claim_status ADD VALUE IF NOT EXISTS 'superseded'")


def downgrade():
    # PostgreSQL cannot drop one enum label without rebuilding the type.
    # Preserve existing assignments rather than remapping claims to another status.
    pass
