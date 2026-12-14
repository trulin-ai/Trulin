"""add_missing_columns_from_init_db

Revision ID: g8b2c6d5e437
Revises: f7a1b5c4d326
Create Date: 2026-12-14 12:12:00.000000

"""
from typing import Sequence, Union

from alembic import op


revision: str = 'g8b2c6d5e437'
down_revision: Union[str, Sequence[str], None] = 'f7a1b5c4d326'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UPGRADE_STATEMENTS = (
    "ALTER TABLE organizations ADD COLUMN IF NOT EXISTS domain_whitelist JSONB DEFAULT '[]'::jsonb;",
    "ALTER TABLE organizations ADD COLUMN IF NOT EXISTS allowed_auth_methods JSONB DEFAULT '[]'::jsonb;",
    "ALTER TABLE organizations ADD COLUMN IF NOT EXISTS governance_config JSONB DEFAULT '{}'::jsonb;",
    "ALTER TABLE organizations ADD COLUMN IF NOT EXISTS setup_completed BOOLEAN DEFAULT FALSE;",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar_url TEXT;",
    "ALTER TABLE users ALTER COLUMN avatar_url TYPE TEXT;",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS title VARCHAR(100);",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS department VARCHAR(100);",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS phone VARCHAR(50);",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS bio TEXT;",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS timezone VARCHAR(100);",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS user_preferences JSONB DEFAULT '{}'::jsonb;",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS active_session_id VARCHAR(255);",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_active_device VARCHAR(255);",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS hashed_password VARCHAR(255);",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_verified BOOLEAN DEFAULT TRUE;",
    "ALTER TABLE data_sources ADD COLUMN IF NOT EXISTS domain VARCHAR(100) DEFAULT 'General';",
    "ALTER TABLE data_sources ADD COLUMN IF NOT EXISTS owner_id UUID REFERENCES users(id) ON DELETE SET NULL;",
    "ALTER TABLE data_sources ADD COLUMN IF NOT EXISTS connection_config JSONB DEFAULT '{}'::jsonb;",
    "ALTER TABLE data_sources ADD COLUMN IF NOT EXISTS source_family VARCHAR(50) NOT NULL DEFAULT 'document';",
    "ALTER TABLE data_sources ADD COLUMN IF NOT EXISTS source_intent VARCHAR(50) NOT NULL DEFAULT 'governance_policy';",
    "ALTER TABLE data_sources ADD COLUMN IF NOT EXISTS scope_config JSONB DEFAULT '{}'::jsonb;",
    "ALTER TABLE data_sources ADD COLUMN IF NOT EXISTS capabilities JSONB DEFAULT '{}'::jsonb;",
    "ALTER TABLE documents ADD COLUMN IF NOT EXISTS domain VARCHAR(100) DEFAULT 'General';",
    "ALTER TABLE documents ADD COLUMN IF NOT EXISTS owner_id UUID REFERENCES users(id) ON DELETE SET NULL;",
    "ALTER TABLE documents ADD COLUMN IF NOT EXISTS folder_id UUID REFERENCES folders(id) ON DELETE SET NULL;",
    "CREATE INDEX IF NOT EXISTS idx_documents_org_folder ON documents(organization_id, folder_id);",
    "ALTER TABLE claims ADD COLUMN IF NOT EXISTS embedding JSONB;",
    "ALTER TABLE claims ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(120);",
    "ALTER TABLE claims ADD COLUMN IF NOT EXISTS embedding_dim INTEGER;",
    "ALTER TABLE claim_conflicts ADD COLUMN IF NOT EXISTS conflicting_fields JSONB DEFAULT '[]'::jsonb;",
    "ALTER TABLE claim_conflicts ADD COLUMN IF NOT EXISTS supporting_evidence JSONB DEFAULT '{}'::jsonb;",
    "ALTER TABLE claim_conflicts ADD COLUMN IF NOT EXISTS source_authority JSONB DEFAULT '{}'::jsonb;",
    "ALTER TABLE claim_conflicts ADD COLUMN IF NOT EXISTS applicable_scope JSONB DEFAULT '{}'::jsonb;",
    "ALTER TABLE claim_conflicts ADD COLUMN IF NOT EXISTS effective_dates JSONB DEFAULT '{}'::jsonb;",
    "ALTER TABLE claim_conflicts ADD COLUMN IF NOT EXISTS reviewer_decision VARCHAR(50);",
    "ALTER TABLE claim_conflicts ADD COLUMN IF NOT EXISTS resolution_rationale TEXT;",
    "CREATE INDEX IF NOT EXISTS idx_conflicts_claim_a ON claim_conflicts(claim_a_id);",
    "CREATE INDEX IF NOT EXISTS idx_conflicts_claim_b ON claim_conflicts(claim_b_id);",
    "CREATE INDEX IF NOT EXISTS idx_conflicts_status ON claim_conflicts(resolution_status);",
)


def upgrade() -> None:
    for stmt in UPGRADE_STATEMENTS:
        op.execute(stmt)


def downgrade() -> None:
    # Additive schema parity migration; columns are preserved on downgrade.
    pass
