"""PQ3-D8 Real PostgreSQL Two-Transaction Publication Consistency Regressions.

ZERO mocking of _revalidate_active_citations(). Uses real production ChatService, real
PostgreSQL 16 row & shared/exclusive advisory locks, separate AsyncSession transactions,
deterministic asyncio.Event synchronization barriers, and pg_stat_activity / pg_locks
observations.

Covers:
  A. Workspace access revocation racing verified answer publication (both orderings).
  B. Evidence deletion racing verified answer publication (both orderings).
  C. Document supersession racing verified answer publication (both orderings).
  D. User deactivation racing verified answer publication.
  E. Source archive/deactivation racing verified answer publication.
  F. Successful unchanged-evidence publication (with D4 version provenance).
  G. Publication commit failure rolls back cleanly without returning verified answer.
  + Post-revocation GET /v1/chat/sessions/{id} redaction check.
"""

from __future__ import annotations

import asyncio
import decimal
import json
import os
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.chat import _serialize_scoped_session
from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus, OrganizationStatus, RecordStatus, UserRole
from app.db.models.chat import ChatMessage, ChatSession
from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.claim_trust_score import ClaimTrustScore
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User
from app.services.chat_service import ChatService
from app.services.document_lifecycle import lock_document, lock_source


async def _seed_fixture(label: str) -> dict:
    async with AsyncSessionLocal() as db:
        user_id = uuid.uuid4()
        org_id = uuid.uuid4()
        src_id = uuid.uuid4()
        folder_id = uuid.uuid4()
        doc_id = uuid.uuid4()
        ver_id = uuid.uuid4()
        claim_id = uuid.uuid4()
        ev_id = uuid.uuid4()
        sess_id = uuid.uuid4()

        db.add(Organization(
            id=org_id,
            name=f"D8 Org {label}",
            slug=f"d8-{label}-{uuid.uuid4().hex[:6]}",
            status=OrganizationStatus.ACTIVE,
            governance_config={"workspaces": [{"id": "ws_main", "name": "Main", "domain": "governance", "member_ids": [str(user_id)]}]},
        ))
        await db.flush()
        db.add(User(
            id=user_id,
            organization_id=org_id,
            email=f"d8-{label}-{uuid.uuid4().hex[:6]}@example.com",
            name="Alice",
            role=UserRole.DEVELOPER,
            status=RecordStatus.ACTIVE,
        ))
        db.add(DataSource(
            id=src_id,
            organization_id=org_id,
            workspace_id="ws_main",
            name="Policy Repo",
            source_type="manual",
            external_id=f"d8://{uuid.uuid4()}",
            authority_level=90,
            status=RecordStatus.ACTIVE,
        ))
        await db.flush()
        db.add(Folder(id=folder_id, organization_id=org_id, workspace_id="ws_main", name="Policies"))
        await db.flush()
        db.add(Document(
            id=doc_id,
            organization_id=org_id,
            source_id=src_id,
            folder_id=folder_id,
            external_id=f"d8-doc://{uuid.uuid4()}",
            title="Travel Policy",
            document_type="policy",
            content_uri="Standard employee travel reimbursement limit is $880 USD per trip.",
            content_hash=uuid.uuid4().hex,
            status=RecordStatus.ACTIVE,
        ))
        await db.flush()
        db.add(DocumentVersion(
            id=ver_id,
            document_id=doc_id,
            version_number=1,
            content_hash=uuid.uuid4().hex,
            content_uri="Standard employee travel reimbursement limit is $880 USD per trip.",
            is_current=True,
        ))
        await db.flush()
        db.add(Claim(
            id=claim_id,
            organization_id=org_id,
            document_version_id=ver_id,
            claim_text="Standard employee travel reimbursement limit is $880 USD per trip.",
            subject="Employee",
            predicate="travel_limit",
            object="$880 USD",
            claim_type="policy",
            status=ClaimStatus.VERIFIED,
        ))
        await db.flush()
        db.add(ClaimEvidence(
            id=ev_id,
            claim_id=claim_id,
            document_id=doc_id,
            evidence_type="verbatim_quote",
            section="Sec 1",
            page_number=1,
            text_span="Standard employee travel reimbursement limit is $880 USD per trip.",
        ))
        db.add(ClaimTrustScore(
            id=uuid.uuid4(),
            claim_id=claim_id,
            source_score=decimal.Decimal("0.92"),
            freshness_score=decimal.Decimal("0.95"),
            evidence_score=decimal.Decimal("0.95"),
            consistency_score=decimal.Decimal("1.0"),
            authority_score=decimal.Decimal("0.90"),
            human_score=decimal.Decimal("0.0"),
            overall_score=decimal.Decimal("0.92"),
            scoring_model="multi_factor_trust_v1",
            scoring_version="1.0.0",
        ))
        db.add(ChatSession(
            id=sess_id,
            organization_id=org_id,
            user_id=user_id,
            user_name="Alice",
            user_role="developer",
            title="D8 Test",
            workspace_id="ws_main",
            domain="governance",
        ))
        await db.commit()
        return {
            "org_id": org_id, "user_id": user_id, "src_id": src_id, "folder_id": folder_id,
            "doc_id": doc_id, "ver_id": ver_id, "claim_id": claim_id, "ev_id": ev_id, "sess_id": sess_id,
        }


