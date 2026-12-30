"""PQ2 corrective regressions for D1 (DOCX security), D2 (version isolation), D3 (canonical atomicity), and D4 (purge coordination)."""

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
from sqlalchemy import delete, select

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
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.ingestion_job import IngestionJob
from app.db.models.organization import Organization
from app.db.models.user import User
from app.db.models.user_activity import UserActivityLog
from app.extraction import unified_pipeline as pipeline_mod
from app.ingestion.document_engine import storage as canonical_storage
from app.ingestion.document_engine.schema import CanonicalDocument
from app.ingestion.document_engine.storage import CanonicalDocumentStore
from app.main import app
from app.services.document_integrity import diagnose_document_integrity, retry_document_storage_cleanup
from app.services.upload_storage import LocalUploads
from app.workers import ingestion_worker as worker_mod
from app.workers.ingestion_worker import IngestionWorker


def _make_docx_custom(
    body_xml: str,
    *,
    content_types_xml: str | None = None,
    rels_xml: str | None = None,
    extra_parts: list[tuple[str, bytes]] | None = None,
) -> bytes:
    ct = content_types_xml or (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = rels_xml or (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", ct)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", body_xml)
        for name, payload in extra_parts or []:
            zf.writestr(name, payload)
    return buf.getvalue()


def _make_clean_docx(text: str) -> bytes:
    esc = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    body = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{esc}</w:t></w:r></w:p></w:body>"
        "</w:document>"
    )
    return _make_docx_custom(body)


def _make_altchunk_docx() -> bytes:
    body = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<w:body><w:p><w:r><w:t>Safe intro</w:t></w:r></w:p><w:altChunk r:id="rIdHtml"/></w:body>'
        "</w:document>"
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rIdHtml" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/aFChunk" '
        'Target="chunk.html"/>'
        "</Relationships>"
    )
    return _make_docx_custom(
        body,
        extra_parts=[
            ("word/_rels/document.xml.rels", doc_rels.encode("utf-8")),
            ("word/chunk.html", b"<html><script>window.__PQ2_CANARY__=1</script></html>"),
        ],
    )


def _make_dup_entry_docx() -> bytes:
    buf = io.BytesIO()
    clean_body = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>First</w:t></w:r></w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr("word/document.xml", clean_body)
        zf.writestr("word/document.xml", clean_body)
    return buf.getvalue()


def test_pq2_d1_strict_docx_validator_matrix(monkeypatch):
    # Valid clean DOCX and safe external HTTPS hyperlink
    assert documents_api._is_valid_docx_bytes(_make_clean_docx("Policy threshold is $500 USD.")) is True
    safe_link_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
        'Target="https://example.com/policy" TargetMode="External"/>'
        "</Relationships>"
    )
    assert documents_api._is_valid_docx_bytes(
        _make_docx_custom(
            '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Link ok</w:t></w:r></w:p></w:body></w:document>',
            rels_xml=safe_link_rels,
        )
    ) is True

    # altChunk + aFChunk active content
    assert documents_api._is_valid_docx_bytes(_make_altchunk_docx()) is False
    # Duplicate ZIP entry
    assert documents_api._is_valid_docx_bytes(_make_dup_entry_docx()) is False
    # DTD / ENTITY XML (UTF-8 and UTF-16)
    dtd_body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<!DOCTYPE foo [<!ENTITY xxe "boom">]>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>'
    )
    assert documents_api._is_valid_docx_bytes(_make_docx_custom(dtd_body)) is False
    assert documents_api._is_valid_docx_bytes(
        _make_docx_custom(
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>',
            extra_parts=[("word/evil.xml", dtd_body.encode("utf-16"))],
        )
    ) is False

    # Unsafe external relationship schemes (javascript:, file:) and non-hyperlink external fetch
    for bad_rel_type, bad_target in (
        ("http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", "javascript:alert(1)"),
        ("http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", "file:///etc/passwd"),
        ("http://schemas.openxmlformats.org/officeDocument/2006/relationships/image", "https://attacker.example/pixel.png"),
        ("http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate", "https://attacker.example/t.dotm"),
    ):
        bad_rels = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId9" Type="{bad_rel_type}" Target="{bad_target}" TargetMode="External"/>'
            "</Relationships>"
        )
        assert documents_api._is_valid_docx_bytes(
            _make_docx_custom(
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>',
                rels_xml=bad_rels,
            )
        ) is False

    # Forbidden macro ContentType and embedded HTML/SVG/VBA parts
    macro_ct = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.ms-word.document.macroEnabled.main+xml"/>'
        "</Types>"
    )
    assert documents_api._is_valid_docx_bytes(
        _make_docx_custom(
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>',
            content_types_xml=macro_ct,
        )
    ) is False
    assert documents_api._is_valid_docx_bytes(
        _make_docx_custom(
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>',
            extra_parts=[("word/vbaProject.bin", b"VBA")],
        )
    ) is False

    # Actual decompressed byte limit defeats spoofed/huge entries
    monkeypatch.setattr(documents_api, "_DOCX_MAX_ENTRY_BYTES", 500)
    assert documents_api._is_valid_docx_bytes(_make_clean_docx("A" * 2000)) is False


