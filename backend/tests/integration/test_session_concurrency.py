"""Real PostgreSQL concurrency and session-consistency tests for org switching and invites."""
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
from app.db.models.user_activity import UserActivityLog
from app.db.models.agent import Agent
from app.db.models.document import Document
from app.db.models.organization import Organization
from app.db.models.organization_invite import OrganizationInvite
from app.db.models.user import User
from app.main import app


async def _wait_until_blocked_by(holder_pid: int, timeout: float = 5.0) -> None:
    """Deterministically wait until PostgreSQL reports a backend blocked on holder_pid's row lock."""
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


async def _seed_two_org_account(with_org_b_member: bool = True, with_invite: bool = False):
    from tests.unit.disposable_db import require_disposable_db

    await require_disposable_db()
    suffix = uuid.uuid4().hex[:8]
    email = f"conc-{suffix}@example.com"
    org_a_id = uuid.uuid4()
    org_b_id = uuid.uuid4()
    user_a_id = uuid.uuid4()
    user_b_id = uuid.uuid4() if with_org_b_member else None
    invite_id = uuid.uuid4() if with_invite else None
    sid_a = str(uuid.uuid4())
    sid_b = str(uuid.uuid4())
    pw_hash = get_password_hash("TestPass-Conc-123!")

    async with AsyncSessionLocal() as db:
        org_a = Organization(
            id=org_a_id,
            name=f"Conc Org A {suffix}",
            slug=f"conc-a-{suffix}",
            status=OrganizationStatus.ACTIVE,
            setup_completed=False,
        )
        org_b = Organization(
            id=org_b_id,
            name=f"Conc Org B {suffix}",
            slug=f"conc-b-{suffix}",
            status=OrganizationStatus.ACTIVE,
            setup_completed=True,
        )
        db.add_all([org_a, org_b])
        await db.flush()

        user_a = User(
            id=user_a_id,
            organization_id=org_a_id,
            name="Conc User A",
            email=email,
            hashed_password=pw_hash,
            role=UserRole.ADMIN,
            status=RecordStatus.ACTIVE,
            is_verified=True,
            active_session_id=sid_a,
        )
        db.add(user_a)
        if with_org_b_member:
            user_b = User(
                id=user_b_id,
                organization_id=org_b_id,
                name="Conc User B",
                email=email,
                hashed_password=pw_hash,
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
                is_verified=True,
                active_session_id=sid_b,
            )
            db.add(user_b)
        if with_invite:
            invite = OrganizationInvite(
                id=invite_id,
                organization_id=org_b_id,
                email=email,
                role=UserRole.REVIEWER,
                token=f"inv-tok-{suffix}",
                invited_by_id=user_a_id,
                expires_at=datetime.now(timezone.utc) + timedelta(days=1),
                status="pending",
            )
            db.add(invite)
        await db.commit()

    tok_a = create_access_token(
        subject=str(user_a_id),
        claims={
            "email": email,
            "role": "admin",
            "org_id": str(org_a_id),
            "name": "Conc User A",
            "session_id": sid_a,
        },
    )
    return {
        "org_a_id": org_a_id,
        "org_b_id": org_b_id,
        "user_a_id": user_a_id,
        "user_b_id": user_b_id,
        "invite_id": invite_id,
        "email": email,
        "password": "TestPass-Conc-123!",
        "tok_a": tok_a,
        "sid_a": sid_a,
    }


def _client(token: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
        timeout=15.0,
    )


@pytest.mark.asyncio
async def test_switch_org_concurrent_same_membership_preserves_single_authoritative_session():
    """Two concurrent switches targeting the same membership serialize cleanly; only DB winner stays valid."""
    seed = await _seed_two_org_account(with_org_b_member=True)

    async def do_switch():
        async with _client(seed["tok_a"]) as c:
            return await c.post(f"/v1/organizations/{seed['org_b_id']}/switch", json={})

    r1, r2 = await asyncio.gather(do_switch(), do_switch())
    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200, r2.text

    t1 = r1.json()["access_token"]
    t2 = r2.json()["access_token"]
    s1 = decode_token(t1)["session_id"]
    s2 = decode_token(t2)["session_id"]
    assert s1 != s2

    async with AsyncSessionLocal() as db:
        db_sid = await db.scalar(select(User.active_session_id).where(User.id == seed["user_b_id"]))
    assert db_sid in {s1, s2}

    winner_tok, loser_tok = (t1, t2) if db_sid == s1 else (t2, t1)
    async with _client(winner_tok) as cw, _client(loser_tok) as cl:
        me_win = await cw.get("/v1/auth/me")
        me_lose = await cl.get("/v1/auth/me")
    assert me_win.status_code == 200
    assert me_lose.status_code == 401
    assert "SESSION_SUPERSEDED" in me_lose.text


