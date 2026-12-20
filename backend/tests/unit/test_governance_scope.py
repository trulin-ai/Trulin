from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.models.claim import Claim
from app.db.models.claim_conflict import ClaimConflict
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User
from app.main import app
from .disposable_db import require_disposable_db
from .test_auth_tenant_isolation_runtime import _seed_two_tenants, _delete_two_tenants


@pytest.mark.parametrize("role,resolve,edit", [
    ("reviewer", 200, 403), ("compliance_officer", 200, 200),
    ("data_owner", 403, 200), ("viewer", 403, 403), ("admin", 200, 200),
])
async def test_governance_scope(role, resolve, edit):
    await require_disposable_db()
    ids = await _seed_two_tenants()
    org, other, uid, _, _, sid = ids[:6]
    try:
        async with AsyncSessionLocal() as db:
            actor = await db.get(User, uid)
            actor.role = role
            tenant = await db.get(Organization, org)
            tenant.governance_config = {"workspaces": [
                {"id": "shared", "name": "Shared", "member_ids": [str(uid)]},
                {"id": "private", "name": "Private", "member_ids": []}]}
            await db.flush()
            source = DataSource(organization_id=org, source_type="file", name="Synthetic")
            folder = Folder(organization_id=org, name="Root", workspace_id="shared")
            db.add_all([source, folder])
            await db.flush()
            doc = Document(organization_id=org, source_id=source.id, folder_id=folder.id, title="Rules")
            db.add(doc)
            await db.flush()
            version = DocumentVersion(document_id=doc.id, version_number=1)
            db.add(version)
            await db.flush()
            a, b, review = claims = [Claim(organization_id=org, document_version_id=version.id,
                claim_text=f"Records must be retained for {n} days.", claim_type="rule", status="active")
                for n in (10, 20, 30)]
            review.status = "candidate"
            db.add_all(claims)
            await db.flush()
            for claim in claims:
                db.add(ClaimEvidence(claim_id=claim.id, document_id=doc.id,
                                     evidence_type="text", text_span=claim.claim_text))
            pair = ClaimConflict(claim_a_id=a.id, claim_b_id=b.id, conflict_type="contradiction",
                                 severity="high", confidence=0.95, resolution_status="human_review_required")
            db.add(pair)
            await db.commit()

        token = create_access_token(subject=str(uid), claims={"session_id": sid})
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test",
                               headers={"Authorization": f"Bearer {token}", "X-Workspace-Id": "shared"}) as c:
            url = f"/v1/conflicts/{pair.id}/resolve"
            body = {"reviewer_id": str(uuid4()), "decision": "approve", "chosen_claim_id": str(a.id)}
            action = f"/v1/review/{review.id}/action"
            for headers in ({"X-Workspace-Id": "private"}, {"X-Organization-Id": str(other)}):
                assert (await c.post(url, headers=headers, json=body)).status_code in (403, 404)
                assert (await c.post(action, headers=headers, json={"action": "reject"})).status_code in (403, 404)
            if role in ("reviewer", "compliance_officer", "viewer"):
                assert (await c.post(f"/v1/sources/{source.id}/schedule", json={"schedule": "1m"})).status_code == 403
            async with AsyncSessionLocal() as db:
                assert (await db.get(DataSource, source.id)).connection_config == source.connection_config
                assert (await db.get(ClaimConflict, pair.id)).resolved_by is None
                assert (await db.get(Claim, review.id)).status == "candidate"
            result = await c.post(url, json=body)
            reviewed = await c.post(action, json={"action": "reject"})
            assert (result.status_code, reviewed.status_code) == (resolve, edit)
            if edit == 200:
                assert (await c.post(action, json={"action": "approve"})).status_code == 409
            async with AsyncSessionLocal() as db:
                persisted = await db.get(ClaimConflict, pair.id)
                assert persisted.resolved_by == (uid if resolve == 200 else None)
                assert (await db.get(Claim, b.id)).status == ("outdated" if resolve == 200 else "active")
                assert (await db.get(Claim, review.id)).status == ("rejected" if edit == 200 else "candidate")
                (await db.get(Organization, org)).governance_config = {"workspaces": [
                    {"id": "shared", "name": "Shared", "member_ids": []}]}
                await db.commit()
            assert (await c.post(url, json=body)).status_code in (403, 404)
            async with AsyncSessionLocal() as db:
                (await db.get(Organization, org)).governance_config = {"workspaces": [
                    {"id": "shared", "name": "Shared", "member_ids": [str(uid)]}]}
                (await db.get(User, uid)).status = "inactive"
                await db.commit()
            assert (await c.post(action, json={"action": "approve"})).status_code in (401, 403)
            async with AsyncSessionLocal() as db:
                assert (await db.get(Claim, review.id)).status == ("rejected" if edit == 200 else "candidate")
    finally:
        from sqlalchemy import delete
        from app.db.models.human_review import HumanReview
        async with AsyncSessionLocal() as db:
            await db.execute(delete(HumanReview).where(HumanReview.organization_id == org))
            await db.execute(delete(ClaimConflict).where(ClaimConflict.resolved_by == uid))
            await db.commit()
        await _delete_two_tenants(ids)


