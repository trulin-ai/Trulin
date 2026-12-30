"""PQ2 regressions: secure DOCX preview, version content integrity, canonical versioning, and storage purge."""

from __future__ import annotations

import hashlib
import io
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
    ClaimStatus,
    IngestionJobStatus,
    OrganizationStatus,
    RecordStatus,
    SourceFamily,
    SourceIntent,
    UserRole,
)
from app.db.models.claim import Claim
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.ingestion_job import IngestionJob
from app.db.models.organization import Organization
from app.db.models.user import User
from app.ingestion.document_engine import storage as canonical_storage
from app.main import app
from app.services.upload_storage import LocalUploads
from app.workers import ingestion_worker as worker_mod


def _make_docx(text: str, *, include_macro: bool = False) -> bytes:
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
        esc = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{esc}</w:t></w:r></w:p></w:body>"
            "</w:document>",
        )
        if include_macro:
            zf.writestr("word/vbaProject.bin", b"FAKE_VBA_MACRO")
    return buf.getvalue()


def _make_plain_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("hello.txt", "not a docx")
    return buf.getvalue()


def test_pq2_docx_validation_and_header_filename_sanitization():
    assert documents_api._is_valid_docx_bytes(_make_docx("Valid policy body")) is True
    assert documents_api._is_valid_docx_bytes(_make_docx("Macro body", include_macro=True)) is False
    assert documents_api._is_valid_docx_bytes(_make_plain_zip()) is False
    assert documents_api._is_valid_docx_bytes(b"<html><script>alert(1)</script></html>") is False
    assert documents_api._is_valid_docx_bytes(b"%PDF-1.4\n%fake") is False
    assert documents_api._is_valid_docx_bytes(b"PK\x03\x04corrupted") is False
    assert documents_api._is_valid_docx_bytes(b"") is False

    safe = documents_api._safe_header_filename('../../evil"\r\nX-Injected: 1', ".docx")
    assert "\r" not in safe and "\n" not in safe and '"' not in safe
    assert "/" not in safe and "\\" not in safe
    assert safe.endswith(".docx")
    assert documents_api._safe_header_filename("   ", ".pdf") == "document.pdf"


