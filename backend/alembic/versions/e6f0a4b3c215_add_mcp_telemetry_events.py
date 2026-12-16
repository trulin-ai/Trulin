"""add_mcp_telemetry_events

Revision ID: e6f0a4b3c215
Revises: d5e9f3a2b104
Create Date: 2026-12-13 23:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e6f0a4b3c215'
down_revision: Union[str, Sequence[str], None] = 'd5e9f3a2b104'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'mcp_telemetry_events',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('organization_id', sa.UUID(), nullable=True),
        sa.Column('tool_name', sa.String(length=255), nullable=False),
        sa.Column('client_type', sa.String(length=120), server_default=sa.text("'REST Client'"), nullable=False),
        sa.Column('actor_id', sa.String(length=255), server_default=sa.text("'mcp-agent'"), nullable=False),
        sa.Column('actor_role', sa.String(length=64), server_default=sa.text("'support'"), nullable=False),
        sa.Column('simulated', sa.Boolean(), server_default=sa.text('FALSE'), nullable=False),
        sa.Column('args_hash', sa.String(length=64), nullable=True),
        sa.Column('verdict', sa.String(length=64), server_default=sa.text("'ALLOW'"), nullable=False),
        sa.Column('trust_score', sa.Float(), server_default=sa.text('0.9'), nullable=False),
        sa.Column('latency_ms', sa.Float(), server_default=sa.text('0.0'), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('response_summary', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('NOW()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('idx_mcp_telemetry_org', 'mcp_telemetry_events', ['organization_id'])
    op.create_index('idx_mcp_telemetry_tool', 'mcp_telemetry_events', ['tool_name'])
    op.create_index('idx_mcp_telemetry_created_at', 'mcp_telemetry_events', ['created_at'])


def downgrade() -> None:
    op.drop_index('idx_mcp_telemetry_created_at', table_name='mcp_telemetry_events')
    op.drop_index('idx_mcp_telemetry_tool', table_name='mcp_telemetry_events')
    op.drop_index('idx_mcp_telemetry_org', table_name='mcp_telemetry_events')
    op.drop_table('mcp_telemetry_events')
