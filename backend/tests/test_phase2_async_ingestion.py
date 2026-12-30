"""Phase 2 integration & unit tests: 202 Accepted, durable worker, checkpoint/resume, idempotency, auth, and quarantine."""

import asyncio
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.api.resource_access import folder_scope
from app.api.v1 import documents as docs_api
from app.core.security import create_access_token
from app.db.database import get_db
from app.db.enums import IngestionJobStatus, RecordStatus
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.ingestion_job import IngestionJob
from app.extraction.models import CandidateClaim, ExtractionStrategyType
from app.extraction.pipeline import Layer5ExtractionPipeline
from app.ingestion.envelope import CanonicalSourceEnvelope, SourceIntent
from app.ingestion.parsers.evidence_model import ParsedEvidenceResult, ParsedEvidenceUnit
from app.main import app
from app.workers.ingestion_worker import IngestionWorker, _is_protected_pdf


ORG_A = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
ORG_B = uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
SRC_ID = uuid.UUID("44444444-4444-4444-4444-444444444444")
FOLDER_ID = uuid.UUID("55555555-5555-4555-8555-555555555555")


def _make_unit(uid: str, text: str, start: int = 0) -> ParsedEvidenceUnit:
    return ParsedEvidenceUnit(
        unit_id=uid,
        envelope_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        asset_id="asset-1",
        content_hash=f"hash-{uid}",
        block_type="clause",
        content_text=text,
        section_path=["Policy"],
        locator={"page": 1},
        char_start=start,
        char_end=start + len(text),
    )


def _make_claim(cid: str, uid: str, text: str, strat: ExtractionStrategyType) -> CandidateClaim:
    return CandidateClaim(
        candidate_id=cid,
        envelope_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        unit_id=uid,
        asset_id="asset-1",
        content_hash=f"hash-{cid}",
        claim_text=text,
        evidence_text_span=text,
        subject="Customer",
        predicate="must",
        object=text,
        claim_type="policy",
        extraction_strategy=strat,
        confidence=0.95,
    )


class _InMemoryStore:
    def __init__(self):
        self.jobs: dict[uuid.UUID, IngestionJob] = {}
        self.docs: dict[uuid.UUID, Document] = {}
        self.versions: dict[uuid.UUID, DocumentVersion] = {}
        self.users: dict[uuid.UUID, SimpleNamespace] = {}


class _FakeResult:
    def __init__(self, items):
        self._items = items

    def scalar_one_or_none(self):
        return self._items[0] if self._items else None

    def scalars(self):
        return SimpleNamespace(all=lambda: list(self._items))


class _FakeAsyncSession:
    def __init__(self, store: _InMemoryStore):
        self.store = store

    def add(self, obj):
        if isinstance(obj, IngestionJob):
            self.store.jobs[obj.id] = obj
        elif isinstance(obj, Document):
            self.store.docs[obj.id] = obj

    async def commit(self):
        return None

    async def flush(self):
        return None

    async def rollback(self):
        return None

    async def refresh(self, obj):
        return None

    async def get(self, model, key):
        if model is IngestionJob:
            return self.store.jobs.get(key)
        if model is Document:
            return self.store.docs.get(key)
        if model is DocumentVersion:
            return self.store.versions.get(key)
        return None

    async def scalar(self, stmt, params=None):
        return True

    async def execute(self, stmt):
        sql = str(stmt)
        if "FROM users" in sql:
            return _FakeResult(list(self.store.users.values()))
        if "FROM ingestion_jobs" in sql:
            params = stmt.compile().params
            jobs = list(self.store.jobs.values())
            for k, v in params.items():
                if "document_id" in k:
                    jobs = [j for j in jobs if j.document_id == v]
                elif "batch_id" in k:
                    jobs = [j for j in jobs if j.batch_id == v]
                elif "organization_id" in k:
                    jobs = [j for j in jobs if j.organization_id == v]
                elif "content_hash" in k:
                    jobs = [j for j in jobs if j.content_hash == v]
            return _FakeResult(jobs)
        return _FakeResult([])


class _FakeSessionFactory:
    def __init__(self, store: _InMemoryStore):
        self.store = store

    def __call__(self):
        return self

    async def __aenter__(self):
        return _FakeAsyncSession(self.store)

    async def __aexit__(self, exc_type, exc, tb):
        return False


