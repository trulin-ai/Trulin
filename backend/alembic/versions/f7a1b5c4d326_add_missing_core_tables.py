"""add_missing_core_tables

Revision ID: f7a1b5c4d326
Revises: e6f0a4b3c215
Create Date: 2026-12-14 12:05:00.000000

TR-013 identity-safe ownership (v2):
- Decoupled from live ORM metadata (`app.db.models` / `Base.metadata`).
- Creates the 9 historical core tables using explicit frozen SQLAlchemy Core
  DDL representing the schema state as of revision `f7a1b5c4d326` (prior to
  later revisions `j7e3f4a5b6c8`, `m1a2b3c4d5e6`, and `n2b3c4d5e6f7`, which
  add their own indexes, columns, types, and constraints explicitly).
- Existing databases already past `f7a1b5c4d326` are unaffected.
- Fresh installs create tables idempotently (matching prior `checkfirst=True`
  semantics) and converge identically at head `n2b3c4d5e6f7`.
- On upgrade, records a checksummed v2 ownership record in the
  `alembic_version` table comment binding:
    * database name, database OID, PostgreSQL system_identifier (when readable),
      schema name, and a per-execution random ownership token;
    * exact catalog identity (OID, relfilenode, relkind, schema, name,
      structural definition SHA-256, and PK index OID/relfilenode/token comment)
      for every table created by this revision (no application table comment is
      modified, keeping `alembic check` clean);
    * exact catalog identity (OID, relfilenode, relkind) for every preserved
      table;
    * exact catalog identity (index OID, index relfilenode, target table OID,
      target table name, schema, relkind, uniqueness, access method,
      pg_get_indexdef SHA-256, and per-object token comment) for every index
      created by this revision.
- On downgrade, locks all relevant target tables in ACCESS EXCLUSIVE mode
  inside the migration transaction, validates the database/cluster identity and
  every recorded table/index identity BEFORE executing any DROP statement,
  drops only verified migration-owned tables and verified migration-owned
  indexes on preserved tables, and restores the prior `alembic_version` comment.
- Recovery procedure when downgrade is refused:
  Databases stamped by older f7 revisions (no record or v1 name-only record),
  databases restored via pg_dump/pg_restore (new database/object OIDs or cluster
  identifier), or databases where target objects were replaced, renamed,
  altered, or rebuilt (e.g. VACUUM FULL/REINDEX changing relfilenode) cannot
  be downgraded automatically. Restore the pre-f7a1b5c4d326 backup instead.
"""
import base64
import hashlib
import json
import secrets
from typing import Any, Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f7a1b5c4d326"
down_revision: Union[str, Sequence[str], None] = "e6f0a4b3c215"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MISSING_CORE_TABLES = (
    "organization_invites",
    "user_activity_logs",
    "chat_sessions",
    "chat_messages",
    "decision_evaluations",
    "hitl_escalations",
    "ingestion_jobs",
    "webhook_subscriptions",
    "webhook_dispatch_logs",
)

MISSING_CORE_INDEXES = (
    ("idx_org_invites_org", "organization_invites"),
    ("idx_org_invites_token", "organization_invites"),
    ("idx_org_invites_email", "organization_invites"),
    ("idx_activity_organization", "user_activity_logs"),
    ("idx_activity_user", "user_activity_logs"),
    ("idx_activity_created_at", "user_activity_logs"),
    ("idx_activity_action_type", "user_activity_logs"),
    ("idx_chat_sessions_org_user", "chat_sessions"),
    ("idx_chat_sessions_created_at", "chat_sessions"),
    ("idx_chat_messages_session", "chat_messages"),
    ("idx_chat_messages_created_at", "chat_messages"),
    ("idx_decision_evaluations_org", "decision_evaluations"),
    ("idx_decision_evaluations_audit_id", "decision_evaluations"),
    ("idx_decision_evaluations_verdict", "decision_evaluations"),
    ("idx_decision_evaluations_created_at", "decision_evaluations"),
    ("idx_decision_evaluations_actor", "decision_evaluations"),
    ("idx_hitl_org", "hitl_escalations"),
    ("idx_hitl_status", "hitl_escalations"),
    ("idx_hitl_created_at", "hitl_escalations"),
    ("idx_ingestion_jobs_doc", "ingestion_jobs"),
    ("idx_ingestion_jobs_batch", "ingestion_jobs"),
    ("idx_ingestion_jobs_org_hash", "ingestion_jobs"),
    ("idx_ingestion_jobs_status", "ingestion_jobs"),
    ("idx_webhooks_organization", "webhook_subscriptions"),
    ("idx_webhooks_active", "webhook_subscriptions"),
    ("idx_dispatch_webhook", "webhook_dispatch_logs"),
    ("idx_dispatch_org", "webhook_dispatch_logs"),
    ("idx_dispatch_created_at", "webhook_dispatch_logs"),
)

_INDEX_TO_TABLE = dict(MISSING_CORE_INDEXES)
_OWNERSHIP_PREFIX = "trulin-migration-ownership:v3:"
_OBJECT_COMMENT_PREFIX = "trulin-owned:v3:"


