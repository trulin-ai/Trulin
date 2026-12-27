"""Real PostgreSQL integration tests for organization setup wizard invitation lifecycle."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select

from app.core.security import create_access_token, get_password_hash
from app.db.database import AsyncSessionLocal
from app.db.enums import OrganizationStatus, RecordStatus, UserRole
from app.db.models.organization import Organization
from app.db.models.organization_invite import OrganizationInvite
from app.db.models.user import User
from app.main import app


async def _seed_admin_and_orgs():
    from tests.unit.disposable_db import require_disposable_db

    await require_disposable_db()
    suffix = uuid.uuid4().hex[:8]
    org_a_id = uuid.uuid4()
    org_other_id = uuid.uuid4()
    admin_id = uuid.uuid4()
    existing_member_id = uuid.uuid4()
    recipient_id = uuid.uuid4()
    wrong_user_id = uuid.uuid4()
    admin_sid = str(uuid.uuid4())
    recipient_sid = str(uuid.uuid4())
    wrong_sid = str(uuid.uuid4())
    pw_hash = get_password_hash("TestPass-Inv-123!")

    admin_email = f"admin-{suffix}@example.com"
    existing_email = f"existing-{suffix}@example.com"
    recipient_email = f"recipient-{suffix}@example.com"
    wrong_email = f"wrong-{suffix}@example.com"
    escalated_email = f"escalated-{suffix}@example.com"
    new_email = f"newmember-{suffix}@example.com"

    async with AsyncSessionLocal() as db:
        db.add_all([
            Organization(
                id=org_a_id,
                name=f"Setup Inv Org {suffix}",
                slug=f"setup-inv-{suffix}",
                status=OrganizationStatus.ACTIVE,
                setup_completed=False,
            ),
            Organization(
                id=org_other_id,
                name=f"Other Org {suffix}",
                slug=f"other-inv-{suffix}",
                status=OrganizationStatus.ACTIVE,
                setup_completed=True,
            ),
        ])
        await db.flush()
        db.add_all([
            User(
                id=admin_id,
                organization_id=org_a_id,
                name="Setup Admin",
                email=admin_email,
                hashed_password=pw_hash,
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
                is_verified=True,
                active_session_id=admin_sid,
            ),
            User(
                id=existing_member_id,
                organization_id=org_a_id,
                name="Existing Member",
                email=existing_email,
                hashed_password=pw_hash,
                role=UserRole.VIEWER,
                status=RecordStatus.ACTIVE,
                is_verified=True,
            ),
            User(
                id=recipient_id,
                organization_id=org_other_id,
                name="Eligible Recipient",
                email=recipient_email,
                hashed_password=pw_hash,
                role=UserRole.VIEWER,
                status=RecordStatus.ACTIVE,
                is_verified=True,
                active_session_id=recipient_sid,
            ),
            User(
                id=wrong_user_id,
                organization_id=org_other_id,
                name="Wrong User",
                email=wrong_email,
                hashed_password=pw_hash,
                role=UserRole.VIEWER,
                status=RecordStatus.ACTIVE,
                is_verified=True,
                active_session_id=wrong_sid,
            ),
        ])
        await db.commit()

    def _tok(uid: uuid.UUID, oid: uuid.UUID, email: str, role: str, name: str, sid: str) -> str:
        return create_access_token(
            subject=str(uid),
            claims={"email": email, "role": role, "org_id": str(oid), "name": name, "session_id": sid},
        )

    return {
        "org_a_id": org_a_id,
        "org_other_id": org_other_id,
        "admin_id": admin_id,
        "existing_email": existing_email,
        "recipient_email": recipient_email,
        "wrong_email": wrong_email,
        "escalated_email": escalated_email,
        "new_email": new_email,
        "admin_tok": _tok(admin_id, org_a_id, admin_email, "admin", "Setup Admin", admin_sid),
        "recipient_tok": _tok(recipient_id, org_other_id, recipient_email, "viewer", "Eligible Recipient", recipient_sid),
        "wrong_tok": _tok(wrong_user_id, org_other_id, wrong_email, "viewer", "Wrong User", wrong_sid),
    }


def _client(token: str | None = None) -> httpx.AsyncClient:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers=headers,
        timeout=15.0,
    )


def _setup_payload(org_id: uuid.UUID, initial_members: list[dict]) -> dict:
    return {
        "organization_id": str(org_id),
        "name": f"Configured Org {org_id.hex[:6]}",
        "domain_whitelist": ["example.com"],
        "allowed_auth_methods": ["google"],
        "industry": "Enterprise SaaS & Cloud Infrastructure",
        "trust_threshold": 0.8,
        "conflict_policy": "human_in_the_loop",
        "regulatory_frameworks": ["NIST AI 600-1"],
        "liability_cap_usd": 75000,
        "seed_baseline_policies": True,
        "initial_members": initial_members,
    }


@pytest.mark.asyncio
async def test_setup_wizard_invitation_pending_discoverable_and_accept_direct_lifecycle():
    """Setup creates genuinely pending invites; eligible recipient discovers and accepts once."""
    seed = await _seed_admin_and_orgs()

    async with _client(seed["admin_tok"]) as c_admin:
        res = await c_admin.post(
            "/v1/organizations/setup-wizard",
            json=_setup_payload(
                seed["org_a_id"],
                [
                    {"email": seed["recipient_email"].upper(), "role": "reviewer"},
                    {"email": seed["recipient_email"], "role": "developer"},  # duplicate ignored
                    {"email": seed["existing_email"].upper(), "role": "reviewer"},  # already a member
                    {"email": seed["escalated_email"], "role": "admin"},  # capped to viewer
                ],
            ),
        )
    assert res.status_code == 200, res.text
    admin_new_tok = res.json()["access_token"]
    assert res.json()["refresh_token"]

    async with AsyncSessionLocal() as db:
        invites = (
            await db.execute(
                select(OrganizationInvite).where(OrganizationInvite.organization_id == seed["org_a_id"])
            )
        ).scalars().all()
        premature_member = await db.scalar(
            select(User.id).where(
                (User.organization_id == seed["org_a_id"])
                & (func.lower(User.email) == seed["recipient_email"])
            )
        )
    assert premature_member is None
    assert len(invites) == 2
    by_email = {inv.email: inv for inv in invites}
    rec_inv = by_email[seed["recipient_email"]]
    esc_inv = by_email[seed["escalated_email"]]
    assert rec_inv.status == "pending"
    assert rec_inv.role == UserRole.REVIEWER
    assert rec_inv.invited_by_id == seed["admin_id"]
    assert rec_inv.expires_at > datetime.now(timezone.utc)
    assert rec_inv.token
    assert esc_inv.status == "pending"
    assert esc_inv.role == UserRole.VIEWER
    assert seed["existing_email"] not in by_email

    # Premature org switch denied before acceptance.
    async with _client(seed["recipient_tok"]) as c_rec:
        sw_denied = await c_rec.post(f"/v1/organizations/{seed['org_a_id']}/switch", json={})
        assert sw_denied.status_code == 403

        my_invs = await c_rec.get("/v1/organizations/my-invitations")
        assert my_invs.status_code == 200, my_invs.text
        assert any(i["id"] == str(rec_inv.id) and i["status"] == "pending" for i in my_invs.json())

    # Admin pending list & public token inspection both expose the pending invite.
    async with _client(admin_new_tok) as c_admin_new, _client() as c_anon:
        org_invs = await c_admin_new.get(f"/v1/organizations/{seed['org_a_id']}/invites")
        assert org_invs.status_code == 200
        assert any(i["id"] == str(rec_inv.id) and i["status"] == "pending" for i in org_invs.json())

        insp = await c_anon.get(f"/v1/organizations/invites/inspect?token={rec_inv.token}")
        assert insp.status_code == 200, insp.text
        assert insp.json()["is_expired"] is False
        assert insp.json()["role"] == "reviewer"

    # Recipient accepts through accept-direct.
    async with _client(seed["recipient_tok"]) as c_rec:
        acc = await c_rec.post(f"/v1/organizations/invites/{rec_inv.id}/accept-direct", json={})
        assert acc.status_code == 200, acc.text
        rec_new_tok = acc.json()["access_token"]

    async with AsyncSessionLocal() as db:
        refreshed_inv = await db.scalar(select(OrganizationInvite).where(OrganizationInvite.id == rec_inv.id))
        members = (
            await db.execute(
                select(User).where(
                    (User.organization_id == seed["org_a_id"])
                    & (func.lower(User.email) == seed["recipient_email"])
                )
            )
        ).scalars().all()
    assert refreshed_inv.status == "accepted"
    assert len(members) == 1
    assert members[0].role == UserRole.REVIEWER
    assert members[0].status == RecordStatus.ACTIVE

    # Accepted session is valid; invite disappears from pending lists; duplicate accepts fail.
    async with _client(rec_new_tok) as c_rec_new, _client(admin_new_tok) as c_admin_new, _client() as c_anon:
        me = await c_rec_new.get("/v1/auth/me")
        assert me.status_code == 200
        assert me.json()["organization_id"] == str(seed["org_a_id"])
        assert me.json()["role"] == "reviewer"

        dup_direct = await c_rec_new.post(f"/v1/organizations/invites/{rec_inv.id}/accept-direct", json={})
        assert dup_direct.status_code == 404

        dup_token = await c_anon.post("/v1/organizations/invites/accept", json={"token": rec_inv.token})
        assert dup_token.status_code == 400

        after_my_invs = await c_rec_new.get("/v1/organizations/my-invitations")
        assert not any(i["id"] == str(rec_inv.id) for i in after_my_invs.json())

        after_org_invs = await c_admin_new.get(f"/v1/organizations/{seed['org_a_id']}/invites")
        assert not any(i["id"] == str(rec_inv.id) for i in after_org_invs.json())

    async with AsyncSessionLocal() as db:
        count_members = await db.scalar(
            select(func.count(User.id)).where(
                (User.organization_id == seed["org_a_id"])
                & (func.lower(User.email) == seed["recipient_email"])
            )
        )
        final_role = await db.scalar(
            select(User.role).where(
                (User.organization_id == seed["org_a_id"])
                & (func.lower(User.email) == seed["recipient_email"])
            )
        )
    assert count_members == 1
    assert final_role == UserRole.REVIEWER


@pytest.mark.asyncio
async def test_setup_wizard_invitation_accept_by_token_for_new_user():
    """New external recipient accepts setup-created invite via public token endpoint."""
    seed = await _seed_admin_and_orgs()

    async with _client(seed["admin_tok"]) as c_admin:
        res = await c_admin.post(
            "/v1/organizations/setup-wizard",
            json=_setup_payload(seed["org_a_id"], [{"email": seed["new_email"], "role": "data_owner"}]),
        )
    assert res.status_code == 200, res.text

    async with AsyncSessionLocal() as db:
        inv = await db.scalar(
            select(OrganizationInvite).where(
                (OrganizationInvite.organization_id == seed["org_a_id"])
                & (OrganizationInvite.email == seed["new_email"])
            )
        )
        premature = await db.scalar(
            select(User.id).where(
                (User.organization_id == seed["org_a_id"])
                & (func.lower(User.email) == seed["new_email"])
            )
        )
    assert inv is not None and inv.status == "pending"
    assert inv.role == UserRole.DATA_OWNER
    assert premature is None

    async with _client() as c_anon:
        acc = await c_anon.post(
            "/v1/organizations/invites/accept",
            json={"token": inv.token, "full_name": "New Setup Member", "password": "NewMemberPass-123!"},
        )
        assert acc.status_code == 200, acc.text
        tok = acc.json()["access_token"]
        dup = await c_anon.post("/v1/organizations/invites/accept", json={"token": inv.token})
        assert dup.status_code == 400

    async with _client(tok) as c_member:
        me = await c_member.get("/v1/auth/me")
        assert me.status_code == 200
        assert me.json()["organization_id"] == str(seed["org_a_id"])
        assert me.json()["role"] == "data_owner"

    async with AsyncSessionLocal() as db:
        inv_status = await db.scalar(select(OrganizationInvite.status).where(OrganizationInvite.id == inv.id))
        member_count = await db.scalar(
            select(func.count(User.id)).where(
                (User.organization_id == seed["org_a_id"])
                & (func.lower(User.email) == seed["new_email"])
            )
        )
    assert inv_status == "accepted"
    assert member_count == 1


@pytest.mark.asyncio
async def test_setup_wizard_invitation_negative_controls_wrong_user_invalid_revoked_expired():
    """Wrong user, invalid token, revoked invite, and expired invite fail closed with no membership."""
    seed = await _seed_admin_and_orgs()

    async with _client(seed["admin_tok"]) as c_admin:
        res = await c_admin.post(
            "/v1/organizations/setup-wizard",
            json=_setup_payload(
                seed["org_a_id"],
                [
                    {"email": seed["recipient_email"], "role": "reviewer"},
                    {"email": seed["new_email"], "role": "reviewer"},
                ],
            ),
        )
    assert res.status_code == 200, res.text
    admin_new_tok = res.json()["access_token"]

    async with AsyncSessionLocal() as db:
        invs = {
            i.email: i
            for i in (
                await db.execute(
                    select(OrganizationInvite).where(OrganizationInvite.organization_id == seed["org_a_id"])
                )
            ).scalars().all()
        }
    rec_inv = invs[seed["recipient_email"]]
    exp_inv = invs[seed["new_email"]]
    assert rec_inv.status == "pending" and exp_inv.status == "pending"

    # 1. Wrong authenticated recipient denied (403); invite stays pending.
    async with _client(seed["wrong_tok"]) as c_wrong:
        bad = await c_wrong.post(f"/v1/organizations/invites/{rec_inv.id}/accept-direct", json={})
        assert bad.status_code == 403

    # 2. Invalid token denied.
    async with _client() as c_anon:
        assert (await c_anon.get("/v1/organizations/invites/inspect?token=bogus-invalid-token")).status_code == 404
        assert (await c_anon.post("/v1/organizations/invites/accept", json={"token": "bogus-invalid-token"})).status_code == 400

    # 3. Revoked invite cannot be accepted through either path.
    async with _client(admin_new_tok) as c_admin_new:
        rev = await c_admin_new.delete(f"/v1/organizations/{seed['org_a_id']}/invites/{rec_inv.id}")
        assert rev.status_code == 204
    async with _client(seed["recipient_tok"]) as c_rec, _client() as c_anon:
        assert (await c_rec.post(f"/v1/organizations/invites/{rec_inv.id}/accept-direct", json={})).status_code == 404
        assert (await c_anon.post("/v1/organizations/invites/accept", json={"token": rec_inv.token})).status_code == 400

    # 4. Expired invite reports is_expired=True and fails acceptance closed.
    async with AsyncSessionLocal() as db:
        db_exp = await db.scalar(select(OrganizationInvite).where(OrganizationInvite.id == exp_inv.id))
        db_exp.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        await db.commit()

    async with _client() as c_anon:
        insp_exp = await c_anon.get(f"/v1/organizations/invites/inspect?token={exp_inv.token}")
        assert insp_exp.status_code == 200
        assert insp_exp.json()["is_expired"] is True
        acc_exp = await c_anon.post("/v1/organizations/invites/accept", json={"token": exp_inv.token})
        assert acc_exp.status_code == 400

    async with AsyncSessionLocal() as db:
        exp_status = await db.scalar(select(OrganizationInvite.status).where(OrganizationInvite.id == exp_inv.id))
        rev_status = await db.scalar(select(OrganizationInvite.status).where(OrganizationInvite.id == rec_inv.id))
        created_members = await db.scalar(
            select(func.count(User.id)).where(
                (User.organization_id == seed["org_a_id"])
                & (func.lower(User.email).in_([seed["recipient_email"], seed["wrong_email"], seed["new_email"]]))
            )
        )
    assert exp_status == "expired"
    assert rev_status == "revoked"
    assert created_members == 0