async def _cleanup(org_id: uuid.UUID) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Organization).where(Organization.id == org_id))
        await db.commit()


async def _observe_blocked_mutation() -> dict:
    async with AsyncSessionLocal() as pdb:
        rows = (await pdb.execute(text(
            "SELECT pid, state, wait_event_type, wait_event, pg_blocking_pids(pid) AS blockers, left(query, 90) AS q "
            "FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid() "
            "AND wait_event_type = 'Lock'"
        ))).all()
        return {
            "blocked_count": len(rows),
            "sample": [
                {"pid": r.pid, "wait_event": r.wait_event, "blockers": list(r.blockers or []), "q": r.q}
                for r in rows
            ],
        }


async def _run_mutation_wins_first(label: str, mutate_fn) -> dict:
    """Order 1: Invalidating mutation commits BEFORE chat enters locked publication validation."""
    fx = await _seed_fixture(label)
    try:
        before_reval = asyncio.Event()
        mutation_committed = asyncio.Event()

        async def _tx_chat():
            async with AsyncSessionLocal() as db:
                svc = ChatService(db)
                orig_reval = svc._revalidate_active_citations

                async def _barrier_reval(**kwargs):
                    before_reval.set()
                    await asyncio.wait_for(mutation_committed.wait(), timeout=5.0)
                    return await orig_reval(**kwargs)  # real locked validation, NEVER mocked

                svc._revalidate_active_citations = _barrier_reval
                return await svc.process_user_message(
                    session_id=fx["sess_id"],
                    organization_id=fx["org_id"],
                    content="What is the standard employee travel reimbursement limit?",
                    user_id=fx["user_id"],
                    user_name="Alice",
                    user_role="developer",
                    workspace_id="ws_main",
                )

        async def _tx_mutate():
            await asyncio.wait_for(before_reval.wait(), timeout=5.0)
            async with AsyncSessionLocal() as mdb:
                await mutate_fn(mdb, fx)
                await mdb.commit()
            mutation_committed.set()

        chat_res, _ = await asyncio.gather(_tx_chat(), _tx_mutate())
        async with AsyncSessionLocal() as vdb:
            msg = await vdb.get(ChatMessage, uuid.UUID(chat_res["assistant_message"]["id"]))
            pmeta = msg.metadata_json or {}

        assert chat_res["assistant_message"]["metadata_json"]["answer_verified"] is False
        assert chat_res["assistant_message"]["metadata_json"]["citations"] == []
        assert pmeta["answer_verified"] is False
        assert pmeta["is_abstention"] is True
        assert pmeta["answer_status"] == "ABSTAINED"
        assert pmeta["citations"] == []
        return {"scenario": label, "order": "mutation_wins_first", "persisted_verified": pmeta["answer_verified"], "status": pmeta["answer_status"]}
    finally:
        await _cleanup(fx["org_id"])


