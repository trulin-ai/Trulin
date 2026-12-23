"""Harden connector schema: config revisions, credential binding, fencing tokens, composite tenant FKs.

Revision ID: i6d2e3f4a5b7
Revises: h5c1d2e3f4a6
Create Date: 2026-12-22 09:15:00.000000

Downgrade note:
    Reversing this migration drops composite tenant foreign keys, fencing columns,
    and credential binding metadata. It is safe for schema rollback ONLY after
    exporting connector_sync_runs / connector_sync_events / connector_assets if
    run history must be retained. See docs/LIVE_CONNECTORS_REMEDIATION.md.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "i6d2e3f4a5b7"
down_revision: Union[str, None] = "h5c1d2e3f4a6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Fail loudly if any pre-existing rows violate composite tenant/source bindings.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM connector_sync_runs r
                JOIN data_sources s ON s.id = r.source_id
                WHERE r.organization_id <> s.organization_id
            ) THEN
                RAISE EXCEPTION 'Cannot add composite FK: connector_sync_runs contains cross-tenant rows';
            END IF;
            IF EXISTS (
                SELECT 1
                FROM connector_sync_events e
                JOIN connector_sync_runs r ON r.id = e.run_id
                WHERE e.organization_id <> r.organization_id OR e.source_id <> r.source_id
            ) THEN
                RAISE EXCEPTION 'Cannot add composite FK: connector_sync_events contains mismatched org/source rows';
            END IF;
            IF EXISTS (
                SELECT 1
                FROM connector_assets a
                JOIN data_sources s ON s.id = a.source_id
                WHERE a.organization_id <> s.organization_id
            ) THEN
                RAISE EXCEPTION 'Cannot add composite FK: connector_assets contains cross-tenant rows';
            END IF;
        END $$;
        """
    )

    # 2. DataSource revision, credential binding & server-derived health columns.
    op.add_column("data_sources", sa.Column("config_revision", sa.Integer(), nullable=False, server_default=sa.text("1")))
    op.add_column("data_sources", sa.Column("credential_binding", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("data_sources", sa.Column("health_status", sa.String(length=32), nullable=False, server_default=sa.text("'unverified'")))
    op.add_column("data_sources", sa.Column("health_verified_revision", sa.Integer(), nullable=True))
    op.create_unique_constraint("uq_data_sources_org_id", "data_sources", ["organization_id", "id"])

    # 3. ConnectorSyncRun fencing, delegation, scope snapshot & source-scoped idempotency.
    op.add_column("connector_sync_runs", sa.Column("delegated_actor_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("connector_sync_runs", sa.Column("fencing_token", sa.BigInteger(), nullable=False, server_default=sa.text("0")))
    op.add_column("connector_sync_runs", sa.Column("config_revision", sa.Integer(), nullable=False, server_default=sa.text("1")))
    op.add_column("connector_sync_runs", sa.Column("request_fingerprint", sa.String(length=64), nullable=True))
    op.add_column("connector_sync_runs", sa.Column("inventory_complete", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("connector_sync_runs", sa.Column("scope_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.create_foreign_key(
        "fk_connector_sync_runs_delegated_actor",
        "connector_sync_runs",
        "users",
        ["delegated_actor_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.drop_index("uq_connector_sync_org_idempotency", table_name="connector_sync_runs")
    op.create_index(
        "uq_connector_sync_source_idempotency",
        "connector_sync_runs",
        ["organization_id", "source_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.create_unique_constraint(
        "uq_connector_sync_runs_org_source_id",
        "connector_sync_runs",
        ["organization_id", "source_id", "id"],
    )

    # Replace independent source FK with composite RESTRICT FK (prevents silent history cascade).
    op.drop_constraint("fk_connector_sync_runs_source", "connector_sync_runs", type_="foreignkey")
    op.create_foreign_key(
        "fk_connector_sync_runs_org_source",
        "connector_sync_runs",
        "data_sources",
        ["organization_id", "source_id"],
        ["organization_id", "id"],
        ondelete="RESTRICT",
    )

    # 4. ConnectorSyncEvent composite FK binding (org, source, run).
    op.drop_constraint("fk_connector_sync_events_run", "connector_sync_events", type_="foreignkey")
    op.drop_constraint("fk_connector_sync_events_source", "connector_sync_events", type_="foreignkey")
    op.create_foreign_key(
        "fk_connector_sync_events_org_source_run",
        "connector_sync_events",
        "connector_sync_runs",
        ["organization_id", "source_id", "run_id"],
        ["organization_id", "source_id", "id"],
        ondelete="CASCADE",
    )

    # 5. ConnectorAsset branch/revision columns & composite FK binding (org, source).
    op.add_column("connector_assets", sa.Column("branch_or_partition", sa.String(length=255), nullable=True))
    op.add_column("connector_assets", sa.Column("source_revision", sa.String(length=255), nullable=True))
    op.drop_constraint("fk_connector_assets_source", "connector_assets", type_="foreignkey")
    op.create_foreign_key(
        "fk_connector_assets_org_source",
        "connector_assets",
        "data_sources",
        ["organization_id", "source_id"],
        ["organization_id", "id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint("fk_connector_assets_org_source", "connector_assets", type_="foreignkey")
    op.create_foreign_key(
        "fk_connector_assets_source",
        "connector_assets",
        "data_sources",
        ["source_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.drop_column("connector_assets", "source_revision")
    op.drop_column("connector_assets", "branch_or_partition")

    op.drop_constraint("fk_connector_sync_events_org_source_run", "connector_sync_events", type_="foreignkey")
    op.create_foreign_key(
        "fk_connector_sync_events_source",
        "connector_sync_events",
        "data_sources",
        ["source_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_connector_sync_events_run",
        "connector_sync_events",
        "connector_sync_runs",
        ["run_id"],
        ["id"],
        ondelete="CASCADE",
    )

    op.drop_constraint("fk_connector_sync_runs_org_source", "connector_sync_runs", type_="foreignkey")
    op.create_foreign_key(
        "fk_connector_sync_runs_source",
        "connector_sync_runs",
        "data_sources",
        ["source_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.drop_constraint("uq_connector_sync_runs_org_source_id", "connector_sync_runs", type_="unique")
    op.drop_index("uq_connector_sync_source_idempotency", table_name="connector_sync_runs")
    op.create_index(
        "uq_connector_sync_org_idempotency",
        "connector_sync_runs",
        ["organization_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.drop_constraint("fk_connector_sync_runs_delegated_actor", "connector_sync_runs", type_="foreignkey")
    op.drop_column("connector_sync_runs", "scope_snapshot")
    op.drop_column("connector_sync_runs", "inventory_complete")
    op.drop_column("connector_sync_runs", "request_fingerprint")
    op.drop_column("connector_sync_runs", "config_revision")
    op.drop_column("connector_sync_runs", "fencing_token")
    op.drop_column("connector_sync_runs", "delegated_actor_id")

    op.drop_constraint("uq_data_sources_org_id", "data_sources", type_="unique")
    op.drop_column("data_sources", "health_verified_revision")
    op.drop_column("data_sources", "health_status")
    op.drop_column("data_sources", "credential_binding")
    op.drop_column("data_sources", "config_revision")
