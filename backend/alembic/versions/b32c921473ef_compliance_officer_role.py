"""Allow the existing compliance officer role on PostgreSQL."""

from alembic import op

revision = "b32c921473ef"
down_revision = "a4c71f0b32de"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TYPE user_role ADD VALUE IF NOT EXISTS 'compliance_officer'")


def downgrade():
    # PostgreSQL cannot drop one enum label without rebuilding the type.
    # Preserve existing assignments rather than remapping users to another role.
    pass