@pytest.mark.asyncio
async def test_upload_and_batch_return_202_and_enforce_idempotency(tmp_path):
    store = _InMemoryStore()

    async def _override_db():
        yield _FakeAsyncSession(store)

    async def _fake_enqueue(scope, db, **kwargs):
        import hashlib
        content_hash = hashlib.sha256(kwargs["raw_bytes"]).hexdigest()
        for existing in store.jobs.values():
            if existing.organization_id == kwargs["organization_id"] and existing.content_hash == content_hash:
                return existing, store.docs[existing.document_id], SimpleNamespace(id=uuid.uuid4(), version_number=1), FOLDER_ID, True
        doc_id = uuid.uuid4()
        ver_id = uuid.uuid4()
        doc = Document(
            id=doc_id,
            organization_id=kwargs["organization_id"],
            source_id=SRC_ID,
            folder_id=FOLDER_ID,
            external_id=f"file://{kwargs['filename']}",
            title=kwargs["filename"],
            content_uri="[Queued]",
            document_type="policy",
            content_hash=content_hash,
            status=RecordStatus.PROCESSING,
        )
        job = IngestionJob(
            id=uuid.uuid4(),
            document_id=doc_id,
            document_version_id=ver_id,
            batch_id=kwargs.get("batch_id"),
            organization_id=kwargs["organization_id"],
            workspace_id=FOLDER_ID,
            content_hash=content_hash,
            filename=kwargs["filename"],
            status=IngestionJobStatus.QUEUED.value,
            stage=IngestionJobStatus.QUEUED.value,
            progress_percent=0,
            units_total=0,
            units_completed=0,
            chunks_total=0,
            chunks_completed=0,
            claims_extracted=0,
            claims_quarantined=0,
            retry_count=0,
            checkpoint_data={},
            updated_at=datetime.now(timezone.utc),
            created_at=datetime.now(timezone.utc),
        )
        store.docs[doc_id] = doc
        store.jobs[job.id] = job
        return job, doc, SimpleNamespace(id=ver_id, version_number=1), FOLDER_ID, False

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[folder_scope] = lambda: (ORG_A, "shared")
    admin_user = SimpleNamespace(id=uuid.uuid4(), organization_id=ORG_A, role="admin")
    try:
        with (
            patch.object(docs_api, "_enqueue_ingestion_job", side_effect=_fake_enqueue),
            patch.object(docs_api, "get_current_user", AsyncMock(return_value=admin_user)),
            patch.object(docs_api, "_persist_uploaded_file_bytes", lambda *args, **kwargs: None),
        ):
            transport = httpx.ASGITransport(app=app)
            headers = {"Authorization": "Bearer test-admin-token"}
            async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as client:
                # 1. Single upload returns 202
                r1 = await client.post(
                    "/v1/documents/upload",
                    data={"organization_id": str(ORG_A)},
                    files={"file": ("policy.pdf", b"Customer must pay within 30 days.", "application/pdf")},
                )
                assert r1.status_code == 202
                body1 = r1.json()
                assert body1["status"] == "QUEUED"
                assert body1["deduplicated"] is False

                # 2. Duplicate upload with same SHA-256 returns same document/job
                r2 = await client.post(
                    "/v1/documents/upload",
                    data={"organization_id": str(ORG_A)},
                    files={"file": ("policy.pdf", b"Customer must pay within 30 days.", "application/pdf")},
                )
                assert r2.status_code == 202
                body2 = r2.json()
                assert body2["deduplicated"] is True
                assert body2["document_id"] == body1["document_id"]
                assert body2["ingestion_job_id"] == body1["ingestion_job_id"]

                # 3. Folder batch returns 202 with batch_id & job IDs
                r_batch = await client.post(
                    "/v1/documents/upload-folder-batch",
                    data={"organization_id": str(ORG_A)},
                    files=[
                        ("files", ("a.txt", b"Rule A content", "text/plain")),
                        ("files", ("b.txt", b"Rule B content", "text/plain")),
                    ],
                )
                assert r_batch.status_code == 202
                batch_body = r_batch.json()
                assert batch_body["status"] == "QUEUED"
                assert len(batch_body["ingestion_job_ids"]) == 2

                # 4. Document and batch status endpoints return real status
                r_doc_st = await client.get(f"/v1/documents/{body1['document_id']}/ingestion-status")
                assert r_doc_st.status_code == 200
                assert r_doc_st.json()["status"] == "QUEUED"

                r_batch_st = await client.get(f"/v1/document-batches/{batch_body['batch_id']}/ingestion-status")
                assert r_batch_st.status_code == 200
                assert r_batch_st.json()["total_documents"] == 2
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_authorization_denies_viewer_upload_and_cross_org_status():
    store = _InMemoryStore()
    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    store.jobs[job_id] = IngestionJob(
        id=job_id,
        document_id=doc_id,
        organization_id=ORG_A,
        content_hash="abc",
        filename="secret.pdf",
        status=IngestionJobStatus.READY.value,
        stage=IngestionJobStatus.READY.value,
        progress_percent=100,
        units_total=1,
        units_completed=1,
        chunks_total=1,
        chunks_completed=1,
        claims_extracted=1,
        claims_quarantined=0,
        retry_count=0,
        checkpoint_data={},
        updated_at=datetime.now(timezone.utc),
        created_at=datetime.now(timezone.utc),
    )

    async def _override_db():
        yield _FakeAsyncSession(store)

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[folder_scope] = lambda: (ORG_A, "shared")
    viewer_user = SimpleNamespace(id=uuid.uuid4(), organization_id=ORG_A, role="viewer")
    admin_user = SimpleNamespace(id=uuid.uuid4(), organization_id=ORG_A, role="admin")
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Viewer role denied on upload
            with patch.object(docs_api, "get_current_user", AsyncMock(return_value=viewer_user)):
                r_viewer = await client.post(
                    "/v1/documents/upload",
                    headers={"Authorization": "Bearer test-viewer-token"},
                    data={"organization_id": str(ORG_A)},
                    files={"file": ("p.txt", b"hello", "text/plain")},
                )
            assert r_viewer.status_code == 403

            # Cross-org query param denied on status
            with patch.object(docs_api, "get_current_user", AsyncMock(return_value=admin_user)):
                r_cross = await client.get(
                    f"/v1/documents/{doc_id}/ingestion-status",
                    headers={"Authorization": "Bearer test-admin-token"},
                    params={"organization_id": str(ORG_B)},
                )
            assert r_cross.status_code == 403

            # Invalid bearer token denied
            r_bad_tok = await client.get(
                f"/v1/documents/{doc_id}/ingestion-status",
                headers={"Authorization": "Bearer invalid.jwt.token"},
            )
            assert r_bad_tok.status_code == 401
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_checkpoint_resume_and_failed_chunk_isolation():
    calls: list[str] = []

    class _StubRouter:
        async def extract(self, unit: ParsedEvidenceUnit, strategy: ExtractionStrategyType):
            calls.append(unit.unit_id)
            if unit.unit_id == "u2":
                raise ValueError("Transient/malformed chunk")
            return [_make_claim(f"c_{unit.unit_id}", unit.unit_id, unit.content_text, strategy)]

    pipeline = Layer5ExtractionPipeline(
        strategy_router=_StubRouter(),
        enable_concurrency=True,
        enable_coalescing=False,
        concurrency_override=2,
    )
    units = [
        _make_unit("u1", "Customer must pay all applicable taxes within thirty days.", start=0),
        _make_unit("u2", "Customer must fail safely on broken chunk without aborting.", start=60),
        _make_unit("u3", "Customer must retain audit logs for ninety days minimum.", start=120),
    ]
    env = CanonicalSourceEnvelope(
        envelope_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        asset_id="asset-1",
        organization_id=ORG_A,
        source_id=SRC_ID,
        source_family="document",
        native_format="pdf",
        source_version="1.0",
        filename="resume.pdf",
        raw_payload=b"Customer must pay all applicable taxes within thirty days.\nCustomer must fail safely on broken chunk without aborting.\nCustomer must retain audit logs for ninety days minimum.",
        source_intent=SourceIntent.GOVERNANCE_POLICY,
        content_hash="abc",
    )
    ev_res = ParsedEvidenceResult(
        envelope_id=env.envelope_id,
        asset_id="asset-1",
        source_family="document",
        parser_name="test_parser",
        source_format="pdf",
        total_units=3,
        units=units,
    )

    # Simulate resume where chunk 0 ("u1") already completed before crash
    prior_claim = _make_claim("c_u1", "u1", units[0].content_text, ExtractionStrategyType.LLM_SEMANTIC).model_dump(mode="json")
    checkpoint = {"completed_chunk_claims": {"0": [prior_claim]}, "units_completed": 1}
    res = await pipeline.process_envelope(env, ev_res, resume_checkpoint=checkpoint)

    # Chunk 0 was NOT re-extracted; chunk 1 failed in isolation; chunk 2 completed
    assert "u1" not in calls
    assert "u3" in calls
    assert [c.candidate_id for c in res.candidates] == ["c_u1", "c_u3"]


