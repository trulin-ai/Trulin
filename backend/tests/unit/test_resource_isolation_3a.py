"""HTTP boundary tests. No lifespan, live connectors or external delivery."""
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from app.main import app
from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import UserRole, RecordStatus
from app.db.models.claim_conflict import ClaimConflict
from app.db.models.user import User
from app.db.models.organization import Organization
from app.db.models.folder import Folder
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.decision_evaluation import DecisionEvaluation
from app.db.models.hitl_escalation import HitlEscalation
from app.db.models.webhook import WebhookSubscription
from .disposable_db import require_disposable_db
from .test_auth_tenant_isolation_runtime import _seed_two_tenants, _delete_two_tenants


@pytest.fixture
async def client():
    await require_disposable_db()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/v1/") as c:
        yield c


@pytest.mark.parametrize("path", [
    "audit/logs", "audit/export", "audit/summary", "decisions/stream", "webhooks", "hitl/summary",
    "sources", "steward/audit", "steward/drift", "monitoring/quality", "merkle/status",
    "red-team/catalog", "review/certification/ae3/metrics",
])
async def test_identity_required(client, path):
    assert (await client.get(path)).status_code == 401
    assert (await client.get(path, headers={"Authorization": "Bearer invalid"})).status_code == 401


@pytest.fixture
async def resources(client):
    ids = await _seed_two_tenants()
    org, other, uid, _, _, sid = ids[:6]
    try:
        async with AsyncSessionLocal() as db:
            (await db.get(Organization, org)).governance_config = {"workspaces": [
                {"id": "shared", "name": "Shared"}, {"id": "private", "name": "Private", "member_ids": []}]}
            await db.flush()
            entries = []
            for tenant, key, marker in [(org, "shared", "Visible33"), (org, "private", "Hidden33"),
                                        (other, ids[8], "Foreign33")]:
                f = Folder(organization_id=tenant, name=marker, workspace_id=key)
                src = DataSource(organization_id=tenant, workspace_id=key, source_type="slack", name=marker)
                db.add_all([f, src])
                await db.flush()
                doc = Document(organization_id=tenant, folder_id=f.id, source_id=src.id, title=marker)
                db.add(doc)
                await db.flush()
                ver = DocumentVersion(document_id=doc.id, version_number=1)
                db.add(ver)
                await db.flush()
                claim = Claim(organization_id=tenant, document_version_id=ver.id,
                              claim_text=marker + " policy requires review", claim_type="rule", status="active")
                db.add(claim)
                await db.flush()
                db.add(ClaimEvidence(claim_id=claim.id, document_id=doc.id, evidence_type="text",
                                     text_span=claim.claim_text))
                decision = DecisionEvaluation(organization_id=tenant, audit_id=str(uuid4()), actor_id=str(uid),
                    actor_role="admin", decision_prompt=marker, verdict="BLOCK", risk_level="HIGH", reasons=[],
                    context_items=[{"claim_id": str(claim.id), "claim": marker}], audit_token=uuid4().hex, execution_ms=1)
                ticket = HitlEscalation(organization_id=tenant, audit_id=decision.audit_id, actor_id=str(uid),
                    actor_role="admin", action_prompt=marker, reasons=[], status="PENDING", category="Synthetic",
                    liability_prevented_usd=0)
                db.add_all([decision, ticket])
                entries.append((src, claim, decision, ticket))
            foreign = WebhookSubscription(organization_id=other, name="Foreign33", url="https://example.invalid",
                channel_type="generic", trigger_on_block=True, trigger_on_review=True,
                min_liability_threshold_usd=1, is_active=True)
            db.add(foreign)
            await db.commit()
        token = create_access_token(subject=str(uid), claims={"session_id": sid})
        client.headers.update({"Authorization": f"Bearer {token}", "X-Workspace-Id": "shared"})
        yield org, other, uid, entries, foreign
    finally:
        async with AsyncSessionLocal() as db:
            from sqlalchemy import delete
            from app.db.models.human_review import HumanReview
            await db.execute(delete(HumanReview).where(HumanReview.reviewer_id == uid))
            await db.commit()
        await _delete_two_tenants(ids)


async def test_reports(client, resources):
    org, other, uid, entries, foreign = resources
    for path in ("audit/logs?limit=1", "audit/export", "decisions/stream?limit=1", "hitl/escalations",
                 "sources?limit=1", "steward/audit", "users/domains", "audit/compliance-dossier"):
        url = path + ("&" if "?" in path else "?") + f"organization_id={org}"
        result = await client.get(url)
        assert result.status_code == 200, path
        assert "Hidden33" not in result.text and "Foreign33" not in result.text, path
        if path.startswith(("audit/logs", "decisions", "sources", "hitl")):
            assert "Visible33" in result.text
        assert (await client.get(url, headers={"X-Organization-Id": str(other)})).status_code == 403
        assert (await client.get(url, headers={"X-Workspace-Id": "private"})).status_code == 404
    assert (await client.get("hitl/summary")).json()["total_count"] == 1
    for src, claim, decision, ticket in entries[1:]:
        for path in (f"audit/{decision.audit_id}", f"audit/{decision.id}/lineage", f"sources/{src.id}"):
            assert (await client.get(path)).status_code == 404
    assert (await client.get(f"audit/{entries[0][2].audit_id}")).status_code == 200