def test_pq2_d3_canonical_store_atomic_promotion_and_validation(tmp_path: Path, monkeypatch):
    doc_id = str(uuid.uuid4())
    store = CanonicalDocumentStore(tmp_path / "canonical")

    d1 = CanonicalDocument.model_validate({
        "document_id": doc_id,
        "document_type": "DOCX",
        "metadata": {"title": "Doc V1", "source_filename": "v1.docx", "content_hash": "a" * 64},
        "processing": {"parser_version": "2.0"},
        "raw_text": "V1_TEXT",
    })
    d2 = CanonicalDocument.model_validate({
        "document_id": doc_id,
        "document_type": "DOCX",
        "metadata": {"title": "Doc V2", "source_filename": "v2.docx", "content_hash": "b" * 64},
        "processing": {"parser_version": "2.0"},
        "raw_text": "V2_TEXT",
    })

    p2 = store.save(d2, doc_id, version=2, update_latest=True)
    assert p2.exists()
    # Save v1 with update_latest=False: latest MUST remain v2!
    store.save(d1, doc_id, version=1, update_latest=False)
    assert store.load(doc_id, version=1).metadata.title == "Doc V1"
    assert store.load(doc_id, version=2).metadata.title == "Doc V2"
    assert store.load(doc_id).metadata.title == "Doc V2"
    assert store.load(doc_id).metadata.content_hash == "b" * 64

    # Simulated write failure during os.replace leaves previous latest intact & no temp file left behind
    orig_replace = canonical_storage.os.replace

    def fail_replace(src, dst):
        if str(dst).endswith("latest_canonical.json"):
            raise OSError("disk full simulated")
        return orig_replace(src, dst)

    monkeypatch.setattr(canonical_storage.os, "replace", fail_replace)
    with pytest.raises(OSError, match="disk full simulated"):
        store.promote_latest(doc_id, 1)
    assert store.load(doc_id).metadata.title == "Doc V2"
    doc_dir = tmp_path / "canonical" / doc_id
    assert not list(doc_dir.glob("*.tmp"))

    # Restore and confirm explicit promote_latest works
    monkeypatch.setattr(canonical_storage.os, "replace", orig_replace)
    store.promote_latest(doc_id, 1)
    assert store.load(doc_id).metadata.title == "Doc V1"

    with pytest.raises(ValueError):
        store.save(d1, "../escape", version=1)
    with pytest.raises(ValueError):
        store.save(d1, "a/b", version=1)
    with pytest.raises(ValueError):
        store.save(d1, doc_id, version=0)


async def _seed_org_and_admin(db):
    org_id = uuid.uuid4()
    user_id = uuid.uuid4()
    ws = f"ws-pq2c-{org_id.hex[:6]}"
    folder_id = uuid.uuid4()
    src_id = uuid.uuid4()
    db.add(Organization(
        id=org_id,
        name="PQ2C Org",
        slug=f"pq2c-{org_id.hex[:8]}",
        status=OrganizationStatus.ACTIVE,
        setup_completed=True,
        governance_config={"setup_completed": True, "workspaces": [{"id": ws, "name": "WS"}]},
    ))
    await db.flush()
    user = User(
        id=user_id,
        organization_id=org_id,
        email=f"pq2c-{user_id.hex[:8]}@example.com",
        name="PQ2C Admin",
        hashed_password=get_password_hash("Pq2cPass!2026"),
        role=UserRole.ADMIN,
        status=RecordStatus.ACTIVE,
        is_verified=True,
        active_session_id=f"s-{user_id.hex[:8]}",
    )
    db.add(user)
    await db.flush()
    db.add(Folder(id=folder_id, organization_id=org_id, workspace_id=ws, name="PQ2C Folder", depth=0))
    db.add(DataSource(
        id=src_id,
        organization_id=org_id,
        workspace_id=ws,
        name="PQ2C Source",
        source_type="file",
        source_family=SourceFamily.DOCUMENT,
        source_intent=SourceIntent.GOVERNANCE_POLICY,
        external_id=f"pq2c-src-{src_id.hex[:6]}",
        authority_level=85,
        status=RecordStatus.ACTIVE,
    ))
    await db.flush()
    tok = create_access_token(
        subject=str(user_id),
        claims={"email": user.email, "role": "admin", "org_id": str(org_id), "name": user.name, "session_id": user.active_session_id},
    )
    hdrs = {"Authorization": f"Bearer {tok}", "X-Organization-Id": str(org_id), "X-Workspace-Id": ws}
    return org_id, user_id, ws, folder_id, src_id, hdrs