async def test_current_and_historical_evidence_in_model_inputs(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    from app.core.config import settings
    from app.db.models.chat import ChatMessage
    from app.db.models.claim_trust_score import ClaimTrustScore
    from app.llm.mock_provider import MockLLMProvider
    from app.retrieval import engine as retrieval

    await require_disposable_db()
    ids = await _seed_two_tenants()
    org, _, uid, _, _, sid = ids[:6]
    try:
        async with AsyncSessionLocal() as db:
            tenant = await db.get(Organization, org)
            tenant.governance_config = {"workspaces": [
                {"id": "shared", "name": "Shared"},
                {"id": "private", "name": "Private", "member_ids": []}]}
            await db.flush()
            source = DataSource(organization_id=org, source_type="file", name="Synthetic")
            folders = [Folder(organization_id=org, name=k, workspace_id=k) for k in ("shared", "private")]
            db.add_all([source, *folders])
            await db.flush()
            docs = [Document(organization_id=org, source_id=source.id, folder_id=f.id,
                             title=f"{f.name} record retention policy") for f in folders]
            db.add_all(docs)
            await db.flush()
            old, current = [DocumentVersion(document_id=docs[0].id, version_number=n,
                                            is_current=n == 2) for n in (1, 2)]
            db.add_all([old, current])
            await db.flush()
            # Same primary document, ranking terms, status and trust. Vary only
            # version currency and evidence membership, with one marker per case.
            cases = [("Alpha32", current, [0]), ("Bravo32", current, [0, 1]),
                     ("Charlie32", old, [0]), ("Delta32", current, [1])]
            claims = []
            for marker, version, links in cases:
                claim = Claim(organization_id=org, document_version_id=version.id,
                              claim_text=f"Employees must retain {marker} payroll records for 30 days.",
                              subject="Employees", predicate="must retain", object="payroll records for 30 days",
                              claim_type="rule", status="verified")
                db.add(claim)
                await db.flush()
                claims.append(claim)
                db.add(ClaimTrustScore(claim_id=claim.id, source_score=.96, freshness_score=.96,
                    evidence_score=.96, consistency_score=.96, authority_score=.96,
                    human_score=.96, overall_score=.96))
                for n in links:
                    db.add(ClaimEvidence(claim_id=claim.id, document_id=docs[n].id,
                                         evidence_type="text", text_span=claim.claim_text))
            await db.commit()

        token = create_access_token(subject=str(uid), claims={"session_id": sid})
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test",
                               headers={"Authorization": f"Bearer {token}", "X-Workspace-Id": "shared"}) as c:
            chat = await c.post("/v1/chat/sessions", json={"organization_id": str(org), "workspace_id": "shared"})
            chat_id = chat.json()["id"]
            async with AsyncSessionLocal() as db:
                db.add(ChatMessage(session_id=chat_id, role="user", content="Payroll records retention",
                                   metadata_json={"workspace_id": "shared"}))
                db.add(ChatMessage(session_id=chat_id, role="user", content="UnknownScopeSecret"))
                await db.commit()
            provider = MockLLMProvider()
            provider.client = MagicMock()
            provider.model = "synthetic"
            rewrite = AsyncMock()
            rewrite.return_value.choices = [MagicMock()]
            rewrite.return_value.choices[0].message.content = "How long must employees retain payroll records?"
            provider.client.chat.completions.create = rewrite
            provider.get_embeddings = AsyncMock(wraps=provider.get_embeddings)
            provider.mock_completion_text = '{"statements":[]}'
            provider.generate_completion = AsyncMock(return_value=provider.mock_completion_text)
            monkeypatch.setattr("app.services.chat_service.get_llm_provider", lambda: provider)
            monkeypatch.setattr(settings, "enable_query_rewrite", True)
            monkeypatch.setattr(settings, "enable_llm_wording_refinement", True)
            monkeypatch.setattr(retrieval, "_EMBEDDING_CACHE", {})
            contexts = []
            original = retrieval.ContextRetrievalEngine.query_context

            async def capture_context(self, *args, **kwargs):
                result = await original(self, *args, **kwargs)
                contexts.append(result)
                return result

            monkeypatch.setattr(retrieval.ContextRetrievalEngine, "query_context", capture_context)
            candidates = set()

            def record_claim(session, obj):
                if isinstance(obj, Claim):
                    candidates.add(obj.id)

            event.listen(Session, "loaded_as_persistent", record_claim)
            try:
                answer = await c.post(f"/v1/chat/sessions/{chat_id}/messages", json={
                    "organization_id": str(org), "content": "How long must they retain those payroll records?"})
            finally:
                event.remove(Session, "loaded_as_persistent", record_claim)
            assert answer.status_code == 200
            assert candidates == {claims[0].id}
            assert "Payroll records retention" in str(rewrite.await_args_list)
            assert "UnknownScopeSecret" not in str(rewrite.await_args_list)
            assert [str(item.claim_id) for item in contexts[0].context] == [str(claims[0].id)]
            msg = answer.json()["assistant_message"]
            citations = msg["metadata_json"]["citations"]
            assert [item["claim_id"] for item in citations] == [str(claims[0].id)]
            for stage in (provider.get_embeddings.await_args_list, contexts, citations,
                          provider.generate_completion.await_args_list, msg["content"]):
                assert "Alpha32" in str(stage)
            captured = str((rewrite.await_args_list, provider.get_embeddings.await_args_list,
                            contexts, provider.generate_completion.await_args_list, answer.text))
            for (marker, _, _), claim in zip(cases[1:], claims[1:]):
                assert marker not in captured and str(claim.id) not in captured
    finally:
        await _delete_two_tenants(ids)
