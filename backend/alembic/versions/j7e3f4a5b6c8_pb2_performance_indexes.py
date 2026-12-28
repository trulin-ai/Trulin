"""Performance Batch 2: missing FK and composite sort indexes.

Revision ID: j7e3f4a5b6c8
Revises: i6d2e3f4a5b7
Create Date: 2026-12-28 17:20:00.000000

Safety & Deployment notes:
- Before accepting any pre-existing index on upgrade or dropping any index on
  downgrade, this migration inspects PostgreSQL system catalogs (`pg_class`,
  `pg_namespace`, `pg_index`, `pg_am`, `pg_attribute`, `pg_opclass`,
  `pg_collation`) and requires an exact match on schema, object kind, table
  ownership, access method, uniqueness, primary/exclusion flags, expressions,
  predicates, included columns, ordered key columns, key attribute types,
  operator classes (schema-qualified name + default flag), collations
  (`InvalidOid`/0 for non-collatable keys, column-default or explicit qualified
  collation for collatable keys), sort directions, NULL ordering, validity,
  readiness, and liveness. Mismatches fail closed with an actionable
  `RuntimeError` without replacing or removing the existing object.
- Fresh installs pass through historical migration
  `f7a1b5c4d326_add_missing_core_tables.py`, which invokes
  `Base.metadata.create_all()` using the current SQLAlchemy models; that
  pre-creates `idx_decision_evaluations_org_created_id` and
  `idx_activity_org_created_id` with exact PB2 definitions. Upgrade accepts
  those exact matches; downgrade validates and drops all 10 PB2 definitions to
  restore the historical `i6d2e3f4a5b7` schema.
- Transactional DDL limitation: this migration uses ordinary transactional
  `CREATE INDEX` statements compatible with Alembic test and fresh installs.
  It is NOT approved for direct execution against large live production tables
  because PostgreSQL transactional index builds take a `SHARE` lock that blocks
  concurrent writes. See `docs/PERFORMANCE_BATCH_2_IMPLEMENTATION.md` for the
  controlled `CREATE INDEX CONCURRENTLY` rollout, invalid-index recovery, and
  normal `alembic upgrade j7e3f4a5b6c8` procedure (never manual `alembic stamp`).
"""

from dataclasses import dataclass
from typing import Any, Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "j7e3f4a5b6c8"
down_revision: Union[str, Sequence[str], None] = "i6d2e3f4a5b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# PostgreSQL btree pg_index.indoption bit flags (src/include/catalog/pg_index.h)
INDOPTION_DESC = 0x0001
INDOPTION_NULLS_FIRST = 0x0002


@dataclass(frozen=True)
class IndexColumnSpec:
    name: str
    data_type: str
    opclass: str
    # None => non-collatable (expect indcollation OID == 0 / InvalidOid)
    # "default" => collatable column using its own attcollation (e.g. database default)
    # "<schema>.<collname>" => explicit qualified collation match
    collation: str | None = None
    opclass_is_default: bool = True
    desc: bool = False
    nulls_first: bool = False

    def ddl_element(self) -> Union[str, sa.TextClause]:
        if self.desc and self.nulls_first:
            return sa.text(f"{self.name} DESC")
        if self.desc and not self.nulls_first:
            return sa.text(f"{self.name} DESC NULLS LAST")
        if not self.desc and self.nulls_first:
            return sa.text(f"{self.name} ASC NULLS FIRST")
        return self.name


@dataclass(frozen=True)
class PB2IndexSpec:
    name: str
    table: str
    columns: tuple[IndexColumnSpec, ...]
    access_method: str = "btree"
    unique: bool = False
    predicate: str | None = None
    included_columns: tuple[str, ...] = ()

    def create_elements(self) -> list[Union[str, sa.TextClause]]:
        return [col.ddl_element() for col in self.columns]


def _uuid_col(name: str) -> IndexColumnSpec:
    return IndexColumnSpec(name=name, data_type="uuid", opclass="pg_catalog.uuid_ops", collation=None)