@pytest.mark.asyncio
async def test_pq2_d2_d3_out_of_order_version_isolation_and_latest_pointer(tmp_path: Path, monkeypatch):
    uploads_dir = tmp_path / "uploads"
    canon_dir = tmp_path / "canonical"
    uploads_dir.mkdir()
    canon_dir.mkdir()
    canon_store = CanonicalDocumentStore(canon_dir)
    monkeypatch.setattr(worker_mod, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(documents_api, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(canonical_storage, "CANONICAL_ARTIFACTS_DIR", canon_dir)
    monkeypatch.setattr(canonical_storage, "default_canonical_store", canon_store)

    v1_bytes = _make_clean_docx(
        "V1_UNIQUE_POLICY_MARKER: Standard employee travel reimbursement up to $100 USD is approved "
        "by the department manager. Expenses exceeding $100 USD require Vice President approval within 48 hours."
    )
    v2_bytes = _make_clean_docx(
        "V2_UNIQUE_POLICY_MARKER: Standard employee travel reimbursement up to $900 USD is approved "
        "by the department manager. Expenses exceeding $900 USD require Vice President approval within 24 hours."
    )
    doc_id = uuid.uuid4()
    v1_id, v2_id = uuid.uuid4(), uuid.uuid4()
    job1_id, job2_id = uuid.uuid4(), uuid.uuid4()
    store = LocalUploads(uploads_dir)
    h1 = store.put(doc_id, v1_bytes)
    h2 = store.put(doc_id, v2_bytes)

    org_id = None
    try:
        async with AsyncSessionLocal() as db:
            org_id, user_id, ws, folder_id, src_id, hdrs = await _seed_org_and_admin(db)
            db.add(Document(
                id=doc_id,
                organization_id=org_id,
                source_id=src_id,
                folder_id=folder_id,
                external_id=f"pq2c-doc-{doc_id.hex[:8]}",
                title="Travel Policy",
                document_type="docx",
                content_uri="[Queued for background ingestion: v1.docx]",
                content_hash=h1,
                status=RecordStatus.PROCESSING,
            ))
            await db.flush()
            db.add(DocumentVersion(
                id=v1_id,
                document_id=doc_id,
                version_number=1,
                content_uri="[Queued for background ingestion: v1.docx]",
                content_hash=h1,
                is_current=True,
            ))
            await db.flush()
            db.add(IngestionJob(
                id=job1_id,
                document_id=doc_id,
                document_version_id=v1_id,
                organization_id=org_id,
                workspace_id=folder_id,
                created_by_user_id=user_id,
                content_hash=h1,
                filename="v1.docx",
                document_type="policy",
                provider="mock",
                use_mock=True,
                status=IngestionJobStatus.PARSING.value,
                stage=IngestionJobStatus.PARSING.value,
            ))
            await db.commit()

        # Deterministic barrier: pause v1 AFTER UnifiedExtractionPipeline committed (no open FK lock).
        v1_paused = asyncio.Event()
        release_v1 = asyncio.Event()
        from app.services.conflict_service import ConflictService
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

        # While v1 is paused mid-flight, replace it with v2 (is_current=True) and run v2 to READY!
        async with AsyncSessionLocal() as db:
            v1_row = await db.get(DocumentVersion, v1_id)
            doc_row = await db.get(Document, doc_id)
            v1_row.is_current = False
            await db.flush()
            db.add(DocumentVersion(
                id=v2_id,
                document_id=doc_id,
                version_number=2,
                content_uri="[Queued for background ingestion: v2.docx]",
                content_hash=h2,
                is_current=True,
            ))
            doc_row.content_hash = h2
            doc_row.content_uri = "[Queued for background ingestion: v2.docx]"
            doc_row.status = RecordStatus.PROCESSING
            await db.flush()
            db.add(IngestionJob(
                id=job2_id,
                document_id=doc_id,
                document_version_id=v2_id,
                organization_id=org_id,
                workspace_id=folder_id,
                created_by_user_id=user_id,
                content_hash=h2,
                filename="v2.docx",
                document_type="policy",
                provider="mock",
                use_mock=True,
                status=IngestionJobStatus.PARSING.value,
                stage=IngestionJobStatus.PARSING.value,
            ))
            await db.commit()

        await asyncio.wait_for(worker.process_job(job2_id), timeout=30.0)
        # Release late v1 job AFTER v2 is already READY!
        release_v1.set()
        await asyncio.wait_for(v1_task, timeout=20.0)

        async with AsyncSessionLocal() as db:
            j1 = await db.get(IngestionJob, job1_id)
            j2 = await db.get(IngestionJob, job2_id)
            d = await db.get(Document, doc_id)
            v1 = await db.get(DocumentVersion, v1_id)
            v2 = await db.get(DocumentVersion, v2_id)

            assert j2.status == IngestionJobStatus.READY.value
            assert j1.status == IngestionJobStatus.CANCELLED.value
            assert "Superseded" in (j1.error or "")
            assert d.status == RecordStatus.ACTIVE
            assert d.content_hash == h2
            assert "V2_UNIQUE_POLICY_MARKER" in (d.content_uri or "")
            assert "V1_UNIQUE_POLICY_MARKER" not in (d.content_uri or "")
            assert "V1_UNIQUE_POLICY_MARKER" in (v1.content_uri or "")
            assert "V2_UNIQUE_POLICY_MARKER" in (v2.content_uri or "")

            diag = await diagnose_document_integrity(db, doc_id, uploads_dir=uploads_dir, canonical_dir=canon_dir)
            assert diag["status"] == "healthy"
            assert diag["latest_matches_current"] is True

        # Verify distinct versioned canonical artifacts & latest points strictly to v2!
        c1 = canon_store.load(str(doc_id), version=1)
        c2 = canon_store.load(str(doc_id), version=2)
        c_latest = canon_store.load(str(doc_id))
        assert c1 is not None and c2 is not None and c_latest is not None
        assert c1.metadata.content_hash == h1
        assert c2.metadata.content_hash == h2
        assert c_latest.metadata.content_hash == h2
        assert "V1_UNIQUE_POLICY_MARKER" in json.dumps(c1.model_dump())
        assert "V2_UNIQUE_POLICY_MARKER" in json.dumps(c2.model_dump())
        assert "V2_UNIQUE_POLICY_MARKER" in json.dumps(c_latest.model_dump())

        # API structured endpoint returns v2 even if latest is somehow tampered to stale v1 hash
        canon_store.promote_latest(str(doc_id), 1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_struct = await client.get(f"/v1/documents/{doc_id}/structured", headers=hdrs)
            assert r_struct.status_code == 200
            assert r_struct.json()["metadata"]["content_hash"] == h2
    finally:
        if org_id is not None:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(Organization).where(Organization.id == org_id))
                await db.commit()


@pytest.mark.asyncio
async def test_pq2_d3_canonical_write_failure_prevents_false_ready(tmp_path: Path, monkeypatch):
    uploads_dir = tmp_path / "uploads"
    canon_dir = tmp_path / "canonical"
    uploads_dir.mkdir()
    canon_dir.mkdir()

    class BrokenCanonicalStore(CanonicalDocumentStore):
        def save(self, doc, document_id, version=1, *, update_latest=True):
            raise OSError("canonical storage unavailable")

    monkeypatch.setattr(worker_mod, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(canonical_storage, "CANONICAL_ARTIFACTS_DIR", canon_dir)
    monkeypatch.setattr(canonical_storage, "default_canonical_store", BrokenCanonicalStore(canon_dir))

    raw = _make_clean_docx(
        "Canonical Persistence Policy: Standard employee travel reimbursement up to $500 USD is approved "
        "by the department manager. Expenses exceeding $500 USD require Vice President approval within 48 hours."
    )
    doc_id, v_id, job_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    digest = LocalUploads(uploads_dir).put(doc_id, raw)
    org_id = None
    try:
        async with AsyncSessionLocal() as db:
            org_id, user_id, _ws, folder_id, src_id, _hdrs = await _seed_org_and_admin(db)
            db.add(Document(
                id=doc_id, organization_id=org_id, source_id=src_id, folder_id=folder_id,
                external_id=f"pq2c-fail-{doc_id.hex[:8]}", title="Fail Test", document_type="docx",
                content_uri="[Queued for background ingestion: f.docx]", content_hash=digest, status=RecordStatus.PROCESSING,
            ))
            await db.flush()
            db.add(DocumentVersion(
                id=v_id, document_id=doc_id, version_number=1,
                content_uri="[Queued for background ingestion: f.docx]", content_hash=digest, is_current=True,
            ))
            await db.flush()
            db.add(IngestionJob(
                id=job_id, document_id=doc_id, document_version_id=v_id,
                organization_id=org_id, workspace_id=folder_id, created_by_user_id=user_id,
                content_hash=digest, filename="f.docx", document_type="policy",
                provider="mock", use_mock=True, status=IngestionJobStatus.PARSING.value,
                stage=IngestionJobStatus.PARSING.value, max_retries=1,
            ))
            await db.commit()

        await IngestionWorker(max_concurrent_jobs=1).process_job(job_id)

        async with AsyncSessionLocal() as db:
            j = await db.get(IngestionJob, job_id)
            d = await db.get(Document, doc_id)
            assert j.status == IngestionJobStatus.FAILED.value
            assert j.error == "OSError"
            assert d.status == RecordStatus.FAILED
    finally:
        if org_id is not None:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(Organization).where(Organization.id == org_id))
                await db.commit()


@pytest.mark.asyncio
async def test_pq2_d4_purge_worker_race_cleanup_failure_retry_and_altchunk_download(tmp_path: Path, monkeypatch):
    uploads_dir = tmp_path / "uploads"
    canon_dir = tmp_path / "canonical"
    uploads_dir.mkdir()
    canon_dir.mkdir()
    canon_store = CanonicalDocumentStore(canon_dir)
    monkeypatch.setattr(worker_mod, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(documents_api, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(canonical_storage, "CANONICAL_ARTIFACTS_DIR", canon_dir)
    monkeypatch.setattr(canonical_storage, "default_canonical_store", canon_store)

    altchunk_bytes = _make_altchunk_docx()
    clean_bytes = _make_clean_docx("Unrelated intact policy.")
    target_id, intact_id, alt_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    v_target_id, job_target_id = uuid.uuid4(), uuid.uuid4()
    store = LocalUploads(uploads_dir)
    h_target = store.put(target_id, clean_bytes)
    h_intact = store.put(intact_id, clean_bytes)
    h_alt = store.put(alt_id, altchunk_bytes)
    (canon_dir / str(intact_id)).mkdir(parents=True, exist_ok=True)
    (canon_dir / str(intact_id) / "v1_canonical.json").write_text("{}", encoding="utf-8")

    org_id = None
    try:
        async with AsyncSessionLocal() as db:
            org_id, user_id, _ws, folder_id, src_id, hdrs = await _seed_org_and_admin(db)
            for did, title, digest, st in (
                (target_id, "Purge Race Doc", h_target, RecordStatus.PROCESSING),
                (intact_id, "Unrelated Doc", h_intact, RecordStatus.ACTIVE),
                (alt_id, "AltChunk Doc", h_alt, RecordStatus.ACTIVE),
            ):
                db.add(Document(
                    id=did, organization_id=org_id, source_id=src_id, folder_id=folder_id,
                    external_id=f"pq2c-{did.hex[:8]}", title=title, document_type="docx",
                    content_uri="[Queued for background ingestion: p.docx]" if did == target_id else title,
                    content_hash=digest, status=st,
                ))
            await db.flush()
            db.add(DocumentVersion(
                id=v_target_id, document_id=target_id, version_number=1,
                content_uri="[Queued for background ingestion: p.docx]", content_hash=h_target, is_current=True,
            ))
            await db.flush()
            db.add(IngestionJob(
                id=job_target_id, document_id=target_id, document_version_id=v_target_id,
                organization_id=org_id, workspace_id=folder_id, created_by_user_id=user_id,
                content_hash=h_target, filename="p.docx", document_type="policy",
                provider="mock", use_mock=True, status=IngestionJobStatus.PARSING.value,
                stage=IngestionJobStatus.PARSING.value,
            ))
            await db.commit()

        # Verify altChunk DOCX is forced to attachment octet-stream
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_alt = await client.get(f"/v1/documents/{alt_id}/file", headers=hdrs)
            assert r_alt.status_code == 200
            assert r_alt.headers["content-type"] == "application/octet-stream"
            assert r_alt.headers["content-disposition"] == "attachment"
            assert r_alt.headers["x-content-type-options"] == "nosniff"

            # Pause worker right before final publication (after extraction commit), then permanently purge with simulated cleanup failure
            paused = asyncio.Event()
            release = asyncio.Event()
            from app.services.conflict_service import ConflictService
            real_conflict = ConflictService.run_conflict_detection_for_version

            async def pause_for_purge(self, version_id):
                if version_id == v_target_id:
                    paused.set()
                    await release.wait()
                return await real_conflict(self, version_id)

            monkeypatch.setattr(ConflictService, "run_conflict_detection_for_version", pause_for_purge)
            worker_task = asyncio.create_task(IngestionWorker(max_concurrent_jobs=1).process_job(job_target_id))
            await asyncio.wait_for(paused.wait(), timeout=20.0)

            import shutil
            real_rmtree = shutil.rmtree

            def fail_uploads_rmtree(path, *args, **kwargs):
                if str(target_id) in str(path) and "uploads" in str(path):
                    raise PermissionError("simulated locked handle")
                return real_rmtree(path, *args, **kwargs)

            monkeypatch.setattr(shutil, "rmtree", fail_uploads_rmtree)
            r_del1, r_del2 = await asyncio.gather(
                client.delete(f"/v1/documents/{target_id}?mode=permanent", headers=hdrs),
                client.delete(f"/v1/documents/{target_id}?mode=permanent", headers=hdrs),
            )
            statuses = sorted([r_del1.status_code, r_del2.status_code])
            assert statuses == [200, 404]
            ok_resp = r_del1 if r_del1.status_code == 200 else r_del2
            body = ok_resp.json()
            assert body["cleanup_status"] == "pending_cleanup"
            assert body["jobs_cancelled"] == 1
            assert any("PermissionError" in e for e in body["cleanup_errors"])

            # Resume worker AFTER purge committed — it must NOT recreate canonical directory!
            release.set()
            await asyncio.wait_for(worker_task, timeout=20.0)
            assert not (canon_dir / str(target_id)).exists()

            # Durable audit log records pending cleanup
            async with AsyncSessionLocal() as db:
                log_row = (await db.execute(
                    select(UserActivityLog).where(
                        UserActivityLog.organization_id == org_id,
                        UserActivityLog.target_id == str(target_id),
                        UserActivityLog.action_type == "DOCUMENT_PURGE_CLEANUP_PENDING",
                    )
                )).scalar_one_or_none()
                assert log_row is not None

                # Read-only diagnostic detects orphan directory
                diag = await diagnose_document_integrity(db, target_id, uploads_dir=uploads_dir, canonical_dir=canon_dir)
                assert diag["status"] == "orphaned_storage"
                assert diag["orphan_upload_dir"] is True

                # Retry refuses to delete an existing document
                with pytest.raises(ValueError, match="still exists"):
                    await retry_document_storage_cleanup(db, intact_id, uploads_dir=uploads_dir, canonical_dir=canon_dir)

                # Retry succeeds once rmtree works again and leaves unrelated doc intact
                monkeypatch.setattr(shutil, "rmtree", real_rmtree)
                retry_res = await retry_document_storage_cleanup(db, target_id, uploads_dir=uploads_dir, canonical_dir=canon_dir)
                assert retry_res["cleanup_status"] == "complete"
                assert "uploads" in retry_res["removed"]
                assert not (uploads_dir / str(target_id)).exists()
                assert (uploads_dir / str(intact_id)).exists()
                assert (canon_dir / str(intact_id)).exists()

            # DB rollback before commit must leave physical upload & canonical dirs intact
            from app.services.activity_service import ActivityService
            orig_log = ActivityService.log_activity

            async def boom_log(*args, **kwargs):
                raise RuntimeError("simulated audit db failure")

            monkeypatch.setattr(ActivityService, "log_activity", boom_log)
            with pytest.raises(RuntimeError, match="simulated audit db failure"):
                await client.delete(f"/v1/documents/{intact_id}?mode=permanent", headers=hdrs)
            monkeypatch.setattr(ActivityService, "log_activity", orig_log)
            assert (uploads_dir / str(intact_id)).exists()
            assert (canon_dir / str(intact_id)).exists()
    finally:
        if org_id is not None:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(Organization).where(Organization.id == org_id))
                await db.commit()
