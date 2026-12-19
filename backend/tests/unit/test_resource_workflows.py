
import pytest
from .disposable_db import require_disposable_db
from httpx import ASGITransport, AsyncClient

from app.core.security import create_access_token
from app.main import app
from .test_auth_tenant_isolation_runtime import _seed_two_tenants, _delete_two_tenants


@pytest.mark.asyncio
async def test_active_admin_resource_workflows():
    await require_disposable_db()
    ids = await _seed_two_tenants()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for org, user, session in zip(ids[:2], ids[2:4], ids[5:7]):
                token = create_access_token(subject=str(user), claims={"session_id": session})
                client.headers["Authorization"] = f"Bearer {token}"
                tenants = await client.get("/v1/organizations")
                assert tenants.status_code == 200
                assert [row["id"] for row in tenants.json()] == [str(org)]
                path = f"/v1/organizations/{org}/workspaces"
                for label in ("Finance", "Operations"):
                    workspace = await client.post(path, json={"name": label})
                    assert workspace.status_code == 201
                    key = workspace.json()["id"]
                    listing = await client.get(path)
                    assert listing.status_code == 200
                    assert key in {row["id"] for row in listing.json()}
                    headers = {"X-Workspace-Id": key}
                    root = await client.post("/v1/folders", headers=headers, json={"name": "Records"})
                    assert root.status_code == 201
                    root_id = root.json()["id"]
                    child = await client.post("/v1/folders", headers=headers, json={
                        "name": "Reports", "parent_id": root_id
                    })
                    assert child.status_code == 201
                    child_id = child.json()["id"]
                    listing = await client.get("/v1/folders", headers=headers)
                    assert listing.status_code == 200
                    assert {row["id"] for row in listing.json()} == {root_id, child_id}
                    item = await client.get(f"/v1/folders/{child_id}", headers=headers)
                    assert item.status_code == 200
                    assert item.json()["parent_id"] == root_id
                    for fid in (child_id, root_id):
                        deleted = await client.delete(f"/v1/folders/{fid}", headers=headers)
                        assert deleted.status_code == 200
    finally:
        await _delete_two_tenants(ids)


