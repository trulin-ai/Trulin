"""Persisted PostgreSQL regressions for Performance Batch 2 (indexes, decision_scope, audit, conflicts)."""

from __future__ import annotations

import hashlib
import importlib.util
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, inspect, select, text

from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import ConflictStatus, RecordStatus, UserRole
from app.db.models.claim import Claim
from app.db.models.claim_conflict import ClaimConflict
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.claim_trust_score import ClaimTrustScore
from app.db.models.claim_validity import ClaimValidity
from app.db.models.data_source import DataSource
from app.db.models.decision_evaluation import DecisionEvaluation
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User
from app.db.repositories.claim_repository import scoped_claim_ids
from app.db.repositories.conflict_repository import ConflictRepository
from app.main import app

pytestmark = pytest.mark.asyncio


def _load_pb2_migration():
    path = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "j7e3f4a5b6c8_pb2_performance_indexes.py"
    spec = importlib.util.spec_from_file_location("pb2_migration_j7e3f4a5b6c8", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def test_pb2_indexes_present_in_pg_catalog():
    mig = _load_pb2_migration()

    def _verify(sync_conn):
        for spec in mig.PB2_INDEX_SPECS:
            state = mig.fetch_index_catalog_state(sync_conn, spec.name)
            assert state is not None, f"Missing PB2 index in pg_catalog: {spec.name}"
            mismatches = mig.validate_index_catalog_state(spec, state)
            assert not mismatches, f"PB2 index {spec.name} mismatch: {mismatches}"

    async with AsyncSessionLocal() as db:
        conn = await db.connection()
        await conn.run_sync(_verify)


def test_pb2_index_validator_rejects_invalid_unready_unlive_states():
    mig = _load_pb2_migration()
    spec = mig.PB2_INDEX_SPECS[0]
    base_state = {
        "current_schema_name": "public",
        "index_schema": "public",
        "index_name": spec.name,
        "relkind": "i",
        "table_schema": "public",
        "table_name": spec.table,
        "access_method": "btree",
        "is_unique": False,
        "is_primary": False,
        "is_exclusion": False,
        "is_valid": True,
        "is_ready": True,
        "is_live": True,
        "n_key_atts": 1,
        "n_atts": 1,
        "expressions_sql": None,
        "predicate_sql": None,
        "indkey_arr": [2],
        "indoption_arr": [0],
        "col_names": ["claim_id"],
        "col_types": ["uuid"],
        "col_opclasses": ["pg_catalog.uuid_ops"],
        "col_opclass_defaults": [True],
        "col_collation_oids": [0],
        "col_collations": [None],
        "col_att_collation_oids": [0],
    }
    assert mig.validate_index_catalog_state(spec, base_state) == []
    for flag, expected_msg in (
        ("is_valid", "is_valid expected=True actual=False"),
        ("is_ready", "is_ready expected=True actual=False"),
        ("is_live", "is_live expected=True actual=False"),
    ):
        bad = dict(base_state)
        bad[flag] = False
        assert expected_msg in mig.validate_index_catalog_state(spec, bad)

    # Non-collatable uuid key must reject any non-zero collation OID.
    bad_coll = dict(base_state)
    bad_coll["col_collation_oids"] = [950]
    bad_coll["col_collations"] = ["pg_catalog.C"]
    assert any("InvalidOid(0)" in m for m in mig.validate_index_catalog_state(spec, bad_coll))

    # Non-default opclass flag must be rejected even if the qualified name matched.
    bad_opc = dict(base_state)
    bad_opc["col_opclass_defaults"] = [False]
    assert any("opclass" in m for m in mig.validate_index_catalog_state(spec, bad_opc))


async def test_pb2_migration_collision_handling_in_isolated_schema():
    mig = _load_pb2_migration()
    schema = f"pb2_mig_test_{uuid.uuid4().hex[:10]}"
    claims_spec = next(s for s in mig.PB2_INDEX_SPECS if s.name == "idx_claims_org_created_id")
    ev_spec = next(s for s in mig.PB2_INDEX_SPECS if s.name == "idx_claim_evidence_claim_id")

    def _run_with_ops(sync_conn, fn):
        ctx = MigrationContext.configure(sync_conn)
        orig_op = mig.op
        mig.op = Operations(ctx)
        try:
            return fn(sync_conn)
        finally:
            mig.op = orig_op

    def _reset_schema(sync_conn):
        sync_conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        sync_conn.execute(text(f"CREATE SCHEMA {schema}"))
        sync_conn.execute(text(f"SET LOCAL search_path TO {schema}"))
        for stmt in (
            """
            CREATE TABLE claims (
                id uuid PRIMARY KEY,
                organization_id uuid NOT NULL,
                status text NOT NULL,
                created_at timestamptz NOT NULL
            )
            """,
            """
            CREATE TABLE claim_evidence (
                id uuid PRIMARY KEY,
                claim_id uuid NOT NULL,
                document_id uuid NOT NULL
            )
            """,
            """
            CREATE TABLE unrelated_table (
                id uuid PRIMARY KEY,
                organization_id uuid NOT NULL,
                created_at timestamptz NOT NULL
            )
            """,
            "CREATE INDEX idx_unrelated_keep ON claims (status)",
            "INSERT INTO claims VALUES (gen_random_uuid(), gen_random_uuid(), 'active', now())",
            "INSERT INTO unrelated_table VALUES (gen_random_uuid(), gen_random_uuid(), now())",
        ):
            sync_conn.execute(text(stmt))

    def _verify_unrelated_and_data(sync_conn):
        assert mig.fetch_index_catalog_state(sync_conn, "idx_unrelated_keep") is not None
        assert sync_conn.execute(text("SELECT count(*) FROM claims")).scalar_one() == 1
        assert sync_conn.execute(text("SELECT count(*) FROM unrelated_table")).scalar_one() == 1

    collision_cases = [
        ("wrong_columns", "CREATE INDEX idx_claims_org_created_id ON claims (organization_id, status, id)", "key_columns"),
        ("wrong_column_order", "CREATE INDEX idx_claims_org_created_id ON claims (created_at DESC, organization_id, id)", "key_columns"),
        ("wrong_sort_dir", "CREATE INDEX idx_claims_org_created_id ON claims (organization_id, created_at ASC, id)", "sort expected"),
        ("wrong_nulls_order", "CREATE INDEX idx_claims_org_created_id ON claims (organization_id, created_at DESC NULLS LAST, id)", "nulls_first"),
        ("wrong_table", "CREATE INDEX idx_claims_org_created_id ON unrelated_table (organization_id, created_at DESC, id)", "table_name"),
        ("wrong_uniqueness", "CREATE UNIQUE INDEX idx_claims_org_created_id ON claims (organization_id, created_at DESC, id)", "is_unique"),
        ("wrong_predicate", "CREATE INDEX idx_claims_org_created_id ON claims (organization_id, created_at DESC, id) WHERE status = 'active'", "predicate"),
        ("unexpected_include", "CREATE INDEX idx_claims_org_created_id ON claims (organization_id, created_at DESC, id) INCLUDE (status)", "included_columns"),
        ("unexpected_expression", "CREATE INDEX idx_claims_org_created_id ON claims (organization_id, date_trunc('day', created_at AT TIME ZONE 'UTC'), id)", "expressions"),
        ("unexpected_access_method", "CREATE INDEX idx_claim_evidence_claim_id ON claim_evidence USING hash (claim_id)", "access_method"),
    ]

    try:
        # 1. Absent -> create -> exact match accepted -> downgrade drops exact -> unrelated intact
        async with AsyncSessionLocal() as db:
            conn = await db.connection()

            def _happy_path(sync_conn):
                _reset_schema(sync_conn)
                assert _run_with_ops(sync_conn, lambda c: mig.ensure_pb2_index(c, claims_spec)) == "created"
                assert _run_with_ops(sync_conn, lambda c: mig.ensure_pb2_index(c, claims_spec)) == "accepted_existing"
                _verify_unrelated_and_data(sync_conn)
                assert _run_with_ops(sync_conn, lambda c: mig.drop_pb2_index_if_exact(c, claims_spec)) == "dropped"
                assert mig.fetch_index_catalog_state(sync_conn, claims_spec.name) is None
                assert _run_with_ops(sync_conn, lambda c: mig.drop_pb2_index_if_exact(c, claims_spec)) == "absent"
                _verify_unrelated_and_data(sync_conn)

            await conn.run_sync(_happy_path)
            await db.rollback()

        # 2. Every collision shape must fail closed on BOTH upgrade and downgrade without altering/dropping
        for label, bad_ddl, expected_substr in collision_cases:
            target_spec = ev_spec if "claim_evidence" in bad_ddl else claims_spec
            async with AsyncSessionLocal() as db:
                conn = await db.connection()

                def _check_collision(sync_conn, _ddl=bad_ddl, _spec=target_spec, _sub=expected_substr, _lbl=label):
                    _reset_schema(sync_conn)
                    sync_conn.execute(text(_ddl))
                    with pytest.raises(RuntimeError) as up_exc:
                        _run_with_ops(sync_conn, lambda c: mig.ensure_pb2_index(c, _spec))
                    assert _sub in str(up_exc.value), f"[{_lbl}] upgrade error missing {_sub!r}: {up_exc.value}"

                    with pytest.raises(RuntimeError) as down_exc:
                        _run_with_ops(sync_conn, lambda c: mig.drop_pb2_index_if_exact(c, _spec))
                    assert _sub in str(down_exc.value), f"[{_lbl}] downgrade error missing {_sub!r}: {down_exc.value}"

                    # Original conflicting object, unrelated index, and table data must remain intact.
                    assert mig.fetch_index_catalog_state(sync_conn, _spec.name) is not None
                    _verify_unrelated_and_data(sync_conn)

                await conn.run_sync(_check_collision)
                await db.rollback()

        # 3. Real PostgreSQL operator class collision on uuid btree key
        async with AsyncSessionLocal() as db:
            conn = await db.connection()

            def _check_opclass_collision(sync_conn):
                _reset_schema(sync_conn)
                sync_conn.execute(
                    text(
                        """
                        CREATE OPERATOR CLASS pb2_custom_uuid_ops FOR TYPE uuid USING btree AS
                            OPERATOR 1 <,
                            OPERATOR 2 <=,
                            OPERATOR 3 =,
                            OPERATOR 4 >=,
                            OPERATOR 5 >,
                            FUNCTION 1 uuid_cmp(uuid, uuid)
                        """
                    )
                )
                sync_conn.execute(
                    text(
                        f"CREATE INDEX idx_claim_evidence_claim_id ON claim_evidence (claim_id {schema}.pb2_custom_uuid_ops)"
                    )
                )
                sync_conn.execute(
                    text("INSERT INTO claim_evidence VALUES (gen_random_uuid(), gen_random_uuid(), gen_random_uuid())")
                )
                with pytest.raises(RuntimeError) as up_exc:
                    _run_with_ops(sync_conn, lambda c: mig.ensure_pb2_index(c, ev_spec))
                assert "opclass" in str(up_exc.value)
                with pytest.raises(RuntimeError) as down_exc:
                    _run_with_ops(sync_conn, lambda c: mig.drop_pb2_index_if_exact(c, ev_spec))
                assert "opclass" in str(down_exc.value)
                assert mig.fetch_index_catalog_state(sync_conn, ev_spec.name) is not None
                assert sync_conn.execute(text("SELECT count(*) FROM claim_evidence")).scalar_one() == 1
                _verify_unrelated_and_data(sync_conn)

            await conn.run_sync(_check_opclass_collision)
            await db.rollback()

        # 4. Real PostgreSQL collation collision on a collatable text key + exact matches
        async with AsyncSessionLocal() as db:
            conn = await db.connection()

            def _check_collation_collision(sync_conn):
                _reset_schema(sync_conn)
                sync_conn.execute(text("CREATE TABLE coll_tbl (id uuid PRIMARY KEY, label text NOT NULL)"))
                sync_conn.execute(text("INSERT INTO coll_tbl VALUES (gen_random_uuid(), 'alpha')"))
                sync_conn.execute(text('CREATE INDEX idx_pb2_coll_test ON coll_tbl (label COLLATE "C")'))
                default_spec = mig.PB2IndexSpec(
                    "idx_pb2_coll_test",
                    "coll_tbl",
                    (mig.IndexColumnSpec("label", data_type="text", opclass="pg_catalog.text_ops", collation="default"),),
                )
                c_spec = mig.PB2IndexSpec(
                    "idx_pb2_coll_test",
                    "coll_tbl",
                    (mig.IndexColumnSpec("label", data_type="text", opclass="pg_catalog.text_ops", collation="pg_catalog.C"),),
                )
                # Explicit COLLATE "C" index must be rejected when column-default collation is expected.
                with pytest.raises(RuntimeError) as up_exc:
                    _run_with_ops(sync_conn, lambda c: mig.ensure_pb2_index(c, default_spec))
                assert "collation" in str(up_exc.value)
                with pytest.raises(RuntimeError) as down_exc:
                    _run_with_ops(sync_conn, lambda c: mig.drop_pb2_index_if_exact(c, default_spec))
                assert "collation" in str(down_exc.value)
                assert mig.fetch_index_catalog_state(sync_conn, "idx_pb2_coll_test") is not None
                assert sync_conn.execute(text("SELECT count(*) FROM coll_tbl")).scalar_one() == 1
                # Exact explicit collation spec must accept and safely drop.
                assert _run_with_ops(sync_conn, lambda c: mig.ensure_pb2_index(c, c_spec)) == "accepted_existing"
                assert _run_with_ops(sync_conn, lambda c: mig.drop_pb2_index_if_exact(c, c_spec)) == "dropped"
                # Default-collation create must match default_spec.
                assert _run_with_ops(sync_conn, lambda c: mig.ensure_pb2_index(c, default_spec)) == "created"
                assert _run_with_ops(sync_conn, lambda c: mig.drop_pb2_index_if_exact(c, default_spec)) == "dropped"
                _verify_unrelated_and_data(sync_conn)

            await conn.run_sync(_check_collation_collision)
            await db.rollback()

        # 5. Real PostgreSQL key column data_type mismatch (text vs expected uuid)
        async with AsyncSessionLocal() as db:
            conn = await db.connection()

            def _check_datatype_collision(sync_conn):
                _reset_schema(sync_conn)
                sync_conn.execute(text("CREATE TABLE wrong_type_ev (id uuid PRIMARY KEY, claim_id text NOT NULL)"))
                sync_conn.execute(text("CREATE INDEX idx_claim_evidence_claim_id ON wrong_type_ev (claim_id)"))
                wrong_table_spec = mig.PB2IndexSpec(
                    ev_spec.name, "wrong_type_ev", ev_spec.columns
                )
                with pytest.raises(RuntimeError) as exc:
                    _run_with_ops(sync_conn, lambda c: mig.ensure_pb2_index(c, wrong_table_spec))
                assert "data_type" in str(exc.value)
                assert mig.fetch_index_catalog_state(sync_conn, ev_spec.name) is not None
                _verify_unrelated_and_data(sync_conn)

            await conn.run_sync(_check_datatype_collision)
            await db.rollback()
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            await db.commit()


async def test_pb2_decision_scope_uuid_cast_safety_and_audit_endpoints():
    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    uid_a = uuid.uuid4()
    sid_a = f"pb2-sid-{uid_a.hex[:8]}"
    now = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)

    try:
        async with AsyncSessionLocal() as db:
            db.add_all([
                Organization(
                    id=org_a, name="PB2 Org A", slug=f"pb2-a-{org_a.hex[:8]}",
                    governance_config={"workspaces": [{"id": "ws1", "name": "WS1"}]},
                ),
                Organization(
                    id=org_b, name="PB2 Org B", slug=f"pb2-b-{org_b.hex[:8]}",
                    governance_config={"workspaces": [{"id": "wsb", "name": "WSB"}]},
                ),
            ])
            await db.flush()
            db.add(User(
                id=uid_a, organization_id=org_a, email=f"pb2-{uid_a.hex[:8]}@trulin.test",
                name="PB2 Admin", role=UserRole.ADMIN, status=RecordStatus.ACTIVE,
                is_verified=True, active_session_id=sid_a,
            ))
            f_a = Folder(organization_id=org_a, workspace_id="ws1", name="F A")
            f_b = Folder(organization_id=org_b, workspace_id="wsb", name="F B")
            s_a = DataSource(organization_id=org_a, workspace_id="ws1", source_type="slack", name="S A")
            s_b = DataSource(organization_id=org_b, workspace_id="wsb", source_type="slack", name="S B")
            db.add_all([f_a, f_b, s_a, s_b])
            await db.flush()
            d_a = Document(organization_id=org_a, folder_id=f_a.id, source_id=s_a.id, title="Doc A")
            d_b = Document(organization_id=org_b, folder_id=f_b.id, source_id=s_b.id, title="Doc B")
            db.add_all([d_a, d_b])
            await db.flush()
            v_a = DocumentVersion(document_id=d_a.id, version_number=1, is_current=True)
            v_b = DocumentVersion(document_id=d_b.id, version_number=1, is_current=True)
            db.add_all([v_a, v_b])
            await db.flush()
            c_a = Claim(organization_id=org_a, document_version_id=v_a.id, claim_text="Visible claim", claim_type="rule", status="verified")
            c_b = Claim(organization_id=org_b, document_version_id=v_b.id, claim_text="Foreign claim", claim_type="rule", status="verified")
            db.add_all([c_a, c_b])
            await db.flush()
            db.add_all([
                ClaimEvidence(claim_id=c_a.id, document_id=d_a.id, evidence_type="text", text_span="Visible claim"),
                ClaimEvidence(claim_id=c_b.id, document_id=d_b.id, evidence_type="text", text_span="Foreign claim"),
            ])

            # 2 valid decisions with identical timestamps (tie-breaker order check),
            # plus malformed non-UUID claim_id, malformed version, cross-tenant, and empty context_items.
            valid_1 = DecisionEvaluation(
                audit_id=f"pb2-v1-{org_a.hex[:6]}", organization_id=org_a,
                actor_id="bot-1", actor_role="support", decision_prompt="Refund $3000",
                verdict="BLOCK", risk_level="HIGH", reasons=["Over limit"],
                context_items=[{"claim_id": str(c_a.id), "claim_version": str(v_a.id)}],
                audit_token=hashlib.sha256(b"v1").hexdigest(), execution_ms=10, created_at=now,
            )
            valid_2 = DecisionEvaluation(
                audit_id=f"pb2-v2-{org_a.hex[:6]}", organization_id=org_a,
                actor_id="bot-2", actor_role="support", decision_prompt="Standard lookup",
                verdict="ALLOW", risk_level="LOW", reasons=["OK"],
                context_items=[{"claim_id": str(c_a.id)}],
                audit_token=hashlib.sha256(b"v2").hexdigest(), execution_ms=20, created_at=now,
            )
            malformed_cases = [
                ("mal-cid", [{"claim_id": "not-a-uuid"}]),
                ("mal-ver", [{"claim_id": str(c_a.id), "claim_version": "bad-version"}]),
                ("wrong-ver", [{"claim_id": str(c_a.id), "claim_version": str(v_b.id)}]),
                ("cross-cid", [{"claim_id": str(c_b.id)}]),
                ("empty-arr", []),
                ("non-arr", {"claim_id": str(c_a.id)}),
            ]
            db.add_all([valid_1, valid_2])
            for tag, ctx in malformed_cases:
                db.add(DecisionEvaluation(
                    audit_id=f"pb2-{tag}-{org_a.hex[:6]}", organization_id=org_a,
                    actor_id="bot-x", actor_role="support", decision_prompt=tag,
                    verdict="ALLOW", risk_level="LOW", reasons=[],
                    context_items=ctx,
                    audit_token=hashlib.sha256(tag.encode()).hexdigest(), execution_ms=5, created_at=now,
                ))
            await db.commit()

        token = create_access_token(subject=str(uid_a), claims={"session_id": sid_a})
        headers = {"Authorization": f"Bearer {token}", "X-Workspace-Id": "ws1"}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            logs_res = await client.get("/v1/audit/logs?limit=50&offset=0", headers=headers)
            assert logs_res.status_code == 200, logs_res.text
            body = logs_res.json()
            assert body["total"] == 2
            assert {r["audit_id"] for r in body["logs"]} == {valid_1.audit_id, valid_2.audit_id}
            # Deterministic ordering across identical timestamps via id tie-breaker
            p1 = (await client.get("/v1/audit/logs?limit=1&offset=0", headers=headers)).json()["logs"][0]["id"]
            p2 = (await client.get("/v1/audit/logs?limit=1&offset=1", headers=headers)).json()["logs"][0]["id"]
            assert p1 != p2
            assert p1 == body["logs"][0]["id"] and p2 == body["logs"][1]["id"]

            sum_res = await client.get("/v1/audit/summary", headers=headers)
            assert sum_res.status_code == 200, sum_res.text
            s = sum_res.json()
            assert s["total_decisions"] == 2
            assert s["allow_count"] == 1
            assert s["block_count"] == 1
            assert s["avg_latency_ms"] == 15.0
            assert s["total_blocked_incidents"] == 1
            assert s["financial_liability_prevented_usd"] == 3000.0
    finally:
        async with AsyncSessionLocal() as db:
            for oid in (org_a, org_b):
                await db.execute(delete(DecisionEvaluation).where(DecisionEvaluation.organization_id == oid))
                await db.execute(delete(Organization).where(Organization.id == oid))
            await db.commit()


