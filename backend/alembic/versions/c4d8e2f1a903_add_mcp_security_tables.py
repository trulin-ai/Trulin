"""add_mcp_security_tables

Revision ID: c4d8e2f1a903
Revises: 7ecf91711f29
Create Date: 2026-12-12 23:25:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'c4d8e2f1a903'
down_revision: Union[str, Sequence[str], None] = '7ecf91711f29'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'mcp_agent_tokens',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('token_prefix', sa.String(length=40), nullable=False),
        sa.Column('agent_id', sa.String(length=255), nullable=False),
        sa.Column('role', sa.String(length=50), server_default=sa.text("'developer'"), nullable=False),
        sa.Column('is_platform_operator', sa.Boolean(), server_default=sa.text('FALSE'), nullable=False),
        sa.Column('allowed_tools', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('scopes', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('rate_limit_rpm', sa.Integer(), server_default=sa.text('60'), nullable=False),
        sa.Column('max_sse_connections', sa.Integer(), server_default=sa.text('3'), nullable=False),
        sa.Column('organization_id', sa.UUID(), nullable=False),
        sa.Column('workspace_id', sa.UUID(), nullable=True),
        sa.Column('status', sa.String(length=32), server_default=sa.text("'active'"), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by', sa.UUID(), nullable=True),
        sa.Column('revoked_by', sa.UUID(), nullable=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('NOW()'), nullable=False),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name='fk_mcp_agent_tokens_org', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['workspace_id'], ['folders.id'], name='fk_mcp_agent_tokens_ws', ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('token_hash', name='uq_mcp_agent_tokens_hash'),
    )
    op.create_index('idx_mcp_agent_tokens_org', 'mcp_agent_tokens', ['organization_id'])

    op.create_table(
        'mcp_consumed_permits',
        sa.Column('jti', sa.String(length=64), nullable=False),
        sa.Column('organization_id', sa.UUID(), nullable=False),
        sa.Column('tool_name', sa.String(length=255), nullable=False),
        sa.Column('consumed_at', sa.DateTime(timezone=True), server_default=sa.text('NOW()'), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('jti'),
    )
    op.create_index('idx_mcp_consumed_permits_org', 'mcp_consumed_permits', ['organization_id'])
    op.create_index('idx_mcp_consumed_permits_exp', 'mcp_consumed_permits', ['expires_at'])

    op.create_table(
        'mcp_rate_limit_windows',
        sa.Column('token_id', sa.String(length=128), nullable=False),
        sa.Column('window_start', sa.DateTime(timezone=True), nullable=False),
        sa.Column('count', sa.Integer(), server_default=sa.text('1'), nullable=False),
        sa.PrimaryKeyConstraint('token_id', 'window_start'),
    )
    op.create_index('idx_mcp_rate_limit_window_start', 'mcp_rate_limit_windows', ['window_start'])


def downgrade() -> None:
    op.drop_index('idx_mcp_rate_limit_window_start', table_name='mcp_rate_limit_windows')
    op.drop_table('mcp_rate_limit_windows')
    op.drop_index('idx_mcp_consumed_permits_exp', table_name='mcp_consumed_permits')
    op.drop_index('idx_mcp_consumed_permits_org', table_name='mcp_consumed_permits')
    op.drop_table('mcp_consumed_permits')
    op.drop_index('idx_mcp_agent_tokens_org', table_name='mcp_agent_tokens')
    op.drop_table('mcp_agent_tokens')

