"""Exercise the forward revision in a disposable, transaction-local schema."""
import os
import runpy
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.exc import IntegrityError

from app.db.database import engine


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_folder_scope_revision(legacy):
    if (os.getenv("APP_ENV"), os.getenv("LLM_PROVIDER"), engine.url.host) != (
        "test", "mock", "postgres"
    ) or engine.url.database not in {"trulin_test", "trulin_test_v31"}:
        pytest.skip("Requires isolated Compose")
    revision = Path(__file__).parents[2] / "alembic/versions/a4c71f0b32de_folder_scope.py"

    def exercise(conn):
        sql = conn.exec_driver_sql
        assert sql("SELECT current_database()").scalar_one() == engine.url.database
        schema = "scope_test_" + uuid4().hex
        sql(f"CREATE SCHEMA {schema}")
        sql(f"SET LOCAL search_path TO {schema}")
        sql("CREATE TABLE documents(id int PRIMARY KEY, organization_id int, folder_id int)")
        sql("CREATE TABLE organizations(id int PRIMARY KEY, governance_config json)")
        sql("""CREATE TABLE folders(id int PRIMARY KEY, organization_id int, parent_id int,
               name text, folder_type text, is_system boolean DEFAULT false)""")
        sql("""INSERT INTO organizations VALUES (1, '{"workspaces":[{"id":"a"},{"id":"b"}]}')""")
        if legacy:
            sql("INSERT INTO folders(id, organization_id, name) VALUES(1, 1, 'Records')")
        with Operations.context(MigrationContext.configure(conn)):
            runpy.run_path(str(revision))["upgrade"]()
        if legacy:
            assert sql("SELECT id, name, workspace_id FROM folders").one() == (1, "Records", None)
        sql("""INSERT INTO folders(id, organization_id, name, workspace_id)
               VALUES(2, 1, 'Records', 'a'), (3, 1, 'Records', 'b')""")
        sql("""INSERT INTO folders(id, organization_id, parent_id, name, workspace_id)
               VALUES(4, 1, 2, 'Child', 'a')""")
        assert sql("SELECT count(*) FROM folders WHERE workspace_id IS NOT NULL").scalar_one() == 3

        sql("""INSERT INTO folders(id, organization_id, name, workspace_id, is_system, folder_type)
               VALUES(5,1,'Inbox','a',true,'inbox'),(6,1,'Inbox','b',true,'inbox')""")
        sql("""INSERT INTO organizations VALUES(2,'{"workspaces":[{"id":"a"},{"id":123}]}')""")
        sql("INSERT INTO documents VALUES (1,1,2), (2,1,NULL)")
        sql("UPDATE documents SET folder_id=4 WHERE id=1")
        for mutation, state in [
            ("UPDATE documents SET folder_id=3 WHERE id=1", "23514"),
            ("UPDATE documents SET folder_id=NULL WHERE id=1", "23514"),
            ("UPDATE documents SET folder_id=2 WHERE id=2", "23514"),
            ("INSERT INTO folders VALUES(7,1,NULL,' records ',NULL,false,'a')", "23505"),
            ("INSERT INTO folders VALUES(7,1,NULL,'Other','inbox',true,'a')", "23505"),
            ("INSERT INTO folders VALUES(7,2,NULL,'Other',NULL,false,'123')", "23514"),
            ("INSERT INTO folders VALUES(7,2,NULL,'Other',NULL,false,'b')", "23514"),
            ("INSERT INTO folders VALUES(7,2,2,'Other',NULL,false,'a')", "23514"),
            ("UPDATE folders SET parent_id=4 WHERE id=2", "23514"),
            ("UPDATE folders SET parent_id=3 WHERE id=4", "23514"),
            ("UPDATE folders SET workspace_id='b' WHERE id=4", "23514"),
            ("UPDATE folders SET organization_id=2 WHERE id=2", "23514"),
            ("UPDATE organizations SET governance_config=NULL WHERE id=1", "23514"),
            ("""UPDATE organizations SET governance_config='{"workspaces":[{"id":"a"},{"id":"c"}]}'
                WHERE id=1""", "23514"),
        ]:
            with pytest.raises(IntegrityError) as exc:
                with conn.begin_nested():
                    sql(mutation)
            assert exc.value.orig.sqlstate == state
        assert sql("SELECT parent_id, workspace_id FROM folders WHERE id=4").one() == (2, "a")
        assert sql("SELECT count(*) FROM folders WHERE id=7").scalar_one() == 0

    async with engine.connect() as conn:
        async with conn.begin() as transaction:
            await conn.run_sync(exercise)
            await transaction.rollback()