async def test_source_mutation(client, resources, monkeypatch):
    org, other, uid, entries, _ = resources
    sync = AsyncMock()
    monkeypatch.setattr("app.api.v1.sources.SyncEngine.sync_all_organization_sources", sync)
    for src, claim, decision, ticket in reversed(entries[1:]):
        url = f"sources/{src.id}/schedule?user_role=admin"
        assert (await client.post(url, json={"schedule": "1m"})).status_code == 404
        async with AsyncSessionLocal() as db:
            assert (await db.get(DataSource, src.id)).connection_config == src.connection_config
    assert (await client.post(f"sources/sync-all?organization_id={other}")).status_code == 403
    assert (await client.post(f"sources/sync-all?organization_id={org}")).status_code == 403
    sync.assert_not_awaited()
    assert (await client.post(f"sources/{entries[0][0].id}/schedule", json={"schedule": "off"})).status_code == 200


async def test_hook_ownership(client, resources):
    org, other, uid, entries, foreign = resources
    url = f"webhooks/{foreign.id}"
    assert (await client.patch(url, json={"name": "Changed"})).status_code == 404
    assert (await client.delete(url)).status_code == 404
    async with AsyncSessionLocal() as db:
        assert (await db.get(WebhookSubscription, foreign.id)).name == "Foreign33"
    assert (await client.get(f"webhooks?organization_id={other}")).status_code == 403
    assert (await client.get("webhooks")).status_code == 200


async def test_membership_and_permissions(client, resources):
    org, _, uid, entries, _ = resources
    src, claim, decision, ticket = entries[0]
    async with AsyncSessionLocal() as db:
        user = await db.get(User, uid)
        user.role = UserRole.REVIEWER
        await db.commit()
        assert (await client.get("audit/summary")).status_code == 200
        assert (await client.get("webhooks?user_role=admin")).status_code == 403
        assert (await client.post(f"sources/{src.id}/schedule?user_role=admin",
                                  json={"schedule": "1m"})).status_code == 403
        assert (await client.post("steward/drift/remediate?user_role=admin",
                                  json={"claim_id": str(claim.id), "action": "RETIRE"})).status_code == 403
        assert (await client.post(f"hitl/escalations/{ticket.id}/resolve",
                                  json={"decision": "REJECT"})).status_code == 200
        assert (await db.get(HitlEscalation, ticket.id)).resolved_by_name == user.name
        assert (await db.get(DataSource, src.id)).connection_config == src.connection_config
        assert (await db.get(Claim, claim.id)).status.value == "active"
        user.role = UserRole.VIEWER
        await db.commit()
        assert (await client.get("audit/export")).status_code == 403
        assert (await client.get(f"sources/{src.id}")).status_code == 200
        (await db.get(Organization, org)).governance_config = {"workspaces": [
            {"id": "shared", "name": "Shared", "member_ids": []},
            {"id": "private", "name": "Private", "member_ids": []},
        ]}
        await db.commit()
        assert (await client.get(f"sources/{src.id}")).status_code == 404
        user.status = RecordStatus.INACTIVE
        await db.commit()
        assert (await client.get("sources")).status_code == 403


async def test_nested_decision_and_review(client, resources):
    org, other, uid, entries, _ = resources
    _, claim, decision, ticket = entries[0]
    async with AsyncSessionLocal() as db:
        row = await db.get(DecisionEvaluation, decision.id)
        row.context_items = [*row.context_items, {"claim_id": str(entries[1][1].id)}]
        await db.commit()
    assert (await client.get(f"audit/{decision.id}")).status_code == 404
    assert (await client.get("hitl/summary")).json()["total_count"] == 0
    for _, item, dec, t in entries:
        assert (await client.post(f"hitl/escalations/{t.id}/resolve", json={"decision": "APPROVE"})).status_code == 404
        async with AsyncSessionLocal() as db:
            assert (await db.get(HitlEscalation, t.id)).status == "PENDING"


async def test_actor_and_evidence(client, resources, monkeypatch):
    org, other, uid, entries, _ = resources
    for fn in ("dispatch_decision_event", "record_hitl_escalation_if_needed"):
        monkeypatch.setattr("app.api.v1.decisions." + fn, AsyncMock())
    payload = {"decision": "Hidden33 policy", "actor": {"id": "impostor", "role": "system"}}
    assert (await client.post("decisions/evaluate", json={**payload, "organization_id": str(other)})).status_code == 403
    for _, item, dec, t in entries[1:]:
        context = [{"claim": "injected", "source": "fake", "claim_id": str(item.id)}]
        assert (await client.post("decisions/evaluate", json={**payload, "context": context})).status_code == 404
    result = await client.post("decisions/evaluate", json=payload)
    assert result.status_code == 200
    async with AsyncSessionLocal() as db:
        decision = (await db.scalars(select(DecisionEvaluation).where(
            DecisionEvaluation.decision_prompt == payload["decision"], DecisionEvaluation.organization_id == org
        ))).one()
        assert decision.actor_id == str(uid) and decision.actor_role == "admin"
        assert all(it["claim_id"] == str(entries[0][1].id) for it in decision.context_items)