def _quote_ident(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _escape_sql_literal(value: str) -> str:
    return value.replace("'", "''")


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _table_comment_token(token: str, schema: str, table_name: str) -> str:
    return f"{_OBJECT_COMMENT_PREFIX}{revision}:{token}:table:{schema}:{table_name}:pkey"


def _fetch_pk_index_identity(bind, schema: str, table_oid: int) -> dict[str, Any] | None:
    row = bind.execute(
        sa.text(
            "SELECT ic.oid::bigint, ic.relfilenode::bigint, ic.relname, "
            "       obj_description(ic.oid, 'pg_class') "
            "FROM pg_index i "
            "JOIN pg_class ic ON ic.oid = i.indexrelid "
            "JOIN pg_namespace n ON n.oid = ic.relnamespace "
            "WHERE i.indrelid = :table_oid AND i.indisprimary AND n.nspname = :schema"
        ),
        {"table_oid": table_oid, "schema": schema},
    ).one_or_none()
    if row is None:
        return None
    return {
        "pk_index_oid": int(row[0]),
        "pk_index_relfilenode": int(row[1]),
        "pk_index_name": str(row[2]),
        "pk_comment": row[3],
    }


def _index_comment_token(token: str, schema: str, index_name: str, table_name: str) -> str:
    return f"{_OBJECT_COMMENT_PREFIX}{revision}:{token}:index:{schema}:{index_name}:on:{table_name}"


def _current_schema(bind) -> str:
    schema = bind.execute(sa.text("SELECT current_schema()")).scalar_one_or_none()
    if not schema or not isinstance(schema, str):
        raise RuntimeError("TR-013 cannot determine current PostgreSQL schema; refusing operation")
    return schema


def _current_database_identity(bind) -> dict[str, Any]:
    row = bind.execute(
        sa.text(
            "SELECT d.datname, d.oid::bigint "
            "FROM pg_database d WHERE d.datname = current_database()"
        )
    ).one()
    sys_id: str | None = None
    try:
        with bind.begin_nested():
            sys_val = bind.execute(sa.text("SELECT system_identifier::text FROM pg_control_system()")).scalar_one_or_none()
            if sys_val:
                sys_id = str(sys_val)
    except sa.exc.SQLAlchemyError:
        sys_id = None
    return {
        "database_name": str(row[0]),
        "database_oid": int(row[1]),
        "system_identifier": sys_id,
    }


def _alembic_version_comment(bind, schema: str | None = None) -> str | None:
    if schema:
        qualified = f"{_quote_ident(schema)}.{_quote_ident('alembic_version')}"
        return bind.execute(
            sa.text("SELECT obj_description(to_regclass(:rel), 'pg_class')"),
            {"rel": qualified},
        ).scalar_one_or_none()
    return bind.execute(
        sa.text("SELECT obj_description(to_regclass('alembic_version'), 'pg_class')")
    ).scalar_one_or_none()


def _set_object_comment(object_kind: str, schema: str, name: str, comment: str | None) -> None:
    qualified = f"{_quote_ident(schema)}.{_quote_ident(name)}"
    if comment is None:
        op.execute(sa.text(f"COMMENT ON {object_kind} {qualified} IS NULL"))
    else:
        escaped = _escape_sql_literal(comment)
        op.execute(sa.text(f"COMMENT ON {object_kind} {qualified} IS '{escaped}'"))


def _set_alembic_version_comment(schema: str, comment: str | None) -> None:
    _set_object_comment("TABLE", schema, "alembic_version", comment)


def _fetch_table_definition_sha256(bind, table_oid: int) -> str:
    cols = bind.execute(
        sa.text(
            "SELECT a.attnum, a.attname, format_type(a.atttypid, a.atttypmod), "
            "       a.attnotnull, a.attidentity::text, a.attgenerated::text, "
            "       CASE WHEN a.attcollation = 0 THEN NULL "
            "            ELSE (SELECT cn.nspname || '.' || co.collname "
            "                  FROM pg_collation co "
            "                  JOIN pg_namespace cn ON cn.oid = co.collnamespace "
            "                  WHERE co.oid = a.attcollation) END, "
            "       pg_get_expr(d.adbin, d.adrelid) "
            "FROM pg_attribute a "
            "LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
            "WHERE a.attrelid = :oid AND a.attnum > 0 AND NOT a.attisdropped "
            "ORDER BY a.attnum"
        ),
        {"oid": table_oid},
    ).all()
    constraints = bind.execute(
        sa.text(
            "SELECT con.conname, con.contype::text, con.convalidated, "
            "       con.condeferrable, con.condeferred, "
            "       COALESCE(con.conkey::int[], ARRAY[]::int[]), "
            "       CASE WHEN con.confrelid = 0 THEN NULL "
            "            ELSE (SELECT rn.nspname || '.' || rc.relname "
            "                  FROM pg_class rc "
            "                  JOIN pg_namespace rn ON rn.oid = rc.relnamespace "
            "                  WHERE rc.oid = con.confrelid) END, "
            "       pg_get_constraintdef(con.oid, true) "
            "FROM pg_constraint con "
            "WHERE con.conrelid = :oid AND con.contype IN ('p', 'u', 'f', 'c', 'x') "
            "ORDER BY con.conname, con.contype"
        ),
        {"oid": table_oid},
    ).all()
    meta = bind.execute(
        sa.text(
            "SELECT relkind::text, relpersistence::text, "
            "       COALESCE(reloptions, ARRAY[]::text[]) "
            "FROM pg_class WHERE oid = :oid"
        ),
        {"oid": table_oid},
    ).one()
    canonical = json.dumps(
        {
            "meta": [str(meta[0]), str(meta[1]), sorted(str(x) for x in (meta[2] or []))],
            "columns": [
                [
                    int(r[0]),
                    str(r[1]),
                    str(r[2]),
                    bool(r[3]),
                    str(r[4] or ""),
                    str(r[5] or ""),
                    str(r[6]) if r[6] is not None else None,
                    str(r[7]) if r[7] is not None else None,
                ]
                for r in cols
            ],
            "constraints": [
                [
                    str(r[0]),
                    str(r[1]),
                    bool(r[2]),
                    bool(r[3]),
                    bool(r[4]),
                    [int(k) for k in (r[5] or [])],
                    str(r[6]) if r[6] is not None else None,
                    str(r[7]),
                ]
                for r in constraints
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return _sha256_text(canonical)


def _drop_table_verified(schema: str, table_name: str, expected_t: dict[str, Any]) -> None:
    """Atomically verify table OID/relfilenode/relkind, drop by name, and verify exact OID removed."""
    s_lit = _escape_sql_literal(schema)
    t_lit = _escape_sql_literal(table_name)
    drop_sql = _escape_sql_literal(f"DROP TABLE {_quote_ident(schema)}.{_quote_ident(table_name)}")
    exp_oid = int(expected_t["oid"])
    exp_rfn = int(expected_t["relfilenode"])
    plpgsql = f"""
    DO $$
    DECLARE
        v_oid oid;
        v_rfn oid;
        v_kind "char";
    BEGIN
        SELECT c.oid, c.relfilenode, c.relkind
        INTO v_oid, v_rfn, v_kind
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = '{s_lit}' AND c.relname = '{t_lit}';

        IF v_oid IS DISTINCT FROM {exp_oid}::oid
           OR v_rfn IS DISTINCT FROM {exp_rfn}::oid
           OR v_kind IS DISTINCT FROM 'r'::"char" THEN
            RAISE EXCEPTION 'TR-013 atomic pre-drop table identity mismatch for %', '{t_lit}';
        END IF;

        EXECUTE '{drop_sql}';

        IF EXISTS (SELECT 1 FROM pg_class WHERE oid = {exp_oid}::oid) THEN
            RAISE EXCEPTION 'TR-013 atomic post-drop table identity mismatch for %: original OID still exists', '{t_lit}';
        END IF;
    END $$;
    """
    op.execute(sa.text(plpgsql))


def _drop_index_verified(schema: str, index_name: str, expected_i: dict[str, Any]) -> None:
    """Atomically verify index OID/relfilenode/parent table OID/comment, drop by name, and verify exact OID removed.

    Closes the PostgreSQL ALTER INDEX RENAME + CREATE INDEX race where a parent-table
    ACCESS EXCLUSIVE lock blocks DROP INDEX on the parent but does not block renaming
    the index OID itself. If the original index OID still exists after DROP INDEX
    inside the same transaction, RAISE EXCEPTION aborts and rolls back the entire
    downgrade transaction, preserving any replacement index intact.
    """
    s_lit = _escape_sql_literal(schema)
    i_lit = _escape_sql_literal(index_name)
    c_lit = _escape_sql_literal(str(expected_i["comment"]))
    drop_sql = _escape_sql_literal(f"DROP INDEX {_quote_ident(schema)}.{_quote_ident(index_name)}")
    exp_idx_oid = int(expected_i["index_oid"])
    exp_idx_rfn = int(expected_i["index_relfilenode"])
    exp_tbl_oid = int(expected_i["table_oid"])
    plpgsql = f"""
    DO $$
    DECLARE
        v_oid oid;
        v_rfn oid;
        v_indrelid oid;
        v_kind "char";
        v_comment text;
    BEGIN
        SELECT ic.oid, ic.relfilenode, i.indrelid, ic.relkind, obj_description(ic.oid, 'pg_class')
        INTO v_oid, v_rfn, v_indrelid, v_kind, v_comment
        FROM pg_class ic
        JOIN pg_namespace n ON n.oid = ic.relnamespace
        JOIN pg_index i ON i.indexrelid = ic.oid
        WHERE n.nspname = '{s_lit}' AND ic.relname = '{i_lit}';

        IF v_oid IS DISTINCT FROM {exp_idx_oid}::oid
           OR v_rfn IS DISTINCT FROM {exp_idx_rfn}::oid
           OR v_indrelid IS DISTINCT FROM {exp_tbl_oid}::oid
           OR v_kind IS DISTINCT FROM 'i'::"char"
           OR v_comment IS DISTINCT FROM '{c_lit}' THEN
            RAISE EXCEPTION 'TR-013 atomic pre-drop index identity mismatch for %', '{i_lit}';
        END IF;

        EXECUTE '{drop_sql}';

        IF EXISTS (SELECT 1 FROM pg_class WHERE oid = {exp_idx_oid}::oid) THEN
            RAISE EXCEPTION 'TR-013 atomic post-drop index identity mismatch for %: original OID still exists; rolling back to preserve replacement index', '{i_lit}';
        END IF;
    END $$;
    """
    op.execute(sa.text(plpgsql))


def _fetch_table_identity(bind, schema: str, table_name: str, *, include_definition: bool) -> dict[str, Any] | None:
    row = bind.execute(
        sa.text(
            "SELECT c.oid::bigint, c.relfilenode::bigint, c.relkind::text, "
            "       n.nspname, c.relname, obj_description(c.oid, 'pg_class') "
            "FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relname = :name"
        ),
        {"schema": schema, "name": table_name},
    ).one_or_none()
    if row is None:
        return None
    ident: dict[str, Any] = {
        "oid": int(row[0]),
        "relfilenode": int(row[1]),
        "relkind": str(row[2]),
        "schema": str(row[3]),
        "name": str(row[4]),
    }
    if include_definition:
        ident["def_sha256"] = _fetch_table_definition_sha256(bind, int(row[0]))
        pk_info = _fetch_pk_index_identity(bind, schema, int(row[0]))
        if pk_info is not None:
            ident.update(pk_info)
    return ident


def _fetch_index_identity(bind, schema: str, index_name: str) -> dict[str, Any] | None:
    row = bind.execute(
        sa.text(
            "SELECT ic.oid::bigint, ic.relfilenode::bigint, ic.relkind::text, "
            "       in_.nspname, ic.relname, i.indisunique, am.amname, "
            "       tc.oid::bigint, tn.nspname, tc.relname, "
            "       pg_get_indexdef(ic.oid), obj_description(ic.oid, 'pg_class') "
            "FROM pg_class ic "
            "JOIN pg_namespace in_ ON in_.oid = ic.relnamespace "
            "JOIN pg_am am ON am.oid = ic.relam "
            "LEFT JOIN pg_index i ON i.indexrelid = ic.oid "
            "LEFT JOIN pg_class tc ON tc.oid = i.indrelid "
            "LEFT JOIN pg_namespace tn ON tn.oid = tc.relnamespace "
            "WHERE in_.nspname = :schema AND ic.relname = :name"
        ),
        {"schema": schema, "name": index_name},
    ).one_or_none()
    if row is None:
        return None
    return {
        "index_oid": int(row[0]),
        "index_relfilenode": int(row[1]),
        "relkind": str(row[2]),
        "schema": str(row[3]),
        "name": str(row[4]),
        "is_unique": bool(row[5]) if row[5] is not None else None,
        "access_method": str(row[6]),
        "table_oid": int(row[7]) if row[7] is not None else None,
        "table_schema": str(row[8]) if row[8] is not None else None,
        "table_name": str(row[9]) if row[9] is not None else None,
        "indexdef_sha256": _sha256_text(str(row[10] or "")),
        "comment": row[11],
    }


def _encode_ownership(payload_dict: dict[str, Any]) -> str:
    payload = json.dumps(payload_dict, sort_keys=True, separators=(",", ":"))
    raw = payload.encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    digest = hashlib.sha256(raw).hexdigest()
    return f"{_OWNERSHIP_PREFIX}{encoded}:{digest}"


def _is_nonneg_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def _decode_ownership(comment: str | None) -> dict[str, Any]:
    if not comment or not comment.startswith(_OWNERSHIP_PREFIX):
        raise RuntimeError(
            "TR-013 cannot establish f7 table ownership; refusing downgrade of an ambiguous historical database. "
            "Restore the pre-f7a1b5c4d326 backup to roll back."
        )
    parts = comment[len(_OWNERSHIP_PREFIX) :].split(":", 1)
    if len(parts) != 2:
        raise RuntimeError("TR-013 f7 ownership record is malformed; refusing downgrade")
    encoded, expected_digest = parts
    try:
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        if hashlib.sha256(raw).hexdigest() != expected_digest:
            raise ValueError("ownership digest mismatch")
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("TR-013 f7 ownership record is invalid; refusing downgrade") from exc

    if not isinstance(payload, dict) or payload.get("revision") != revision:
        raise RuntimeError("TR-013 f7 ownership record names a different revision; refusing downgrade")

    schema = payload.get("schema")
    db_name = payload.get("database_name")
    db_oid = payload.get("database_oid")
    sys_id = payload.get("system_identifier")
    token = payload.get("token")
    created = payload.get("created")
    preserved = payload.get("preserved")
    created_indexes = payload.get("created_indexes")
    preserved_indexes = payload.get("preserved_indexes")
    prior_comment = payload.get("prior_comment")
    table_identities = payload.get("table_identities")
    preserved_table_identities = payload.get("preserved_table_identities")
    index_identities = payload.get("index_identities")

    expected = set(MISSING_CORE_TABLES)
    expected_indexes = {name for name, _ in MISSING_CORE_INDEXES}
    if (
        not isinstance(schema, str) or not schema
        or not isinstance(db_name, str) or not db_name
        or not _is_nonneg_int(db_oid) or db_oid == 0
        or (sys_id is not None and (not isinstance(sys_id, str) or not sys_id))
        or not isinstance(token, str) or len(token) < 16
        or not isinstance(created, list)
        or not isinstance(preserved, list)
        or any(not isinstance(name, str) for name in created + preserved)
        or len(set(created)) != len(created)
        or len(set(preserved)) != len(preserved)
        or set(created) & set(preserved)
        or set(created) | set(preserved) != expected
        or not isinstance(created_indexes, list)
        or not isinstance(preserved_indexes, list)
        or any(not isinstance(name, str) for name in created_indexes + preserved_indexes)
        or len(set(created_indexes)) != len(created_indexes)
        or len(set(preserved_indexes)) != len(preserved_indexes)
        or set(created_indexes) & set(preserved_indexes)
        or set(created_indexes) | set(preserved_indexes) != expected_indexes
        or (prior_comment is not None and not isinstance(prior_comment, str))
        or not isinstance(table_identities, dict)
        or set(table_identities.keys()) != set(created)
        or not isinstance(preserved_table_identities, dict)
        or set(preserved_table_identities.keys()) != set(preserved)
        or not isinstance(index_identities, dict)
        or set(index_identities.keys()) != set(created_indexes)
    ):
        raise RuntimeError(
            "TR-013 f7 ownership record is incomplete or does not partition historical objects; refusing downgrade"
        )

    for tbl in created:
        ti = table_identities[tbl]
        if (
            not isinstance(ti, dict)
            or not _is_nonneg_int(ti.get("oid")) or ti.get("oid") == 0
            or not _is_nonneg_int(ti.get("relfilenode")) or ti.get("relfilenode") == 0
            or ti.get("relkind") != "r"
            or ti.get("schema") != schema
            or ti.get("name") != tbl
            or not isinstance(ti.get("def_sha256"), str) or len(ti["def_sha256"]) != 64
            or not _is_nonneg_int(ti.get("pk_index_oid")) or ti.get("pk_index_oid") == 0
            or not _is_nonneg_int(ti.get("pk_index_relfilenode")) or ti.get("pk_index_relfilenode") == 0
            or not isinstance(ti.get("pk_index_name"), str) or not ti.get("pk_index_name")
            or ti.get("pk_comment") != _table_comment_token(token, schema, tbl)
        ):
            raise RuntimeError(
                f"TR-013 f7 table identity metadata invalid for '{tbl}'; refusing downgrade"
            )

    for tbl in preserved:
        pi = preserved_table_identities[tbl]
        if (
            not isinstance(pi, dict)
            or not _is_nonneg_int(pi.get("oid")) or pi.get("oid") == 0
            or not _is_nonneg_int(pi.get("relfilenode")) or pi.get("relfilenode") == 0
            or pi.get("relkind") != "r"
            or pi.get("schema") != schema
            or pi.get("name") != tbl
        ):
            raise RuntimeError(
                f"TR-013 f7 preserved table identity metadata invalid for '{tbl}'; refusing downgrade"
            )

    for idx in created_indexes:
        ii = index_identities[idx]
        expected_tbl = _INDEX_TO_TABLE[idx]
        if (
            not isinstance(ii, dict)
            or not _is_nonneg_int(ii.get("index_oid")) or ii.get("index_oid") == 0
            or not _is_nonneg_int(ii.get("index_relfilenode")) or ii.get("index_relfilenode") == 0
            or not _is_nonneg_int(ii.get("table_oid")) or ii.get("table_oid") == 0
            or ii.get("table_schema") != schema
            or ii.get("table_name") != expected_tbl
            or ii.get("relkind") != "i"
            or ii.get("schema") != schema
            or ii.get("name") != idx
            or not isinstance(ii.get("is_unique"), bool)
            or not isinstance(ii.get("access_method"), str) or not ii.get("access_method")
            or not isinstance(ii.get("indexdef_sha256"), str) or len(ii["indexdef_sha256"]) != 64
            or ii.get("comment") != _index_comment_token(token, schema, idx, expected_tbl)
        ):
            raise RuntimeError(
                f"TR-013 f7 index identity metadata invalid for '{idx}'; refusing downgrade"
            )

    return payload


def _create_table_if_missing(
    existing_tables: set[str],
    name: str,
    *elements: sa.schema.SchemaItem,
) -> None:
    if name not in existing_tables:
        op.create_table(name, *elements)
        existing_tables.add(name)


def _create_index_if_missing(
    index_name: str,
    table_name: str,
    columns: list[str],
    *,
    unique: bool = False,
) -> None:
    unique_sql = "UNIQUE " if unique else ""
    cols_sql = ", ".join(columns)
    op.execute(
        f"CREATE {unique_sql}INDEX IF NOT EXISTS {index_name} "
        f"ON {table_name} ({cols_sql});"
    )


def upgrade() -> None:
    bind = op.get_bind()
    schema = _current_schema(bind)
    db_identity = _current_database_identity(bind)
    existing_tables_before = set(
        bind.execute(
            sa.text(
                "SELECT c.relname FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = :schema AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"
            ),
            {"schema": schema},
        ).scalars()
    )
    existing_tables = set(existing_tables_before)
    existing_indexes_before = set(
        bind.execute(
            sa.text("SELECT indexname FROM pg_indexes WHERE schemaname = :schema"),
            {"schema": schema},
        ).scalars()
    )
    prior_version_comment = _alembic_version_comment(bind, schema)

    # 1. organization_invites
    _create_table_if_missing(
        existing_tables,
        "organization_invites",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=18), nullable=False),
        sa.Column("token", sa.String(length=255), nullable=False),
        sa.Column("invited_by_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=50),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_org_invites_organization",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["invited_by_id"],
            ["users.id"],
            name="fk_org_invites_invited_by",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("token"),
    )
    _create_index_if_missing("idx_org_invites_org", "organization_invites", ["organization_id"])
    _create_index_if_missing("idx_org_invites_token", "organization_invites", ["token"], unique=True)
    _create_index_if_missing("idx_org_invites_email", "organization_invites", ["email"])

    # 2. user_activity_logs (excludes PB2 idx_activity_org_created_id added by j7e3f4a5b6c8)
    _create_table_if_missing(
        existing_tables,
        "user_activity_logs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "user_name",
            sa.String(length=255),
            nullable=False,
            server_default=sa.text("'System'"),
        ),
        sa.Column(
            "user_role",
            sa.String(length=50),
            nullable=False,
            server_default=sa.text("'system'"),
        ),
        sa.Column("action_type", sa.String(length=100), nullable=False),
        sa.Column("target_type", sa.String(length=100), nullable=False),
        sa.Column("target_id", sa.String(length=255), nullable=True),
        sa.Column("target_title", sa.String(length=500), nullable=True),
        sa.Column(
            "domain",
            sa.String(length=100),
            nullable=False,
            server_default=sa.text("'General'"),
        ),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_activity_organization",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_activity_user",
            ondelete="SET NULL",
        ),
    )
    _create_index_if_missing("idx_activity_organization", "user_activity_logs", ["organization_id"])
    _create_index_if_missing("idx_activity_user", "user_activity_logs", ["user_id"])
    _create_index_if_missing("idx_activity_created_at", "user_activity_logs", ["created_at"])
    _create_index_if_missing("idx_activity_action_type", "user_activity_logs", ["action_type"])

    # 3. chat_sessions
    _create_table_if_missing(
        existing_tables,
        "chat_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("user_name", sa.String(length=255), nullable=False),
        sa.Column("user_role", sa.String(length=50), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("workspace_id", sa.String(length=100), nullable=True),
        sa.Column("domain", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
    )
    _create_index_if_missing("idx_chat_sessions_org_user", "chat_sessions", ["organization_id", "user_id"])
    _create_index_if_missing("idx_chat_sessions_created_at", "chat_sessions", ["created_at"])

    # 4. chat_messages
    _create_table_if_missing(
        existing_tables,
        "chat_messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("role", sa.String(length=50), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["chat_sessions.id"], ondelete="CASCADE"),
    )
    _create_index_if_missing("idx_chat_messages_session", "chat_messages", ["session_id"])
    _create_index_if_missing("idx_chat_messages_created_at", "chat_messages", ["created_at"])

    # 5. decision_evaluations (excludes PB2 idx_decision_evaluations_org_created_id added by j7e3f4a5b6c8)
    _create_table_if_missing(
        existing_tables,
        "decision_evaluations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("audit_id", sa.String(length=50), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_id", sa.String(length=100), nullable=False),
        sa.Column("actor_role", sa.String(length=50), nullable=False),
        sa.Column("decision_prompt", sa.Text(), nullable=False),
        sa.Column("verdict", sa.String(length=20), nullable=False),
        sa.Column("risk_level", sa.String(length=20), nullable=False),
        sa.Column("reasons", sa.JSON(), nullable=True),
        sa.Column("preferred_source", sa.String(length=255), nullable=True),
        sa.Column("suggested_action", sa.Text(), nullable=True),
        sa.Column("context_items", sa.JSON(), nullable=True),
        sa.Column("audit_token", sa.String(length=64), nullable=False),
        sa.Column("execution_ms", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_decision_evaluations_org",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("audit_id"),
    )
    _create_index_if_missing("idx_decision_evaluations_org", "decision_evaluations", ["organization_id"])
    _create_index_if_missing("idx_decision_evaluations_audit_id", "decision_evaluations", ["audit_id"])
    _create_index_if_missing("idx_decision_evaluations_verdict", "decision_evaluations", ["verdict"])
    _create_index_if_missing("idx_decision_evaluations_created_at", "decision_evaluations", ["created_at"])
    _create_index_if_missing("idx_decision_evaluations_actor", "decision_evaluations", ["actor_id"])

    # 6. hitl_escalations (pre-PQ4-C baseline; n2b3c4d5e6f7 adds binding/expiry/revocation/chk_hitl_status)
    _create_table_if_missing(
        existing_tables,
        "hitl_escalations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("audit_id", sa.String(length=100), nullable=False),
        sa.Column("actor_id", sa.String(length=100), nullable=False),
        sa.Column("actor_role", sa.String(length=100), nullable=False),
        sa.Column("action_prompt", sa.Text(), nullable=False),
        sa.Column("reasons", sa.JSON(), nullable=True),
        sa.Column("category", sa.String(length=100), nullable=False),
        sa.Column("liability_prevented_usd", sa.Float(), nullable=False),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("suggested_action", sa.Text(), nullable=True),
        sa.Column("resolved_by_name", sa.String(length=255), nullable=True),
        sa.Column("resolved_by_role", sa.String(length=100), nullable=True),
        sa.Column("resolution_decision", sa.String(length=50), nullable=True),
        sa.Column("resolution_notes", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
    )
    _create_index_if_missing("idx_hitl_org", "hitl_escalations", ["organization_id"])
    _create_index_if_missing("idx_hitl_status", "hitl_escalations", ["organization_id", "status"])
    _create_index_if_missing("idx_hitl_created_at", "hitl_escalations", ["created_at"])

    # 7. ingestion_jobs
    _create_table_if_missing(
        existing_tables,
        "ingestion_jobs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("filename", sa.String(length=500), nullable=False),
        sa.Column("relative_path", sa.String(length=1000), nullable=True),
        sa.Column("document_type", sa.String(length=100), nullable=False),
        sa.Column("source_family", sa.String(length=50), nullable=True),
        sa.Column("source_intent", sa.String(length=50), nullable=True),
        sa.Column("provider", sa.String(length=50), nullable=True),
        sa.Column("use_mock", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("stage", sa.String(length=30), nullable=False),
        sa.Column("progress_percent", sa.Integer(), nullable=False),
        sa.Column("units_total", sa.Integer(), nullable=False),
        sa.Column("units_completed", sa.Integer(), nullable=False),
        sa.Column("chunks_total", sa.Integer(), nullable=False),
        sa.Column("chunks_completed", sa.Integer(), nullable=False),
        sa.Column("claims_extracted", sa.Integer(), nullable=False),
        sa.Column("claims_quarantined", sa.Integer(), nullable=False),
        sa.Column("checkpoint_data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("max_retries", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_ingestion_jobs_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["document_version_id"],
            ["document_versions.id"],
            name="fk_ingestion_jobs_doc_version",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_ingestion_jobs_org",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_ingestion_jobs_user",
            ondelete="SET NULL",
        ),
    )
    _create_index_if_missing("idx_ingestion_jobs_doc", "ingestion_jobs", ["document_id"])
    _create_index_if_missing("idx_ingestion_jobs_batch", "ingestion_jobs", ["batch_id"])
    _create_index_if_missing("idx_ingestion_jobs_org_hash", "ingestion_jobs", ["organization_id", "content_hash"])
    _create_index_if_missing("idx_ingestion_jobs_status", "ingestion_jobs", ["status"])

    # 8. webhook_subscriptions (pre-PQ4-B VARCHAR(255); m1a2b3c4d5e6 expands to TEXT & encrypts)
    _create_table_if_missing(
        existing_tables,
        "webhook_subscriptions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("url", sa.String(length=1000), nullable=False),
        sa.Column("channel_type", sa.String(length=50), nullable=False),
        sa.Column("min_liability_threshold_usd", sa.Float(), nullable=False),
        sa.Column("trigger_on_block", sa.Boolean(), nullable=False),
        sa.Column("trigger_on_review", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("secret_token", sa.String(length=255), nullable=True),
        sa.Column("last_triggered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status_code", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
    )
    _create_index_if_missing("idx_webhooks_organization", "webhook_subscriptions", ["organization_id"])
    _create_index_if_missing("idx_webhooks_active", "webhook_subscriptions", ["organization_id", "is_active"])

    # 9. webhook_dispatch_logs (pre-PQ4-B baseline; m1a2b3c4d5e6 adds event_id/attempt_number/delivery_status)
    _create_table_if_missing(
        existing_tables,
        "webhook_dispatch_logs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("webhook_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_type", sa.String(length=50), nullable=False),
        sa.Column("liability_prevented_usd", sa.Float(), nullable=False),
        sa.Column("actor_id", sa.String(length=100), nullable=False),
        sa.Column("verdict", sa.String(length=50), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=True),
        sa.Column("response_body", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.ForeignKeyConstraint(["webhook_id"], ["webhook_subscriptions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
    )
    _create_index_if_missing("idx_dispatch_webhook", "webhook_dispatch_logs", ["webhook_id"])
    _create_index_if_missing("idx_dispatch_org", "webhook_dispatch_logs", ["organization_id"])
    _create_index_if_missing("idx_dispatch_created_at", "webhook_dispatch_logs", ["created_at"])

    created = [name for name in MISSING_CORE_TABLES if name not in existing_tables_before]
    preserved = [name for name in MISSING_CORE_TABLES if name in existing_tables_before]
    created_indexes = [name for name, _ in MISSING_CORE_INDEXES if name not in existing_indexes_before]
    preserved_indexes = [name for name, _ in MISSING_CORE_INDEXES if name in existing_indexes_before]

    token = secrets.token_hex(16)
    for table_name in created:
        t_row = _fetch_table_identity(bind, schema, table_name, include_definition=True)
        if t_row is None or not t_row.get("pk_index_name"):
            raise RuntimeError(f"TR-013 failed to locate primary key index for created table '{table_name}'")
        _set_object_comment(
            "INDEX",
            schema,
            t_row["pk_index_name"],
            _table_comment_token(token, schema, table_name),
        )
    for index_name in created_indexes:
        table_name = _INDEX_TO_TABLE[index_name]
        _set_object_comment(
            "INDEX",
            schema,
            index_name,
            _index_comment_token(token, schema, index_name, table_name),
        )

    table_identities: dict[str, dict[str, Any]] = {}
    for table_name in created:
        ident = _fetch_table_identity(bind, schema, table_name, include_definition=True)
        if ident is None or ident["relkind"] != "r" or ident["relfilenode"] == 0:
            raise RuntimeError(f"TR-013 failed to record created table identity for '{table_name}'")
        table_identities[table_name] = ident

    preserved_table_identities: dict[str, dict[str, Any]] = {}
    for table_name in preserved:
        ident = _fetch_table_identity(bind, schema, table_name, include_definition=False)
        if ident is None or ident["relkind"] != "r" or ident["relfilenode"] == 0:
            raise RuntimeError(f"TR-013 failed to record preserved table identity for '{table_name}'")
        preserved_table_identities[table_name] = ident

    index_identities: dict[str, dict[str, Any]] = {}
    for index_name in created_indexes:
        ident = _fetch_index_identity(bind, schema, index_name)
        expected_table = _INDEX_TO_TABLE[index_name]
        if (
            ident is None
            or ident["relkind"] != "i"
            or ident["index_relfilenode"] == 0
            or ident["table_name"] != expected_table
            or ident["table_schema"] != schema
            or ident["table_oid"] is None
        ):
            raise RuntimeError(
                f"TR-013 failed to record created index identity for '{index_name}' on '{expected_table}'"
            )
        index_identities[index_name] = ident

    payload = {
        "revision": revision,
        "schema": schema,
        "database_name": db_identity["database_name"],
        "database_oid": db_identity["database_oid"],
        "system_identifier": db_identity["system_identifier"],
        "token": token,
        "created": created,
        "preserved": preserved,
        "created_indexes": created_indexes,
        "preserved_indexes": preserved_indexes,
        "prior_comment": prior_version_comment,
        "table_identities": table_identities,
        "preserved_table_identities": preserved_table_identities,
        "index_identities": index_identities,
    }
    _set_alembic_version_comment(schema, _encode_ownership(payload))


def downgrade() -> None:
    bind = op.get_bind()
    ownership = _decode_ownership(_alembic_version_comment(bind))
    expected_schema = ownership["schema"]
    current_schema = _current_schema(bind)
    if current_schema != expected_schema:
        raise RuntimeError(
            f"TR-013 f7 schema mismatch (recorded '{expected_schema}', current '{current_schema}'); "
            "refusing downgrade. Restore the pre-f7a1b5c4d326 backup."
        )

    db_identity = _current_database_identity(bind)
    if (
        db_identity["database_name"] != ownership["database_name"]
        or db_identity["database_oid"] != ownership["database_oid"]
        or (
            ownership["system_identifier"] is not None
            and db_identity["system_identifier"] != ownership["system_identifier"]
        )
    ):
        raise RuntimeError(
            "TR-013 f7 database/cluster identity changed (possible restore/clone); "
            "refusing automated downgrade. Restore the pre-f7a1b5c4d326 backup."
        )

    created = set(ownership["created"])
    preserved = set(ownership["preserved"])
    created_indexes = set(ownership["created_indexes"])
    table_identities = ownership["table_identities"]
    preserved_table_identities = ownership["preserved_table_identities"]
    index_identities = ownership["index_identities"]

    # Lock alembic_version first to prevent concurrent revision changes during validation + DDL.
    op.execute(sa.text(f"LOCK TABLE {_quote_ident(expected_schema)}.{_quote_ident('alembic_version')} IN SHARE ROW EXCLUSIVE MODE"))

    # Pre-check existence before acquiring ACCESS EXCLUSIVE locks so missing objects report cleanly.
    existing_tables = set(
        bind.execute(
            sa.text(
                "SELECT c.relname FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = :schema AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"
            ),
            {"schema": expected_schema},
        ).scalars()
    )
    missing = set(MISSING_CORE_TABLES) - existing_tables
    if missing:
        raise RuntimeError(
            "TR-013 f7 ownership record names missing historical tables; refusing partial downgrade: "
            + ", ".join(sorted(missing))
        )

    # Hold ACCESS EXCLUSIVE locks on all tables that will be dropped or have owned indexes dropped,
    # in deterministic sorted order to prevent deadlocks and close validation-to-DROP races.
    preserved_with_created_indexes = {
        _INDEX_TO_TABLE[idx] for idx in created_indexes if _INDEX_TO_TABLE[idx] in preserved
    }
    lock_tables = sorted(created | preserved_with_created_indexes)
    for table_name in lock_tables:
        op.execute(
            sa.text(
                f"LOCK TABLE {_quote_ident(expected_schema)}.{_quote_ident(table_name)} "
                "IN ACCESS EXCLUSIVE MODE"
            )
        )

    # Validate exact catalog identity for EVERY migration-created table BEFORE any DROP.
    for table_name in MISSING_CORE_TABLES:
        if table_name in created:
            expected_t = table_identities[table_name]
            actual_t = _fetch_table_identity(bind, expected_schema, table_name, include_definition=True)
            if actual_t is None:
                raise RuntimeError(
                    f"TR-013 f7 owned table '{table_name}' is missing; refusing downgrade"
                )
            for field in (
                "oid",
                "relfilenode",
                "relkind",
                "schema",
                "name",
                "def_sha256",
                "pk_index_oid",
                "pk_index_relfilenode",
                "pk_index_name",
                "pk_comment",
            ):
                if actual_t.get(field) != expected_t.get(field):
                    raise RuntimeError(
                        f"TR-013 f7 table identity mismatch for '{table_name}' ({field}); "
                        "refusing downgrade to protect possible replacement/altered object. "
                        "Restore the pre-f7a1b5c4d326 backup."
                    )
        else:
            expected_p = preserved_table_identities[table_name]
            actual_p = _fetch_table_identity(bind, expected_schema, table_name, include_definition=False)
            if actual_p is None:
                raise RuntimeError(
                    f"TR-013 f7 preserved table '{table_name}' is missing; refusing downgrade"
                )
            if table_name in preserved_with_created_indexes:
                for field in ("oid", "relfilenode", "relkind", "schema", "name"):
                    if actual_p.get(field) != expected_p.get(field):
                        raise RuntimeError(
                            f"TR-013 f7 preserved table identity mismatch for '{table_name}' ({field}); "
                            "refusing downgrade. Restore the pre-f7a1b5c4d326 backup."
                        )

    # Validate exact catalog identity & owning table link for EVERY migration-created index BEFORE any DROP.
    existing_indexes = set(
        bind.execute(
            sa.text("SELECT indexname FROM pg_indexes WHERE schemaname = :schema"),
            {"schema": expected_schema},
        ).scalars()
    )
    missing_indexes = {name for name, _ in MISSING_CORE_INDEXES} - existing_indexes
    if missing_indexes:
        raise RuntimeError(
            "TR-013 f7 ownership record names missing historical indexes; refusing partial downgrade: "
            + ", ".join(sorted(missing_indexes))
        )

    for index_name, table_name in MISSING_CORE_INDEXES:
        if index_name in created_indexes:
            expected_i = index_identities[index_name]
            actual_i = _fetch_index_identity(bind, expected_schema, index_name)
            if actual_i is None:
                raise RuntimeError(
                    f"TR-013 f7 owned index '{index_name}' is missing; refusing downgrade"
                )
            for field in (
                "index_oid",
                "index_relfilenode",
                "relkind",
                "schema",
                "name",
                "is_unique",
                "access_method",
                "table_oid",
                "table_schema",
                "table_name",
                "indexdef_sha256",
                "comment",
            ):
                if actual_i.get(field) != expected_i.get(field):
                    raise RuntimeError(
                        f"TR-013 f7 index identity mismatch for '{index_name}' ({field}); "
                        "refusing downgrade to protect possible replacement/moved object. "
                        "Restore the pre-f7a1b5c4d326 backup."
                    )

    # All identity checks succeeded under locks. Now drop ONLY verified migration-owned objects
    # via atomic PL/pgSQL blocks asserting exact pre-drop identity and post-drop OID removal.
    for table_name in reversed(MISSING_CORE_TABLES):
        if table_name in created:
            _drop_table_verified(expected_schema, table_name, table_identities[table_name])

    for index_name, table_name in reversed(MISSING_CORE_INDEXES):
        if index_name in created_indexes and table_name not in created:
            _drop_index_verified(expected_schema, index_name, index_identities[index_name])

    # Restore any pre-existing Alembic table comment after removing our marker.
    _set_alembic_version_comment(expected_schema, ownership["prior_comment"])