@pytest.mark.asyncio
async def test_switch_org_sequential_intent_order_second_commit_wins():
    """Serialized FIFO ordering guarantees second intent's token matches DB active_session_id."""
    seed = await _seed_two_org_account(with_org_b_member=True)

    async with _client(seed["tok_a"]) as c:
        r1 = await c.post(f"/v1/organizations/{seed['org_b_id']}/switch", json={})
        r2 = await c.post(f"/v1/organizations/{seed['org_b_id']}/switch", json={})
    assert r1.status_code == 200 and r2.status_code == 200
    t1 = r1.json()["access_token"]
    t2 = r2.json()["access_token"]
    s2 = decode_token(t2)["session_id"]

    async with AsyncSessionLocal() as db:
        db_sid = await db.scalar(select(User.active_session_id).where(User.id == seed["user_b_id"]))
    assert db_sid == s2

    async with _client(t2) as cw, _client(t1) as cl:
        assert (await cw.get("/v1/auth/me")).status_code == 200
        lose = await cl.get("/v1/auth/me")
        assert lose.status_code == 401
        assert "SESSION_SUPERSEDED" in lose.text


@pytest.mark.asyncio
async def test_switch_org_caller_logged_out_while_waiting_for_lock_fails_closed():
    """If caller logs out while switch waits on PostgreSQL org lock, no zombie token is minted."""
    seed = await _seed_two_org_account(with_org_b_member=True)
    async with AsyncSessionLocal() as db:
        orig_sid_b = await db.scalar(select(User.active_session_id).where(User.id == seed["user_b_id"]))

    async with AsyncSessionLocal() as lock_db:
        holder_pid = await lock_db.scalar(text("SELECT pg_backend_pid()"))
        await lock_db.execute(
            text("SELECT id FROM organizations WHERE id = :oid FOR UPDATE"),
            {"oid": str(seed["org_b_id"])},
        )
        # Dispatch switch (passes get_current_user, then blocks on org FOR UPDATE lock).
        async def do_switch():
            async with _client(seed["tok_a"]) as c:
                return await c.post(f"/v1/organizations/{seed['org_b_id']}/switch", json={})

        sw_task = asyncio.create_task(do_switch())
        await _wait_until_blocked_by(holder_pid)

        # Logout caller while switch is deterministically blocked on the real DB lock.
        async with _client(seed["tok_a"]) as c_out:
            out = await c_out.post("/v1/auth/logout")
            assert out.status_code == 200

        # Release lock so switch resumes and re-verifies caller active_session_id.
        await lock_db.rollback()
        sw_res = await sw_task

    assert sw_res.status_code == 401
    assert "SESSION_SUPERSEDED" in sw_res.text

    async with AsyncSessionLocal() as db:
        after_sid_b = await db.scalar(select(User.active_session_id).where(User.id == seed["user_b_id"]))
    assert after_sid_b == orig_sid_b


@pytest.mark.asyncio
async def test_accept_invite_direct_concurrent_double_accept_exactly_one_wins():
    """Row-locked OrganizationInvite ensures concurrent accepts succeed exactly once."""
    seed = await _seed_two_org_account(with_org_b_member=False, with_invite=True)

    async def do_accept():
        async with _client(seed["tok_a"]) as c:
            return await c.post(f"/v1/organizations/invites/{seed['invite_id']}/accept-direct", json={})

    r1, r2 = await asyncio.gather(do_accept(), do_accept())
    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [200, 404], f"Unexpected statuses: {statuses} ({r1.text} | {r2.text})"

    winner = r1 if r1.status_code == 200 else r2
    win_tok = winner.json()["access_token"]
    async with _client(win_tok) as c:
        assert (await c.get("/v1/auth/me")).status_code == 200

    async with AsyncSessionLocal() as db:
        inv_status = await db.scalar(
            select(OrganizationInvite.status).where(OrganizationInvite.id == seed["invite_id"])
        )
    assert inv_status == "accepted"


@pytest.mark.asyncio
async def test_accept_invite_then_switch_same_membership_preserves_invite_and_final_session():
    """FIFO invite-accept followed by switch(B) preserves accepted invite AND final valid token."""
    seed = await _seed_two_org_account(with_org_b_member=False, with_invite=True)

    async with _client(seed["tok_a"]) as c:
        r_inv = await c.post(f"/v1/organizations/invites/{seed['invite_id']}/accept-direct", json={})
        assert r_inv.status_code == 200, r_inv.text
        tok_inv = r_inv.json()["access_token"]

        r_sw = await c.post(f"/v1/organizations/{seed['org_b_id']}/switch", json={})
        assert r_sw.status_code == 200, r_sw.text
        tok_sw = r_sw.json()["access_token"]

    async with AsyncSessionLocal() as db:
        inv_status = await db.scalar(
            select(OrganizationInvite.status).where(OrganizationInvite.id == seed["invite_id"])
        )
    assert inv_status == "accepted"

    async with _client(tok_sw) as cw, _client(tok_inv) as cl:
        assert (await cw.get("/v1/auth/me")).status_code == 200
        lose = await cl.get("/v1/auth/me")
        assert lose.status_code == 401
        assert "SESSION_SUPERSEDED" in lose.text


