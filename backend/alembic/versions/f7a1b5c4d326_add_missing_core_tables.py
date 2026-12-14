"""add_missing_core_tables

Revision ID: f7a1b5c4d326
Revises: e6f0a4b3c215
Create Date: 2026-12-14 12:05:00.000000

"""
from typing import Sequence, Union

from alembic import op

import app.db.models  # noqa: F401
from app.db.base import Base


revision: str = 'f7a1b5c4d326'
down_revision: Union[str, Sequence[str], None] = 'e6f0a4b3c215'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MISSING_CORE_TABLES = (
    'organization_invites',
    'user_activity_logs',
    'chat_sessions',
    'chat_messages',
    'decision_evaluations',
    'hitl_escalations',
    'ingestion_jobs',
    'webhook_subscriptions',
    'webhook_dispatch_logs',
)


def upgrade() -> None:
    bind = op.get_bind()
    tables = [
        Base.metadata.tables[name]
        for name in MISSING_CORE_TABLES
        if name in Base.metadata.tables
    ]
    Base.metadata.create_all(bind=bind, tables=tables, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    target_set = set(MISSING_CORE_TABLES)
    tables = [
        table
        for table in reversed(Base.metadata.sorted_tables)
        if table.name in target_set
    ]
    Base.metadata.drop_all(bind=bind, tables=tables, checkfirst=True)
