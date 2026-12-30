"""PQ2 two remaining defects regressions:
- PQ2-D2: Acyclic global lock order eliminating worker <-> source-delete and worker <-> upload deadlocks.
- PQ2-D3: Durable backend working-copy discovery metadata on GET /v1/documents/{id}/structured.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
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
    IngestionJobStatus,
    OrganizationStatus,
    RecordStatus,
    SourceFamily,
    SourceIntent,
    UserRole,
)
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_storage_cleanup import DocumentStorageCleanup
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.ingestion_job import IngestionJob
from app.db.models.organization import Organization
from app.db.models.user import User
from app.ingestion.document_engine import storage as canonical_storage
from app.ingestion.document_engine.storage import CanonicalDocumentStore
from app.main import app
from app.services.activity_service import ActivityService
from app.services.conflict_service import ConflictService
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


async def _seed():
    async with AsyncSessionLocal() as db:
        org_id = uuid.uuid4()
        uid = uuid.uuid4()
        ws = f"ws-td-{org_id.hex[:6]}"
        folder_id = uuid.uuid4()
        src_a, src_b, src_keep = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        db.add(Organization(
            id=org_id, name="PQ2TD Org", slug=f"pq2td-{org_id.hex[:8]}",
            status=OrganizationStatus.ACTIVE, setup_completed=True,
            governance_config={"setup_completed": True, "workspaces": [{"id": ws, "name": "WS"}]},
        ))
        await db.flush()
        u = User(
            id=uid, organization_id=org_id, email=f"pq2td-{uid.hex[:8]}@example.com",
            name="PQ2TD Admin", hashed_password=get_password_hash("Pq2tdPass!2026"),
            role=UserRole.ADMIN, status=RecordStatus.ACTIVE, is_verified=True,
            active_session_id=f"std-{uid.hex[:8]}",
        )
        db.add(u)
        await db.flush()
        db.add(Folder(id=folder_id, organization_id=org_id, workspace_id=ws, name="TDFolder", depth=0))
        for sid, name in ((src_a, "SrcA"), (src_b, "SrcB"), (src_keep, "SrcKeep")):
            db.add(DataSource(
                id=sid, organization_id=org_id, workspace_id=ws, name=name,
                source_type="file", source_family=SourceFamily.DOCUMENT,
                source_intent=SourceIntent.GOVERNANCE_POLICY, external_id=f"td-{sid.hex[:6]}",
                authority_level=80, status=RecordStatus.ACTIVE,
            ))
        await db.commit()
        tok = create_access_token(
            str(uid),
            claims={"email": u.email, "role": "admin", "org_id": str(org_id), "name": u.name, "session_id": u.active_session_id},
        )
        return {
            "org_id": org_id, "folder_id": folder_id,
            "src_a": src_a, "src_b": src_b, "src_keep": src_keep,
            "hdrs": {"Authorization": f"Bearer {tok}", "X-Organization-Id": str(org_id), "X-Workspace-Id": ws},
        }


async def _upload(client, hdrs, org_id, folder_id, source_id, filename, payload):
    return await client.post(
        "/v1/documents/upload-and-extract",
        headers=hdrs,
        data={
            "organization_id": str(org_id),
            "folder_id": str(folder_id),
            "source_id": str(source_id),
            "document_type": "policy",
            "external_id": f"file://{filename}",
            "provider": "mock",
            "use_mock": "true",
        },
        files={"file": (filename, payload, DOCX_MIME)},
    )


async def _wait_for_pg_lock_waiter(timeout: float = 10.0) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        async with AsyncSessionLocal() as db:
            cnt = await db.scalar(
                text("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'")
            )
            if cnt and int(cnt) >= 1:
                return True
        await asyncio.sleep(0.05)
    return False


@pytest.mark.asyncio
async def test_pq2_d2_worker_vs_source_delete_and_upload_no_deadlock_both_orders(tmp_path: Path, monkeypatch):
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

    env = await _seed()
    spawned: list[asyncio.Task] = []
    release_events: list[asyncio.Event] = []
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # Keep an unrelated document intact throughout.
            rk = await _upload(client, env["hdrs"], env["org_id"], env["folder_id"], env["src_keep"], "keep.docx", _make_docx("KEEP_TD: Limit $999 USD per day with VP sign-off."))
            assert rk.status_code == 202
            keep_doc_id = uuid.UUID(rk.json()["document_id"])

            # === A1: Worker enters final locked publication FIRST (holds org/source/doc), DELETE source waits, zero deadlock! ===
            ra1 = await _upload(client, env["hdrs"], env["org_id"], env["folder_id"], env["src_a"], "a1.docx", _make_docx("A1_TD: Travel limit is $300 USD with VP approval above $300 USD within 48 hours."))
            assert ra1.status_code == 202
            doc_a1 = uuid.UUID(ra1.json()["document_id"])
            job_a1 = uuid.UUID(ra1.json()["ingestion_job_id"])

            worker_locked = asyncio.Event()
            release_worker = asyncio.Event()
            release_events.append(release_worker)
            real_auth = worker_mod._authorized

            async def pause_in_pub(db, job, doc, **kwargs):
                if kwargs.get("publishing") and doc.id == doc_a1 and not worker_locked.is_set():
                    worker_locked.set()
                    await release_worker.wait()
                return await real_auth(db, job, doc, **kwargs)

            monkeypatch.setattr(worker_mod, "_authorized", pause_in_pub)
            worker = IngestionWorker(max_concurrent_jobs=2)
            t_w1 = asyncio.create_task(worker.process_job(job_a1))
            spawned.append(t_w1)
            await asyncio.wait_for(worker_locked.wait(), timeout=20.0)

            t_del_a1 = asyncio.create_task(client.delete(f"/v1/sources/{env['src_a']}?mode=permanent", headers=env["hdrs"]))
            spawned.append(t_del_a1)
            assert await _wait_for_pg_lock_waiter(timeout=10.0), "Expected DELETE source to wait cleanly on shared lock order"

            release_worker.set()
            await asyncio.wait_for(t_w1, timeout=20.0)
            r_del_a1 = await asyncio.wait_for(t_del_a1, timeout=20.0)
            assert r_del_a1.status_code == 200, r_del_a1.text
            assert r_del_a1.json()["cleanup_status"] == "complete"
            assert not (uploads_dir / str(doc_a1)).exists()
            assert not (canon_dir / str(doc_a1)).exists()
            async with AsyncSessionLocal() as db:
                intent = await db.scalar(select(DocumentStorageCleanup).where(DocumentStorageCleanup.document_id == doc_a1))
                assert intent is not None and intent.status == "completed"

            # === A2: DELETE source holds locks FIRST, worker reaches final publication and waits, zero deadlock, no orphan dirs! ===
            monkeypatch.setattr(worker_mod, "_authorized", real_auth)
            rb = await _upload(client, env["hdrs"], env["org_id"], env["folder_id"], env["src_b"], "b1.docx", _make_docx("B1_TD: Travel limit is $450 USD with VP approval above $450 USD within 48 hours."))
            assert rb.status_code == 202
            doc_b = uuid.UUID(rb.json()["document_id"])
            job_b = uuid.UUID(rb.json()["ingestion_job_id"])
            async with AsyncSessionLocal() as db:
                ver_b_id = (await db.get(IngestionJob, job_b)).document_version_id

            w_ready = asyncio.Event()
            release_w_b = asyncio.Event()
            release_events.append(release_w_b)
            real_conflict = ConflictService.run_conflict_detection_for_version

            async def pause_before_pub(self, version_id):
                res = await real_conflict(self, version_id)
                if version_id == ver_b_id and not w_ready.is_set():
                    w_ready.set()
                    await release_w_b.wait()
                return res

            monkeypatch.setattr(ConflictService, "run_conflict_detection_for_version", pause_before_pub)
            t_wb = asyncio.create_task(worker.process_job(job_b))
            spawned.append(t_wb)
            await asyncio.wait_for(w_ready.wait(), timeout=20.0)

            del_holds = asyncio.Event()
            release_del = asyncio.Event()
            release_events.append(release_del)
            real_log = ActivityService.log_activity

            async def pause_del(self, *args, **kwargs):
                if kwargs.get("action_type") == "CONNECTOR_PURGED" and kwargs.get("target_id") == str(env["src_b"]):
                    del_holds.set()
                    await release_del.wait()
                return await real_log(self, *args, **kwargs)

            monkeypatch.setattr(ActivityService, "log_activity", pause_del)
            t_del_b = asyncio.create_task(client.delete(f"/v1/sources/{env['src_b']}?mode=permanent", headers=env["hdrs"]))
            spawned.append(t_del_b)
            await asyncio.wait_for(del_holds.wait(), timeout=15.0)

            # Release worker so it enters final publication while source delete holds org/source/doc locks!
            release_w_b.set()
            assert await _wait_for_pg_lock_waiter(timeout=10.0), "Expected worker publication to wait cleanly without deadlock"

            release_del.set()
            r_del_b = await asyncio.wait_for(t_del_b, timeout=20.0)
            await asyncio.wait_for(t_wb, timeout=20.0)
            assert r_del_b.status_code == 200
            assert not (uploads_dir / str(doc_b)).exists()
            assert not (canon_dir / str(doc_b)).exists()

            # === B: Worker final publication vs concurrent v2 upload (no deadlock, v2 authoritative!) ===
            monkeypatch.setattr(ActivityService, "log_activity", real_log)
            monkeypatch.setattr(ConflictService, "run_conflict_detection_for_version", real_conflict)
            ru1 = await _upload(client, env["hdrs"], env["org_id"], env["folder_id"], env["src_keep"], "up_race.docx", _make_docx("UP_V1_TD: Limit is $180 USD with manager approval above $180 USD within 48 hours."))
            assert ru1.status_code == 202
            doc_u = uuid.UUID(ru1.json()["document_id"])
            job_u1 = uuid.UUID(ru1.json()["ingestion_job_id"])

            u_locked = asyncio.Event()
            release_u = asyncio.Event()
            release_events.append(release_u)

            async def pause_u_pub(db, job, doc, **kwargs):
                if kwargs.get("publishing") and doc.id == doc_u and not u_locked.is_set():
                    u_locked.set()
                    await release_u.wait()
                return await real_auth(db, job, doc, **kwargs)

            monkeypatch.setattr(worker_mod, "_authorized", pause_u_pub)
            t_wu1 = asyncio.create_task(worker.process_job(job_u1))
            spawned.append(t_wu1)
            await asyncio.wait_for(u_locked.wait(), timeout=20.0)

            t_ru2 = asyncio.create_task(
                _upload(client, env["hdrs"], env["org_id"], env["folder_id"], env["src_keep"], "up_race.docx", _make_docx("UP_V2_TD: Limit is $820 USD with VP approval above $820 USD within 24 hours."))
            )
            spawned.append(t_ru2)
            assert await _wait_for_pg_lock_waiter(timeout=10.0), "Expected v2 upload to wait cleanly without deadlock"

            release_u.set()
            await asyncio.wait_for(t_wu1, timeout=20.0)
            ru2 = await asyncio.wait_for(t_ru2, timeout=20.0)
            assert ru2.status_code == 202, ru2.text
            job_u2 = uuid.UUID(ru2.json()["ingestion_job_id"])
            await asyncio.wait_for(worker.process_job(job_u2), timeout=30.0)

            async with AsyncSessionLocal() as db:
                d_u = await db.get(Document, doc_u)
                j_u2 = await db.get(IngestionJob, job_u2)
                assert j_u2.status == IngestionJobStatus.READY.value
                assert "UP_V2_TD" in (d_u.content_uri or "")
                assert await db.get(Document, keep_doc_id) is not None
                assert (uploads_dir / str(keep_doc_id)).exists()
    finally:
        for ev in release_events:
            ev.set()
        for t in spawned:
            if not t.done():
                t.cancel()
        if spawned:
            await asyncio.gather(*spawned, return_exceptions=True)
        async with AsyncSessionLocal() as db:
            await db.execute(delete(Organization).where(Organization.id == env["org_id"]))
            await db.execute(delete(DocumentStorageCleanup).where(DocumentStorageCleanup.organization_id == env["org_id"]))
            await db.commit()


@pytest.mark.asyncio
async def test_pq2_d3_get_structured_exposes_durable_working_copy_discovery(tmp_path: Path, monkeypatch):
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

    env = await _seed()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r = await _upload(client, env["hdrs"], env["org_id"], env["folder_id"], env["src_keep"], "disc.docx", _make_docx("DISC_VERIFIED_TEXT: Travel limit is $500 USD with VP approval above $500 USD within 48 hours."))
            assert r.status_code == 202
            doc_id = uuid.UUID(r.json()["document_id"])
            job_id = uuid.UUID(r.json()["ingestion_job_id"])
            await asyncio.wait_for(IngestionWorker(max_concurrent_jobs=1).process_job(job_id), timeout=30.0)

            v1_path = canon_dir / str(doc_id) / "v1_canonical.json"
            v1_sha = hashlib.sha256(v1_path.read_bytes()).hexdigest()

            g0 = await client.get(f"/v1/documents/{doc_id}/structured", headers=env["hdrs"])
            assert g0.status_code == 200
            assert g0.json()["available_working_copies"] == []
            assert g0.json()["latest_working_copy_id"] is None
            assert g0.json()["artifact_kind"] == "verified"
            assert g0.json()["is_verified_evidence"] is True

            edit = g0.json()
            edit["metadata"]["title"] = "Saved Draft Title"
            rp = await client.put(f"/v1/documents/{doc_id}/structured", headers=env["hdrs"], json=edit)
            assert rp.status_code == 200
            wc_id = rp.json()["working_copy_id"]

            g1 = await client.get(f"/v1/documents/{doc_id}/structured", headers=env["hdrs"])
            assert g1.status_code == 200
            assert g1.json()["available_working_copies"] == [wc_id]
            assert g1.json()["latest_working_copy_id"] == wc_id
            assert g1.json()["artifact_kind"] == "verified"
            assert g1.json()["is_verified_evidence"] is True
            assert g1.json()["metadata"]["title"] != "Saved Draft Title"

            g_wc = await client.get(f"/v1/documents/{doc_id}/structured?working_copy={wc_id}", headers=env["hdrs"])
            assert g_wc.status_code == 200
            assert g_wc.json()["artifact_kind"] == "working_copy"
            assert g_wc.json()["is_verified_evidence"] is False
            assert g_wc.json()["metadata"]["title"] == "Saved Draft Title"

            assert (await client.get(f"/v1/documents/{doc_id}/structured?working_copy=99", headers=env["hdrs"])).status_code == 404
            assert hashlib.sha256(v1_path.read_bytes()).hexdigest() == v1_sha
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(Organization).where(Organization.id == env["org_id"]))
            await db.execute(delete(DocumentStorageCleanup).where(DocumentStorageCleanup.organization_id == env["org_id"]))
            await db.commit()