@pytest.mark.asyncio
async def test_accept_invite_caller_logged_out_while_waiting_leaves_invite_pending():
    """If caller logs out while accept-direct waits on invite row lock, invite stays pending."""
    seed = await _seed_two_org_account(with_org_b_member=False, with_invite=True)

    async with AsyncSessionLocal() as lock_db:
        holder_pid = await lock_db.scalar(text("SELECT pg_backend_pid()"))
        await lock_db.execute(
            text("SELECT id FROM organization_invites WHERE id = :iid FOR UPDATE"),
            {"iid": str(seed["invite_id"])},
        )
        async def do_accept():
            async with _client(seed["tok_a"]) as c:
                return await c.post(f"/v1/organizations/invites/{seed['invite_id']}/accept-direct", json={})

        acc_task = asyncio.create_task(do_accept())
        await _wait_until_blocked_by(holder_pid)

        async with _client(seed["tok_a"]) as c_out:
            assert (await c_out.post("/v1/auth/logout")).status_code == 200

        await lock_db.rollback()
        acc_res = await acc_task

    assert acc_res.status_code == 401
    assert "SESSION_SUPERSEDED" in acc_res.text

    async with AsyncSessionLocal() as db:
        inv_status = await db.scalar(
            select(OrganizationInvite.status).where(OrganizationInvite.id == seed["invite_id"])
        )
    assert inv_status == "pending"


def _setup_payload(org_id: uuid.UUID, name: str) -> dict:
    return {
        "organization_id": str(org_id),
        "name": name,
        "domain_whitelist": ["example.com"],
        "allowed_auth_methods": ["google"],
        "industry": "Enterprise SaaS & Cloud Infrastructure",
        "trust_threshold": 0.8,
        "conflict_policy": "human_in_the_loop",
        "regulatory_frameworks": ["NIST AI 600-1"],
        "liability_cap_usd": 75000,
        "seed_baseline_policies": True,
        "initial_members": [{"email": f"member-{uuid.uuid4().hex[:6]}@example.com", "role": "reviewer"}],
    }


@pytest.mark.asyncio
async def test_setup_wizard_success_rotates_access_and_refresh_atomically():
    """Completing setup wizard commits mutations + rotated access/refresh tokens atomically."""
    seed = await _seed_two_org_account(with_org_b_member=False)
    new_name = f"Setup Completed {uuid.uuid4().hex[:6]}"

    async with _client(seed["tok_a"]) as c:
        res = await c.post("/v1/organizations/setup-wizard", json=_setup_payload(seed["org_a_id"], new_name))
    assert res.status_code == 200, res.text
    body = res.json()
    new_access = body["access_token"]
    new_refresh = body["refresh_token"]
    assert new_access and new_refresh
    new_sid = decode_token(new_access)["session_id"]
    assert new_sid != seed["sid_a"]
    assert decode_token(new_refresh)["session_id"] == new_sid

    async with AsyncSessionLocal() as db:
        org = await db.scalar(select(Organization).where(Organization.id == seed["org_a_id"]))
        db_sid = await db.scalar(select(User.active_session_id).where(User.id == seed["user_a_id"]))
        doc_count = await db.scalar(select(func.count(Document.id)).where(Document.organization_id == seed["org_a_id"]))
        agent_count = await db.scalar(select(func.count(Agent.id)).where(Agent.organization_id == seed["org_a_id"]))
        act_count = await db.scalar(select(func.count(UserActivityLog.id)).where(UserActivityLog.organization_id == seed["org_a_id"]))
    assert org.setup_completed is True
    assert org.name == new_name
    assert db_sid == new_sid
    assert doc_count == 1 and agent_count == 1 and act_count == 1

    async with _client(new_access) as c_new, _client(seed["tok_a"]) as c_old:
        assert (await c_new.get("/v1/auth/me")).status_code == 200
        old_me = await c_old.get("/v1/auth/me")
        assert old_me.status_code == 401
        assert "SESSION_SUPERSEDED" in old_me.text
        ref = await c_new.post("/v1/auth/refresh", json={"refresh_token": new_refresh})
        assert ref.status_code == 200, ref.text