async def _run_chat_wins_first(label: str, mutate_fn) -> dict:
    """Order 2: Chat acquires shared locks & validates, concurrent mutation BLOCKS on PG lock until chat commits."""
    fx = await _seed_fixture(label)
    try:
        locks_held = asyncio.Event()
        release_commit = asyncio.Event()
        obs: dict = {}

        async def _tx_chat():
            async with AsyncSessionLocal() as db:
                svc = ChatService(db)
                orig_reval = svc._revalidate_active_citations

                async def _barrier_reval(**kwargs):
                    ok = await orig_reval(**kwargs)  # real locked validation holding FOR SHARE + shared advisory locks
                    assert ok is True
                    locks_held.set()
                    await asyncio.wait_for(release_commit.wait(), timeout=5.0)
                    return ok

                svc._revalidate_active_citations = _barrier_reval
                return await svc.process_user_message(
                    session_id=fx["sess_id"],
                    organization_id=fx["org_id"],
                    content="What is the standard employee travel reimbursement limit?",
                    user_id=fx["user_id"],
                    user_name="Alice",
                    user_role="developer",
                    workspace_id="ws_main",
                )

        async def _tx_mutate():
            await asyncio.wait_for(locks_held.wait(), timeout=5.0)
            async with AsyncSessionLocal() as mdb:
                await mutate_fn(mdb, fx)
                await mdb.commit()

        async def _observer():
            await asyncio.wait_for(locks_held.wait(), timeout=5.0)
            # Poll pg_stat_activity until the mutation is observed blocked on a PG Lock, up to 2s
            for _ in range(40):
                snap = await _observe_blocked_mutation()
                if snap["blocked_count"] > 0:
                    obs.update(snap)
                    break
                await asyncio.sleep(0.05)
            release_commit.set()

        chat_res, _, _ = await asyncio.gather(_tx_chat(), _tx_mutate(), _observer())

        assert obs.get("blocked_count", 0) >= 1, f"{label}: mutation was NOT blocked by chat's locks!"
        assert chat_res["assistant_message"]["metadata_json"]["answer_verified"] is True
        assert chat_res["assistant_message"]["metadata_json"]["citations"]
        return {
            "scenario": label,
            "order": "chat_wins_first",
            "persisted_verified": True,
            "pg_lock_observed": obs,
        }
    finally:
        await _cleanup(fx["org_id"])


async def _mut_revoke_workspace(mdb: AsyncSession, fx: dict):
    org = await mdb.scalar(select(Organization).where(Organization.id == fx["org_id"]).with_for_update())
    org.governance_config = {"workspaces": [{"id": "ws_main", "name": "Main", "domain": "governance", "member_ids": []}]}


async def _mut_delete_evidence(mdb: AsyncSession, fx: dict):
    await mdb.execute(delete(ClaimEvidence).where(ClaimEvidence.id == fx["ev_id"]))


async def _mut_supersede_doc(mdb: AsyncSession, fx: dict):
    await lock_document(mdb, fx["doc_id"])
    await mdb.execute(update(DocumentVersion).where(DocumentVersion.id == fx["ver_id"]).values(is_current=False))
    await mdb.execute(update(Claim).where(Claim.id == fx["claim_id"]).values(status=ClaimStatus.SUPERSEDED))


async def _mut_deactivate_user(mdb: AsyncSession, fx: dict):
    await mdb.execute(select(Organization.id).where(Organization.id == fx["org_id"]).with_for_update())
    await mdb.execute(update(User).where(User.id == fx["user_id"]).values(status=RecordStatus.INACTIVE))


async def _mut_archive_source(mdb: AsyncSession, fx: dict):
    await mdb.execute(select(Organization.id).where(Organization.id == fx["org_id"]).with_for_update())
    await lock_source(mdb, fx["src_id"])
    await mdb.execute(update(DataSource).where(DataSource.id == fx["src_id"]).values(status=RecordStatus.INACTIVE))


