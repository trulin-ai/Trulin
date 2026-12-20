"""Phase 3B.3C: Connector and worker isolation tests on disposable PostgreSQL."""
import asyncio
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import IngestionJobStatus
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.ingestion_job import IngestionJob
from app.db.models.organization import Organization
from app.ingestion.sync_engine import SyncEngine
from app.workers.ingestion_worker import IngestionWorker
from .disposable_db import require_disposable_db
from .test_auth_tenant_isolation_runtime import _delete_two_tenants, _seed_two_tenants


@pytest.fixture
async def client():
    await require_disposable_db()
    from app.main import app
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/v1/") as c:
        yield c


@pytest.fixture
async def worker_env(client):
    ids = await _seed_two_tenants()
    org, other, uid, _, _, sid = ids[:6]
    try:
        async with AsyncSessionLocal() as db:
            org_row = await db.get(Organization, org)
            org_row.governance_config = {
                "workspaces": [
                    {"id": "shared", "name": "Shared", "member_ids": [str(uid)]},
                    {"id": "private", "name": "Private", "member_ids": []},
                ]
            }
            await db.flush()
            f_shared = Folder(organization_id=org, name="Shared3C", workspace_id="shared")
            f_private = Folder(organization_id=org, name="Private3C", workspace_id="private")
            f_other = Folder(organization_id=other, name="Other3C", workspace_id=ids[8])
            src = DataSource(organization_id=org, workspace_id="shared", owner_id=uid, source_type="github", name="SharedRepo3C")
            src_other = DataSource(organization_id=other, source_type="github", name="OtherRepo3C")
            db.add_all([f_shared, f_private, f_other, src, src_other])
            await db.flush()

            doc_shared = Document(organization_id=org, folder_id=f_shared.id, source_id=src.id, title="shared.txt")
            doc_other = Document(organization_id=other, folder_id=f_other.id, source_id=src_other.id, title="other.txt")
            db.add_all([doc_shared, doc_other])
            await db.flush()

            doc_shared.content_hash = "h3"
            ver_shared = DocumentVersion(document_id=doc_shared.id, version_number=1,
                                         is_current=True, content_hash="h3")
            db.add(ver_shared)
            await db.commit()

        token = create_access_token(subject=str(uid), claims={"session_id": sid})
        client.headers.update({"Authorization": f"Bearer {token}", "X-Workspace-Id": "shared"})
        yield org, other, uid, f_shared.id, f_private.id, doc_shared.id, doc_other.id, ver_shared.id, src.id
    finally:
        await _delete_two_tenants(ids)


async def test_competing_workers_claim_job_once(worker_env):
    org, _, uid, f_shared_id, _, doc_id, _, ver_id, _ = worker_env
    async with AsyncSessionLocal() as db:
        job = IngestionJob(
            organization_id=org,
            workspace_id=f_shared_id,
            document_id=doc_id,
            document_version_id=ver_id,
            created_by_user_id=uid,
            filename="shared.txt",
            content_hash="abc123",
            status=IngestionJobStatus.QUEUED.value,
            stage=IngestionJobStatus.QUEUED.value,
        )
        db.add(job)
        await db.commit()
        job_id = job.id

    w1 = IngestionWorker(session_factory=AsyncSessionLocal)
    w2 = IngestionWorker(session_factory=AsyncSessionLocal)
    c1, c2 = await asyncio.gather(w1._claim_next_job(), w2._claim_next_job())
    claimed = [c for c in (c1, c2) if c is not None]
    assert claimed == [job_id]


