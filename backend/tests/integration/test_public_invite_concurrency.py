"""Deterministic real PostgreSQL concurrency tests for public POST /v1/organizations/invites/accept."""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select, text

from app.core.security import create_access_token, decode_token, get_password_hash
from app.db.database import AsyncSessionLocal
from app.db.enums import OrganizationStatus, RecordStatus, UserRole
from app.db.models.organization import Organization
from app.db.models.organization_invite import OrganizationInvite
from app.db.models.user import User
from app.main import app


async def _wait_until_blocked_by(holder_pid: int, timeout: float = 5.0) -> None:
    """Deterministically wait until PostgreSQL reports a backend blocked on holder_pid's lock."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        async with AsyncSessionLocal() as probe_db:
            blocked = await probe_db.scalar(
                text(
                    "SELECT 1 FROM pg_stat_activity "
                    "WHERE :holder_pid = ANY(pg_blocking_pids(pid)) "
                    "LIMIT 1"
                ),
                {"holder_pid": holder_pid},
            )
        if blocked:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"Timed out waiting for PostgreSQL lock contention against pid={holder_pid}")


async def _seed_public_invite(with_existing_member: bool):
    from tests.unit.disposable_db import require_disposable_db

    await require_disposable_db()
    suffix = uuid.uuid4().hex[:8]
    org_id = uuid.uuid4()
    invite_id = uuid.uuid4()
    member_id = uuid.uuid4() if with_existing_member else None
    email = f"pubinv-{suffix}@example.com"
    invite_token = f"pub-inv-tok-{suffix}"
    initial_sid = str(uuid.uuid4())
    pw_hash = get_password_hash("TestPass-PubInv-123!")

    async with AsyncSessionLocal() as db:
        db.add(
            Organization(
                id=org_id,
                name=f"PubInv Org {suffix}",
                slug=f"pubinv-{suffix}",
                status=OrganizationStatus.ACTIVE,
                setup_completed=True,
            )
        )
        await db.flush()
        db.add(
            OrganizationInvite(
                id=invite_id,
                organization_id=org_id,
                email=email,
                role=UserRole.REVIEWER,
                token=invite_token,
                expires_at=datetime.now(timezone.utc) + timedelta(days=1),
                status="pending",
            )
        )
        if with_existing_member:
            db.add(
                User(
                    id=member_id,
                    organization_id=org_id,
                    name="Existing Target Member",
                    email=email,
                    hashed_password=pw_hash,
                    role=UserRole.VIEWER,
                    status=RecordStatus.ACTIVE,
                    is_verified=True,
                    active_session_id=initial_sid,
                )
            )
        await db.commit()

    return {
        "org_id": org_id,
        "invite_id": invite_id,
        "member_id": member_id,
        "email": email,
        "invite_token": invite_token,
        "initial_sid": initial_sid,
    }


def _client(token: str | None = None) -> httpx.AsyncClient:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers=headers,
        timeout=15.0,
    )


@pytest.mark.asyncio
async def test_public_accept_invite_waits_on_invite_lock_and_rejects_after_winner_commits():
    """Deterministic barrier: waiter must block on invite FOR UPDATE and fail cleanly after winner commits."""
    seed = await _seed_public_invite(with_existing_member=True)
    winner_sid = str(uuid.uuid4())
    winner_tok = create_access_token(
        subject=str(seed["member_id"]),
        claims={
            "email": seed["email"],
            "role": "reviewer",
            "org_id": str(seed["org_id"]),
            "name": "Existing Target Member",
            "session_id": winner_sid,
        },
    )

    async with AsyncSessionLocal() as lock_db:
        holder_pid = await lock_db.scalar(text("SELECT pg_backend_pid()"))
        await lock_db.execute(
            text("SELECT id FROM organization_invites WHERE id = :iid FOR UPDATE"),
            {"iid": str(seed["invite_id"])},
        )

        async def do_accept():
            async with _client() as c:
                return await c.post(
                    "/v1/organizations/invites/accept",
                    json={"token": seed["invite_token"]},
                )

        waiter_task = asyncio.create_task(do_accept())
        await _wait_until_blocked_by(holder_pid)

        # Simulate winning transaction completing while waiter is blocked on invite lock.
        await lock_db.execute(
            text("UPDATE organization_invites SET status = 'accepted' WHERE id = :iid"),
            {"iid": str(seed["invite_id"])},
        )
        await lock_db.execute(
            text("UPDATE users SET active_session_id = :sid, role = 'reviewer' WHERE id = :uid"),
            {"sid": winner_sid, "uid": str(seed["member_id"])},
        )
        await lock_db.commit()
        waiter_res = await waiter_task

    assert waiter_res.status_code == 400, f"Expected 400 after winner committed, got {waiter_res.status_code}: {waiter_res.text}"

    async with AsyncSessionLocal() as db:
        db_sid = await db.scalar(select(User.active_session_id).where(User.id == seed["member_id"]))
        inv_status = await db.scalar(select(OrganizationInvite.status).where(OrganizationInvite.id == seed["invite_id"]))
    assert db_sid == winner_sid
    assert inv_status == "accepted"

    async with _client(winner_tok) as cw:
        assert (await cw.get("/v1/auth/me")).status_code == 200


@pytest.mark.asyncio
async def test_public_accept_invite_concurrent_existing_member_single_winner():
    """Two concurrent public acceptances against an existing member yield exactly [200, 400] and valid session."""
    seed = await _seed_public_invite(with_existing_member=True)

    async def do_accept():
        async with _client() as c:
            return await c.post(
                "/v1/organizations/invites/accept",
                json={"token": seed["invite_token"]},
            )

    r1, r2 = await asyncio.gather(do_accept(), do_accept())
    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [200, 400], f"Unexpected statuses: {statuses} ({r1.text} | {r2.text})"

    winner = r1 if r1.status_code == 200 else r2
    body = winner.json()
    win_access = body["access_token"]
    win_refresh = body["refresh_token"]
    win_sid = decode_token(win_access)["session_id"]
    assert decode_token(win_refresh)["session_id"] == win_sid
    assert win_sid != seed["initial_sid"]

    async with AsyncSessionLocal() as db:
        db_sid = await db.scalar(select(User.active_session_id).where(User.id == seed["member_id"]))
        db_role = await db.scalar(select(User.role).where(User.id == seed["member_id"]))
        inv_status = await db.scalar(select(OrganizationInvite.status).where(OrganizationInvite.id == seed["invite_id"]))
        member_count = await db.scalar(
            select(func.count(User.id)).where(
                (User.organization_id == seed["org_id"])
                & (func.lower(User.email) == seed["email"])
            )
        )
    assert db_sid == win_sid
    assert db_role == UserRole.REVIEWER
    assert inv_status == "accepted"
    assert member_count == 1

    async with _client(win_access) as cw:
        me = await cw.get("/v1/auth/me")
        assert me.status_code == 200
        assert me.json()["role"] == "reviewer"
        ref = await cw.post("/v1/auth/refresh", json={"refresh_token": win_refresh})
        assert ref.status_code == 200, ref.text


@pytest.mark.asyncio
async def test_public_accept_invite_concurrent_new_member_single_winner():
    """Two concurrent public acceptances for a new member yield exactly [200, 400], one user, valid session."""
    seed = await _seed_public_invite(with_existing_member=False)

    async def do_accept():
        async with _client() as c:
            return await c.post(
                "/v1/organizations/invites/accept",
                json={
                    "token": seed["invite_token"],
                    "full_name": "Concurrent New Member",
                    "password": "NewMemberPass-123!",
                },
            )

    r1, r2 = await asyncio.gather(do_accept(), do_accept())
    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [200, 400], f"Unexpected statuses: {statuses} ({r1.text} | {r2.text})"

    winner = r1 if r1.status_code == 200 else r2
    body = winner.json()
    win_access = body["access_token"]
    win_refresh = body["refresh_token"]
    win_sid = decode_token(win_access)["session_id"]
    assert decode_token(win_refresh)["session_id"] == win_sid

    async with AsyncSessionLocal() as db:
        members = (
            await db.execute(
                select(User).where(
                    (User.organization_id == seed["org_id"])
                    & (func.lower(User.email) == seed["email"])
                )
            )
        ).scalars().all()
        inv_status = await db.scalar(select(OrganizationInvite.status).where(OrganizationInvite.id == seed["invite_id"]))
    assert len(members) == 1
    assert members[0].role == UserRole.REVIEWER
    assert members[0].active_session_id == win_sid
    assert inv_status == "accepted"

    async with _client(win_access) as cw:
        me = await cw.get("/v1/auth/me")
        assert me.status_code == 200
        ref = await cw.post("/v1/auth/refresh", json={"refresh_token": win_refresh})
        assert ref.status_code == 200, ref.text
