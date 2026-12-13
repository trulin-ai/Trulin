"""add_mcp_token_creator_columns

Revision ID: d5e9f3a2b104
Revises: c4d8e2f1a903
Create Date: 2026-12-13 20:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd5e9f3a2b104'
down_revision: Union[str, Sequence[str], None] = 'c4d8e2f1a903'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('mcp_agent_tokens', sa.Column('created_by_token_id', sa.UUID(), nullable=True))
    op.add_column('mcp_agent_tokens', sa.Column('created_by_user_id', sa.UUID(), nullable=True))
    op.create_index('idx_mcp_agent_tokens_created_by_tok', 'mcp_agent_tokens', ['created_by_token_id'])


def downgrade() -> None:
    op.drop_index('idx_mcp_agent_tokens_created_by_tok', table_name='mcp_agent_tokens')
    op.drop_column('mcp_agent_tokens', 'created_by_user_id')
    op.drop_column('mcp_agent_tokens', 'created_by_token_id')