@pytest.mark.asyncio
async def test_restricted_and_unassigned_resources(monkeypatch):
    import json
    from uuid import uuid4
    from sqlalchemy import select, text
    from app.db.database import AsyncSessionLocal
    from app.db.models.organization import Organization
    from app.db.models.user import User
    from app.db.models.user_activity import UserActivityLog
    from app.db.models.folder import Folder
    from app.db.models.document import Document
    from app.db.models.data_source import DataSource
    from app.db.enums import RecordStatus

    await require_disposable_db()
    monkeypatch.delenv("TRULIN_FOLDER_RECONCILIATION", raising=False)
    ids = await _seed_two_tenants()
    org, other, admin, _, _, sid = ids[:6]
    workspaces = [{"id": key, "name": key} for key in ("shared", "private", "removed", "broken")]
    workspaces[1]["member_ids"] = []
    workspaces[2]["member_ids"] = [str(admin)]
    workspaces[3]["member_ids"] = [str(admin), "invalid"]
    try:
        async with AsyncSessionLocal() as db:
            tenant = await db.get(Organization, org)
            tenant.governance_config = {"workspaces": workspaces}
            await db.flush()
            source = DataSource(organization_id=org, workspace_id="shared", source_type="file", name="Synthetic")
            root, hidden, legacy, foreign = [
                Folder(organization_id=tenant_id, name=name, workspace_id=key)
                for tenant_id, name, key in [(org, "Root", "shared"), (org, "Hidden", "private"),
                                             (org, "Old", None), (other, "Foreign", ids[8])]
            ]
            db.add_all([source, root, hidden, legacy, foreign])
            await db.flush()
            child = Folder(organization_id=org, name="Old child", parent_id=legacy.id, depth=1)
            db.add(child)
            await db.flush()
            docs = [Document(organization_id=org, title=f.name, source_id=source.id,
                             folder_id=f.id, external_id="file://private.txt" if f is hidden else str(f.id)) for f in (root, hidden, child)]
            db.add_all(docs)
            await db.flush()
            await db.execute(text("INSERT INTO document_versions(document_id,version_number) VALUES (:doc,1)"),
                             {"doc": docs[2].id})
            await db.execute(text("""INSERT INTO claims(organization_id,document_version_id,claim_text,claim_type,status)
                SELECT :org,id,'LegacyMarker policy requires review','rule','active'
                FROM document_versions WHERE document_id=:doc"""), {"org": org, "doc": docs[2].id})
            await db.execute(text("""INSERT INTO claim_evidence(claim_id,document_id,evidence_type,text_span)
                SELECT id,:doc,'text',claim_text FROM claims WHERE organization_id=:org"""),
                {"doc": docs[2].id, "org": org})
            claim_id = await db.scalar(text("SELECT id FROM claims WHERE organization_id=:org"), {"org": org})
            await db.commit()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            path = f"/v1/organizations/{org}/workspaces"
            assert (await c.get("/v1/folders")).status_code == 401
            assert (await c.get(f"/v1/documents/{docs[0].id}")).status_code == 401
            token = create_access_token(subject=str(admin), claims={"session_id": sid})
            c.headers.update({"Authorization": f"Bearer {token}", "X-Workspace-Id": "shared"})
            assert {w["id"] for w in (await c.get(path)).json()} == {"shared", "removed"}
            assert (await c.get(f"/v1/organizations/{other}/workspaces")).status_code == 404
            assert (await c.patch(path + "/shared", json={"member_ids": []})).status_code == 422
            assert (await c.patch(path + "/private", json={"name": "changed"})).status_code == 404
            assert (await c.patch(f"/v1/organizations/{org}/settings",
                    json={"governance_config": {"workspaces": []}})).status_code == 409
            assert (await c.delete(path + "/shared")).status_code == 409
            assert (await c.get("/v1/folders", headers={"X-Workspace-Id": "removed"})).status_code == 200
            async with AsyncSessionLocal() as db:
                workspaces[2]["member_ids"] = []
                (await db.get(Organization, org)).governance_config = {"workspaces": workspaces}
                await db.commit()
            for key in ("private", "removed", "broken", "missing"):
                assert (await c.get("/v1/folders", headers={"X-Workspace-Id": key})).status_code == 404
                assert (await c.post("/v1/chat/sessions", json={
                    "organization_id": str(org), "workspace_id": key})).status_code == 404
            for f in (legacy, hidden, foreign):
                url = f"/v1/folders/{f.id}"
                for suffix in ("", "/documents?recursive=true", "/metrics"):
                    assert (await c.get(url + suffix)).status_code == 404
                assert (await c.patch(url, json={"name": "changed"})).status_code == 404
                assert (await c.delete(url)).status_code == 404
                assert (await c.post(f"/v1/documents/{docs[0].id}/move",
                    json={"destination_folder_id": str(f.id)})).status_code == 404
            for d in docs[1:]:
                for suffix in ("", "/structured", "/structured?version=1", "/file", "/export", "/extracted-pdf",
                               "/extracted-lines", "/artifacts", "/blast-radius", "/ingestion-status"):
                    assert (await c.get(f"/v1/documents/{d.id}" + suffix)).status_code == 404
                assert (await c.post(f"/v1/documents/{d.id}/move",
                    json={"destination_folder_id": str(root.id)})).status_code == 404
                assert (await c.post("/v1/documents", json={"organization_id": str(org),
                    "folder_id": str(root.id), "source_id": str(source.id), "external_id": d.external_id,
                    "title": "Conflicting upload", "content": "A synthetic document for testing."})).status_code in (404, 409)
            listing = await c.get(f"/v1/documents?organization_id={org}")
            assert [d["id"] for d in listing.json()] == [str(docs[0].id)]
            assert (await c.get(f"/v1/claims/{claim_id}")).status_code == 404
            assert (await c.get(f"/v1/claims?organization_id={org}")).json() == []
            result = await c.post("/v1/context/query", json={"organization_id": str(org),
                "agent_id": str(uuid4()), "query": "LegacyMarker policy", "require_user_scope": False,
                "user_id": str(ids[3]), "authorized_folder_ids": [str(child.id)]})
            assert result.status_code == 200 and not result.json()["context"]
            assert result.json()["relevance_metadata"]["retrieved_candidates"] == 0
            async with AsyncSessionLocal() as db:
                assert (await db.get(Organization, org)).governance_config["workspaces"] == workspaces
                for f in (legacy, hidden, foreign):
                    assert (await db.get(Folder, f.id)).name == f.name
                for d in docs:
                    assert (await db.get(Document, d.id)).folder_id == d.folder_id
            # Two versions of an allowed document, one mixed assertion and a private peer.
            async with AsyncSessionLocal() as db:
                from app.db.models.document_version import DocumentVersion
                from app.db.models.claim import Claim
                from app.db.models.claim_evidence import ClaimEvidence
                from app.db.models.claim_conflict import ClaimConflict
                versions = [DocumentVersion(document_id=docs[n].id, version_number=v, is_current=v == 2)
                            for n, v in [(0, 1), (0, 2), (1, 2)]]
                db.add_all(versions)
                await db.flush()
                public, mixed, secret = assertions = [
                    Claim(organization_id=org, document_version_id=versions[n].id,
                          claim_text=marker + " retention policy requires deletion after 30 days",
                          claim_type="rule", status="active")
                    for n, marker in [(1, "Public32"), (0, "Mixed32"), (2, "Private32")]]
                db.add_all(assertions)
                await db.flush()
                for claim, n in [(public, 0), (mixed, 0), (mixed, 1), (secret, 1)]:
                    db.add(ClaimEvidence(claim_id=claim.id, document_id=docs[n].id,
                                         evidence_type="text", text_span=claim.claim_text))
                db.add(ClaimConflict(claim_a_id=public.id, claim_b_id=secret.id,
                    conflict_type="contradiction", severity="high", confidence=0.95,
                    resolution_status="human_review_required"))
                await db.commit()
            base = f"/v1/documents/{docs[0].id}"
            for claim in (mixed, secret):
                assert (await c.get(f"/v1/claims/{claim.id}")).status_code == 404
            assert "Public32" in (await c.get(f"/v1/claims/{public.id}")).text
            for action in ("delete", "reprocess"):
                url = f"/v1/documents/{docs[1].id}"
                denied = await c.delete(url) if action == "delete" else await c.post(url + "/reprocess")
                assert denied.status_code == 404
            assert (await c.post(f"/v1/claims/extract/{versions[2].id}")).status_code == 404
            assert (await c.get(base)).json()["claims_count"] == 1
            assert (await c.get(base + "/file")).content.startswith(b"%PDF")
            assert (await c.put(f"/v1/documents/{docs[1].id}/structured", json={})).status_code == 404
            folder_docs = await c.get(f"/v1/folders/{root.id}/documents")
            assert folder_docs.status_code == 200 and folder_docs.json()["items"][0]["claims_count"] == 1
            summary = await c.get(f"/v1/claims/lifecycle-summary?organization_id={org}")
            assert summary.status_code == 200 and summary.json()["total_claims"] == 1
            for url in (base + "/extracted-lines", base + "/artifacts", base + "/blast-radius",
                        "/v1/conflicts/pending", "/v1/conflicts/issues", f"/v1/claims?organization_id={org}",
                        f"/v1/review/queue?organization_id={org}", f"/v1/review/summary?organization_id={org}",
                        f"/v1/review/patterns?organization_id={org}", f"/v1/sources/{source.id}/artifacts",
                        "/v1/lineage/graph", f"/v1/lineage/blast-radius/{public.id}"):
                response = await c.get(url)
                assert response.status_code == 200, url
                assert all(x not in response.text for x in ("Mixed32", "Private32", str(secret.id))), url
            async with AsyncSessionLocal() as db:
                assert (await db.get(Claim, secret.id)).claim_text == secret.claim_text
                assert await db.get(DocumentVersion, versions[2].id)
            assert (await c.post(f"/v1/review/{secret.id}/action", json={"action": "reject"})).status_code == 404
            assert (await c.delete(f"/v1/sources/{source.id}")).status_code == 404
            assert (await c.delete(base + "?mode=permanent&user_role=admin")).status_code == 409
            assert (await c.get(f"/v1/lineage/blast-radius/{mixed.id}")).status_code == 404
            assert (await c.get(base)).json()["claims_count"] == 1
            from app.db.models.chat import ChatMessage
            from app.llm.mock_provider import MockLLMProvider
            from unittest.mock import AsyncMock, MagicMock
            from app.core.config import settings

            chat = await c.post("/v1/chat/sessions", json={"organization_id": str(org), "workspace_id": "shared"})
            chat_id = chat.json()["id"]
            async with AsyncSessionLocal() as db:
                db.add_all([ChatMessage(session_id=chat_id, role="user", content="Public32 retention policy",
                                        metadata_json={"workspace_id": "shared"}),
                            ChatMessage(session_id=chat_id, role="assistant", content="Private32 stale answer")])
                await db.commit()
            provider = MockLLMProvider()
            from app.retrieval.engine import _EMBEDDING_CACHE
            monkeypatch.setitem(_EMBEDDING_CACHE, secret.claim_text, [1.0] * 384)
            provider.get_embeddings = AsyncMock(wraps=provider.get_embeddings)
            provider.client = MagicMock()
            provider.model = "synthetic"
            completion = AsyncMock()
            completion.return_value.choices = [MagicMock()]
            completion.return_value.choices[0].message.content = "What is the Public32 retention policy?"
            provider.client.chat.completions.create = completion
            monkeypatch.setattr("app.services.chat_service.get_llm_provider", lambda: provider)
            monkeypatch.setattr(settings, "enable_query_rewrite", True)
            answer = await c.post(f"/v1/chat/sessions/{chat_id}/messages", json={
                "organization_id": str(org), "content": "What about that retention policy?"})
            assert answer.status_code == 200
            prompts = str(completion.await_args_list)
            embeddings = str(provider.get_embeddings.await_args_list)
            assert "Public32" in embeddings and "Private32" not in embeddings and "Mixed32" not in embeddings
            assert "Public32" in prompts
            assert all(x not in prompts + answer.text for x in ("Private32", "Mixed32", str(secret.id)))
            payload = {"organization_id": str(org), "agent_id": str(uuid4()), "query": "retention policy",
                       "require_user_scope": False, "authorized_workspace_ids": ["private", "shared"]}
            assert (await c.post("/v1/context/query", json=dict(payload, workspace_id="private"))).status_code == 403
            saved = c.headers.pop("X-Workspace-Id")
            unscoped = await c.post("/v1/context/query", json=payload)
            assert unscoped.status_code == 200 and unscoped.json()["relevance_metadata"]["retrieved_candidates"] == 0
            assert not unscoped.json()["conflicts"]
            c.headers["X-Workspace-Id"] = saved
            from app.api.v1 import documents as document_routes
            writes = []
            monkeypatch.setattr(document_routes, "_persist_uploaded_file_bytes", lambda *args: writes.append(args))
            batch_data = {"organization_id": str(org), "source_id": str(source.id),
                          "folder_id": str(root.id), "sync": "true", "use_mock": "true"}
            files = [("files", (name, b"Synthetic batch retention policy with enough words.", "text/plain"))
                     for name in ("first.txt", "private.txt")]
            batch = await c.post("/v1/documents/upload-folder", data=batch_data, files=files)
            assert batch.status_code in (404, 409) and not writes
            async with AsyncSessionLocal() as db:
                assert not await db.scalar(select(Document.id).where(
                    Document.organization_id == org, Document.external_id == "file://first.txt"))
                assert (await db.get(Document, docs[1].id)).folder_id == hidden.id
                assert (await db.get(Claim, secret.id)).status == secret.status
            positive = await c.post(
                "/v1/documents/upload-folder",
                data={k: v for k, v in batch_data.items() if k != "source_id"},
                files=files[:1],
            )
            assert positive.status_code == 202 and len(writes) == 1
            recover = f"/v1/folders/{legacy.id}/reconcile"
            assert (await c.post(recover)).status_code == 403
            approval = dict(organization_id=str(org), operator_id=str(admin), root_id=str(legacy.id),
                            workspace_id="shared", evidence_ref="review-31", document_ids=[],
                            folder_ids=[str(legacy.id), str(child.id)])
            monkeypatch.setenv("TRULIN_FOLDER_RECONCILIATION", json.dumps(approval))
            assert (await c.post(recover)).status_code == 409
            approval["document_ids"] = [str(docs[2].id)]
            monkeypatch.setenv("TRULIN_FOLDER_RECONCILIATION", json.dumps(approval))
            assert (await c.post(recover)).status_code == 200
            assert (await c.get(f"/v1/claims/{claim_id}")).status_code == 200
            assert (await c.post(recover)).status_code == 409
            async with AsyncSessionLocal() as db:
                assert (await db.get(Folder, child.id)).workspace_id == "shared"
                assert (await db.get(Document, docs[2].id)).folder_id == child.id
                log = (await db.scalars(select(UserActivityLog).where(
                    UserActivityLog.organization_id == org, UserActivityLog.action_type == "folder_reconciled"
                ))).one()
                assert log.user_id == admin and log.details["evidence_ref"] == "review-31"
                (await db.get(User, admin)).status = RecordStatus.INACTIVE
                await db.commit()
            assert (await c.get(path)).status_code in (401, 403)
    finally:
        await _delete_two_tenants(ids)