@pytest.mark.asyncio
async def test_pq3_d8_all_real_pg_concurrency_scenarios():
    records = []
    # A. Workspace revocation — both orderings
    records.append(await _run_mutation_wins_first("A_ws_revoke_mut_first", _mut_revoke_workspace))
    records.append(await _run_chat_wins_first("A_ws_revoke_chat_first", _mut_revoke_workspace))
    # B. Evidence deletion — both orderings
    records.append(await _run_mutation_wins_first("B_ev_delete_mut_first", _mut_delete_evidence))
    records.append(await _run_chat_wins_first("B_ev_delete_chat_first", _mut_delete_evidence))
    # C. Document supersession — both orderings
    records.append(await _run_mutation_wins_first("C_doc_super_mut_first", _mut_supersede_doc))
    records.append(await _run_chat_wins_first("C_doc_super_chat_first", _mut_supersede_doc))
    # D. User deactivation
    records.append(await _run_mutation_wins_first("D_user_deact_mut_first", _mut_deactivate_user))
    # E. Source archive/deactivation
    records.append(await _run_mutation_wins_first("E_src_archive_mut_first", _mut_archive_source))

    # F. Successful unchanged publication + D4 version provenance + post-revocation reopening redaction
    fx = await _seed_fixture("F_ok_and_reopen")
    try:
        async with AsyncSessionLocal() as db:
            svc = ChatService(db)
            ok_res = await svc.process_user_message(
                session_id=fx["sess_id"],
                organization_id=fx["org_id"],
                content="What is the standard employee travel reimbursement limit?",
                user_id=fx["user_id"],
                user_name="Alice",
                user_role="developer",
                workspace_id="ws_main",
            )
        meta = ok_res["assistant_message"]["metadata_json"]
        assert meta["answer_verified"] is True
        assert meta["citations"]
        assert meta["citations"][0]["document_version_id"] == str(fx["ver_id"])
        assert meta["citations"][0]["version_number"] == 1
        records.append({"scenario": "F_unchanged_ok", "persisted_verified": True, "version_number": 1})

        # Post-publication revocation: already-committed message is redacted on reopen!
        async with AsyncSessionLocal() as mdb:
            await _mut_revoke_workspace(mdb, fx)
            await mdb.commit()
        async with AsyncSessionLocal() as rdb:
            from sqlalchemy.orm import selectinload
            sess = await rdb.scalar(
                select(ChatSession).options(selectinload(ChatSession.messages)).where(ChatSession.id == fx["sess_id"])
            )
            usr = await rdb.get(User, fx["user_id"])
            reopened = await _serialize_scoped_session(rdb, sess, usr)
        assert any((m.get("metadata_json") or {}).get("revoked") is True for m in reopened["messages"])
        records.append({"scenario": "F_post_revoke_reopen_redacted", "revoked": True})
    finally:
        await _cleanup(fx["org_id"])

    # G. Publication commit failure rolls back cleanly without fabricating success
    fx_g = await _seed_fixture("G_commit_fail")
    try:
        async with AsyncSessionLocal() as db:
            svc = ChatService(db)
            real_commit = db.commit
            commit_calls = {"n": 0}

            async def _fail_second_commit():
                commit_calls["n"] += 1
                if commit_calls["n"] == 2:
                    raise RuntimeError("simulated publication commit failure")
                await real_commit()

            with patch.object(db, "commit", side_effect=_fail_second_commit):
                with pytest.raises(RuntimeError, match="simulated publication commit failure"):
                    await svc.process_user_message(
                        session_id=fx_g["sess_id"],
                        organization_id=fx_g["org_id"],
                        content="What is the standard employee travel reimbursement limit?",
                        user_id=fx_g["user_id"],
                        user_name="Alice",
                        user_role="developer",
                        workspace_id="ws_main",
                    )
        async with AsyncSessionLocal() as vdb:
            assist_rows = list(
                await vdb.scalars(
                    select(ChatMessage).where(ChatMessage.session_id == fx_g["sess_id"], ChatMessage.role == "assistant")
                )
            )
            assert assist_rows == []
        records.append({"scenario": "G_commit_fail_rollback", "persisted_assistant_rows": 0})
    finally:
        await _cleanup(fx_g["org_id"])

    out_path = os.environ.get("PQ3_D8_RESULTS_OUT")
    if out_path:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(json.dumps({"results": records}, indent=2), encoding="utf-8")


@pytest.mark.asyncio
async def test_pq3_d8_stale_identity_map_user_refresh():
    """Explicitly verifies a pre-loaded stale User object in session identity map cannot bypass revocation."""
    fx = await _seed_fixture("identity_map")
    try:
        async with AsyncSessionLocal() as db:
            # Pre-load User into SQLAlchemy identity map as ACTIVE
            stale_user = await db.get(User, fx["user_id"])
            assert stale_user.status == RecordStatus.ACTIVE

            # Deactivate User in a completely separate transaction
            async with AsyncSessionLocal() as mdb:
                await mdb.execute(update(User).where(User.id == fx["user_id"]).values(status=RecordStatus.INACTIVE))
                await mdb.commit()

            svc = ChatService(db)
            ok = await svc._revalidate_active_citations(
                organization_id=fx["org_id"],
                user_id=fx["user_id"],
                workspace_id="ws_main",
                citations=[{
                    "claim_id": str(fx["claim_id"]),
                    "document_id": str(fx["doc_id"]),
                    "document_version_id": str(fx["ver_id"]),
                    "version_number": 1,
                }],
            )
            assert ok is False
    finally:
        await _cleanup(fx["org_id"])
