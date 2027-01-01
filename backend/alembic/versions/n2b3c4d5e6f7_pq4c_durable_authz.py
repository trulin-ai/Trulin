"""PQ4-C durable HITL approval binding, expiry, revocation, and issued permit registry.

Revision ID: n2b3c4d5e6f7
Revises: m1a2b3c4d5e6
Create Date: 2026-12-31

Operational notes:
- Extends hitl_escalations with nullable binding/lifecycle columns so historical
  rows remain preserved for audit visibility with binding_complete = FALSE
  (never fabricating missing context, expiry, or approver metadata).
- Adds CheckConstraint chk_hitl_status allowing PENDING, APPROVED, REJECTED,
  EXPIRED, REVOKED.
- Creates authoritative mcp_issued_permits table supporting durable issuance,
  explicit workspace vs org_wide scope mode, revocation, and approval/token
  linkage.
- Downgrade safely refuses to drop populated security binding/revocation state.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "n2b3c4d5e6f7"
down_revision: Union[str, Sequence[str], None] = "m1a2b3c4d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # 1. Extend hitl_escalations (preserve historical rows with binding_complete = FALSE)
    hitl_cols = {c["name"] for c in inspector.get_columns("hitl_escalations")}
    add_hitl_columns = [
        sa.Column("workspace_id", sa.String(length=128), nullable=True),
        sa.Column("requesting_token_id", UUID(as_uuid=True), nullable=True),
        sa.Column("requested_by_user_id", UUID(as_uuid=True), nullable=True),
        sa.Column("tool_name", sa.String(length=255), nullable=True),
        sa.Column("target_resource", sa.String(length=500), nullable=True),
        sa.Column("args_hash", sa.String(length=64), nullable=True),
        sa.Column("policy_digest", sa.String(length=64), nullable=True),
        sa.Column("evidence_digest", sa.String(length=64), nullable=True),
        sa.Column("decision_id", sa.String(length=100), nullable=True),
        sa.Column(
            "binding_complete",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by_user_id", UUID(as_uuid=True), nullable=True),
        sa.Column("revoked_by_user_id", UUID(as_uuid=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revocation_reason", sa.Text(), nullable=True),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consumed_permit_jti", sa.String(length=64), nullable=True),
    ]
    for col in add_hitl_columns:
        if col.name not in hitl_cols:
            op.add_column("hitl_escalations", col)

    hitl_fks = {fk["name"] for fk in inspector.get_foreign_keys("hitl_escalations")}
    if "fk_hitl_requesting_token" not in hitl_fks:
        op.create_foreign_key(
            "fk_hitl_requesting_token",
            "hitl_escalations",
            "mcp_agent_tokens",
            ["requesting_token_id"],
            ["id"],
            ondelete="SET NULL",
        )

    hitl_checks = {ck["name"] for ck in inspector.get_check_constraints("hitl_escalations")}
    if "chk_hitl_status" not in hitl_checks:
        op.create_check_constraint(
            "chk_hitl_status",
            "hitl_escalations",
            "status IN ('PENDING', 'APPROVED', 'REJECTED', 'EXPIRED', 'REVOKED')",
        )

    hitl_indexes = {idx["name"] for idx in inspector.get_indexes("hitl_escalations")}
    if "idx_hitl_org_ws_status" not in hitl_indexes:
        op.create_index(
            "idx_hitl_org_ws_status",
            "hitl_escalations",
            ["organization_id", "workspace_id", "status"],
            unique=False,
        )
    if "idx_hitl_expires_at" not in hitl_indexes:
        op.create_index(
            "idx_hitl_expires_at",
            "hitl_escalations",
            ["expires_at"],
            unique=False,
        )
    if "idx_hitl_requesting_token" not in hitl_indexes:
        op.create_index(
            "idx_hitl_requesting_token",
            "hitl_escalations",
            ["requesting_token_id"],
            unique=False,
        )

    # 2. Create authoritative mcp_issued_permits table
    tables = set(inspector.get_table_names())
    if "mcp_issued_permits" not in tables:
        op.create_table(
            "mcp_issued_permits",
            sa.Column("jti", sa.String(length=64), primary_key=True),
            sa.Column("kid", sa.String(length=64), nullable=False),
            sa.Column("organization_id", UUID(as_uuid=True), nullable=False),
            sa.Column("workspace_id", sa.String(length=128), nullable=True),
            sa.Column("scope_mode", sa.String(length=32), nullable=False),
            sa.Column("agent_id", sa.String(length=255), nullable=False),
            sa.Column("requesting_token_id", UUID(as_uuid=True), nullable=True),
            sa.Column("tool_name", sa.String(length=255), nullable=False),
            sa.Column("target_resource", sa.String(length=500), nullable=True),
            sa.Column("args_hash", sa.String(length=64), nullable=False),
            sa.Column("policy_digest", sa.String(length=64), nullable=True),
            sa.Column("evidence_digest", sa.String(length=64), nullable=True),
            sa.Column("decision_id", sa.String(length=100), nullable=True),
            sa.Column("approval_id", UUID(as_uuid=True), nullable=True),
            sa.Column(
                "simulated",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
            sa.Column(
                "status",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'ISSUED'"),
            ),
            sa.Column(
                "issued_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("NOW()"),
            ),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoked_by_user_id", UUID(as_uuid=True), nullable=True),
            sa.Column("revocation_reason", sa.Text(), nullable=True),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(
                ["organization_id"],
                ["organizations.id"],
                name="fk_mcp_issued_permits_org",
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["requesting_token_id"],
                ["mcp_agent_tokens.id"],
                name="fk_mcp_issued_permits_token",
                ondelete="SET NULL",
            ),
            sa.ForeignKeyConstraint(
                ["approval_id"],
                ["hitl_escalations.id"],
                name="fk_mcp_issued_permits_approval",
                ondelete="RESTRICT",
            ),
            sa.CheckConstraint(
                "status IN ('ISSUED', 'CONSUMED', 'REVOKED', 'EXPIRED')",
                name="chk_mcp_issued_permit_status",
            ),
            sa.CheckConstraint(
                "scope_mode IN ('workspace', 'org_wide') AND "
                "((scope_mode = 'workspace' AND workspace_id IS NOT NULL) OR "
                "(scope_mode = 'org_wide' AND workspace_id IS NULL))",
                name="chk_mcp_issued_permit_scope_mode",
            ),
            sa.CheckConstraint(
                "expires_at > issued_at",
                name="chk_mcp_issued_permit_expiry",
            ),
        )
        op.create_index(
            "idx_mcp_issued_permits_org_status",
            "mcp_issued_permits",
            ["organization_id", "status"],
            unique=False,
        )
        op.create_index(
            "idx_mcp_issued_permits_approval",
            "mcp_issued_permits",
            ["approval_id"],
            unique=False,
        )
        op.create_index(
            "idx_mcp_issued_permits_token",
            "mcp_issued_permits",
            ["requesting_token_id"],
            unique=False,
        )
        op.create_index(
            "idx_mcp_issued_permits_exp",
            "mcp_issued_permits",
            ["expires_at"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "mcp_issued_permits" in tables:
        permit_count = bind.execute(sa.text("SELECT count(*) FROM mcp_issued_permits")).scalar_one()
        if permit_count:
            raise RuntimeError(
                "Refusing destructive downgrade: mcp_issued_permits contains authorization/revocation "
                "records. Restore from a verified pre-migration backup instead."
            )
    bound_count = bind.execute(
        sa.text(
            "SELECT count(*) FROM hitl_escalations "
            "WHERE binding_complete = true OR revoked_at IS NOT NULL OR consumed_at IS NOT NULL"
        )
    ).scalar_one()
    if bound_count:
        raise RuntimeError(
            "Refusing destructive downgrade: hitl_escalations contains bound, revoked, or consumed "
            "approval records. Restore from a verified pre-migration backup instead."
        )

    if "mcp_issued_permits" in tables:
        for idx in (
            "idx_mcp_issued_permits_exp",
            "idx_mcp_issued_permits_token",
            "idx_mcp_issued_permits_approval",
            "idx_mcp_issued_permits_org_status",
        ):
            op.drop_index(idx, table_name="mcp_issued_permits")
        op.drop_table("mcp_issued_permits")

    hitl_indexes = {idx["name"] for idx in inspector.get_indexes("hitl_escalations")}
    for idx in ("idx_hitl_requesting_token", "idx_hitl_expires_at", "idx_hitl_org_ws_status"):
        if idx in hitl_indexes:
            op.drop_index(idx, table_name="hitl_escalations")

    hitl_checks = {ck["name"] for ck in inspector.get_check_constraints("hitl_escalations")}
    if "chk_hitl_status" in hitl_checks:
        op.drop_constraint("chk_hitl_status", "hitl_escalations", type_="check")

    hitl_fks = {fk["name"] for fk in inspector.get_foreign_keys("hitl_escalations")}
    if "fk_hitl_requesting_token" in hitl_fks:
        op.drop_constraint("fk_hitl_requesting_token", "hitl_escalations", type_="foreignkey")

    hitl_cols = {c["name"] for c in inspector.get_columns("hitl_escalations")}
    for col_name in (
        "consumed_permit_jti",
        "consumed_at",
        "revocation_reason",
        "revoked_at",
        "revoked_by_user_id",
        "resolved_by_user_id",
        "expires_at",
        "binding_complete",
        "decision_id",
        "evidence_digest",
        "policy_digest",
        "args_hash",
        "target_resource",
        "tool_name",
        "requested_by_user_id",
        "requesting_token_id",
        "workspace_id",
    ):
        if col_name in hitl_cols:
            op.drop_column("hitl_escalations", col_name)