async def test_pb2_conflict_repo_defers_embedding_and_dedups_across_batches():
    org_id = uuid.uuid4()
    try:
        async with AsyncSessionLocal() as db:
            db.add(Organization(
                id=org_id, name="PB2 Cf Org", slug=f"pb2-cf-{org_id.hex[:8]}",
                governance_config={"workspaces": [{"id": "ws", "name": "WS"}]},
            ))
            await db.flush()
            f = Folder(organization_id=org_id, workspace_id="ws", name="F")
            s = DataSource(organization_id=org_id, workspace_id="ws", source_type="slack", name="S")
            db.add_all([f, s])
            await db.flush()
            d = Document(organization_id=org_id, folder_id=f.id, source_id=s.id, title="Doc")
            db.add(d)
            await db.flush()
            v = DocumentVersion(document_id=d.id, version_number=1, is_current=True)
            db.add(v)
            await db.flush()

            claims = []
            for i in range(6):
                # Pairs (0,1) and (2,3) share identical normalized text to verify dedup
                txt = f"Shared policy text {i % 2}" if i < 4 else f"Unique policy text {i}"
                c = Claim(
                    organization_id=org_id, document_version_id=v.id,
                    claim_text=txt, claim_type="rule", status="verified",
                    embedding=[0.1] * 64, embedding_dim=64,
                )
                claims.append(c)
            db.add_all(claims)
            await db.flush()
            for c in claims:
                db.add(ClaimEvidence(claim_id=c.id, document_id=d.id, evidence_type="text", text_span=c.claim_text))
                db.add(ClaimValidity(claim_id=c.id, is_current=True, validity_status="current"))
                db.add(ClaimTrustScore(
                    claim_id=c.id, source_score=0.9, freshness_score=0.9, evidence_score=0.9,
                    consistency_score=0.9, authority_score=0.9, human_score=0.0, overall_score=0.9,
                ))
            db.add_all([
                ClaimConflict(claim_a_id=claims[0].id, claim_b_id=claims[1].id, conflict_type="contradiction", severity="high", confidence=0.9, resolution_status=ConflictStatus.HUMAN_REVIEW_REQUIRED),
                ClaimConflict(claim_a_id=claims[2].id, claim_b_id=claims[3].id, conflict_type="contradiction", severity="high", confidence=0.9, resolution_status=ConflictStatus.HUMAN_REVIEW_REQUIRED),
                ClaimConflict(claim_a_id=claims[4].id, claim_b_id=claims[5].id, conflict_type="contradiction", severity="high", confidence=0.9, resolution_status=ConflictStatus.HUMAN_REVIEW_REQUIRED),
            ])
            await db.commit()

        async with AsyncSessionLocal() as db:
            repo = ConflictRepository(db)
            visible = scoped_claim_ids(org_id, select(Folder.id).where(Folder.organization_id == org_id, Folder.workspace_id == "ws"))
            rows = await repo.list_pending_review(organization_id=org_id, limit=10, offset=0, visible_ids=visible)
            # Duplicate pair collapsed -> exactly 2 unique conflict pairs returned
            assert len(rows) == 2
            for row in rows:
                assert "embedding" in inspect(row.claim_a).unloaded
                assert "embedding" in inspect(row.claim_b).unloaded
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()