@pytest.mark.asyncio
async def test_setup_wizard_caller_logged_out_while_waiting_for_lock_fails_closed():
    """If caller logs out while setup waits on org lock, zero mutations commit and session stays revoked."""
    seed = await _seed_two_org_account(with_org_b_member=False)
    async with AsyncSessionLocal() as db:
        orig_name = await db.scalar(select(Organization.name).where(Organization.id == seed["org_a_id"]))

    async with AsyncSessionLocal() as lock_db:
        holder_pid = await lock_db.scalar(text("SELECT pg_backend_pid()"))
        await lock_db.execute(
            text("SELECT id FROM organizations WHERE id = :oid FOR UPDATE"),
            {"oid": str(seed["org_a_id"])},
        )

        async def do_setup():
            async with _client(seed["tok_a"]) as c:
                return await c.post(
                    "/v1/organizations/setup-wizard",
                    json=_setup_payload(seed["org_a_id"], "Should Roll Back Logout"),
                )

        setup_task = asyncio.create_task(do_setup())
        await _wait_until_blocked_by(holder_pid)

        async with _client(seed["tok_a"]) as c_out:
            assert (await c_out.post("/v1/auth/logout")).status_code == 200

        await lock_db.rollback()
        setup_res = await setup_task

    assert setup_res.status_code == 401
    assert "SESSION_SUPERSEDED" in setup_res.text

    async with AsyncSessionLocal() as db:
        org = await db.scalar(select(Organization).where(Organization.id == seed["org_a_id"]))
        db_sid = await db.scalar(select(User.active_session_id).where(User.id == seed["user_a_id"]))
        doc_count = await db.scalar(select(func.count(Document.id)).where(Document.organization_id == seed["org_a_id"]))
        agent_count = await db.scalar(select(func.count(Agent.id)).where(Agent.organization_id == seed["org_a_id"]))
        inv_count = await db.scalar(select(func.count(OrganizationInvite.id)).where(OrganizationInvite.organization_id == seed["org_a_id"]))
        act_count = await db.scalar(select(func.count(UserActivityLog.id)).where(UserActivityLog.organization_id == seed["org_a_id"]))
    assert org.setup_completed is False
    assert org.name == orig_name
    assert db_sid is None
    assert doc_count == 0 and agent_count == 0 and inv_count == 0 and act_count == 0


@pytest.mark.asyncio
async def test_setup_wizard_newer_login_while_waiting_for_lock_fails_closed():
    """If a newer login supersedes caller while setup waits on org lock, setup fails closed and newer session wins."""
    seed = await _seed_two_org_account(with_org_b_member=False)
    async with AsyncSessionLocal() as db:
        orig_name = await db.scalar(select(Organization.name).where(Organization.id == seed["org_a_id"]))

    async with AsyncSessionLocal() as lock_db:
        holder_pid = await lock_db.scalar(text("SELECT pg_backend_pid()"))
        await lock_db.execute(
            text("SELECT id FROM organizations WHERE id = :oid FOR UPDATE"),
            {"oid": str(seed["org_a_id"])},
        )

        async def do_setup():
            async with _client(seed["tok_a"]) as c:
                return await c.post(
                    "/v1/organizations/setup-wizard",
                    json=_setup_payload(seed["org_a_id"], "Should Roll Back New Login"),
                )

        setup_task = asyncio.create_task(do_setup())
        await _wait_until_blocked_by(holder_pid)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            timeout=15.0,
        ) as c_login:
            login_res = await c_login.post(
                "/v1/auth/login",
                json={"email": seed["email"], "password": seed["password"]},
            )
            assert login_res.status_code == 200, login_res.text
            tok_new = login_res.json()["access_token"]
            sid_new = decode_token(tok_new)["session_id"]

        await lock_db.rollback()
        setup_res = await setup_task

    assert setup_res.status_code == 401
    assert "SESSION_SUPERSEDED" in setup_res.text

    async with AsyncSessionLocal() as db:
        org = await db.scalar(select(Organization).where(Organization.id == seed["org_a_id"]))
        db_sid = await db.scalar(select(User.active_session_id).where(User.id == seed["user_a_id"]))
        doc_count = await db.scalar(select(func.count(Document.id)).where(Document.organization_id == seed["org_a_id"]))
        agent_count = await db.scalar(select(func.count(Agent.id)).where(Agent.organization_id == seed["org_a_id"]))
        inv_count = await db.scalar(select(func.count(OrganizationInvite.id)).where(OrganizationInvite.organization_id == seed["org_a_id"]))
        act_count = await db.scalar(select(func.count(UserActivityLog.id)).where(UserActivityLog.organization_id == seed["org_a_id"]))
    assert org.setup_completed is False
    assert org.name == orig_name
    assert db_sid == sid_new
    assert doc_count == 0 and agent_count == 0 and inv_count == 0 and act_count == 0

    async with _client(tok_new) as c_new, _client(seed["tok_a"]) as c_old:
        assert (await c_new.get("/v1/auth/me")).status_code == 200
        old_me = await c_old.get("/v1/auth/me")
        assert old_me.status_code == 401
        assert "SESSION_SUPERSEDED" in old_me.text
