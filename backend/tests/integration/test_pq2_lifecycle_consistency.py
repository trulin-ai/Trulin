"""PQ2 lifecycle consistency regressions: shared doc:<id> lock, real API races, guarded on-demand canonical publish, and durable cleanup intent crash recovery."""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import uuid
import zipfile
from pathlib import Path

import httpx
import pytest
from sqlalchemy import delete, select, text

from app.api.v1 import documents as documents_api
from app.core.security import create_access_token, get_password_hash
from app.db.database import AsyncSessionLocal
from app.db.enums import (
    ClaimStatus,
    IngestionJobStatus,
    OrganizationStatus,
    RecordStatus,
    SourceFamily,
    SourceIntent,
    UserRole,
)
from app.db.models.claim import Claim
from app.db.models.claim_validity import ClaimValidity
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_storage_cleanup import DocumentStorageCleanup
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.ingestion_job import IngestionJob
from app.db.models.organization import Organization
from app.db.models.user import User
from app.ingestion.document_engine import storage as canonical_storage
from app.ingestion.document_engine.processors.docx_processor import DocxProcessor
from app.ingestion.document_engine.storage import CanonicalDocumentStore
from app.main import app
from app.services.activity_service import ActivityService
from app.services.conflict_service import ConflictService
from app.services.document_integrity import (
    create_cleanup_intent,
    diagnose_document_integrity,
    list_pending_document_cleanups,
    process_pending_cleanup_intent,
    recover_pending_document_cleanups,
    scan_legacy_orphan_directories,
)
from app.services.upload_storage import LocalUploads
from app.workers import ingestion_worker as worker_mod
from app.workers.ingestion_worker import IngestionWorker

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _make_docx(text_body: str) -> bytes:
    esc = text_body.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{esc}</w:t></w:r></w:p></w:body>"
            "</w:document>",
        )
    return buf.getvalue()


async def _seed_env(db):
    org_id = uuid.uuid4()
    user_id = uuid.uuid4()
    ws = f"ws-pq2l-{org_id.hex[:6]}"
    folder_id = uuid.uuid4()
    src_id = uuid.uuid4()
    db.add(Organization(
        id=org_id,
        name="PQ2L Org",
        slug=f"pq2l-{org_id.hex[:8]}",
        status=OrganizationStatus.ACTIVE,
        setup_completed=True,
        governance_config={"setup_completed": True, "workspaces": [{"id": ws, "name": "WS"}]},
    ))
    await db.flush()
    user = User(
        id=user_id,
        organization_id=org_id,
        email=f"pq2l-{user_id.hex[:8]}@example.com",
        name="PQ2L Admin",
        hashed_password=get_password_hash("Pq2lPass!2026"),
        role=UserRole.ADMIN,
        status=RecordStatus.ACTIVE,
        is_verified=True,
        active_session_id=f"s-{user_id.hex[:8]}",
    )
    db.add(user)
    await db.flush()
    db.add(Folder(id=folder_id, organization_id=org_id, workspace_id=ws, name="PQ2L Folder", depth=0))
    db.add(DataSource(
        id=src_id,
        organization_id=org_id,
        workspace_id=ws,
        name="PQ2L Uploads",
        source_type="file",
        source_family=SourceFamily.DOCUMENT,
        source_intent=SourceIntent.GOVERNANCE_POLICY,
        external_id=f"pq2l-src-{src_id.hex[:6]}",
        authority_level=85,
        status=RecordStatus.ACTIVE,
    ))
    await db.commit()
    tok = create_access_token(
        subject=str(user_id),
        claims={
            "email": user.email,
            "role": "admin",
            "org_id": str(org_id),
            "name": user.name,
            "session_id": user.active_session_id,
        },
    )
    hdrs = {"Authorization": f"Bearer {tok}", "X-Organization-Id": str(org_id), "X-Workspace-Id": ws}
    return org_id, user_id, ws, folder_id, src_id, hdrs


async def _upload_via_api(client, hdrs, org_id, folder_id, src_id, filename, payload):
    return await client.post(
        "/v1/documents/upload-and-extract",
        headers=hdrs,
        data={
            "organization_id": str(org_id),
            "folder_id": str(folder_id),
            "source_id": str(src_id),
            "document_type": "policy",
            "external_id": f"file://{filename}",
            "provider": "mock",
            "use_mock": "true",
        },
        files={"file": (filename, payload, DOCX_MIME)},
    )