@pytest.mark.asyncio
async def test_pq2_file_serving_security_and_storage_purge(tmp_path: Path, monkeypatch):
    uploads_dir = tmp_path / "uploads"
    canon_dir = tmp_path / "canonical"
    uploads_dir.mkdir()
    canon_dir.mkdir()
    monkeypatch.setattr(documents_api, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(canonical_storage, "CANONICAL_ARTIFACTS_DIR", canon_dir)

    org_id = uuid.uuid4()
    other_org_id = uuid.uuid4()
    user_id = uuid.uuid4()
    ws1, ws2 = "ws-pq2-a", "ws-pq2-b"
    f1_id = uuid.uuid4()
    src_id = uuid.uuid4()
    docx_id, docm_id, html_id, pdf_id, corrupt_id = [uuid.uuid4() for _ in range(5)]

    docx_bytes = _make_docx("PQ2 Safe DOCX Policy: Travel limit is $500 USD.")
    docm_bytes = _make_docx("Macro doc", include_macro=True)
    html_bytes = b"<html><body><script>alert(1)</script></body></html>"
    pdf_bytes = b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n"
    corrupt_bytes = _make_docx("Original bytes before tampering")

    async with AsyncSessionLocal() as db:
        try:
            db.add_all([
                Organization(
                    id=org_id,
                    name="PQ2 Org A",
                    slug=f"pq2-a-{org_id.hex[:8]}",
                    status=OrganizationStatus.ACTIVE,
                    setup_completed=True,
                    governance_config={"setup_completed": True, "workspaces": [{"id": ws1, "name": "WS1"}, {"id": ws2, "name": "WS2"}]},
                ),
                Organization(
                    id=other_org_id,
                    name="PQ2 Org B",
                    slug=f"pq2-b-{other_org_id.hex[:8]}",
                    status=OrganizationStatus.ACTIVE,
                    setup_completed=True,
                    governance_config={"setup_completed": True, "workspaces": [{"id": "ws-other", "name": "Other"}]},
                ),
            ])
            await db.flush()
            user = User(
                id=user_id,
                organization_id=org_id,
                email=f"pq2-{user_id.hex[:8]}@example.com",
                name="PQ2 Admin",
                hashed_password=get_password_hash("Pq2Pass!2026"),
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
                is_verified=True,
                active_session_id=f"s-{user_id.hex[:8]}",
            )
            db.add(user)
            await db.flush()
            db.add(Folder(id=f1_id, organization_id=org_id, workspace_id=ws1, name="PQ2 F1", depth=0))
            db.add(
                DataSource(
                    id=src_id,
                    organization_id=org_id,
                    workspace_id=ws1,
                    name="PQ2 Uploads",
                    source_type="file",
                    source_family=SourceFamily.DOCUMENT,
                    source_intent=SourceIntent.GOVERNANCE_POLICY,
                    external_id=f"pq2-src-{src_id.hex[:6]}",
                    authority_level=80,
                    status=RecordStatus.ACTIVE,
                )
            )
            await db.flush()

            store = LocalUploads(uploads_dir)
            items = [
                (docx_id, 'Travel "Policy"\r\nX-Test', "docx", docx_bytes),
                (docm_id, "Macro Policy", "docm", docm_bytes),
                (html_id, "Evil Html", "html", html_bytes),
                (pdf_id, "Sample PDF", "pdf", pdf_bytes),
                (corrupt_id, "Tampered DOCX", "docx", corrupt_bytes),
            ]
            for did, title, dtype, payload in items:
                digest = store.put(did, payload)
                db.add(
                    Document(
                        id=did,
                        organization_id=org_id,
                        source_id=src_id,
                        folder_id=f1_id,
                        external_id=f"pq2://{did.hex[:8]}",
                        title=title,
                        document_type=dtype,
                        content_uri=f"Body for {title}",
                        content_hash=digest,
                        status=RecordStatus.ACTIVE,
                    )
                )
                await db.flush()
                db.add(
                    DocumentVersion(
                        id=uuid.uuid4(),
                        document_id=did,
                        version_number=1,
                        content_uri=f"Body for {title}",
                        content_hash=digest,
                        is_current=True,
                    )
                )
            # Tamper with on-disk bytes for corrupt_id
            tamper_path = uploads_dir / str(corrupt_id) / "sha256" / hashlib.sha256(corrupt_bytes).hexdigest()
            tamper_path.write_bytes(b"TAMPERED_BYTES")
            # Seed a canonical artifact dir for docx_id to verify permanent delete cleanup
            (canon_dir / str(docx_id)).mkdir(parents=True, exist_ok=True)
            (canon_dir / str(docx_id) / "v1_canonical.json").write_text("{}", encoding="utf-8")
            await db.commit()

            tok = create_access_token(
                subject=str(user_id),
                claims={"email": user.email, "role": "admin", "org_id": str(org_id), "name": user.name, "session_id": user.active_session_id},
            )
            ws1_hdr = {"Authorization": f"Bearer {tok}", "X-Organization-Id": str(org_id), "X-Workspace-Id": ws1}
            ws2_hdr = {"Authorization": f"Bearer {tok}", "X-Organization-Id": str(org_id), "X-Workspace-Id": ws2}
            org_b_hdr = {"Authorization": f"Bearer {tok}", "X-Organization-Id": str(other_org_id), "X-Workspace-Id": "ws-other"}

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                # Valid DOCX inline preview with sanitized filename
                r_docx = await client.get(f"/v1/documents/{docx_id}/file", headers=ws1_hdr)
                assert r_docx.status_code == 200
                assert r_docx.headers["content-type"] == documents_api._DOCX_MEDIA_TYPE
                disp = r_docx.headers["content-disposition"]
                assert disp.startswith("inline; filename=") and disp.endswith('.docx"')
                assert "X-Test" in disp and "\r" not in disp and "\n" not in disp
                assert r_docx.headers["x-content-type-options"] == "nosniff"
                assert r_docx.content == docx_bytes

                # Download mode forces attachment
                r_dl = await client.get(f"/v1/documents/{docx_id}/file?download=1", headers=ws1_hdr)
                assert r_dl.status_code == 200
                assert r_dl.headers["content-disposition"].startswith("attachment; filename=")

                # PDF stays inline application/pdf
                r_pdf = await client.get(f"/v1/documents/{pdf_id}/file", headers=ws1_hdr)
                assert r_pdf.status_code == 200
                assert r_pdf.headers["content-type"] == "application/pdf"
                assert r_pdf.headers["content-disposition"].startswith("inline; filename=")
                assert r_pdf.headers["x-content-type-options"] == "nosniff"

                # Macro DOCM & active HTML stay forced attachment octet-stream
                for bad_id in (docm_id, html_id):
                    rb = await client.get(f"/v1/documents/{bad_id}/file", headers=ws1_hdr)
                    assert rb.status_code == 200
                    assert rb.headers["content-type"] == "application/octet-stream"
                    assert rb.headers["content-disposition"] == "attachment"
                    assert rb.headers["x-content-type-options"] == "nosniff"

                # Tampered bytes fail closed with 409
                r_bad = await client.get(f"/v1/documents/{corrupt_id}/file", headers=ws1_hdr)
                assert r_bad.status_code == 409

                # Workspace & org isolation
                assert (await client.get(f"/v1/documents/{docx_id}/file", headers=ws2_hdr)).status_code == 404
                assert (await client.get(f"/v1/documents/{docx_id}/file", headers=org_b_hdr)).status_code == 403

                # Permanent delete removes content-addressed upload dir AND canonical artifact dir
                assert (uploads_dir / str(docx_id)).is_dir()
                assert (canon_dir / str(docx_id)).is_dir()
                r_del = await client.delete(f"/v1/documents/{docx_id}?mode=permanent", headers=ws1_hdr)
                assert r_del.status_code == 200
                assert not (uploads_dir / str(docx_id)).exists()
                assert not (canon_dir / str(docx_id)).exists()
                assert (await client.get(f"/v1/documents/{docx_id}", headers=ws1_hdr)).status_code == 404
        finally:
            await db.rollback()
            await db.execute(delete(Organization).where(Organization.id.in_([org_id, other_org_id])))
            await db.commit()


@pytest.mark.asyncio
async def test_pq2_worker_persists_version_content_and_distinct_canonical_versions(tmp_path: Path, monkeypatch):
    uploads_dir = tmp_path / "uploads"
    canon_dir = tmp_path / "canonical"
    uploads_dir.mkdir()
    canon_dir.mkdir()
    monkeypatch.setattr(worker_mod, "STORAGE_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(canonical_storage, "default_canonical_store", canonical_storage.CanonicalDocumentStore(base_dir=canon_dir))

    org_id = uuid.uuid4()
    user_id = uuid.uuid4()
    ws_id = "ws-pq2-ver"
    f_id = uuid.uuid4()
    src_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    v1_id = uuid.uuid4()
    v2_id = uuid.uuid4()
    docx_v1 = _make_docx("PQ2 Policy Version One: Reimbursement up to $500 requires manager approval.")
    docx_v2 = _make_docx("PQ2 Policy Version Two: Reimbursement up to $750 requires director approval.")
    store = LocalUploads(uploads_dir)
    h1 = store.put(doc_id, docx_v1)
    h2 = store.put(doc_id, docx_v2)

    async with AsyncSessionLocal() as db:
        try:
            db.add(
                Organization(
                    id=org_id,
                    name="PQ2 Ver Org",
                    slug=f"pq2-v-{org_id.hex[:8]}",
                    status=OrganizationStatus.ACTIVE,
                    setup_completed=True,
                    governance_config={"setup_completed": True, "workspaces": [{"id": ws_id, "name": "Ver WS"}]},
                )
            )
            await db.flush()
            db.add(
                User(
                    id=user_id,
                    organization_id=org_id,
                    email=f"pq2v-{user_id.hex[:8]}@example.com",
                    name="PQ2 Ver Admin",
                    hashed_password=get_password_hash("Pq2Pass!2026"),
                    role=UserRole.ADMIN,
                    status=RecordStatus.ACTIVE,
                    is_verified=True,
                )
            )
            db.add(Folder(id=f_id, organization_id=org_id, workspace_id=ws_id, name="Ver F", depth=0))
            db.add(
                DataSource(
                    id=src_id,
                    organization_id=org_id,
                    workspace_id=ws_id,
                    name="Ver Src",
                    source_type="file",
                    source_family=SourceFamily.DOCUMENT,
                    source_intent=SourceIntent.GOVERNANCE_POLICY,
                    external_id=f"pq2v-src-{src_id.hex[:6]}",
                    authority_level=80,
                    status=RecordStatus.ACTIVE,
                )
            )
            await db.flush()
            doc = Document(
                id=doc_id,
                organization_id=org_id,
                source_id=src_id,
                folder_id=f_id,
                external_id=f"pq2v://{doc_id.hex[:8]}",
                title="PQ2 Versioned Policy",
                document_type="policy",
                content_uri="[Queued for background ingestion: pq2_policy.docx]",
                content_hash=h1,
                status=RecordStatus.PROCESSING,
            )
            db.add(doc)
            await db.flush()
            v1 = DocumentVersion(
                id=v1_id,
                document_id=doc_id,
                version_number=1,
                content_uri="[Queued for background ingestion: pq2_policy.docx]",
                content_hash=h1,
                is_current=True,
            )
            job1_id = uuid.uuid4()
            db.add(v1)
            await db.flush()
            db.add(
                IngestionJob(
                    id=job1_id,
                    document_id=doc_id,
                    document_version_id=v1_id,
                    organization_id=org_id,
                    workspace_id=f_id,
                    created_by_user_id=user_id,
                    content_hash=h1,
                    filename="pq2_policy.docx",
                    document_type="policy",
                    provider="mock",
                    use_mock=True,
                    status=IngestionJobStatus.QUEUED.value,
                    stage=IngestionJobStatus.QUEUED.value,
                )
            )
            await db.commit()

            worker = worker_mod.IngestionWorker(session_factory=AsyncSessionLocal, max_concurrent_jobs=1)
            await worker.process_job(job1_id)

            db.expire_all()
            v1_after = await db.get(DocumentVersion, v1_id)
            assert v1_after is not None
            assert not v1_after.content_uri.startswith("[Queued for background ingestion:")
            assert "$500" in v1_after.content_uri
            assert (canon_dir / str(doc_id) / "v1_canonical.json").is_file()
            v1_canon_text = (canon_dir / str(doc_id) / "v1_canonical.json").read_text(encoding="utf-8")
            assert "$500" in v1_canon_text

            # Now simulate v2 replacement upload & run worker on job2
            v1_after.is_current = False
            doc_rec = await db.get(Document, doc_id)
            doc_rec.content_uri = "[Queued for background ingestion: pq2_policy.docx]"
            doc_rec.content_hash = h2
            doc_rec.status = RecordStatus.PROCESSING
            db.add(
                DocumentVersion(
                    id=v2_id,
                    document_id=doc_id,
                    version_number=2,
                    content_uri="[Queued for background ingestion: pq2_policy.docx]",
                    content_hash=h2,
                    is_current=True,
                )
            )
            job2_id = uuid.uuid4()
            await db.flush()
            db.add(
                IngestionJob(
                    id=job2_id,
                    document_id=doc_id,
                    document_version_id=v2_id,
                    organization_id=org_id,
                    workspace_id=f_id,
                    created_by_user_id=user_id,
                    content_hash=h2,
                    filename="pq2_policy.docx",
                    document_type="policy",
                    provider="mock",
                    use_mock=True,
                    status=IngestionJobStatus.QUEUED.value,
                    stage=IngestionJobStatus.QUEUED.value,
                )
            )
            await db.commit()

            await worker.process_job(job2_id)
            db.expire_all()
            v1_final = await db.get(DocumentVersion, v1_id)
            v2_final = await db.get(DocumentVersion, v2_id)
            assert "$500" in v1_final.content_uri and not v1_final.is_current
            assert "$750" in v2_final.content_uri and v2_final.is_current
            # Both canonical versions preserved distinctly without overwriting v1!
            assert (canon_dir / str(doc_id) / "v1_canonical.json").is_file()
            assert (canon_dir / str(doc_id) / "v2_canonical.json").is_file()
            assert "$500" in (canon_dir / str(doc_id) / "v1_canonical.json").read_text(encoding="utf-8")
            assert "$750" in (canon_dir / str(doc_id) / "v2_canonical.json").read_text(encoding="utf-8")
        finally:
            await db.rollback()
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()