def _timestamptz_desc_col(name: str) -> IndexColumnSpec:
    return IndexColumnSpec(
        name=name,
        data_type="timestamp with time zone",
        opclass="pg_catalog.timestamptz_ops",
        collation=None,
        desc=True,
        nulls_first=True,
    )


def _enum_col(name: str, enum_type: str) -> IndexColumnSpec:
    return IndexColumnSpec(name=name, data_type=enum_type, opclass="pg_catalog.enum_ops", collation=None)


# Canonical specification matching the 7 SQLAlchemy model __table_args__ definitions.
# All 10 PB2 index key columns are non-collatable (uuid, timestamptz, enum) with default btree opclasses.
PB2_INDEX_SPECS: tuple[PB2IndexSpec, ...] = (
    PB2IndexSpec("idx_claim_evidence_claim_id", "claim_evidence", (_uuid_col("claim_id"),)),
    PB2IndexSpec("idx_claim_evidence_document_id", "claim_evidence", (_uuid_col("document_id"),)),
    PB2IndexSpec("idx_claim_validity_claim_id", "claim_validity", (_uuid_col("claim_id"),)),
    PB2IndexSpec(
        "idx_claims_org_created_id",
        "claims",
        (
            _uuid_col("organization_id"),
            _timestamptz_desc_col("created_at"),
            _uuid_col("id"),
        ),
    ),
    PB2IndexSpec(
        "idx_claims_org_status_created_id",
        "claims",
        (
            _uuid_col("organization_id"),
            _enum_col("status", "claim_status"),
            _timestamptz_desc_col("created_at"),
            _uuid_col("id"),
        ),
    ),
    PB2IndexSpec(
        "idx_documents_org_status_created_id",
        "documents",
        (
            _uuid_col("organization_id"),
            _enum_col("status", "record_status"),
            _timestamptz_desc_col("created_at"),
            _uuid_col("id"),
        ),
    ),
    PB2IndexSpec(
        "idx_documents_org_folder_updated_id",
        "documents",
        (
            _uuid_col("organization_id"),
            _uuid_col("folder_id"),
            _timestamptz_desc_col("updated_at"),
            _uuid_col("id"),
        ),
    ),
    PB2IndexSpec(
        "idx_conflicts_status_created_id",
        "claim_conflicts",
        (
            _enum_col("resolution_status", "conflict_status"),
            _timestamptz_desc_col("created_at"),
            _uuid_col("id"),
        ),
    ),
    PB2IndexSpec(
        "idx_decision_evaluations_org_created_id",
        "decision_evaluations",
        (
            _uuid_col("organization_id"),
            _timestamptz_desc_col("created_at"),
            _uuid_col("id"),
        ),
    ),
    PB2IndexSpec(
        "idx_activity_org_created_id",
        "user_activity_logs",
        (
            _uuid_col("organization_id"),
            _timestamptz_desc_col("created_at"),
            _uuid_col("id"),
        ),
    ),
)