async def test_administration(client, resources):
    org, other, uid, entries, _ = resources
    req = {"organization_id": str(org), "name": "Synthetic", "url": "https://example.invalid"}
    assert (await client.post("webhooks", json={**req, "organization_id": str(other)})).status_code == 403
    response = await client.post("webhooks", json=req)
    assert response.status_code == 201
    url = "webhooks/" + response.json()["id"]
    assert (await client.patch(url, json={"name": "Synthetic2"})).status_code == 200
    assert (await client.delete(url)).status_code == 204
    assert (await client.get("webhooks")).json() == []
    assert (await client.get("review/certification/ae3/metrics")).status_code == 404
    assert (await client.get("merkle/status")).status_code == 404
    assert (await client.get("red-team/catalog")).status_code == 200


async def test_steward_targets(client, resources):
    org, other, uid, entries, _ = resources
    for _, claim, _, _ in entries[1:]:
        req = {"claim_id": str(claim.id), "action": "RETIRE", "attester_id": str(uuid4())}
        assert (await client.post("steward/drift/remediate", json=req)).status_code == 404
        assert (await client.post("steward/actions/apply", json={
            "action_type": "DEPRECATE_CLAIM", "target_id": str(claim.id)})).status_code == 404
        async with AsyncSessionLocal() as db:
            assert (await db.get(Claim, claim.id)).status.value == "active"
    claim = entries[0][1]
    async with AsyncSessionLocal() as db:
        peer = Claim(organization_id=org, document_version_id=claim.document_version_id,
                     claim_text="Another rule", claim_type="rule", status="active")
        db.add(peer)
        await db.flush()
        pair = ClaimConflict(claim_a_id=claim.id, claim_b_id=peer.id, conflict_type="contradiction",
                             severity="high", confidence=.95, resolution_status="human_review_required")
        db.add(pair)
        await db.commit()
    req = {"action_type": "RESOLVE_CONFLICT", "target_id": str(pair.id), "reviewer_id": str(uuid4())}
    assert (await client.post("steward/actions/apply", json={**req, "payload": {
        "suggested_winner_id": str(entries[1][1].id)}})).status_code == 404
    async with AsyncSessionLocal() as db:
        assert (await db.get(ClaimConflict, pair.id)).resolution_status.value == "human_review_required"
    assert (await client.post("steward/actions/apply", json=req)).status_code == 200
    assert (await client.get("steward/drift")).status_code == 200
    assert (await client.post("steward/drift/remediate", json={
        "claim_id": str(claim.id), "action": "RETIRE", "attester_id": str(uuid4())})).status_code == 200


async def test_activity_metrics(client, resources):
    org, other, uid, entries, _ = resources
    req = {"organization_id": str(org), "action_type": "ROLE_UPDATED", "target_type": "claim"}
    for _, claim, _, _ in entries[1:]:
        assert (await client.post("users/activity", json={**req, "target_id": str(claim.id)})).status_code == 404
    assert (await client.post("users/activity", json={**req, "target_id": str(entries[0][1].id)})).status_code == 201
    events = (await client.get("users/activity")).json()
    assert events["total"] == 1 and events["activities"][0]["action_type"] == "CLIENT_ACTIVITY"
    feedback = {"organization_id": str(org), "feedback_type": "helpful"}
    assert (await client.post("monitoring/feedback", json={**feedback, "message_id": str(uuid4())})).status_code == 404
    assert (await client.post("monitoring/feedback", json=feedback)).status_code == 200
    assert (await client.get("monitoring/quality")).status_code == 200


async def test_unscoped_reset(client, resources, monkeypatch):
    org, _, _, entries, _ = resources
    seed = AsyncMock(return_value={})
    monkeypatch.setattr("app.services.demo_seeder_service.DemoSeederService.seed_starter_knowledge", seed)
    assert (await client.post(f"organizations/{org}/reset-demo-data")).status_code == 409
    seed.assert_not_awaited()


async def test_chat_feedback_visibility(client, resources):
    from app.db.models.chat import ChatSession
    from app.api.v1.chat import _owned_session_ids
    org, _, uid, _, _ = resources
    async with AsyncSessionLocal() as db:
        user = await db.get(User, uid)
        hidden = ChatSession(organization_id=org, user_id=uid, workspace_id="private", title="Private")
        db.add(hidden)
        await db.commit()
        assert str(hidden.id) not in await _owned_session_ids(db, user)