async def test_worker_enforces_tenant_and_workspace_boundaries(worker_env):
    org, _, uid, f_shared_id, f_private_id, doc_shared_id, doc_other_id, ver_id, _ = worker_env
    async with AsyncSessionLocal() as db:
        cross_tenant_job = IngestionJob(
            organization_id=org,
            workspace_id=f_shared_id,
            document_id=doc_other_id,
            created_by_user_id=uid,
            filename="other.txt",
            content_hash="h1",
            status=IngestionJobStatus.PARSING.value,
            stage=IngestionJobStatus.PARSING.value,
        )
        cross_ws_job = IngestionJob(
            organization_id=org,
            workspace_id=f_private_id,
            document_id=doc_shared_id,
            document_version_id=ver_id,
            created_by_user_id=uid,
            filename="shared.txt",
            content_hash="h2",
            status=IngestionJobStatus.PARSING.value,
            stage=IngestionJobStatus.PARSING.value,
        )
        db.add_all([cross_tenant_job, cross_ws_job])
        await db.commit()
        j1, j2 = cross_tenant_job.id, cross_ws_job.id

    worker = IngestionWorker(session_factory=AsyncSessionLocal)
    await worker.process_job(j1)
    await worker.process_job(j2)

    async with AsyncSessionLocal() as db:
        r1 = await db.get(IngestionJob, j1)
        r2 = await db.get(IngestionJob, j2)
        assert r1.status == IngestionJobStatus.FAILED.value
        assert "Tenant boundary mismatch" in (r1.error or "")
        assert r2.status == IngestionJobStatus.FAILED.value
        assert "Workspace boundary mismatch" in (r2.error or "")


async def test_worker_does_not_mark_ready_on_trust_timeout(worker_env, monkeypatch):
    org, _, uid, f_shared_id, _, doc_id, _, ver_id, _ = worker_env
    async with AsyncSessionLocal() as db:
        job = IngestionJob(
            organization_id=org,
            workspace_id=f_shared_id,
            document_id=doc_id,
            document_version_id=ver_id,
            created_by_user_id=uid,
            filename="shared.txt",
            content_hash="h3",
            status=IngestionJobStatus.PARSING.value,
            stage=IngestionJobStatus.PARSING.value,
            max_retries=0,
        )
        db.add(job)
        await db.commit()
        job_id = job.id

    monkeypatch.setattr("app.workers.ingestion_worker._load_persisted_bytes", lambda *_: b"Refund within 30 days.")
    fake_eval = type("Eval", (), {"lifecycle_decision": type("Dec", (), {"value": "accept"})()})()
    fake_res = type(
        "Res",
        (),
        {
            "evidence_result": type("Ev", (), {"units": [1]})(),
            "candidates": [1],
            "evaluations": [fake_eval],
        },
    )()
    monkeypatch.setattr(
        "app.extraction.unified_pipeline.UnifiedExtractionPipeline.execute",
        AsyncMock(return_value=fake_res),
    )
    monkeypatch.setattr(
        "app.services.conflict_service.ConflictService.run_conflict_detection_for_version",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        "app.services.trust_service.TrustService.calculate_for_version",
        AsyncMock(side_effect=asyncio.TimeoutError()),
    )

    worker = IngestionWorker(session_factory=AsyncSessionLocal)
    await worker.process_job(job_id)

    async with AsyncSessionLocal() as db:
        updated = await db.get(IngestionJob, job_id)
        assert updated.status != IngestionJobStatus.READY.value
        assert updated.status == IngestionJobStatus.FAILED.value
        assert "Trust scoring timed out" in (updated.error or "")


async def test_create_source_and_cross_tenant_sync_guard(client, worker_env, monkeypatch):
    org, _, _, _, _, _, doc_other_id, _, src_id = worker_env

    resp = await client.post(
        "sources",
        json={
            "name": "NewGitHub3C",
            "source_type": "github",
            "connection_config": {"repository": "acme/docs", "token": "ghp_test_123456"},
        },
    )
    assert resp.status_code == 201
    assert resp.json()["organization_id"] == str(org)

    async with AsyncSessionLocal() as db:
        doc_other = await db.get(Document, doc_other_id)
        fake_ver = type("Ver", (), {"id": uuid4(), "version_number": 1})()
        fake_connector = type("Conn", (), {"sync": AsyncMock(return_value=[(doc_other, fake_ver, True)])})()
        engine = SyncEngine(db)
        monkeypatch.setattr(engine, "get_connector_for_source", lambda *args, **kwargs: fake_connector)
        res = await engine.sync_data_source(src_id, use_mock_llm=True)
        assert res.status == "error"
        assert "Cross-tenant document" in (res.message or "")
