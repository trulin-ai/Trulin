"""TR-013 ownership and fail-closed downgrade regression coverage."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from tests.unit.disposable_db import require_disposable_db, validate_target


_BACKEND_ROOT = Path(__file__).resolve().parents[2]
_MIGRATION_PATH = _BACKEND_ROOT / "alembic" / "versions" / "f7a1b5c4d326_add_missing_core_tables.py"
_MIGRATION_SPEC = importlib.util.spec_from_file_location("pq5_f7_migration", _MIGRATION_PATH)
assert _MIGRATION_SPEC and _MIGRATION_SPEC.loader
_MIGRATION = importlib.util.module_from_spec(_MIGRATION_SPEC)
_MIGRATION_SPEC.loader.exec_module(_MIGRATION)


def _database_case():
    base = make_url(os.environ["DATABASE_URL"])
    validate_target(base, os.environ, settings.app_env, settings.llm_provider)
    return base


async def _create_database(base, name: str) -> None:
    admin = create_async_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as connection:
            await connection.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await admin.dispose()


async def _drop_database(base, name: str) -> None:
    admin = create_async_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as connection:
            await connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
    finally:
        await admin.dispose()


async def _execute(base, name: str, statement: str, params: dict | None = None):
    engine = create_async_engine(base.set(database=name))
    try:
        async with engine.begin() as connection:
            return await connection.execute(text(statement), params or {})
    finally:
        await engine.dispose()


def _alembic(base, name: str, *command: str, check: bool = True) -> subprocess.CompletedProcess:
    url = base.set(database=name).render_as_string(hide_password=False)
    env = dict(os.environ)
    env.update(
        APP_ENV="test",
        LLM_PROVIDER="mock",
        TRULIN_DISPOSABLE_DB=name,
        POSTGRES_DB=name,
        POSTGRES_SERVER=base.host or "postgres",
        POSTGRES_PORT=str(base.port or 5432),
        DATABASE_URL=url,
    )
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *command],
        cwd=_BACKEND_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    if check:
        assert result.returncode == 0, (
            f"alembic {' '.join(command)} failed ({result.returncode})\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


def _create_preexisting_chat_sessions(base, name: str, row: bool) -> None:
    ddl = """
        CREATE TABLE chat_sessions (
            id uuid PRIMARY KEY NOT NULL,
            organization_id uuid NOT NULL,
            user_id uuid NULL,
            user_name varchar(255) NOT NULL,
            user_role varchar(50) NOT NULL,
            title varchar(500) NOT NULL,
            workspace_id varchar(100) NULL,
            domain varchar(100) NULL,
            created_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL
        )
    """
    asyncio.run(_execute(base, name, ddl))
    if row:
        asyncio.run(
            _execute(
                base,
                name,
                """INSERT INTO chat_sessions
                   (id, organization_id, user_name, user_role, title, created_at, updated_at)
                   VALUES ('11111111-1111-4111-8111-111111111111',
                           '22222222-2222-4222-8222-222222222222',
                           'Pre-existing', 'admin', 'Keep this row', NOW(), NOW())""",
            )
        )


def _table_exists(base, name: str, table: str) -> bool:
    result = asyncio.run(
        _execute(base, name, "SELECT to_regclass(:table)", {"table": f"public.{table}"})
    )
    return result.scalar_one() is not None


def _ownership(base, name: str) -> dict:
    result = asyncio.run(
        _execute(base, name, "SELECT obj_description(to_regclass('alembic_version'), 'pg_class')")
    )
    return _MIGRATION._decode_ownership(result.scalar_one_or_none())


@pytest.fixture
def pq5_ownership_database():
    base = _database_case()
    asyncio.run(require_disposable_db())
    for _ in range(20):
        name = f"trulin_test_local_{uuid.uuid4().int % 1_000_000_000_000:012d}"
        try:
            asyncio.run(_create_database(base, name))
            break
        except Exception as exc:
            if "already exists" not in str(exc).lower():
                raise
    else:
        raise RuntimeError("Could not allocate a unique disposable PQ5 ownership database")
    try:
        yield base, name
    finally:
        asyncio.run(_drop_database(base, name))


def test_tr013_mixed_populated_preexisting_and_migration_owned_tables(pq5_ownership_database):
    base, name = pq5_ownership_database
    _alembic(base, name, "upgrade", "e6f0a4b3c215")
    _create_preexisting_chat_sessions(base, name, row=True)
    asyncio.run(
        _execute(
            base,
            name,
            "CREATE INDEX idx_chat_sessions_created_at ON chat_sessions (created_at)",
        )
    )
    _alembic(base, name, "upgrade", "f7a1b5c4d326")

    ownership = _ownership(base, name)
    assert ownership["created"] == [
        table for table in _MIGRATION.MISSING_CORE_TABLES if table != "chat_sessions"
    ]
    assert ownership["preserved"] == ["chat_sessions"]
    assert "idx_chat_sessions_created_at" in ownership["preserved_indexes"]
    assert "idx_chat_sessions_org_user" in ownership["created_indexes"]
    assert ownership["prior_comment"] is None
    preserved = asyncio.run(
        _execute(base, name, "SELECT title FROM chat_sessions WHERE user_name='Pre-existing'")
    )
    assert preserved.scalar_one() == "Keep this row"

    _alembic(base, name, "downgrade", "e6f0a4b3c215")
    assert _table_exists(base, name, "chat_sessions")
    assert not _table_exists(base, name, "organization_invites")
    assert not _table_exists(base, name, "webhook_dispatch_logs")
    indexes = asyncio.run(
        _execute(
            base,
            name,
            "SELECT indexname FROM pg_indexes WHERE schemaname='public' AND tablename='chat_sessions'",
        )
    )
    assert set(indexes.scalars().all()) == {"chat_sessions_pkey", "idx_chat_sessions_created_at"}
    remaining = asyncio.run(_execute(base, name, "SELECT title FROM chat_sessions"))
    assert remaining.scalar_one() == "Keep this row"
    version = asyncio.run(_execute(base, name, "SELECT version_num FROM alembic_version"))
    assert version.scalar_one() == "e6f0a4b3c215"


def test_tr013_preexisting_empty_table_survives_downgrade(pq5_ownership_database):
    base, name = pq5_ownership_database
    _alembic(base, name, "upgrade", "e6f0a4b3c215")
    _create_preexisting_chat_sessions(base, name, row=False)
    _alembic(base, name, "upgrade", "f7a1b5c4d326")
    assert _ownership(base, name)["preserved"] == ["chat_sessions"]

    _alembic(base, name, "downgrade", "e6f0a4b3c215")
    assert _table_exists(base, name, "chat_sessions")
    count = asyncio.run(_execute(base, name, "SELECT count(*) FROM chat_sessions"))
    assert count.scalar_one() == 0
    indexes = asyncio.run(
        _execute(
            base,
            name,
            "SELECT indexname FROM pg_indexes WHERE schemaname='public' AND tablename='chat_sessions'",
        )
    )
    assert set(indexes.scalars().all()) == {"chat_sessions_pkey"}


def test_tr013_owned_tables_drop_and_fresh_later_chain_remains_valid(pq5_ownership_database):
    base, name = pq5_ownership_database
    _alembic(base, name, "upgrade", "e6f0a4b3c215")
    _alembic(base, name, "upgrade", "f7a1b5c4d326")
    ownership = _ownership(base, name)
    assert ownership["created"] == list(_MIGRATION.MISSING_CORE_TABLES)
    assert ownership["preserved"] == []

    _alembic(base, name, "downgrade", "e6f0a4b3c215")
    assert all(not _table_exists(base, name, table) for table in _MIGRATION.MISSING_CORE_TABLES)
    _alembic(base, name, "upgrade", "head")
    current = _alembic(base, name, "current")
    assert "n2b3c4d5e6f7" in current.stdout
    _alembic(base, name, "check")


def test_tr013_ambiguous_legacy_ownership_fails_closed_without_data_or_revision_loss(
    pq5_ownership_database,
):
    base, name = pq5_ownership_database
    _alembic(base, name, "upgrade", "e6f0a4b3c215")
    _alembic(base, name, "upgrade", "f7a1b5c4d326")
    asyncio.run(
        _execute(
            base,
            name,
            "INSERT INTO organizations (id, name, slug) VALUES ('44444444-4444-4444-8444-444444444444', 'Legacy owner', 'pq5-legacy-owner')",
        )
    )
    asyncio.run(
        _execute(base, name, "INSERT INTO chat_sessions (id, organization_id, user_name, user_role, title, created_at, updated_at) VALUES ('33333333-3333-4333-8333-333333333333', '44444444-4444-4444-8444-444444444444', 'Legacy', 'admin', 'Must remain', NOW(), NOW())")
    )
    # Simulate a deployed f7 database produced before the ownership marker existed.
    asyncio.run(_execute(base, name, "COMMENT ON TABLE alembic_version IS NULL"))

    result = _alembic(base, name, "downgrade", "e6f0a4b3c215", check=False)
    assert result.returncode != 0
    assert "refusing downgrade of an ambiguous historical database" in result.stderr
    version = asyncio.run(_execute(base, name, "SELECT version_num FROM alembic_version"))
    assert version.scalar_one() == "f7a1b5c4d326"
    row = asyncio.run(_execute(base, name, "SELECT title FROM chat_sessions WHERE user_name='Legacy'"))
    assert row.scalar_one() == "Must remain"
    assert _table_exists(base, name, "organization_invites")


def _index_exists(base, name: str, index_name: str) -> bool:
    result = asyncio.run(
        _execute(base, name, "SELECT to_regclass(:idx)", {"idx": f"public.{index_name}"})
    )
    return result.scalar_one() is not None


def _index_table_name(base, name: str, index_name: str) -> str | None:
    result = asyncio.run(
        _execute(
            base,
            name,
            "SELECT tc.relname FROM pg_class ic "
            "JOIN pg_namespace n ON n.oid = ic.relnamespace "
            "JOIN pg_index i ON i.indexrelid = ic.oid "
            "JOIN pg_class tc ON tc.oid = i.indrelid "
            "WHERE n.nspname = 'public' AND ic.relname = :idx",
            {"idx": index_name},
        )
    )
    return result.scalar_one_or_none()


def test_tr013_prior_non_null_alembic_comment_roundtrip(pq5_ownership_database):
    base, name = pq5_ownership_database
    _alembic(base, name, "upgrade", "e6f0a4b3c215")
    asyncio.run(_execute(base, name, "COMMENT ON TABLE alembic_version IS 'pq5-v2-prior-comment'"))
    _alembic(base, name, "upgrade", "f7a1b5c4d326")
    assert _ownership(base, name)["prior_comment"] == "pq5-v2-prior-comment"
    _alembic(base, name, "downgrade", "e6f0a4b3c215")
    restored = asyncio.run(
        _execute(base, name, "SELECT obj_description(to_regclass('alembic_version'), 'pg_class')")
    )
    assert restored.scalar_one() == "pq5-v2-prior-comment"


def test_tr013_same_name_replacement_table_refused_and_preserved(pq5_ownership_database):
    base, name = pq5_ownership_database
    _alembic(base, name, "upgrade", "e6f0a4b3c215")
    _alembic(base, name, "upgrade", "f7a1b5c4d326")
    asyncio.run(_execute(base, name, "DROP TABLE organization_invites CASCADE"))
    asyncio.run(
        _execute(
            base,
            name,
            """CREATE TABLE organization_invites (
                id uuid PRIMARY KEY NOT NULL,
                organization_id uuid NOT NULL,
                email varchar(255) NOT NULL,
                role varchar(18) NOT NULL,
                token varchar(255) NOT NULL UNIQUE,
                invited_by_id uuid NULL,
                expires_at timestamptz NOT NULL,
                status varchar(50) NOT NULL DEFAULT 'pending',
                created_at timestamptz NOT NULL DEFAULT NOW()
            )""",
        )
    )
    asyncio.run(
        _execute(
            base,
            name,
            """INSERT INTO organization_invites
               (id, organization_id, email, role, token, expires_at)
               VALUES ('55555555-5555-4555-8555-555555555555', gen_random_uuid(),
                       'replacement@example.com', 'viewer', 'replacement-token', NOW() + interval '1 day')""",
        )
    )
    asyncio.run(_execute(base, name, "CREATE INDEX idx_org_invites_org ON organization_invites (organization_id)"))
    asyncio.run(_execute(base, name, "CREATE UNIQUE INDEX idx_org_invites_token ON organization_invites (token)"))
    asyncio.run(_execute(base, name, "CREATE INDEX idx_org_invites_email ON organization_invites (email)"))

    res = _alembic(base, name, "downgrade", "e6f0a4b3c215", check=False)
    assert res.returncode != 0
    assert "table identity mismatch" in res.stderr
    assert _table_exists(base, name, "organization_invites")
    email = asyncio.run(
        _execute(base, name, "SELECT email FROM organization_invites WHERE token='replacement-token'")
    )
    assert email.scalar_one() == "replacement@example.com"
    assert _table_exists(base, name, "webhook_dispatch_logs")
    version = asyncio.run(_execute(base, name, "SELECT version_num FROM alembic_version"))
    assert version.scalar_one() == "f7a1b5c4d326"


def test_tr013_same_name_replacement_index_same_table_refused_and_preserved(pq5_ownership_database):
    base, name = pq5_ownership_database
    _alembic(base, name, "upgrade", "e6f0a4b3c215")
    _create_preexisting_chat_sessions(base, name, row=True)
    _alembic(base, name, "upgrade", "f7a1b5c4d326")

    asyncio.run(_execute(base, name, "DROP INDEX idx_chat_sessions_org_user"))
    asyncio.run(
        _execute(base, name, "CREATE INDEX idx_chat_sessions_org_user ON chat_sessions (organization_id, user_id)")
    )

    res = _alembic(base, name, "downgrade", "e6f0a4b3c215", check=False)
    assert res.returncode != 0
    assert "index identity mismatch" in res.stderr
    assert _index_exists(base, name, "idx_chat_sessions_org_user")
    assert _index_table_name(base, name, "idx_chat_sessions_org_user") == "chat_sessions"
    assert _table_exists(base, name, "organization_invites")
    row = asyncio.run(_execute(base, name, "SELECT title FROM chat_sessions WHERE user_name='Pre-existing'"))
    assert row.scalar_one() == "Keep this row"
    version = asyncio.run(_execute(base, name, "SELECT version_num FROM alembic_version"))
    assert version.scalar_one() == "f7a1b5c4d326"


def test_tr013_same_name_replacement_index_other_table_refused_and_preserved(pq5_ownership_database):
    base, name = pq5_ownership_database
    _alembic(base, name, "upgrade", "e6f0a4b3c215")
    _create_preexisting_chat_sessions(base, name, row=True)
    _alembic(base, name, "upgrade", "f7a1b5c4d326")

    asyncio.run(_execute(base, name, "DROP INDEX idx_chat_sessions_org_user"))
    asyncio.run(
        _execute(base, name, "CREATE INDEX idx_chat_sessions_org_user ON organizations (name)")
    )

    res = _alembic(base, name, "downgrade", "e6f0a4b3c215", check=False)
    assert res.returncode != 0
    assert "index identity mismatch" in res.stderr
    assert _index_exists(base, name, "idx_chat_sessions_org_user")
    assert _index_table_name(base, name, "idx_chat_sessions_org_user") == "organizations"
    assert _table_exists(base, name, "organization_invites")
    version = asyncio.run(_execute(base, name, "SELECT version_num FROM alembic_version"))
    assert version.scalar_one() == "f7a1b5c4d326"


def test_tr013_renamed_object_and_malformed_or_v1_metadata_fail_closed(pq5_ownership_database):
    base, name = pq5_ownership_database
    _alembic(base, name, "upgrade", "e6f0a4b3c215")
    _alembic(base, name, "upgrade", "f7a1b5c4d326")
    raw_marker = asyncio.run(
        _execute(base, name, "SELECT obj_description(to_regclass('alembic_version'), 'pg_class')")
    ).scalar_one()

    # 1. Renamed owned table -> refused, renamed table and revision preserved
    asyncio.run(_execute(base, name, "ALTER TABLE organization_invites RENAME TO org_invites_renamed"))
    r_ren = _alembic(base, name, "downgrade", "e6f0a4b3c215", check=False)
    assert r_ren.returncode != 0
    assert _table_exists(base, name, "org_invites_renamed")
    assert asyncio.run(_execute(base, name, "SELECT version_num FROM alembic_version")).scalar_one() == "f7a1b5c4d326"
    asyncio.run(_execute(base, name, "ALTER TABLE org_invites_renamed RENAME TO organization_invites"))

    # 2. Renamed owned index -> refused, renamed index and revision preserved
    asyncio.run(_execute(base, name, "ALTER INDEX idx_org_invites_email RENAME TO idx_org_invites_email_moved"))
    r_idx = _alembic(base, name, "downgrade", "e6f0a4b3c215", check=False)
    assert r_idx.returncode != 0
    assert _index_exists(base, name, "idx_org_invites_email_moved")
    asyncio.run(_execute(base, name, "ALTER INDEX idx_org_invites_email_moved RENAME TO idx_org_invites_email"))

    # 3. Malformed, legacy v1, and tampered-digest metadata -> all refused fail-closed
    for bad_comment in (
        "trulin-migration-ownership:v1:abc:def",
        "trulin-migration-ownership:v2:not-base64",
        raw_marker[:-1] + ("0" if raw_marker[-1] != "0" else "1"),
    ):
        escaped = bad_comment.replace("'", "''")
        asyncio.run(_execute(base, name, f"COMMENT ON TABLE alembic_version IS '{escaped}'"))
        r_bad = _alembic(base, name, "downgrade", "e6f0a4b3c215", check=False)
        assert r_bad.returncode != 0
        assert _table_exists(base, name, "organization_invites")
        assert asyncio.run(_execute(base, name, "SELECT version_num FROM alembic_version")).scalar_one() == "f7a1b5c4d326"

    # 4. Restore valid v2 marker and confirm normal downgrade still works cleanly
    escaped_ok = raw_marker.replace("'", "''")
    asyncio.run(_execute(base, name, f"COMMENT ON TABLE alembic_version IS '{escaped_ok}'"))
    _alembic(base, name, "downgrade", "e6f0a4b3c215")
    assert not _table_exists(base, name, "organization_invites")


def test_tr013_database_clone_restore_refuses_downgrade_and_allows_forward_upgrade(pq5_ownership_database):
    base, name = pq5_ownership_database
    _alembic(base, name, "upgrade", "e6f0a4b3c215")
    _alembic(base, name, "upgrade", "f7a1b5c4d326")
    asyncio.run(
        _execute(
            base,
            name,
            "INSERT INTO organizations (id, name, slug) VALUES ('66666666-6666-4666-8666-666666666666', 'Restore Org', 'pq5-restore-org')",
        )
    )
    asyncio.run(
        _execute(
            base,
            name,
            "INSERT INTO chat_sessions (id, organization_id, user_name, user_role, title, created_at, updated_at) "
            "VALUES ('77777777-7777-4777-8777-777777777777', '66666666-6666-4666-8666-666666666666', 'Restored', 'admin', 'Survive restore', NOW(), NOW())",
        )
    )

    # Simulate a logical restore into a new database (new database_name, database_oid, and object OIDs)
    restored_name = f"trulin_test_local_{uuid.uuid4().int % 1_000_000_000_000:012d}"
    admin = create_async_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        async def _clone():
            async with admin.connect() as conn:
                await conn.execute(text(f'CREATE DATABASE "{restored_name}" WITH TEMPLATE "{name}"'))
        asyncio.run(_clone())

        # Downgrade MUST fail closed on the restored/cloned database (different database_name / database_oid)
        r_down = _alembic(base, restored_name, "downgrade", "e6f0a4b3c215", check=False)
        assert r_down.returncode != 0
        assert "database/cluster identity changed" in r_down.stderr
        assert _table_exists(base, restored_name, "organization_invites")
        title = asyncio.run(_execute(base, restored_name, "SELECT title FROM chat_sessions")).scalar_one()
        assert title == "Survive restore"
        assert asyncio.run(_execute(base, restored_name, "SELECT version_num FROM alembic_version")).scalar_one() == "f7a1b5c4d326"

        # Forward upgrade to head and alembic check MUST still succeed cleanly on the restored DB
        _alembic(base, restored_name, "upgrade", "head")
        assert "n2b3c4d5e6f7" in _alembic(base, restored_name, "current").stdout
        _alembic(base, restored_name, "check")
    finally:
        asyncio.run(_drop_database(base, restored_name))
        asyncio.run(admin.dispose())


def test_tr013_changed_column_default_and_constraint_and_v2_marker_refused(pq5_ownership_database):
    base, name = pq5_ownership_database
    _alembic(base, name, "upgrade", "e6f0a4b3c215")
    _alembic(base, name, "upgrade", "f7a1b5c4d326")

    # Seed a marker row so we prove altered table + data survive refused downgrade
    asyncio.run(
        _execute(
            base,
            name,
            "INSERT INTO organizations (id, name, slug) VALUES ('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', 'Def Org', 'pq5-def-org')",
        )
    )
    asyncio.run(
        _execute(
            base,
            name,
            "INSERT INTO organization_invites (id, organization_id, email, role, token, expires_at) "
            "VALUES ('bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', "
            "'def@example.com', 'viewer', 'tok-def-keep', NOW() + interval '1 day')",
        )
    )

    async def _get_ident():
        eng = create_async_engine(base.set(database=name))
        try:
            async with eng.connect() as conn:
                return await conn.run_sync(
                    lambda sc: _MIGRATION._fetch_table_identity(
                        sc, "public", "organization_invites", include_definition=True
                    )
                )
        finally:
            await eng.dispose()

    before = asyncio.run(_get_ident())

    # 1. Exact Codex probe: alter ONLY the column default expression
    asyncio.run(
        _execute(base, name, "ALTER TABLE organization_invites ALTER COLUMN status SET DEFAULT 'changed-default'")
    )
    after_default = asyncio.run(_get_ident())
    assert after_default["def_sha256"] != before["def_sha256"]

    res_def = _alembic(base, name, "downgrade", "e6f0a4b3c215", check=False)
    assert res_def.returncode != 0
    assert "def_sha256" in res_def.stderr
    assert _table_exists(base, name, "organization_invites")
    email = asyncio.run(
        _execute(base, name, "SELECT email FROM organization_invites WHERE token='tok-def-keep'")
    ).scalar_one()
    assert email == "def@example.com"
    assert asyncio.run(_execute(base, name, "SELECT version_num FROM alembic_version")).scalar_one() == "f7a1b5c4d326"

    # 2. Restoring the original default restores the exact original def_sha256;
    #    adding a CHECK constraint MUST also change def_sha256 and fail closed.
    asyncio.run(
        _execute(base, name, "ALTER TABLE organization_invites ALTER COLUMN status SET DEFAULT 'pending'")
    )
    restored = asyncio.run(_get_ident())
    assert restored["def_sha256"] == before["def_sha256"]

    asyncio.run(
        _execute(base, name, "ALTER TABLE organization_invites ADD CONSTRAINT chk_pq5_test CHECK (length(email) > 0)")
    )
    after_chk = asyncio.run(_get_ident())
    assert after_chk["def_sha256"] != before["def_sha256"]
    res_chk = _alembic(base, name, "downgrade", "e6f0a4b3c215", check=False)
    assert res_chk.returncode != 0
    assert "def_sha256" in res_chk.stderr
    assert asyncio.run(_execute(base, name, "SELECT version_num FROM alembic_version")).scalar_one() == "f7a1b5c4d326"

    # 3. Legacy v2 ownership markers MUST be rejected fail-closed by v3 decoder
    with pytest.raises(RuntimeError, match="refusing downgrade"):
        _MIGRATION._decode_ownership("trulin-migration-ownership:v2:abc:def")


def test_tr013_concurrent_index_rename_and_replacement_on_other_table_rolls_back(pq5_ownership_database):
    base, name = pq5_ownership_database
    _alembic(base, name, "upgrade", "e6f0a4b3c215")
    _create_preexisting_chat_sessions(base, name, row=True)
    _alembic(base, name, "upgrade", "f7a1b5c4d326")

    async def _run_race():
        eng = create_async_engine(base.set(database=name))
        c1 = await eng.connect()
        c2 = await eng.connect()
        tx1 = await c1.begin()
        try:
            # Session 1 acquires the exact parent-table lock held by downgrade() and runs preflight
            await c1.execute(text("LOCK TABLE chat_sessions IN ACCESS EXCLUSIVE MODE"))
            expected_i = await c1.run_sync(
                lambda sc: _MIGRATION._fetch_index_identity(sc, "public", "idx_chat_sessions_org_user")
            )
            assert expected_i is not None

            # Session 2 executes the exact Codex interleaving while chat_sessions holds ACCESS EXCLUSIVE:
            # rename the validated original index and create a same-name replacement on organizations(name).
            await c2.execute(text("SET lock_timeout TO '3000ms'"))
            await c2.execute(
                text("ALTER INDEX idx_chat_sessions_org_user RENAME TO idx_chat_sessions_org_user_saved")
            )
            await c2.execute(
                text("CREATE INDEX idx_chat_sessions_org_user ON organizations (name)")
            )
            await c2.commit()

            repl_i = await c2.run_sync(
                lambda sc: _MIGRATION._fetch_index_identity(sc, "public", "idx_chat_sessions_org_user")
            )
            assert repl_i is not None and repl_i["index_oid"] != expected_i["index_oid"]
            assert repl_i["table_name"] == "organizations"

            # 1. Invoke the ACTUAL _MIGRATION._drop_index_verified() helper inside a savepoint.
            captured_sql: list[str] = []
            orig_op_execute = _MIGRATION.op.execute
            try:
                _MIGRATION.op.execute = lambda stmt: captured_sql.append(str(stmt))
                _MIGRATION._drop_index_verified("public", "idx_chat_sessions_org_user", expected_i)
            finally:
                _MIGRATION.op.execute = orig_op_execute
            assert len(captured_sql) == 1
            helper_sql = captured_sql[0]

            with pytest.raises(Exception, match="TR-013 atomic pre-drop index identity mismatch"):
                async with c1.begin_nested():
                    await c1.execute(text(helper_sql))

            # 2. Prove that EVEN IF pre-drop check had already passed right before rename+recreate,
            #    the atomic post-drop OID existence check inside the SAME DO $$ block raises and
            #    ROLLS BACK the DROP INDEX, leaving the replacement index on organizations intact!
            post_only_sql = helper_sql.split("EXECUTE ", 1)[1]
            with pytest.raises(Exception, match="TR-013 atomic post-drop index identity mismatch"):
                async with c1.begin_nested():
                    await c1.execute(text(f"DO $$\nBEGIN\n    EXECUTE {post_only_sql}"))

            await tx1.rollback()

            # Both the renamed original index AND the replacement index on organizations MUST survive!
            after_saved = await c2.run_sync(
                lambda sc: _MIGRATION._fetch_index_identity(sc, "public", "idx_chat_sessions_org_user_saved")
            )
            after_repl = await c2.run_sync(
                lambda sc: _MIGRATION._fetch_index_identity(sc, "public", "idx_chat_sessions_org_user")
            )
            assert after_saved is not None and after_saved["index_oid"] == expected_i["index_oid"]
            assert after_repl is not None and after_repl["index_oid"] == repl_i["index_oid"]
            assert after_repl["table_name"] == "organizations"
        finally:
            if tx1.is_active:
                await tx1.rollback()
            await c1.close()
            await c2.close()
            await eng.dispose()

    asyncio.run(_run_race())
    # End-to-end Alembic downgrade MUST also fail closed and keep both indexes + f7 revision!
    r_down = _alembic(base, name, "downgrade", "e6f0a4b3c215", check=False)
    assert r_down.returncode != 0
    assert _index_exists(base, name, "idx_chat_sessions_org_user_saved")
    assert _index_table_name(base, name, "idx_chat_sessions_org_user") == "organizations"
    assert _table_exists(base, name, "organization_invites")
    assert asyncio.run(_execute(base, name, "SELECT version_num FROM alembic_version")).scalar_one() == "f7a1b5c4d326"
