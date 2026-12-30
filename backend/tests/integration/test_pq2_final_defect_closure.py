"""PQ2 final focused defect closure regressions:
- PQ2-D2: source:<id> lock serializing permanent source deletion vs concurrent upload creation & rollback.
- PQ2-D3: isolated working_copies/ namespace preventing PUT /structured collisions with verified canonical artifacts.
- PQ2-D4: fair persistent next_attempt_at exponential backoff preventing head-of-line starvation across 120+ cleanup intents.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import shutil
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import delete, select, text

from app.api.v1 import documents as documents_api
from app.core.security import create_access_token, get_password_hash
from app.db.database import AsyncSessionLocal
from app.db.enums import (
    OrganizationStatus,
    RecordStatus,
    SourceFamily,
    SourceIntent,
    UserRole,
)
from app.db.models.claim import Claim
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
from app.services import document_lifecycle as dl_mod
from app.services.activity_service import ActivityService
from app.services.document_integrity import (
    create_cleanup_intent,
    diagnose_document_integrity,
    recover_pending_document_cleanups,
)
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


async def _seed_two_orgs():
    async with AsyncSessionLocal() as db:
        org_a, org_b = uuid.uuid4(), uuid.uuid4()
        uid_a, uid_b = uuid.uuid4(), uuid.uuid4()
        ws1, ws2, wsb = f"ws1-{org_a.hex[:6]}", f"ws2-{org_a.hex[:6]}", f"wsb-{org_b.hex[:6]}"
        f1, f_keep = uuid.uuid4(), uuid.uuid4()
        src_del, src_keep = uuid.uuid4(), uuid.uuid4()
        db.add_all([
            Organization(
                id=org_a, name="PQ2F Org A", slug=f"pq2fa-{org_a.hex[:8]}",
                status=OrganizationStatus.ACTIVE, setup_completed=True,
                governance_config={"setup_completed": True, "workspaces": [{"id": ws1, "name": "WS1"}, {"id": ws2, "name": "WS2"}]},
            ),
            Organization(
                id=org_b, name="PQ2F Org B", slug=f"pq2fb-{org_b.hex[:8]}",
                status=OrganizationStatus.ACTIVE, setup_completed=True,
                governance_config={"setup_completed": True, "workspaces": [{"id": wsb, "name": "WSB"}]},
            ),
        ])
        await db.flush()
        ua = User(
            id=uid_a, organization_id=org_a, email=f"pq2fa-{uid_a.hex[:8]}@example.com",
            name="PQ2F Admin A", hashed_password=get_password_hash("Pq2fPass!2026"),
            role=UserRole.ADMIN, status=RecordStatus.ACTIVE, is_verified=True,
            active_session_id=f"sa-{uid_a.hex[:8]}",
        )
        ub = User(
            id=uid_b, organization_id=org_b, email=f"pq2fb-{uid_b.hex[:8]}@example.com",
            name="PQ2F Admin B", hashed_password=get_password_hash("Pq2fPass!2026"),
            role=UserRole.ADMIN, status=RecordStatus.ACTIVE, is_verified=True,
            active_session_id=f"sb-{uid_b.hex[:8]}",
        )
        db.add_all([ua, ub])
        await db.flush()
        db.add_all([
            Folder(id=f1, organization_id=org_a, workspace_id=ws1, name="F1", depth=0),
            Folder(id=f_keep, organization_id=org_a, workspace_id=ws1, name="FKeep", depth=0),
            DataSource(
                id=src_del, organization_id=org_a, workspace_id=ws1, name="Delete Target Source",
                source_type="file", source_family=SourceFamily.DOCUMENT,
                source_intent=SourceIntent.GOVERNANCE_POLICY, external_id=f"pq2f-del-{src_del.hex[:6]}",
                authority_level=80, status=RecordStatus.ACTIVE,
            ),
            DataSource(
                id=src_keep, organization_id=org_a, workspace_id=ws1, name="Unrelated Keep Source",
                source_type="file", source_family=SourceFamily.DOCUMENT,
                source_intent=SourceIntent.GOVERNANCE_POLICY, external_id=f"pq2f-keep-{src_keep.hex[:6]}",
                authority_level=80, status=RecordStatus.ACTIVE,
            ),
        ])
        await db.commit()
        tok_a = create_access_token(str(uid_a), claims={"email": ua.email, "role": "admin", "org_id": str(org_a), "name": ua.name, "session_id": ua.active_session_id})
        tok_b = create_access_token(str(uid_b), claims={"email": ub.email, "role": "admin", "org_id": str(org_b), "name": ub.name, "session_id": ub.active_session_id})
        return {
            "org_a": org_a, "org_b": org_b, "f1": f1, "f_keep": f_keep,
            "src_del": src_del, "src_keep": src_keep,
            "hdr_ws1": {"Authorization": f"Bearer {tok_a}", "X-Organization-Id": str(org_a), "X-Workspace-Id": ws1},
            "hdr_ws2": {"Authorization": f"Bearer {tok_a}", "X-Organization-Id": str(org_a), "X-Workspace-Id": ws2},
            "hdr_b": {"Authorization": f"Bearer {tok_b}", "X-Organization-Id": str(org_b), "X-Workspace-Id": wsb},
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


async def _wait_for_lock_waiter(timeout: float = 10.0) -> str | None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        async with AsyncSessionLocal() as db:
            ev = await db.scalar(
                text(
                    "SELECT wait_event FROM pg_stat_activity "
                    "WHERE wait_event_type = 'Lock' AND wait_event IN ('advisory', 'transactionid') LIMIT 1"
                )
            )
            if ev:
                return str(ev)
        await asyncio.sleep(0.05)
    return None


@pytest.mark.asyncio
async def test_pq2_d2_source_delete_vs_concurrent_upload_races_and_rollback(tmp_path: Path, monkeypatch):
    uploads_dir = tmp_path / "uploads"
    canon_dir = tmp_path / "canonical"
    uploads_dir.mkdir()
    canon_dir.mkdir()
    monkeypatch.setattr(documents_api, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(worker_mod, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(canonical_storage, "CANONICAL_ARTIFACTS_DIR", canon_dir)
    monkeypatch.setattr(worker_mod.global_ingestion_worker, "notify", lambda: None)

    env = await _seed_two_orgs()
    spawned: list[asyncio.Task] = []
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # Seed unrelated source doc that must stay intact throughout.
            rk = await _upload(client, env["hdr_ws1"], env["org_a"], env["f_keep"], env["src_keep"], "keep.docx", _make_docx("KEEP_POLICY: Limit $999 USD."))
            assert rk.status_code == 202
            keep_doc_id = uuid.UUID(rk.json()["document_id"])

            # Scenario D: Source delete rollback leaves source, doc, and files intact, zero cleanup intents.
            rd = await _upload(client, env["hdr_ws1"], env["org_a"], env["f1"], env["src_del"], "existing.docx", _make_docx("EXIST_POLICY: Limit $500 USD."))
            assert rd.status_code == 202
            existing_doc_id = uuid.UUID(rd.json()["document_id"])

            orig_log = ActivityService.log_activity
            async def boom_log(*args, **kwargs):
                raise RuntimeError("simulated source delete rollback")
            monkeypatch.setattr(ActivityService, "log_activity", boom_log)
            with pytest.raises(RuntimeError, match="simulated source delete rollback"):
                await client.delete(f"/v1/sources/{env['src_del']}?mode=permanent", headers=env["hdr_ws1"])
            monkeypatch.setattr(ActivityService, "log_activity", orig_log)
            assert (uploads_dir / str(existing_doc_id)).exists()
            async with AsyncSessionLocal() as db:
                assert await db.get(DataSource, env["src_del"]) is not None
                assert await db.get(Document, existing_doc_id) is not None
                assert await db.scalar(select(DocumentStorageCleanup).where(DocumentStorageCleanup.document_id == existing_doc_id)) is None

            # Scenario B: Upload holds source:<id> first -> DELETE source waits on advisory lock -> upload commits -> DELETE includes NEW doc!
            upload_holding = asyncio.Event()
            release_upload = asyncio.Event()
            real_persist = documents_api._persist_uploaded_file_bytes

            def hook_persist(doc_id, filename, raw_bytes):
                res = real_persist(doc_id, filename, raw_bytes)
                if filename == "race_b.docx" and not upload_holding.is_set():
                    upload_holding.set()
                return res

            # Async barrier right inside DocumentRepository right after new doc creation (still holding source:<id>!).
            from app.db.repositories.claim_repository import ClaimRepository
            from app.db.repositories.document_repository import DocumentRepository
            real_ingest_fn = DocumentRepository.get_or_create_version_with_dedup

            async def paused_ingest(self, *args, **kwargs):
                res = await real_ingest_fn(self, *args, **kwargs)
                if kwargs.get("external_id") == "file://race_b.docx" and not upload_holding.is_set():
                    upload_holding.set()
                    await release_upload.wait()
                return res

            monkeypatch.setattr(DocumentRepository, "get_or_create_version_with_dedup", paused_ingest)
            up_task_b = asyncio.create_task(
                _upload(client, env["hdr_ws1"], env["org_a"], env["f1"], env["src_del"], "race_b.docx", _make_docx("RACE_B_POLICY: Limit $600 USD."))
            )
            spawned.append(up_task_b)
            await asyncio.wait_for(upload_holding.wait(), timeout=15.0)

            del_task_b = asyncio.create_task(
                client.delete(f"/v1/sources/{env['src_del']}?mode=permanent", headers=env["hdr_ws1"])
            )
            spawned.append(del_task_b)
            wait_ev_b = await _wait_for_lock_waiter(timeout=10.0)
            assert wait_ev_b in ("advisory", "transactionid"), f"Expected DELETE source to block on lock, got {wait_ev_b!r}"

            release_upload.set()
            rb_resp = await asyncio.wait_for(up_task_b, timeout=15.0)
            assert rb_resp.status_code == 202, rb_resp.text
            race_b_doc_id = uuid.UUID(rb_resp.json()["document_id"])

            del_resp_b = await asyncio.wait_for(del_task_b, timeout=15.0)
            assert del_resp_b.status_code == 200, del_resp_b.text
            del_body = del_resp_b.json()
            assert del_body["documents_affected"] == 2
            assert del_body["cleanup_status"] == "complete"
            assert not (uploads_dir / str(existing_doc_id)).exists()
            assert not (uploads_dir / str(race_b_doc_id)).exists()
            # BOTH cascaded documents have completed durable cleanup intents!
            async with AsyncSessionLocal() as db:
                intents = (await db.execute(
                    select(DocumentStorageCleanup).where(
                        DocumentStorageCleanup.document_id.in_([existing_doc_id, race_b_doc_id])
                    )
                )).scalars().all()
                assert {i.document_id for i in intents} == {existing_doc_id, race_b_doc_id}
                assert all(i.status == "completed" for i in intents)
                # Unrelated keep source/doc untouched!
                assert await db.get(DataSource, env["src_keep"]) is not None
                assert await db.get(Document, keep_doc_id) is not None
                assert (uploads_dir / str(keep_doc_id)).exists()

            # Scenario C: Upload waits on source:<id> while DELETE source runs & commits -> upload fails safely (404), ZERO orphan files!
            monkeypatch.setattr(DocumentRepository, "get_or_create_version_with_dedup", real_ingest_fn)
            src_c = uuid.uuid4()
            async with AsyncSessionLocal() as db:
                db.add(DataSource(
                    id=src_c, organization_id=env["org_a"], workspace_id=env["hdr_ws1"]["X-Workspace-Id"],
                    name="Scenario C Source", source_type="file", source_family=SourceFamily.DOCUMENT,
                    source_intent=SourceIntent.GOVERNANCE_POLICY, external_id=f"pq2f-c-{src_c.hex[:6]}",
                    authority_level=80, status=RecordStatus.ACTIVE,
                ))
                await db.commit()

            del_holding = asyncio.Event()
            release_del = asyncio.Event()
            real_create_intent = ActivityService.log_activity

            async def pause_del_log(self, *args, **kwargs):
                if kwargs.get("action_type") == "CONNECTOR_PURGED" and kwargs.get("target_id") == str(src_c):
                    del_holding.set()
                    await release_del.wait()
                return await real_create_intent(self, *args, **kwargs)

            monkeypatch.setattr(ActivityService, "log_activity", pause_del_log)
            del_task_c = asyncio.create_task(client.delete(f"/v1/sources/{src_c}?mode=permanent", headers=env["hdr_ws1"]))
            spawned.append(del_task_c)
            await asyncio.wait_for(del_holding.wait(), timeout=15.0)

            before_dirs = set(p.name for p in uploads_dir.iterdir())
            up_task_c = asyncio.create_task(
                _upload(client, env["hdr_ws1"], env["org_a"], env["f1"], src_c, "race_c.docx", _make_docx("RACE_C_POLICY: Limit $700 USD."))
            )
            spawned.append(up_task_c)
            wait_ev_c = await _wait_for_lock_waiter(timeout=10.0)
            assert wait_ev_c in ("advisory", "transactionid"), f"Expected upload to block on lock, got {wait_ev_c!r}"

            release_del.set()
            del_resp_c = await asyncio.wait_for(del_task_c, timeout=15.0)
            assert del_resp_c.status_code == 200
            up_resp_c = await asyncio.wait_for(up_task_c, timeout=15.0)
            assert up_resp_c.status_code in (404, 409), up_resp_c.text
            after_dirs = set(p.name for p in uploads_dir.iterdir())
            assert after_dirs == before_dirs, f"Orphan upload directory created by rejected upload: {after_dirs - before_dirs}"
    finally:
        if "release_upload" in locals():
            release_upload.set()
        if "release_del" in locals():
            release_del.set()
        if "spawned" in locals() and spawned:
            for t in spawned:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*spawned, return_exceptions=True)
        async with AsyncSessionLocal() as db:
            await db.execute(delete(Organization).where(Organization.id.in_([env["org_a"], env["org_b"]])))
            await db.execute(delete(DocumentStorageCleanup).where(DocumentStorageCleanup.organization_id.in_([env["org_a"], env["org_b"]])))
            await db.commit()


@pytest.mark.asyncio
async def test_pq2_d3_working_copy_isolated_from_verified_canonical_and_evidence(tmp_path: Path, monkeypatch):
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

    env = await _seed_two_orgs()
    spawned: list[asyncio.Task] = []
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            v1_bytes = _make_docx("VERIFIED_V1_MARKER: Travel reimbursement limit is $250 USD with VP approval above $250 USD within 48 hours.")
            r1 = await _upload(client, env["hdr_ws1"], env["org_a"], env["f1"], env["src_keep"], "wc_iso.docx", v1_bytes)
            assert r1.status_code == 202
            doc_id = uuid.UUID(r1.json()["document_id"])
            j1_id = uuid.UUID(r1.json()["ingestion_job_id"])
            await asyncio.wait_for(IngestionWorker(max_concurrent_jobs=1).process_job(j1_id), timeout=30.0)

            v1_path = canon_dir / str(doc_id) / "v1_canonical.json"
            latest_path = canon_dir / str(doc_id) / "latest_canonical.json"
            v1_sha_before = hashlib.sha256(v1_path.read_bytes()).hexdigest()
            latest_sha_before = hashlib.sha256(latest_path.read_bytes()).hexdigest()

            # A + B. Save TWO working copies — verified artifacts MUST stay byte-for-byte unchanged!
            r_get_v1 = await client.get(f"/v1/documents/{doc_id}/structured?version=1", headers=env["hdr_ws1"])
            assert r_get_v1.status_code == 200
            assert r_get_v1.json()["artifact_kind"] == "verified"
            assert r_get_v1.json()["is_verified_evidence"] is True

            edit1 = r_get_v1.json()
            edit1["metadata"]["title"] = "Working Copy One"
            rp1 = await client.put(f"/v1/documents/{doc_id}/structured", headers=env["hdr_ws1"], json=edit1)
            assert rp1.status_code == 200 and rp1.json()["artifact_kind"] == "working_copy" and rp1.json()["is_verified_evidence"] is False
            edit2 = r_get_v1.json()
            edit2["metadata"]["title"] = "Working Copy Two"
            rp2 = await client.put(f"/v1/documents/{doc_id}/structured", headers=env["hdr_ws1"], json=edit2)
            assert rp2.status_code == 200 and rp2.json()["working_copy_id"] == 2

            assert hashlib.sha256(v1_path.read_bytes()).hexdigest() == v1_sha_before
            assert hashlib.sha256(latest_path.read_bytes()).hexdigest() == latest_sha_before
            assert canon_store.list_versions(str(doc_id)) == [1]
            assert canon_store.list_working_copies(str(doc_id)) == [1, 2]

            # D + E. Explicit retrieval distinguishes verified vs working copy; combining both returns 400!
            assert (await client.get(f"/v1/documents/{doc_id}/structured?version=1&working_copy=1", headers=env["hdr_ws1"])).status_code == 400
            assert (await client.get(f"/v1/documents/{doc_id}/structured?version=2", headers=env["hdr_ws1"])).status_code == 404
            r_wc1 = await client.get(f"/v1/documents/{doc_id}/structured?working_copy=1", headers=env["hdr_ws1"])
            assert r_wc1.status_code == 200
            assert r_wc1.json()["metadata"]["title"] == "Working Copy One"
            assert r_wc1.json()["artifact_kind"] == "working_copy"
            assert r_wc1.json()["is_verified_evidence"] is False

            # H. Cross-workspace 404 and cross-org 403/404 denial on working copy
            assert (await client.get(f"/v1/documents/{doc_id}/structured?working_copy=1", headers=env["hdr_ws2"])).status_code == 404
            assert (await client.get(f"/v1/documents/{doc_id}/structured?working_copy=1", headers=env["hdr_b"])).status_code in (403, 404)

            # C. Subsequent real v2 upload lands at v2_canonical.json with ZERO collision with working_copies/!
            v2_bytes = _make_docx("VERIFIED_V2_MARKER: Travel reimbursement limit is $880 USD with CFO approval above $880 USD within 24 hours.")
            r2 = await _upload(client, env["hdr_ws1"], env["org_a"], env["f1"], env["src_keep"], "wc_iso.docx", v2_bytes)
            assert r2.status_code == 202
            j2_id = uuid.UUID(r2.json()["ingestion_job_id"])
            await asyncio.wait_for(IngestionWorker(max_concurrent_jobs=1).process_job(j2_id), timeout=30.0)
            r_get_v2 = await client.get(f"/v1/documents/{doc_id}/structured?version=2", headers=env["hdr_ws1"])
            assert r_get_v2.status_code == 200
            assert r_get_v2.json()["artifact_kind"] == "verified"
            assert "VERIFIED_V2_MARKER" in json.dumps(r_get_v2.json())
            assert canon_store.load_working_copy(str(doc_id), 1).metadata.title == "Working Copy One"
            assert canon_store.load_working_copy(str(doc_id), 2).metadata.title == "Working Copy Two"

            # Legacy ambiguous v99_canonical.json detected read-only by diagnose_document_integrity
            (canon_dir / str(doc_id) / "v99_canonical.json").write_text(v1_path.read_text(encoding="utf-8"), encoding="utf-8")
            async with AsyncSessionLocal() as db:
                diag = await diagnose_document_integrity(db, doc_id, uploads_dir=uploads_dir, canonical_dir=canon_dir)
                assert any(a["version_number"] == 99 and a["reason"] == "no_matching_db_version" for a in diag["ambiguous_canonical_artifacts"])

            # G. Permanent deletion removes BOTH verified canonical files AND working_copies/!
            r_del = await client.delete(f"/v1/documents/{doc_id}?mode=permanent", headers=env["hdr_ws1"])
            assert r_del.status_code == 200 and r_del.json()["cleanup_status"] == "complete"
            assert not (canon_dir / str(doc_id)).exists()
            assert not (uploads_dir / str(doc_id)).exists()
    finally:
        if "release_upload" in locals():
            release_upload.set()
        if "release_del" in locals():
            release_del.set()
        if "spawned" in locals() and spawned:
            for t in spawned:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*spawned, return_exceptions=True)
        async with AsyncSessionLocal() as db:
            await db.execute(delete(Organization).where(Organization.id.in_([env["org_a"], env["org_b"]])))
            await db.execute(delete(DocumentStorageCleanup).where(DocumentStorageCleanup.organization_id.in_([env["org_a"], env["org_b"]])))
            await db.commit()


@pytest.mark.asyncio
async def test_pq2_d4_fair_cleanup_recovery_prevents_starvation_with_120_intents(tmp_path: Path):
    uploads_dir = tmp_path / "uploads"
    canon_dir = tmp_path / "canonical"
    uploads_dir.mkdir()
    canon_dir.mkdir()
    org_id = uuid.uuid4()
    base_now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)
    failing_ids: list[uuid.UUID] = []
    healthy_ids: list[uuid.UUID] = []
    live_doc_ids: list[uuid.UUID] = []

    try:
        # Seed org + 50 live docs (whose cleanup intents refuse deletion -> fail persistently!).
        async with AsyncSessionLocal() as db:
            ws = f"ws-starve-{org_id.hex[:6]}"
            src_id = uuid.uuid4()
            db.add(Organization(
                id=org_id, name="Starve Org", slug=f"starve-{org_id.hex[:8]}",
                status=OrganizationStatus.ACTIVE, setup_completed=True,
                governance_config={"setup_completed": True, "workspaces": [{"id": ws, "name": "WS"}]},
            ))
            await db.flush()
            db.add(DataSource(
                id=src_id, organization_id=org_id, workspace_id=ws, name="Starve Src",
                source_type="file", source_family=SourceFamily.DOCUMENT,
                source_intent=SourceIntent.GOVERNANCE_POLICY, external_id=f"starve-{src_id.hex[:6]}",
                authority_level=80, status=RecordStatus.ACTIVE,
            ))
            await db.flush()
            # Oldest 50: point to live documents -> guaranteed persistent refusal!
            for idx in range(50):
                did = uuid.uuid4()
                live_doc_ids.append(did)
                db.add(Document(
                    id=did, organization_id=org_id, source_id=src_id,
                    external_id=f"live-{idx}", title=f"Live {idx}", document_type="policy",
                    content_hash="0" * 64, status=RecordStatus.ACTIVE,
                ))
                db.add(DocumentStorageCleanup(
                    id=uuid.uuid4(), document_id=did, organization_id=org_id,
                    storage_scopes=["uploads", "canonical"], status="pending", attempt_count=0,
                    created_at=base_now - timedelta(minutes=200 - idx),
                    next_attempt_at=base_now - timedelta(minutes=200 - idx),
                    updated_at=base_now - timedelta(minutes=200 - idx),
                ))
                failing_ids.append(did)

            # Newer 70: orphaned deleted docs with real directories on disk!
            for idx in range(70):
                did = uuid.uuid4()
                healthy_ids.append(did)
                (uploads_dir / str(did)).mkdir(parents=True, exist_ok=True)
                (uploads_dir / str(did) / "f.bin").write_bytes(b"old")
                db.add(DocumentStorageCleanup(
                    id=uuid.uuid4(), document_id=did, organization_id=org_id,
                    storage_scopes=["uploads", "canonical"], status="pending", attempt_count=0,
                    created_at=base_now - timedelta(minutes=100 - idx),
                    next_attempt_at=base_now - timedelta(minutes=100 - idx),
                    updated_at=base_now - timedelta(minutes=100 - idx),
                ))
            await db.commit()

        # Cycle 1 at t=0: processes oldest 50 failing intents -> pushes them into 30s backoff!
        c1 = await recover_pending_document_cleanups(
            AsyncSessionLocal, limit=50, uploads_dir=uploads_dir, canonical_dir=canon_dir, now=base_now
        )
        assert c1["discovered"] == 50 and c1["pending_cleanup"] == 50 and c1["completed"] == 0

        # Cycle 2 at t+5s: backed-off 50 are SKIPPED -> processes newer intents 51..100 -> ALL 50 COMPLETE!
        c2 = await recover_pending_document_cleanups(
            AsyncSessionLocal, limit=50, uploads_dir=uploads_dir, canonical_dir=canon_dir, now=base_now + timedelta(seconds=5)
        )
        assert c2["discovered"] == 50 and c2["completed"] == 50 and c2["pending_cleanup"] == 0

        # Cycle 3 at t+10s: processes remaining 20 intents -> ALL 20 COMPLETE!
        c3 = await recover_pending_document_cleanups(
            AsyncSessionLocal, limit=50, uploads_dir=uploads_dir, canonical_dir=canon_dir, now=base_now + timedelta(seconds=10)
        )
        assert c3["discovered"] == 20 and c3["completed"] == 20 and c3["pending_cleanup"] == 0

        # Confirm zero starvation: all 70 newer dirs gone & completed, oldest 50 remain pending & observable!
        assert all(not (uploads_dir / str(d)).exists() for d in healthy_ids)
        async with AsyncSessionLocal() as db:
            done_cnt = (await db.execute(
                select(DocumentStorageCleanup).where(
                    DocumentStorageCleanup.document_id.in_(healthy_ids),
                    DocumentStorageCleanup.status == "completed",
                )
            )).scalars().all()
            assert len(done_cnt) == 70
            fail_rows = (await db.execute(
                select(DocumentStorageCleanup).where(
                    DocumentStorageCleanup.document_id.in_(failing_ids),
                )
            )).scalars().all()
            assert len(fail_rows) == 50
            assert all(r.status == "pending" and r.attempt_count == 1 and r.last_error for r in fail_rows)

        # Cycle 4 at t+35s (after 30s backoff expires): failing 50 become eligible again -> attempt_count=2, backoff grows to 60s!
        c4 = await recover_pending_document_cleanups(
            AsyncSessionLocal, limit=50, uploads_dir=uploads_dir, canonical_dir=canon_dir, now=base_now + timedelta(seconds=35)
        )
        assert c4["discovered"] == 50 and c4["pending_cleanup"] == 50
        async with AsyncSessionLocal() as db:
            sample = await db.scalar(
                select(DocumentStorageCleanup).where(DocumentStorageCleanup.document_id == failing_ids[0])
            )
            assert sample.attempt_count == 2
            assert sample.next_attempt_at == base_now + timedelta(seconds=95)  # 35s + 60s backoff
    finally:
        if "release_upload" in locals():
            release_upload.set()
        if "release_del" in locals():
            release_del.set()
        if "spawned" in locals() and spawned:
            for t in spawned:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*spawned, return_exceptions=True)
        async with AsyncSessionLocal() as db:
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.execute(delete(DocumentStorageCleanup).where(DocumentStorageCleanup.organization_id == org_id))
            await db.commit()