@pytest.mark.asyncio
async def test_worker_recovery_retries_dead_letter_and_quarantine(tmp_path, monkeypatch):
    # Isolate the retry state machine. Real authority and lock checks live in
    # test_connector_worker_isolation against disposable PostgreSQL.
    from unittest.mock import AsyncMock
    monkeypatch.setattr("app.workers.ingestion_worker._own_job", AsyncMock(return_value=True))
    monkeypatch.setattr("app.workers.ingestion_worker._authorized", AsyncMock(return_value=True))
    monkeypatch.setattr("app.workers.ingestion_worker._lock_document", AsyncMock(return_value=None))
    store = _InMemoryStore()
    async def _fake_locked_get(db, model, key):
        return await db.get(model, key)
    monkeypatch.setattr("app.workers.ingestion_worker._locked_get", _fake_locked_get)
    worker = IngestionWorker(session_factory=_FakeSessionFactory(store))

    # 1. Interrupted job recovers to QUEUED
    interrupted_id = uuid.uuid4()
    store.jobs[interrupted_id] = IngestionJob(
        id=interrupted_id,
        document_id=uuid.uuid4(),
        organization_id=ORG_A,
        content_hash="h1",
        filename="interrupted.pdf",
        status=IngestionJobStatus.EXTRACTING.value,
        stage=IngestionJobStatus.EXTRACTING.value,
        checkpoint_data={"last_completed_chunk": 3},
        updated_at=datetime.now(timezone.utc),
        created_at=datetime.now(timezone.utc),
    )
    recovered = await worker.recover_interrupted_jobs()
    assert recovered == 1
    assert store.jobs[interrupted_id].status == IngestionJobStatus.QUEUED.value
    assert store.jobs[interrupted_id].checkpoint_data["last_completed_chunk"] == 3

    # 2. Protected PDF gets QUARANTINED
    doc_q = Document(
        id=uuid.uuid4(),
        organization_id=ORG_A,
        source_id=SRC_ID,
        external_id="file://locked.pdf",
        title="Locked",
        content_uri="[Queued]",
        content_hash="h2",
        document_type="policy",
        status=RecordStatus.PROCESSING,
    )
    ver_q = DocumentVersion(
        id=uuid.uuid4(),
        document_id=doc_q.id,
        version_number=1,
        content_uri="[Queued]",
        content_hash="h2",
        is_current=True,
    )
    job_q = IngestionJob(
        id=uuid.uuid4(),
        document_id=doc_q.id,
        document_version_id=ver_q.id,
        organization_id=ORG_A,
        content_hash="h2",
        filename="locked.pdf",
        status=IngestionJobStatus.PARSING.value,
        stage=IngestionJobStatus.PARSING.value,
        retry_count=0,
        max_retries=3,
        checkpoint_data={},
        updated_at=datetime.now(timezone.utc),
        created_at=datetime.now(timezone.utc),
    )
    store.docs[doc_q.id] = doc_q
    store.versions[ver_q.id] = ver_q
    store.jobs[job_q.id] = job_q

    with patch("app.workers.ingestion_worker._load_persisted_bytes", return_value=b"%PDF-1.4\n/Encrypt"), \
         patch("app.workers.ingestion_worker._is_protected_pdf", return_value=True):
        await worker.process_job(job_q.id)
    assert store.jobs[job_q.id].status == IngestionJobStatus.QUARANTINED.value

    # 3. Transient failure retries up to max_retries then dead-letters to FAILED
    doc_f = Document(
        id=uuid.uuid4(),
        organization_id=ORG_A,
        source_id=SRC_ID,
        external_id="file://flaky.pdf",
        title="Flaky",
        content_uri="[Queued]",
        content_hash="h3",
        document_type="policy",
        status=RecordStatus.PROCESSING,
    )
    ver_f = DocumentVersion(
        id=uuid.uuid4(),
        document_id=doc_f.id,
        version_number=1,
        content_uri="[Queued]",
        content_hash="h3",
        is_current=True,
    )
    job_f = IngestionJob(
        id=uuid.uuid4(),
        document_id=doc_f.id,
        document_version_id=ver_f.id,
        organization_id=ORG_A,
        content_hash="h3",
        filename="flaky.pdf",
        status=IngestionJobStatus.PARSING.value,
        stage=IngestionJobStatus.PARSING.value,
        retry_count=0,
        max_retries=2,
        checkpoint_data={},
        updated_at=datetime.now(timezone.utc),
        created_at=datetime.now(timezone.utc),
    )
    store.docs[doc_f.id] = doc_f
    store.versions[ver_f.id] = ver_f
    store.jobs[job_f.id] = job_f

    with patch("app.workers.ingestion_worker._load_persisted_bytes", side_effect=TimeoutError("Storage timeout")):
        await worker.process_job(job_f.id)
        assert store.jobs[job_f.id].status == IngestionJobStatus.QUEUED.value
        assert store.jobs[job_f.id].retry_count == 1
        store.jobs[job_f.id].status = IngestionJobStatus.PARSING.value
        await worker.process_job(job_f.id)
        assert store.jobs[job_f.id].status == IngestionJobStatus.FAILED.value
        assert store.jobs[job_f.id].retry_count == 2
