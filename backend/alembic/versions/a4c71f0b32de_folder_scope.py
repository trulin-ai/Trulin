"""Stage workspace ownership without guessing legacy assignments."""
from alembic import op
import sqlalchemy as sa

revision = "a4c71f0b32de"
down_revision = "g8b2c6d5e437"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("folders", sa.Column("workspace_id", sa.Text(), nullable=True))
    op.create_index("ix_folder_scope", "folders", ["organization_id", "workspace_id", "parent_id"])
    # Keep a separate uniqueness domain for unassigned legacy rows.
    for name, suffix, condition in (
        ("uq_folders_root_normalized_name", ", lower(trim(name))", "parent_id IS NULL"),
        ("uq_folders_single_system_inbox", "", "is_system AND folder_type = 'inbox'"),
    ):
        op.execute(f"DROP INDEX IF EXISTS {name}")
        op.execute(f"CREATE UNIQUE INDEX {name} ON folders "
                   f"(organization_id, COALESCE(workspace_id, ''){suffix}) WHERE {condition}")

    op.execute("""
        CREATE FUNCTION check_folder_scope() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'UPDATE' AND (
              OLD.organization_id IS DISTINCT FROM NEW.organization_id OR
              (OLD.workspace_id IS NOT NULL AND OLD.workspace_id IS DISTINCT FROM NEW.workspace_id)
          ) THEN
            RAISE EXCEPTION 'Folder ownership is immutable' USING ERRCODE = '23514';
          END IF;
          -- Serialize parent changes and governance edits for this tenant.
          PERFORM 1 FROM organizations WHERE id = NEW.organization_id FOR UPDATE;
          IF NEW.parent_id IS NOT NULL AND EXISTS (
            WITH RECURSIVE ancestors(id, parent_id) AS (
              SELECT id, parent_id FROM folders WHERE id = NEW.parent_id
              UNION
              SELECT p.id, p.parent_id FROM folders p JOIN ancestors a ON p.id = a.parent_id
            ) SELECT 1 FROM ancestors WHERE id = NEW.id
          ) THEN
            RAISE EXCEPTION 'Folder cycle' USING ERRCODE = '23514';
          END IF;
          IF NEW.workspace_id IS NOT NULL THEN
            IF NEW.workspace_id IN ('global', 'all') OR NEW.workspace_id !~ '^[A-Za-z0-9_-]+$' OR (
              SELECT count(*) FROM organizations o,
                LATERAL jsonb_array_elements(o.governance_config::jsonb->'workspaces') w
              WHERE o.id = NEW.organization_id AND jsonb_typeof(w->'id') = 'string' AND w->>'id' = NEW.workspace_id
            ) <> 1 THEN
              RAISE EXCEPTION 'Invalid folder workspace' USING ERRCODE = '23514';
            END IF;
          END IF;
          IF NEW.parent_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM folders p WHERE p.id = NEW.parent_id
              AND p.organization_id = NEW.organization_id
              AND p.workspace_id IS NOT DISTINCT FROM NEW.workspace_id
          ) THEN
            RAISE EXCEPTION 'Invalid folder parent' USING ERRCODE = '23514';
          END IF;
          IF EXISTS (SELECT 1 FROM folders c WHERE c.parent_id = NEW.id
                     AND c.workspace_id IS DISTINCT FROM NEW.workspace_id) THEN
            RAISE EXCEPTION 'Incompatible child scope' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END; $$
    """)
    op.execute("""CREATE CONSTRAINT TRIGGER enforce_folder_scope
        AFTER INSERT OR UPDATE ON folders DEFERRABLE INITIALLY IMMEDIATE
        FOR EACH ROW EXECUTE FUNCTION check_folder_scope()""")

    # A composite tenant FK already exists. Also prevent workspace transfers via
    # direct updates and deduplication, including from an unassigned document.
    op.execute("""
        CREATE FUNCTION check_document_folder_move() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
          previous_scope text;
          target_scope text;
        BEGIN
          SELECT workspace_id INTO previous_scope FROM folders WHERE id = OLD.folder_id FOR SHARE;
          SELECT workspace_id INTO target_scope FROM folders WHERE id = NEW.folder_id FOR SHARE;
          IF NEW.organization_id IS DISTINCT FROM OLD.organization_id
             OR previous_scope IS DISTINCT FROM target_scope THEN
            RAISE EXCEPTION 'Incompatible document folder' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END; $$
    """)
    op.execute("""CREATE TRIGGER enforce_document_folder_move
        BEFORE UPDATE OF organization_id, folder_id ON documents
        FOR EACH ROW EXECUTE FUNCTION check_document_folder_move()""")

    # JSON workspace definitions can also change outside the workspace endpoints.
    op.execute("""
        CREATE FUNCTION preserve_folder_workspaces() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF EXISTS (
            SELECT 1 FROM folders f WHERE f.organization_id = NEW.id
              AND f.workspace_id IS NOT NULL AND (
                SELECT count(*) FROM jsonb_array_elements(NEW.governance_config::jsonb->'workspaces') w
                WHERE jsonb_typeof(w->'id') = 'string' AND w->>'id' = f.workspace_id
              ) <> 1
          ) THEN
            RAISE EXCEPTION 'Workspace still owns folders' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END; $$
    """)
    op.execute("""CREATE TRIGGER preserve_folder_workspaces
        BEFORE UPDATE OF governance_config ON organizations
        FOR EACH ROW EXECUTE FUNCTION preserve_folder_workspaces()""")


def downgrade():
    raise RuntimeError("Removing workspace ownership requires a reviewed data migration.")