@pytest.mark.asyncio
async def test_concurrent_moves_and_read_only_membership():
    import asyncio
    from uuid import UUID
    from sqlalchemy import select
    from app.db.database import AsyncSessionLocal
    from app.db.enums import UserRole
    from app.db.models.user import User
    from app.db.models.folder import Folder
    from app.db.models.organization import Organization

    await require_disposable_db()
    ids = await _seed_two_tenants()
    org, admin, key = ids[0], ids[2], ids[7]
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            token = create_access_token(subject=str(admin), claims={"session_id": ids[5]})
            c.headers.update({"Authorization": f"Bearer {token}", "X-Workspace-Id": key})
            a, b = [(await c.post("/v1/folders", json={"name": name})).json()["id"] for name in ("A", "B")]
            outcomes = await asyncio.wait_for(asyncio.gather(
                c.post(f"/v1/folders/{a}/move", json={"new_parent_id": b}),
                c.post(f"/v1/folders/{b}/move", json={"new_parent_id": a}),
            ), timeout=15)
            assert sorted(r.status_code for r in outcomes) == [200, 400]
            async with AsyncSessionLocal() as db:
                admin_row = await db.get(User, admin)
                admin_row.role = UserRole.VIEWER
                before = (await db.get(Organization, org)).governance_config
                await db.commit()
            assert (await c.get("/v1/folders")).status_code == 200
            assert (await c.delete(f"/v1/folders/{a}")).status_code == 403
            assert (await c.patch(f"/v1/folders/{b}", json={"name": "changed"})).status_code == 403
            assert (await c.post("/v1/folders", json={"name": "forbidden"})).status_code == 403
            assert (await c.patch(f"/v1/organizations/{org}/settings",
                    json={"governance_config": {"workspaces": []}})).status_code == 403
            assert (await c.patch(f"/v1/organizations/{org}/workspaces/{key}", json={"name": "changed"})).status_code == 403
            async with AsyncSessionLocal() as db:
                rows = list(await db.scalars(select(Folder).where(Folder.organization_id == org)))
                assert {f.name for f in rows} == {"A", "B"}
                assert {f.id for f in rows} == {UUID(a), UUID(b)}
                assert sum(f.parent_id is None for f in rows) == 1
                assert (await db.get(Organization, org)).governance_config == before
    finally:
        await _delete_two_tenants(ids)