@pytest.mark.asyncio
async def test_pq2_d2_real_upload_api_races_late_v1_worker_and_competing_versions(tmp_path: Path, monkeypatch):
    uploads_dir = tmp_path / "uploads"
    canon_dir = tmp_path / "canonical"
    uploads_dir.mkdir()
    canon_dir.mkdir()
    canon_store = CanonicalDocumentStore(canon_dir)
    monkeypatch.setattr(documents_api, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(worker_mod, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(canonical_storage, "CANONICAL_ARTIFACTS_DIR", canon_dir)
    monkeypatch.setattr(canonical_storage, "default_canonical_store", canon_store)
    monkeypatch.setattr(worker_mod.global_ingestion_worker, "notify", lambda: None)

    v1_bytes = _make_docx(
        "V1_API_MARKER: Standard employee travel reimbursement up to $150 USD is approved "
        "by the department manager. Expenses exceeding $150 USD require Vice President approval within 48 hours."
    )
    v2_bytes = _make_docx(
        "V2_API_MARKER: Standard employee travel reimbursement up to $850 USD is approved "
        "by the department manager. Expenses exceeding $850 USD require Vice President approval within 24 hours."
    )
    v3_bytes = _make_docx(
        "V3_API_MARKER: Standard employee travel reimbursement up to $950 USD is approved "
        "by the department manager. Expenses exceeding $950 USD require Vice President approval within 12 hours."
    )
    v4_bytes = _make_docx(
        "V4_API_MARKER: Standard employee travel reimbursement up to $1,050 USD is approved "
        "by the department manager. Expenses exceeding $1,050 USD require CFO approval within 12 hours."
    )

    org_id = None
    try:
        async with AsyncSessionLocal() as db:
            org_id, _uid, _ws, folder_id, src_id, hdrs = await _seed_env(db)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # A. Upload v1 through REAL production upload endpoint.
            r1 = await _upload_via_api(client, hdrs, org_id, folder_id, src_id, "travel_policy.docx", v1_bytes)
            assert r1.status_code == 202, r1.text
            doc_id = uuid.UUID(r1.json()["document_id"])
            job1_id = uuid.UUID(r1.json()["ingestion_job_id"])

            async with AsyncSessionLocal() as db:
                j1_init = await db.get(IngestionJob, job1_id)
                v1_id = j1_init.document_version_id
                h1 = j1_init.content_hash

            # Pause v1 worker AFTER extraction commits (post-commit barrier).
            v1_paused = asyncio.Event()
            release_v1 = asyncio.Event()
            real_conflict = ConflictService.run_conflict_detection_for_version

            async def barrier_conflict(self, version_id):
                if version_id == v1_id:
                    v1_paused.set()
                    await release_v1.wait()
                return await real_conflict(self, version_id)

            monkeypatch.setattr(ConflictService, "run_conflict_detection_for_version", barrier_conflict)
            worker = IngestionWorker(max_concurrent_jobs=2)
            v1_task = asyncio.create_task(worker.process_job(job1_id))
            await asyncio.wait_for(v1_paused.wait(), timeout=20.0)

            # B. Replace v1 with v2 through REAL production upload endpoint (must share doc:<id> lock).
            r2 = await _upload_via_api(client, hdrs, org_id, folder_id, src_id, "travel_policy.docx", v2_bytes)
            assert r2.status_code == 202, r2.text
            assert uuid.UUID(r2.json()["document_id"]) == doc_id
            job2_id = uuid.UUID(r2.json()["ingestion_job_id"])

            async with AsyncSessionLocal() as db:
                j2_init = await db.get(IngestionJob, job2_id)
                v2_id = j2_init.document_version_id
                h2 = j2_init.content_hash
                v1_row = await db.get(DocumentVersion, v1_id)
                v2_row = await db.get(DocumentVersion, v2_id)
                assert v1_row.is_current is False
                assert v2_row.is_current is True
                assert v2_row.version_number == 2
                # v1 non-rejected claims already superseded by production upload route (rejected remain rejected).
                v1_claims = (await db.execute(select(Claim).where(Claim.document_version_id == v1_id))).scalars().all()
                assert v1_claims and all(c.status in (ClaimStatus.SUPERSEDED, ClaimStatus.REJECTED) for c in v1_claims)
                assert any(c.status == ClaimStatus.SUPERSEDED for c in v1_claims)

            # D. Complete v2 worker first (reverse completion order).
            await asyncio.wait_for(worker.process_job(job2_id), timeout=30.0)

            # C. Resume late v1 worker.
            release_v1.set()
            await asyncio.wait_for(v1_task, timeout=20.0)

            async with AsyncSessionLocal() as db:
                j1 = await db.get(IngestionJob, job1_id)
                j2 = await db.get(IngestionJob, job2_id)
                doc = await db.get(Document, doc_id)
                v1_after = await db.get(DocumentVersion, v1_id)
                v2_after = await db.get(DocumentVersion, v2_id)

                assert j2.status == IngestionJobStatus.READY.value
                assert j1.status == IngestionJobStatus.CANCELLED.value
                assert "Superseded" in (j1.error or "")
                assert doc.status == RecordStatus.ACTIVE
                assert doc.content_hash == h2
                assert "V2_API_MARKER" in (doc.content_uri or "")
                assert "V1_API_MARKER" not in (doc.content_uri or "")
                assert "V1_API_MARKER" in (v1_after.content_uri or "")
                assert "V2_API_MARKER" in (v2_after.content_uri or "")

                # Zero reactivation of superseded v1 claims or validities (rejected claims stay rejected)!
                v1_claims_after = (await db.execute(select(Claim).where(Claim.document_version_id == v1_id))).scalars().all()
                assert v1_claims_after and all(c.status in (ClaimStatus.SUPERSEDED, ClaimStatus.REJECTED) for c in v1_claims_after)
                assert any(c.status == ClaimStatus.SUPERSEDED for c in v1_claims_after)
                v1_vals = (await db.execute(
                    select(ClaimValidity).where(ClaimValidity.claim_id.in_([c.id for c in v1_claims_after]))
                )).scalars().all()
                assert all(v.is_current is False for v in v1_vals)

                v2_claims = (await db.execute(select(Claim).where(Claim.document_version_id == v2_id))).scalars().all()
                assert v2_claims and all(c.status != ClaimStatus.SUPERSEDED for c in v2_claims)

            c_latest = canon_store.load(str(doc_id))
            c_v1 = canon_store.load(str(doc_id), version=1)
            c_v2 = canon_store.load(str(doc_id), version=2)
            assert c_latest.metadata.content_hash == h2
            assert c_v2.metadata.content_hash == h2
            assert c_v1.metadata.content_hash == h1
            assert "V2_API_MARKER" in json.dumps(c_latest.model_dump())

            # Concurrent competing version uploads serialize cleanly with unique versions and single is_current.
            r3, r4 = await asyncio.gather(
                _upload_via_api(client, hdrs, org_id, folder_id, src_id, "travel_policy.docx", v3_bytes),
                _upload_via_api(client, hdrs, org_id, folder_id, src_id, "travel_policy.docx", v4_bytes),
            )
            assert r3.status_code == 202 and r4.status_code == 202
            assert uuid.UUID(r3.json()["document_id"]) == doc_id
            assert uuid.UUID(r4.json()["document_id"]) == doc_id

            async with AsyncSessionLocal() as db:
                vers = (await db.execute(
                    select(DocumentVersion)
                    .where(DocumentVersion.document_id == doc_id)
                    .order_by(DocumentVersion.version_number.asc())
                )).scalars().all()
                assert [v.version_number for v in vers] == [1, 2, 3, 4]
                assert sum(1 for v in vers if v.is_current) == 1
    finally:
        if org_id is not None:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(Organization).where(Organization.id == org_id))
                await db.execute(delete(DocumentStorageCleanup).where(DocumentStorageCleanup.organization_id == org_id))
                await db.commit()


@pytest.mark.asyncio
async def test_pq2_d3_on_demand_structured_api_race_with_version_replacement_and_delete(tmp_path: Path, monkeypatch):
    uploads_dir = tmp_path / "uploads"
    canon_dir = tmp_path / "canonical"
    uploads_dir.mkdir()
    canon_dir.mkdir()
    canon_store = CanonicalDocumentStore(canon_dir)
    monkeypatch.setattr(documents_api, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(worker_mod, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(canonical_storage, "CANONICAL_ARTIFACTS_DIR", canon_dir)
    monkeypatch.setattr(canonical_storage, "default_canonical_store", canon_store)
    monkeypatch.setattr(worker_mod.global_ingestion_worker, "notify", lambda: None)

    v1_bytes = _make_docx(
        "V1_STRUCT_MARKER: Expense reimbursement limit is $200 USD per trip. "
        "Approvals above $200 USD require director sign-off within 48 hours."
    )
    v2_bytes = _make_docx(
        "V2_STRUCT_MARKER: Expense reimbursement limit is $750 USD per trip. "
        "Approvals above $750 USD require director sign-off within 24 hours."
    )
    del_bytes = _make_docx(
        "DEL_STRUCT_MARKER: Temporary policy document to delete during structured generation. "
        "Approvals above $300 USD require manager sign-off within 48 hours."
    )

    org_id = None
    try:
        async with AsyncSessionLocal() as db:
            org_id, _uid, _ws, folder_id, src_id, hdrs = await _seed_env(db)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r1 = await _upload_via_api(client, hdrs, org_id, folder_id, src_id, "struct_race.docx", v1_bytes)
            assert r1.status_code == 202
            doc_id = uuid.UUID(r1.json()["document_id"])
            job1_id = uuid.UUID(r1.json()["ingestion_job_id"])
            async with AsyncSessionLocal() as db:
                h1 = (await db.get(IngestionJob, job1_id)).content_hash

            # Barrier inside DocxProcessor.generate_canonical_document for v1 on-demand generation.
            gen_paused = asyncio.Event()
            release_gen = asyncio.Event()
            del_paused = asyncio.Event()
            release_del = asyncio.Event()
            real_gen = DocxProcessor.generate_canonical_document

            def hooked_gen(self, raw_bytes, filename, title=None, document_id=None):
                res = real_gen(self, raw_bytes, filename, title=title, document_id=document_id)
                dump = json.dumps(res.model_dump())
                if "V1_STRUCT_MARKER" in dump and not gen_paused.is_set():
                    gen_paused.set()
                    # Block thread cleanly until released? Use flag check via async wrapper on registry.process instead!
                return res

            from app.ingestion.document_engine import default_processor_registry
            real_process = default_processor_registry.process
            loop = asyncio.get_running_loop()
            gen_wait_fut = loop.create_future()
            del_wait_fut = loop.create_future()

            async def _noop_release():
                pass

            # Replace get_document_structured's call to process() using a clean pause hook right before publish!
            from app.services import document_lifecycle as dl_mod
            real_publish = dl_mod.publish_canonical_artifact_guarded

            async def paused_publish(db_arg, **kwargs):
                c_dump = json.dumps(kwargs["canonical_doc"].model_dump()) if kwargs.get("canonical_doc") is not None else ""
                if "V1_STRUCT_MARKER" in c_dump and not gen_paused.is_set():
                    gen_paused.set()
                    await release_gen.wait()
                if "DEL_STRUCT_MARKER" in c_dump and not del_paused.is_set():
                    del_paused.set()
                    await release_del.wait()
                return await real_publish(db_arg, **kwargs)

            monkeypatch.setattr(dl_mod, "publish_canonical_artifact_guarded", paused_publish)

            # A. Start GET /structured for v1 (no cached canonical artifact exists yet).
            v1_struct_task = asyncio.create_task(client.get(f"/v1/documents/{doc_id}/structured", headers=hdrs))
            await asyncio.wait_for(gen_paused.wait(), timeout=20.0)

            # B. Replace v1 with v2 via REAL upload API and complete v2 worker (publishes v2 + latest!).
            r2 = await _upload_via_api(client, hdrs, org_id, folder_id, src_id, "struct_race.docx", v2_bytes)
            assert r2.status_code == 202
            job2_id = uuid.UUID(r2.json()["ingestion_job_id"])
            async with AsyncSessionLocal() as db:
                h2 = (await db.get(IngestionJob, job2_id)).content_hash
            await asyncio.wait_for(IngestionWorker(max_concurrent_jobs=1).process_job(job2_id), timeout=30.0)

            # C. Resume delayed v1 structured generation.
            release_gen.set()
            r_struct = await asyncio.wait_for(v1_struct_task, timeout=20.0)
            assert r_struct.status_code == 200
            # MUST return authoritative v2 — NEVER stale v1 disguised as current!
            assert r_struct.json()["metadata"]["content_hash"] == h2
            assert "V2_STRUCT_MARKER" in json.dumps(r_struct.json())
            assert "V1_STRUCT_MARKER" not in json.dumps(r_struct.json())
            # latest_canonical.json MUST remain strictly v2!
            latest = canon_store.load(str(doc_id))
            assert latest is not None and latest.metadata.content_hash == h2
            assert "V2_STRUCT_MARKER" in json.dumps(latest.model_dump())

            # PUT /structured working copy must write to working_copies/ and NOT overwrite verified or latest!
            edited = r_struct.json()
            edited["metadata"]["title"] = "Edited Working Copy"
            r_put = await client.put(f"/v1/documents/{doc_id}/structured", headers=hdrs, json=edited)
            assert r_put.status_code == 200
            put_body = r_put.json()
            assert put_body["artifact_kind"] == "working_copy"
            assert put_body["is_verified_evidence"] is False
            wc_id = put_body["working_copy_id"]
            assert canon_store.load_working_copy(str(doc_id), wc_id).metadata.title == "Edited Working Copy"
            assert canon_store.load(str(doc_id)).metadata.content_hash == h2
            assert canon_store.load(str(doc_id)).metadata.title != "Edited Working Copy"

            # D. Permanent deletion during on-demand generation prevents obsolete canonical creation.
            rd = await _upload_via_api(client, hdrs, org_id, folder_id, src_id, "del_during_struct.docx", del_bytes)
            assert rd.status_code == 202
            del_doc_id = uuid.UUID(rd.json()["document_id"])

            del_struct_task = asyncio.create_task(client.get(f"/v1/documents/{del_doc_id}/structured", headers=hdrs))
            await asyncio.wait_for(del_paused.wait(), timeout=20.0)
            r_del = await client.delete(f"/v1/documents/{del_doc_id}?mode=permanent", headers=hdrs)
            assert r_del.status_code == 200
            assert r_del.json()["cleanup_status"] == "complete"

            release_del.set()
            r_after_del = await asyncio.wait_for(del_struct_task, timeout=20.0)
            assert r_after_del.status_code == 404
            assert not (canon_dir / str(del_doc_id)).exists()
    finally:
        if org_id is not None:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(Organization).where(Organization.id == org_id))
                await db.execute(delete(DocumentStorageCleanup).where(DocumentStorageCleanup.organization_id == org_id))
                await db.commit()


@pytest.mark.asyncio
async def test_pq2_d4_durable_cleanup_intent_crash_recovery_and_legacy_scan(tmp_path: Path, monkeypatch):
    uploads_dir = tmp_path / "uploads"
    canon_dir = tmp_path / "canonical"
    uploads_dir.mkdir()
    canon_dir.mkdir()
    monkeypatch.setattr(documents_api, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(worker_mod, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(canonical_storage, "CANONICAL_ARTIFACTS_DIR", canon_dir)
    monkeypatch.setattr(worker_mod.global_ingestion_worker, "notify", lambda: None)

    doc_bytes = _make_docx("PQ2 D4 Durable Cleanup Policy: limit is $400 USD per day with receipt required.")
    org_id = None
    try:
        async with AsyncSessionLocal() as db:
            org_id, _uid, _ws, folder_id, src_id, hdrs = await _seed_env(db)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # Seed unrelated intact doc that must NEVER be touched (distinct bytes per doc!).
            ri = await _upload_via_api(client, hdrs, org_id, folder_id, src_id, "intact_keep.docx", _make_docx("INTACT_DOC_UNIQUE: Travel limit $401 USD per day."))
            assert ri.status_code == 202
            intact_id = uuid.UUID(ri.json()["document_id"])
            (canon_dir / str(intact_id)).mkdir(parents=True, exist_ok=True)
            (canon_dir / str(intact_id) / "v1_canonical.json").write_text("{}", encoding="utf-8")

            # A. Rollback before commit leaves doc, files, and zero cleanup intents intact.
            ra = await _upload_via_api(client, hdrs, org_id, folder_id, src_id, "rollback_doc.docx", _make_docx("ROLLBACK_DOC_UNIQUE: Travel limit $402 USD per day."))
            rb_id = uuid.UUID(ra.json()["document_id"])
            (canon_dir / str(rb_id)).mkdir(parents=True, exist_ok=True)
            (canon_dir / str(rb_id) / "v1_canonical.json").write_text("{}", encoding="utf-8")
            orig_log = ActivityService.log_activity

            async def boom_log(*args, **kwargs):
                raise RuntimeError("simulated audit failure before commit")

            monkeypatch.setattr(ActivityService, "log_activity", boom_log)
            with pytest.raises(RuntimeError, match="simulated audit failure"):
                await client.delete(f"/v1/documents/{rb_id}?mode=permanent", headers=hdrs)
            monkeypatch.setattr(ActivityService, "log_activity", orig_log)
            assert (uploads_dir / str(rb_id)).exists()
            assert (canon_dir / str(rb_id)).exists()
            async with AsyncSessionLocal() as db:
                assert await db.get(Document, rb_id) is not None
                assert await db.scalar(select(DocumentStorageCleanup).where(DocumentStorageCleanup.document_id == rb_id)) is None

            # B. Crash right AFTER DB delete commit, BEFORE filesystem cleanup runs!
            rc = await _upload_via_api(client, hdrs, org_id, folder_id, src_id, "crash_doc.docx", _make_docx("CRASH_DOC_UNIQUE: Travel limit $403 USD per day."))
            crash_id = uuid.UUID(rc.json()["document_id"])
            (canon_dir / str(crash_id)).mkdir(parents=True, exist_ok=True)
            (canon_dir / str(crash_id) / "v1_canonical.json").write_text("{}", encoding="utf-8")

            from app.services import document_integrity as di_mod
            real_proc = di_mod.process_pending_cleanup_intent

            async def crash_before_cleanup(*args, **kwargs):
                raise RuntimeError("simulated process crash post-commit")

            monkeypatch.setattr(di_mod, "process_pending_cleanup_intent", crash_before_cleanup)
            with pytest.raises(RuntimeError, match="simulated process crash post-commit"):
                await client.delete(f"/v1/documents/{crash_id}?mode=permanent", headers=hdrs)
            monkeypatch.setattr(di_mod, "process_pending_cleanup_intent", real_proc)

            # C. Fresh session discovers pending obligation WITHOUT knowing crash_id!
            assert (uploads_dir / str(crash_id)).exists()
            assert (canon_dir / str(crash_id)).exists()
            async with AsyncSessionLocal() as db:
                pending = await list_pending_document_cleanups(db)
                match = [p for p in pending if p["document_id"] == str(crash_id)]
                assert len(match) == 1
                assert match[0]["status"] == "pending"
                crash_intent_id = uuid.UUID(match[0]["intent_id"])

            # D. Fresh recovery pass completes cleanup & marks completed.
            rec = await recover_pending_document_cleanups(
                AsyncSessionLocal,
                limit=50,
                uploads_dir=uploads_dir,
                canonical_dir=canon_dir,
            )
            assert rec["completed"] >= 1
            assert not (uploads_dir / str(crash_id)).exists()
            assert not (canon_dir / str(crash_id)).exists()
            async with AsyncSessionLocal() as db:
                row = await db.get(DocumentStorageCleanup, crash_intent_id)
                assert row.status == "completed"
                assert row.attempt_count == 1
                assert row.completed_at is not None

            # E. Cleanup failure stays pending, records error, succeeds on retry.
            rf = await _upload_via_api(client, hdrs, org_id, folder_id, src_id, "fail_retry_doc.docx", _make_docx("FAIL_RETRY_UNIQUE: Travel limit $404 USD per day."))
            fail_id = uuid.UUID(rf.json()["document_id"])
            real_rmtree = shutil.rmtree

            def deny_rmtree(path, *args, **kwargs):
                if str(fail_id) in str(path):
                    raise PermissionError("locked handle simulated")
                return real_rmtree(path, *args, **kwargs)

            monkeypatch.setattr(shutil, "rmtree", deny_rmtree)
            r_fail = await client.delete(f"/v1/documents/{fail_id}?mode=permanent", headers=hdrs)
            assert r_fail.status_code == 200
            assert r_fail.json()["cleanup_status"] == "pending_cleanup"
            fail_intent_id = uuid.UUID(r_fail.json()["cleanup_intent_id"])
            monkeypatch.setattr(shutil, "rmtree", real_rmtree)

            # F + G. Simulate files already deleted before completion recorded + concurrent retries.
            real_rmtree(uploads_dir / str(fail_id), ignore_errors=True)
            async def run_one():
                async with AsyncSessionLocal() as s:
                    return await process_pending_cleanup_intent(s, fail_intent_id, uploads_dir=uploads_dir, canonical_dir=canon_dir)
            res1, res2 = await asyncio.gather(run_one(), run_one())
            assert res1["cleanup_status"] == "complete"
            assert res2["cleanup_status"] == "complete"

            # H. Refuse cleanup for an existing document!
            async with AsyncSessionLocal() as db:
                live_intent = await create_cleanup_intent(db, document_id=intact_id, organization_id=org_id)
                await db.commit()
                refuse = await process_pending_cleanup_intent(db, live_intent.id, uploads_dir=uploads_dir, canonical_dir=canon_dir)
                assert refuse["cleanup_status"] == "pending_cleanup"
                assert "still exists" in refuse["cleanup_errors"][0]
                assert (uploads_dir / str(intact_id)).exists()
                assert (canon_dir / str(intact_id)).exists()

            # I. Legacy orphan directory detected read-only without deleting it.
            legacy_id = uuid.uuid4()
            legacy_dir = uploads_dir / str(legacy_id)
            legacy_dir.mkdir(parents=True, exist_ok=True)
            (legacy_dir / "old.bin").write_bytes(b"orphan")
            async with AsyncSessionLocal() as db:
                scan = await scan_legacy_orphan_directories(db, uploads_dir=uploads_dir, canonical_dir=canon_dir)
                assert any(o["document_id"] == str(legacy_id) for o in scan["legacy_orphans"])
                assert legacy_dir.exists()
    finally:
        if org_id is not None:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(Organization).where(Organization.id == org_id))
                await db.execute(delete(DocumentStorageCleanup).where(DocumentStorageCleanup.organization_id == org_id))
                await db.commit()


@pytest.mark.asyncio
async def test_pq2_migration_k8f4a5b6c7d9_blocks_downgrade_when_pending_exists():
    """Verify k8f4a5b6c7d9 downgrade guard refuses to silently discard pending cleanup obligations."""
    pending_id = uuid.uuid4()
    org_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        await db.execute(
            text(
                "INSERT INTO document_storage_cleanups (id, document_id, organization_id, storage_scopes, status, attempt_count) "
                "VALUES (:id, :doc_id, :org_id, CAST(:scopes AS jsonb), 'pending', 0)"
            ),
            {"id": uuid.uuid4(), "doc_id": pending_id, "org_id": org_id, "scopes": '["uploads","canonical"]'},
        )
        await db.commit()

    def _run_downgrade():
        import subprocess
        import sys
        return subprocess.run(
            [
                sys.executable,
                "-c",
                "from alembic import command; from alembic.config import Config; "
                "command.downgrade(Config('alembic.ini'), 'j7e3f4a5b6c8')",
            ],
            capture_output=True,
            text=True,
        )

    def _run_upgrade_head():
        import subprocess
        import sys
        return subprocess.run(
            [
                sys.executable,
                "-c",
                "from alembic import command; from alembic.config import Config; "
                "command.upgrade(Config('alembic.ini'), 'head')",
            ],
            capture_output=True,
            text=True,
        )

    try:
        async with AsyncSessionLocal() as db:
            rev_before = (await db.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
        proc = await asyncio.to_thread(_run_downgrade)
        assert proc.returncode != 0
        assert "Refusing downgrade of k8f4a5b6c7d9" in (proc.stderr + proc.stdout)
        async with AsyncSessionLocal() as db:
            rev_after = (await db.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
            tbl_exists = (await db.execute(text("SELECT to_regclass('public.document_storage_cleanups') IS NOT NULL"))).scalar_one()
            pending_row = (await db.execute(
                select(DocumentStorageCleanup.status).where(DocumentStorageCleanup.document_id == pending_id)
            )).scalar_one_or_none()
            assert rev_after == rev_before == "n2b3c4d5e6f7"
            assert tbl_exists is True
            assert pending_row == "pending"
    finally:
        await asyncio.to_thread(_run_upgrade_head)
        async with AsyncSessionLocal() as db:
            await db.execute(delete(DocumentStorageCleanup).where(DocumentStorageCleanup.document_id == pending_id))
            await db.commit()