_CATALOG_QUERY = sa.text(
    """
    SELECT
        current_schema() AS current_schema_name,
        in_.nspname AS index_schema,
        ic.relname AS index_name,
        ic.relkind::text AS relkind,
        tn.nspname AS table_schema,
        tc.relname AS table_name,
        am.amname AS access_method,
        i.indisunique AS is_unique,
        i.indisprimary AS is_primary,
        i.indisexclusion AS is_exclusion,
        i.indisvalid AS is_valid,
        i.indisready AS is_ready,
        i.indislive AS is_live,
        i.indnkeyatts AS n_key_atts,
        i.indnatts AS n_atts,
        pg_get_expr(i.indexprs, i.indrelid) AS expressions_sql,
        pg_get_expr(i.indpred, i.indrelid) AS predicate_sql,
        i.indkey::smallint[] AS indkey_arr,
        i.indoption::smallint[] AS indoption_arr,
        COALESCE(
            (
                SELECT array_agg(a.attname::text ORDER BY k.ord)
                FROM unnest(i.indkey::smallint[]) WITH ORDINALITY AS k(attnum, ord)
                LEFT JOIN pg_attribute a
                  ON a.attrelid = i.indrelid
                 AND a.attnum = k.attnum
                 AND NOT a.attisdropped
            ),
            ARRAY[]::text[]
        ) AS col_names,
        COALESCE(
            (
                SELECT array_agg(format_type(a.atttypid, a.atttypmod)::text ORDER BY k.ord)
                FROM unnest(i.indkey::smallint[]) WITH ORDINALITY AS k(attnum, ord)
                LEFT JOIN pg_attribute a
                  ON a.attrelid = i.indrelid
                 AND a.attnum = k.attnum
                 AND NOT a.attisdropped
            ),
            ARRAY[]::text[]
        ) AS col_types,
        COALESCE(
            (
                SELECT array_agg(
                    CASE WHEN opc.oid IS NULL THEN NULL ELSE opcn.nspname || '.' || opc.opcname END
                    ORDER BY c.ord
                )
                FROM unnest(i.indclass::oid[]) WITH ORDINALITY AS c(opcoid, ord)
                LEFT JOIN pg_opclass opc ON opc.oid = c.opcoid
                LEFT JOIN pg_namespace opcn ON opcn.oid = opc.opcnamespace
            ),
            ARRAY[]::text[]
        ) AS col_opclasses,
        COALESCE(
            (
                SELECT array_agg(COALESCE(opc.opcdefault, FALSE) ORDER BY c.ord)
                FROM unnest(i.indclass::oid[]) WITH ORDINALITY AS c(opcoid, ord)
                LEFT JOIN pg_opclass opc ON opc.oid = c.opcoid
            ),
            ARRAY[]::boolean[]
        ) AS col_opclass_defaults,
        COALESCE(
            (
                SELECT array_agg(cl.colloid::bigint ORDER BY cl.ord)
                FROM unnest(i.indcollation::oid[]) WITH ORDINALITY AS cl(colloid, ord)
            ),
            ARRAY[]::bigint[]
        ) AS col_collation_oids,
        COALESCE(
            (
                SELECT array_agg(
                    CASE
                        WHEN cl.colloid = 0 OR col.oid IS NULL THEN NULL
                        ELSE coln.nspname || '.' || col.collname
                    END
                    ORDER BY cl.ord
                )
                FROM unnest(i.indcollation::oid[]) WITH ORDINALITY AS cl(colloid, ord)
                LEFT JOIN pg_collation col ON col.oid = cl.colloid
                LEFT JOIN pg_namespace coln ON coln.oid = col.collnamespace
            ),
            ARRAY[]::text[]
        ) AS col_collations,
        COALESCE(
            (
                SELECT array_agg(COALESCE(a.attcollation, 0)::bigint ORDER BY k.ord)
                FROM unnest(i.indkey::smallint[]) WITH ORDINALITY AS k(attnum, ord)
                LEFT JOIN pg_attribute a
                  ON a.attrelid = i.indrelid
                 AND a.attnum = k.attnum
                 AND NOT a.attisdropped
            ),
            ARRAY[]::bigint[]
        ) AS col_att_collation_oids
    FROM pg_class ic
    JOIN pg_namespace in_ ON in_.oid = ic.relnamespace
    LEFT JOIN pg_index i ON i.indexrelid = ic.oid
    LEFT JOIN pg_class tc ON tc.oid = i.indrelid
    LEFT JOIN pg_namespace tn ON tn.oid = tc.relnamespace
    LEFT JOIN pg_am am ON am.oid = ic.relam
    WHERE in_.nspname = current_schema()
      AND ic.relname = :index_name
    """
)


def fetch_index_catalog_state(bind: sa.engine.Connection, index_name: str) -> dict[str, Any] | None:
    row = bind.execute(_CATALOG_QUERY, {"index_name": index_name}).mappings().first()
    if row is None:
        return None
    return dict(row)


