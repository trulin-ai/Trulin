"""Automated Python-vs-PostgreSQL enum and schema consistency regression tests."""
from __future__ import annotations

import pytest
from sqlalchemy import text

from app.db import enums as db_enums_mod
from app.db.database import AsyncSessionLocal
from .disposable_db import require_disposable_db

_PG_ENUM_MAP = {
    "organization_status": db_enums_mod.OrganizationStatus,
    "user_role": db_enums_mod.UserRole,
    "record_status": db_enums_mod.RecordStatus,
    "claim_status": db_enums_mod.ClaimStatus,
    "conflict_status": db_enums_mod.ConflictStatus,
    "review_decision": db_enums_mod.ReviewDecision,
}


@pytest.mark.asyncio
async def test_all_postgresql_enums_contain_every_python_enum_value():
    """Every label in mapped Python enums must exist in PostgreSQL pg_enum."""
    await require_disposable_db()
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                text(
                    """
                    SELECT t.typname, array_agg(en.enumlabel ORDER BY en.enumsortorder)
                    FROM pg_type t
                    JOIN pg_enum en ON t.oid = en.enumtypid
                    GROUP BY t.typname
                    ORDER BY t.typname
                    """
                )
            )
        ).all()
    pg_enums = {row[0]: set(row[1]) for row in rows}
    mismatches = {}
    for pg_name, py_enum in _PG_ENUM_MAP.items():
        if pg_name not in pg_enums:
            mismatches[pg_name] = f"missing PostgreSQL enum type {pg_name}"
            continue
        py_vals = {m.value for m in py_enum}
        missing = sorted(py_vals - pg_enums[pg_name])
        if missing:
            mismatches[pg_name] = {"missing_in_pg": missing, "pg_values": sorted(pg_enums[pg_name])}
    assert not mismatches, f"PostgreSQL enum drift detected: {mismatches}"


@pytest.mark.asyncio
async def test_auditor_role_persistence_and_permissions():
    """Verify UserRole.AUDITOR persists in PostgreSQL and is read-only / non-admin."""
    import uuid
    from sqlalchemy import delete
    from app.core.permissions import Permission, has_permission
    from app.db.models.organization import Organization
    from app.db.models.user import User

    await require_disposable_db()
    org_id = uuid.uuid4()
    uid = uuid.uuid4()
    try:
        async with AsyncSessionLocal() as db:
            db.add(Organization(id=org_id, name="Auditor Test Org", slug=f"aud-{org_id.hex[:8]}"))
            await db.flush()
            db.add(
                User(
                    id=uid,
                    organization_id=org_id,
                    email=f"auditor-{uid.hex[:8]}@trulin.test",
                    name="Auditor Test",
                    role=db_enums_mod.UserRole.AUDITOR,
                    status=db_enums_mod.RecordStatus.ACTIVE,
                )
            )
            await db.commit()
            loaded = await db.get(User, uid)
            assert loaded is not None and loaded.role == db_enums_mod.UserRole.AUDITOR
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(User).where(User.id == uid))
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()

    assert has_permission("auditor", Permission.DECISIONS_AUDIT) is True
    assert has_permission("auditor", Permission.SOURCES_READ) is True
    assert has_permission("auditor", Permission.CLAIMS_READ) is True
    assert has_permission("auditor", Permission.CONFLICTS_READ) is True
    assert has_permission("auditor", Permission.SOURCES_MANAGE) is False
    assert has_permission("auditor", Permission.SOURCES_SYNC) is False
    assert has_permission("auditor", Permission.CLAIMS_EDIT) is False
    assert has_permission("auditor", Permission.CLAIMS_DELETE) is False
    assert has_permission("auditor", Permission.CONFLICTS_RESOLVE) is False
    assert has_permission("auditor", Permission.ORG_MEMBERS_MANAGE) is False


@pytest.mark.asyncio
async def test_conflict_status_unresolved_ambiguity_canonical_compatibility():
    """
    Document and verify why PostgreSQL conflict_status carries both uppercase
    'UNRESOLVED_AMBIGUITY' (written by staging_promotion_service.py:209) and
    lowercase 'unresolved_ambiguity' (ConflictStatus.UNRESOLVED_AMBIGUITY_LOWER).
    """
    await require_disposable_db()
    async with AsyncSessionLocal() as db:
        labels = set(
            (
                await db.execute(
                    text(
                        """
                        SELECT en.enumlabel
                        FROM pg_type t
                        JOIN pg_enum en ON t.oid = en.enumtypid
                        WHERE t.typname = 'conflict_status'
                        """
                    )
                )
            ).scalars().all()
        )
    assert db_enums_mod.ConflictStatus.UNRESOLVED_AMBIGUITY.value == "UNRESOLVED_AMBIGUITY"
    assert db_enums_mod.ConflictStatus.UNRESOLVED_AMBIGUITY_LOWER.value == "unresolved_ambiguity"
    assert "UNRESOLVED_AMBIGUITY" in labels
    assert "unresolved_ambiguity" in labels
    # Both representations normalize to the same canonical uppercase key
    assert (
        db_enums_mod.ConflictStatus.UNRESOLVED_AMBIGUITY.value.lower()
        == db_enums_mod.ConflictStatus.UNRESOLVED_AMBIGUITY_LOWER.value.lower()
        == "unresolved_ambiguity"
    )