def validate_index_catalog_state(spec: PB2IndexSpec, state: dict[str, Any]) -> list[str]:
    """Return a list of exact definition mismatches; empty list means exact PB2 match."""
    mismatches: list[str] = []
    expected_schema = state.get("current_schema_name")

    if state.get("index_schema") != expected_schema:
        mismatches.append(f"index_schema expected={expected_schema!r} actual={state.get('index_schema')!r}")
    if state.get("relkind") != "i":
        mismatches.append(f"relkind expected='i' actual={state.get('relkind')!r}")
        return mismatches

    if state.get("table_schema") != expected_schema:
        mismatches.append(f"table_schema expected={expected_schema!r} actual={state.get('table_schema')!r}")
    if state.get("table_name") != spec.table:
        mismatches.append(f"table_name expected={spec.table!r} actual={state.get('table_name')!r}")
    if state.get("access_method") != spec.access_method:
        mismatches.append(f"access_method expected={spec.access_method!r} actual={state.get('access_method')!r}")
    if bool(state.get("is_unique")) != spec.unique:
        mismatches.append(f"is_unique expected={spec.unique!r} actual={state.get('is_unique')!r}")
    if bool(state.get("is_primary")):
        mismatches.append("is_primary expected=False actual=True")
    if bool(state.get("is_exclusion")):
        mismatches.append("is_exclusion expected=False actual=True")
    if not bool(state.get("is_valid")):
        mismatches.append(f"is_valid expected=True actual={state.get('is_valid')!r}")
    if not bool(state.get("is_ready")):
        mismatches.append(f"is_ready expected=True actual={state.get('is_ready')!r}")
    if not bool(state.get("is_live")):
        mismatches.append(f"is_live expected=True actual={state.get('is_live')!r}")

    expressions_sql = state.get("expressions_sql")
    if expressions_sql is not None:
        mismatches.append(f"expressions expected=None actual={expressions_sql!r}")

    predicate_sql = state.get("predicate_sql")
    if predicate_sql != spec.predicate:
        mismatches.append(f"predicate expected={spec.predicate!r} actual={predicate_sql!r}")

    indkey = list(state.get("indkey_arr") or ())
    indoption = list(state.get("indoption_arr") or ())
    col_names = list(state.get("col_names") or ())
    col_types = list(state.get("col_types") or ())
    col_opclasses = list(state.get("col_opclasses") or ())
    col_opclass_defaults = list(state.get("col_opclass_defaults") or ())
    col_collation_oids = list(state.get("col_collation_oids") or ())
    col_collations = list(state.get("col_collations") or ())
    col_att_collation_oids = list(state.get("col_att_collation_oids") or ())
    n_key = int(state.get("n_key_atts") or 0)
    n_atts = int(state.get("n_atts") or 0)

    expected_key_count = len(spec.columns)
    expected_inc_count = len(spec.included_columns)
    if n_key != expected_key_count:
        mismatches.append(f"n_key_atts expected={expected_key_count} actual={n_key}")
    if n_atts != expected_key_count + expected_inc_count:
        mismatches.append(f"n_atts expected={expected_key_count + expected_inc_count} actual={n_atts}")
    if any(k == 0 for k in indkey[:n_key]):
        mismatches.append(f"indkey contains expression slot(s) actual={indkey!r}")

    actual_key_cols = tuple(col_names[:n_key])
    expected_key_cols = tuple(c.name for c in spec.columns)
    if actual_key_cols != expected_key_cols:
        mismatches.append(f"key_columns expected={expected_key_cols!r} actual={actual_key_cols!r}")
    else:
        for idx, col_spec in enumerate(spec.columns):
            opt = int(indoption[idx]) if idx < len(indoption) else -1
            actual_desc = bool(opt & INDOPTION_DESC)
            actual_nulls_first = bool(opt & INDOPTION_NULLS_FIRST)
            if actual_desc != col_spec.desc or actual_nulls_first != col_spec.nulls_first:
                mismatches.append(
                    f"column[{idx}] {col_spec.name!r} sort expected=(desc={col_spec.desc}, nulls_first={col_spec.nulls_first}) "
                    f"actual=(desc={actual_desc}, nulls_first={actual_nulls_first}, indoption={opt})"
                )

            actual_type = col_types[idx] if idx < len(col_types) else None
            if actual_type != col_spec.data_type:
                mismatches.append(
                    f"column[{idx}] {col_spec.name!r} data_type expected={col_spec.data_type!r} actual={actual_type!r}"
                )

            actual_opclass = col_opclasses[idx] if idx < len(col_opclasses) else None
            actual_opc_default = bool(col_opclass_defaults[idx]) if idx < len(col_opclass_defaults) else None
            if actual_opclass != col_spec.opclass or actual_opc_default != col_spec.opclass_is_default:
                mismatches.append(
                    f"column[{idx}] {col_spec.name!r} opclass expected=({col_spec.opclass!r}, default={col_spec.opclass_is_default}) "
                    f"actual=({actual_opclass!r}, default={actual_opc_default})"
                )

            actual_coll_oid = int(col_collation_oids[idx]) if idx < len(col_collation_oids) else -1
            actual_coll_name = col_collations[idx] if idx < len(col_collations) else None
            att_coll_oid = int(col_att_collation_oids[idx]) if idx < len(col_att_collation_oids) else -1
            if col_spec.collation is None:
                if actual_coll_oid != 0 or att_coll_oid != 0:
                    mismatches.append(
                        f"column[{idx}] {col_spec.name!r} collation expected=InvalidOid(0) "
                        f"actual=(indcollation_oid={actual_coll_oid}, name={actual_coll_name!r}, attcollation_oid={att_coll_oid})"
                    )
            elif col_spec.collation == "default":
                if actual_coll_oid != att_coll_oid:
                    mismatches.append(
                        f"column[{idx}] {col_spec.name!r} collation expected=column_default(oid={att_coll_oid}) "
                        f"actual=(indcollation_oid={actual_coll_oid}, name={actual_coll_name!r})"
                    )
            else:
                if actual_coll_oid == 0 or actual_coll_name != col_spec.collation:
                    mismatches.append(
                        f"column[{idx}] {col_spec.name!r} collation expected={col_spec.collation!r} "
                        f"actual=(indcollation_oid={actual_coll_oid}, name={actual_coll_name!r})"
                    )

    actual_inc_cols = tuple(col_names[n_key:n_atts])
    if actual_inc_cols != spec.included_columns:
        mismatches.append(f"included_columns expected={spec.included_columns!r} actual={actual_inc_cols!r}")

    return mismatches


def _require_exact_match(spec: PB2IndexSpec, state: dict[str, Any], phase: str) -> None:
    mismatches = validate_index_catalog_state(spec, state)
    if mismatches:
        detail = "; ".join(mismatches)
        raise RuntimeError(
            f"PB2 migration {phase} refused to accept/modify conflicting object {spec.name!r} "
            f"(expected on table {spec.table!r}): {detail}. "
            "Resolve the schema collision manually before retrying; no existing object was altered or dropped."
        )


def ensure_pb2_index(bind: sa.engine.Connection, spec: PB2IndexSpec) -> str:
    """Create the index if absent, or accept an existing index only on exact catalog match."""
    existing = fetch_index_catalog_state(bind, spec.name)
    if existing is not None:
        _require_exact_match(spec, existing, phase="upgrade")
        return "accepted_existing"

    op.create_index(
        spec.name,
        spec.table,
        spec.create_elements(),
        unique=spec.unique,
    )
    created = fetch_index_catalog_state(bind, spec.name)
    if created is None:
        raise RuntimeError(f"PB2 migration upgrade created {spec.name!r} on {spec.table!r}, but it is absent from pg_catalog.")
    _require_exact_match(spec, created, phase="upgrade_post_create")
    return "created"


def drop_pb2_index_if_exact(bind: sa.engine.Connection, spec: PB2IndexSpec) -> str:
    """Drop the index only if it is absent (no-op) or matches the exact PB2 catalog definition."""
    existing = fetch_index_catalog_state(bind, spec.name)
    if existing is None:
        return "absent"

    _require_exact_match(spec, existing, phase="downgrade")
    op.drop_index(spec.name, table_name=spec.table)
    return "dropped"


def upgrade() -> None:
    bind = op.get_bind()
    for spec in PB2_INDEX_SPECS:
        ensure_pb2_index(bind, spec)


def downgrade() -> None:
    bind = op.get_bind()
    for spec in reversed(PB2_INDEX_SPECS):
        drop_pb2_index_if_exact(bind, spec)
