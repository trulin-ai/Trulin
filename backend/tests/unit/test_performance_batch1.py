"""Batch 1 corrective regressions covering PB1-01 through PB1-09."""

from __future__ import annotations

import asyncio
import gzip
import json
import re
import time
import tracemalloc
import uuid
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy import inspect as sa_inspect, text

from app.core.perf_middleware import (
    DEFAULT_MAX_BUFFER_BYTES,
    SelectiveGZipMiddleware,
    attach_db_timing_listeners,
    db_metrics_var,
    is_route_compression_eligible,
    parse_accept_encoding,
)
from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal, engine
from app.db.enums import ClaimStatus, OrganizationStatus, RecordStatus, UserRole
from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.claim_trust_score import ClaimTrustScore
from app.db.models.claim_validity import ClaimValidity
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User
from app.db.repositories.claim_repository import ClaimRepository, claim_folder_scope
from app.schemas.claim import ClaimResponse
from app.services.folder_service import FolderService
from .disposable_db import require_disposable_db


@pytest.fixture
async def perf_env():
    await require_disposable_db()
    org_id = uuid.uuid4()
    other_org_id = uuid.uuid4()
    uid = uuid.uuid4()
    other_uid = uuid.uuid4()
    sid = f"perf-sid-{uuid.uuid4().hex[:8]}"
    other_sid = f"perf-osid-{uuid.uuid4().hex[:8]}"
    ws_a = f"ws_a_{uuid.uuid4().hex[:6]}"
    ws_b = f"ws_b_{uuid.uuid4().hex[:6]}"
    emb = [0.12345] * 256

    async with AsyncSessionLocal() as db:
        org = Organization(
            id=org_id,
            name="Perf Test Org",
            slug=f"perf-org-{uuid.uuid4().hex[:6]}",
            status=OrganizationStatus.ACTIVE,
            governance_config={
                "workspaces": [
                    {"id": ws_a, "name": "WS A", "member_ids": [str(uid)]},
                    {"id": ws_b, "name": "WS B", "member_ids": [str(uid)]},
                ]
            },
        )
        other_org = Organization(
            id=other_org_id,
            name="Other Org",
            slug=f"other-org-{uuid.uuid4().hex[:6]}",
            status=OrganizationStatus.ACTIVE,
            governance_config={"workspaces": [{"id": ws_a, "name": "Other WS", "member_ids": [str(other_uid)]}]},
        )
        db.add_all([org, other_org])
        await db.flush()

        user = User(
            id=uid,
            organization_id=org_id,
            name="Alice",
            email=f"a-{uid.hex[:6]}@example.com",
            role=UserRole.ADMIN,
            status=RecordStatus.ACTIVE,
            is_verified=True,
            active_session_id=sid,
        )
        other_user = User(
            id=other_uid,
            organization_id=other_org_id,
            name="Bob",
            email=f"b-{other_uid.hex[:6]}@example.com",
            role=UserRole.ADMIN,
            status=RecordStatus.ACTIVE,
            is_verified=True,
            active_session_id=other_sid,
        )
        db.add_all([user, other_user])
        await db.flush()

        f_root = Folder(id=uuid.uuid4(), organization_id=org_id, workspace_id=ws_a, name="Inbox", depth=0, is_system=True, folder_type="inbox", created_by=uid)
        f_b = Folder(id=uuid.uuid4(), organization_id=org_id, workspace_id=ws_b, name="Restricted B", depth=0, is_system=True, folder_type="inbox", created_by=uid)
        db.add_all([f_root, f_b])
        await db.flush()
        f_child = Folder(id=uuid.uuid4(), organization_id=org_id, workspace_id=ws_a, parent_id=f_root.id, name="Child", depth=1, is_system=False, folder_type="custom", created_by=uid)
        db.add(f_child)
        await db.flush()

        src_a = DataSource(id=uuid.uuid4(), organization_id=org_id, workspace_id=ws_a, owner_id=uid, name="Src A", source_type="github", external_id=f"src://{uuid.uuid4().hex[:6]}")
        src_b = DataSource(id=uuid.uuid4(), organization_id=org_id, workspace_id=ws_b, owner_id=uid, name="Src B", source_type="github", external_id=f"src://{uuid.uuid4().hex[:6]}")
        db.add_all([src_a, src_b])
        await db.flush()

        doc_a = Document(id=uuid.uuid4(), organization_id=org_id, source_id=src_a.id, folder_id=f_root.id, owner_id=uid, title="Doc A", external_id=f"ext://{uuid.uuid4().hex[:6]}", status=RecordStatus.ACTIVE)
        doc_b = Document(id=uuid.uuid4(), organization_id=org_id, source_id=src_b.id, folder_id=f_b.id, owner_id=uid, title="Doc B", external_id=f"ext://{uuid.uuid4().hex[:6]}", status=RecordStatus.ACTIVE)
        db.add_all([doc_a, doc_b])
        await db.flush()

        ver_a = DocumentVersion(id=uuid.uuid4(), document_id=doc_a.id, version_number=1, is_current=True, content_hash="h" * 64)
        ver_b = DocumentVersion(id=uuid.uuid4(), document_id=doc_b.id, version_number=1, is_current=True, content_hash="g" * 64)
        db.add_all([ver_a, ver_b])
        await db.flush()

        claim_pure = Claim(
            id=uuid.uuid4(), organization_id=org_id, document_version_id=ver_a.id,
            claim_text="Pure WS A rule: refunds within 30 days.", claim_type="obligation",
            status=ClaimStatus.ACTIVE, embedding=emb, embedding_model="test", embedding_dim=256,
        )
        claim_mixed = Claim(
            id=uuid.uuid4(), organization_id=org_id, document_version_id=ver_a.id,
            claim_text="Mixed provenance claim touching WS B.", claim_type="obligation",
            status=ClaimStatus.ACTIVE, embedding=emb, embedding_model="test", embedding_dim=256,
        )
        db.add_all([claim_pure, claim_mixed])
        await db.flush()

        db.add_all([
            ClaimEvidence(id=uuid.uuid4(), claim_id=claim_pure.id, document_id=doc_a.id, evidence_type="exact_quote", page_number=1, text_span="30 days"),
            ClaimEvidence(id=uuid.uuid4(), claim_id=claim_mixed.id, document_id=doc_a.id, evidence_type="exact_quote", page_number=1, text_span="A"),
            ClaimEvidence(id=uuid.uuid4(), claim_id=claim_mixed.id, document_id=doc_b.id, evidence_type="exact_quote", page_number=1, text_span="B"),
            ClaimTrustScore(
                id=uuid.uuid4(),
                claim_id=claim_pure.id,
                source_score=0.9,
                freshness_score=0.9,
                evidence_score=0.9,
                consistency_score=0.9,
                authority_score=0.9,
                overall_score=0.9,
            ),
            ClaimValidity(id=uuid.uuid4(), claim_id=claim_pure.id, is_current=True, valid_from=datetime.now(timezone.utc), validity_status="valid"),
        ])
        await db.commit()

    tok_a = create_access_token(subject=str(uid), claims={"email": user.email, "role": "admin", "org_id": str(org_id), "name": "Alice", "session_id": sid})
    tok_other = create_access_token(subject=str(other_uid), claims={"email": other_user.email, "role": "admin", "org_id": str(other_org_id), "name": "Bob", "session_id": other_sid})

    try:
        yield {
            "org_id": org_id,
            "uid": uid,
            "email": user.email,
            "sid": sid,
            "ws_a": ws_a,
            "ws_b": ws_b,
            "src_a_id": src_a.id,
            "ver_a_id": ver_a.id,
            "claim_pure_id": claim_pure.id,
            "claim_mixed_id": claim_mixed.id,
            "doc_a_id": doc_a.id,
            "headers_a": {"Authorization": f"Bearer {tok_a}", "X-Workspace-Id": ws_a, "Accept-Encoding": "gzip"},
            "headers_other": {"Authorization": f"Bearer {tok_other}", "X-Workspace-Id": ws_a, "Accept-Encoding": "gzip"},
        }
    finally:
        async with AsyncSessionLocal() as cleanup:
            for oid in (org_id, other_org_id):
                obj = await cleanup.get(Organization, oid)
                if obj:
                    await cleanup.delete(obj)
            await cleanup.commit()


async def test_deferred_embedding_equivalence_and_mixed_provenance_isolation(perf_env):
    from app.main import app

    org_id = perf_env["org_id"]
    ws_a = perf_env["ws_a"]
    ver_a_id = perf_env["ver_a_id"]
    pure_id = perf_env["claim_pure_id"]
    mixed_id = perf_env["claim_mixed_id"]

    async with AsyncSessionLocal() as db:
        repo = ClaimRepository(db)
        allowed = FolderService(db, ws_a).folder_ids(org_id)
        scope = claim_folder_scope(org_id, allowed)

        deferred_list = await repo.list_by_organization(org_id, scope_filter=scope)
        assert [c.id for c in deferred_list] == [pure_id]
        assert mixed_id not in [c.id for c in deferred_list]
        assert "embedding" in sa_inspect(deferred_list[0]).unloaded
        deferred_dump = ClaimResponse.model_validate(deferred_list[0]).model_dump()

    async with AsyncSessionLocal() as db_full:
        repo_full = ClaimRepository(db_full)
        allowed_full = FolderService(db_full, ws_a).folder_ids(org_id)
        scope_full = claim_folder_scope(org_id, allowed_full)
        full_list = await repo_full.list_by_organization(org_id, scope_filter=scope_full, include_embedding=True)
        assert [c.id for c in full_list] == [pure_id]
        assert "embedding" not in sa_inspect(full_list[0]).unloaded
        assert full_list[0].embedding is not None and len(full_list[0].embedding) == 256
        assert deferred_dump == ClaimResponse.model_validate(full_list[0]).model_dump()

    async with AsyncSessionLocal() as db_other:
        repo_other = ClaimRepository(db_other)
        allowed_other = FolderService(db_other, ws_a).folder_ids(org_id)
        scope_other = claim_folder_scope(org_id, allowed_other)
        ver_claims = await repo_other.list_by_version(ver_a_id)
        assert len(ver_claims) == 2
        assert all("embedding" in sa_inspect(c).unloaded for c in ver_claims)
        detail = await repo_other.get_with_details(pure_id, scope_filter=scope_other)
        assert detail is not None and "embedding" in sa_inspect(detail).unloaded
        assert ClaimResponse.model_validate(detail).id == pure_id
        assert await repo_other.get_with_details(mixed_id, scope_filter=scope_other) is None

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r_ok = await client.get(f"/v1/claims?organization_id={org_id}&limit=50", headers=perf_env["headers_a"])
        assert r_ok.status_code == 200
        assert [row["id"] for row in r_ok.json()] == [str(pure_id)]

        r_cross = await client.get(f"/v1/claims?organization_id={org_id}&limit=50", headers=perf_env["headers_other"])
        assert r_cross.status_code in (403, 404) or r_cross.json() == []

        # PB1-09 regression: ensure get_source_artifacts retains its needed `defer` import.
        r_src_art = await client.get(f"/v1/sources/{perf_env['src_a_id']}/artifacts", headers=perf_env["headers_a"])
        assert r_src_art.status_code == 200


async def test_catalog_private_no_store_and_folder_equivalence_and_server_timing(perf_env):
    from app.main import app

    org_id = perf_env["org_id"]
    timing_re = re.compile(r"^db_hdr;dur=\d+\.\d{2}, resp_start;dur=\d+\.\d{2}$")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        unauth = await client.get("/v1/sources/catalog")
        assert unauth.status_code in (401, 403)

        cat = await client.get("/v1/sources/catalog", headers=perf_env["headers_a"])
        assert cat.status_code == 200
        assert cat.headers.get("cache-control") == "private, no-store"
        assert cat.headers.get("content-encoding") == "gzip"
        assert "accept-encoding" in cat.headers.get("vary", "").lower()
        assert timing_re.match(cat.headers.get("server-timing", ""))
        assert "select" not in cat.headers.get("server-timing", "").lower()
        assert str(org_id) not in cat.headers.get("server-timing", "")

        # PB1-05: Reflected search query disables compression on catalog.
        cat_search = await client.get("/v1/sources/catalog?search=github", headers=perf_env["headers_a"])
        assert cat_search.status_code == 200
        assert "content-encoding" not in cat_search.headers
        assert cat_search.headers.get("cache-control") == "private, no-store"

        # Flat vs tree equivalence.
        flat_r = await client.get(f"/v1/folders?organization_id={org_id}&tree=false", headers=perf_env["headers_a"])
        tree_r = await client.get(f"/v1/folders?organization_id={org_id}&tree=true", headers=perf_env["headers_a"])
        assert flat_r.status_code == 200 and tree_r.status_code == 200
        flat_data = flat_r.json()
        tree_data = tree_r.json()
        assert len(flat_data) == 2
        assert {"created_by", "created_at", "updated_at"}.issubset(flat_data[0].keys())
        assert len(tree_data) == 1 and tree_data[0]["id"] == flat_data[0]["id"]
        assert len(tree_data[0]["children"]) == 1
        assert tree_data[0]["children"][0]["id"] == flat_data[1]["id"]
        assert tree_data[0]["direct_documents_count"] == flat_data[0]["direct_documents_count"]


async def test_pb1_01_catalog_revalidates_session_replacement_and_revocations(perf_env):
    """PB1-01 backend matrix: positive control, token/session replacement, ws & org revocation."""
    from app.main import app

    uid = perf_env["uid"]
    org_id = perf_env["org_id"]
    ws_a = perf_env["ws_a"]
    email = perf_env["email"]

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Authorized positive control
        r_ok = await client.get("/v1/sources/catalog", headers=perf_env["headers_a"])
        assert r_ok.status_code == 200
        assert r_ok.headers.get("cache-control") == "private, no-store"

        # 2. Same-user session replacement supersedes prior token
        new_sid = f"perf-sid-new-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            u = await db.get(User, uid)
            u.active_session_id = new_sid
            await db.commit()
        r_old = await client.get("/v1/sources/catalog", headers=perf_env["headers_a"])
        assert r_old.status_code == 401
        assert "SESSION_SUPERSEDED" in str(r_old.json().get("detail", ""))

        tok_new = create_access_token(
            subject=str(uid),
            claims={"email": email, "role": "admin", "org_id": str(org_id), "name": "Alice", "session_id": new_sid},
        )
        headers_new = {"Authorization": f"Bearer {tok_new}", "X-Workspace-Id": ws_a, "Accept-Encoding": "gzip"}
        r_new = await client.get("/v1/sources/catalog", headers=headers_new)
        assert r_new.status_code == 200

        # 3. Workspace membership revocation -> 404 (workspace_membership hides existence)
        async with AsyncSessionLocal() as db:
            o = await db.get(Organization, org_id)
            cfg = dict(o.governance_config or {})
            cfg["workspaces"] = [{"id": w["id"], "name": w["name"], "member_ids": []} for w in cfg.get("workspaces", [])]
            o.governance_config = cfg
            await db.commit()
        r_ws_rev = await client.get("/v1/sources/catalog", headers=headers_new)
        assert r_ws_rev.status_code == 404
        assert "Workspace not found" in str(r_ws_rev.json().get("detail", ""))

        # 4. Organization membership deactivation -> 401/403
        async with AsyncSessionLocal() as db:
            u = await db.get(User, uid)
            u.status = RecordStatus.INACTIVE
            await db.commit()
        r_org_rev = await client.get("/v1/sources/catalog", headers=headers_new)
        assert r_org_rev.status_code in (401, 403)


@pytest.mark.parametrize(
    "header_values,expected_gzip,expected_both_prohibited",
    [
        ([], False, False),
        ([""], False, False),
        (["gzip"], True, False),
        (["GZIP"], True, False),
        (["  gzip ; q = 0.5  "], True, False),
        (["gzip;q=0.001"], True, False),
        (["gzip;q=1.000"], True, False),
        (["gzip;q=0"], False, False),
        (["gzip;q=0.0"], False, False),
        (["gzip;q=0.00"], False, False),
        (["gzip;q=0.000"], False, False),
        (["identity"], False, False),
        (["*"], True, False),
        (["*;q=0.8"], True, False),
        (["*;q=0"], False, True),
        (["*, gzip;q=0"], False, False),
        (["gzip;q=0, *"], False, False),
        (["gzip;q=0.0, identity;q=0"], False, True),
        (["gzip;q=0.2, gzip;q=0.8"], True, False),
        (["gzip;q=0.8, gzip;q=0"], False, False),
        (["gzip;q=1.5"], False, False),
        (["gzip;q=-0.1"], False, False),
        (["gzip;q=abc"], False, False),
        (["gzip;q="], False, False),
        (["gzip;q=0.1234"], False, False),
        (["gzip;q=0.5;q=0.9"], False, False),
        (["br, deflate", "gzip;q=0.4"], True, False),
        (["br, gzip;q=0.0", "gzip;q=0.9"], False, False),
    ],
)
def test_pb1_02_accept_encoding_negotiation(header_values, expected_gzip, expected_both_prohibited):
    headers = [(b"accept-encoding", v.encode("latin-1")) for v in header_values]
    parsed = parse_accept_encoding(headers)
    assert parsed["gzip_allowed"] is expected_gzip
    assert parsed["both_prohibited"] is expected_both_prohibited


def test_pb1_05_route_allowlist_policy():
    # Allowed read-only non-secret routes
    assert is_route_compression_eligible("GET", "/v1/sources/catalog")
    assert is_route_compression_eligible("GET", "/v1/sources")
    assert is_route_compression_eligible("GET", "/v1/documents")
    assert is_route_compression_eligible("GET", f"/v1/documents/{uuid.uuid4()}/artifacts")
    assert is_route_compression_eligible("GET", "/v1/claims")
    assert is_route_compression_eligible("GET", "/v1/folders")
    assert is_route_compression_eligible("GET", "/v1/conflicts/pending")
    assert is_route_compression_eligible("GET", "/v1/lineage/graph")

    # Reflected search param excluded
    assert not is_route_compression_eligible("GET", "/v1/sources/catalog", b"search=secret")
    # Sensitive, mutating, streaming, or unreviewed routes excluded
    for method, path in [
        ("POST", "/v1/claims"),
        ("HEAD", "/v1/claims"),
        ("GET", "/v1/auth/me"),
        ("GET", "/v1/auth/permissions/matrix"),
        ("POST", "/v1/auth/login"),
        ("GET", "/v1/audit/logs"),
        ("GET", "/v1/audit/summary"),
        ("GET", "/v1/mcp/tokens"),
        ("GET", "/v1/mcp/sse"),
        ("GET", "/v1/webhooks"),
        ("GET", "/v1/merkle/proof/abc"),
        ("GET", "/v1/chat/stream"),
        ("GET", "/v1/chat/sessions/1/messages"),
        ("GET", "/v1/users"),
        ("GET", "/v1/organizations"),
        ("GET", "/v1/sources/123/rotate-credentials"),
        ("GET", f"/v1/documents/{uuid.uuid4()}/file"),
        ("GET", f"/v1/documents/{uuid.uuid4()}/extracted-pdf"),
    ]:
        assert not is_route_compression_eligible(method, path)


async def test_pb1_03_04_06_bounded_buffer_range_vary_and_cancellation():
    max_buf = 64 * 1024  # 64 KiB cap for tight deterministic memory test
    sub = FastAPI()
    sub.add_middleware(SelectiveGZipMiddleware, minimum_size=1024, compresslevel=5, max_buffer_bytes=max_buf)

    large_payload = json.dumps({"items": ["a" * 64] * 3000}).encode("utf-8")  # > 190 KiB
    assert len(large_payload) > max_buf * 2

    @sub.get("/v1/claims")
    async def claims_route(request: Request):
        mode = request.query_params.get("mode", "small")
        if mode == "small":
            return {"ok": True}
        if mode == "large_ok":
            return {"items": ["value-" + ("x" * 20)] * 120}
        if mode == "incompressible":
            return Response(content=b'{"x":"' + b"1" * 1030 + b'"}', media_type="application/json")
        if mode == "vary_existing":
            return JSONResponse(
                content={"items": ["v" * 20] * 120},
                headers={"Vary": "Origin", "Cache-Control": "private, no-store"},
            )
        if mode == "vary_dup":
            return JSONResponse(
                content={"ok": True},
                headers={"Vary": "Origin, Accept-Encoding"},
            )
        if mode == "vary_star":
            return JSONResponse(content={"ok": True}, headers={"Vary": "*"})
        if mode == "chunked_over_cap":
            chunk_size = 16 * 1024
            async def gen():
                for i in range(0, len(large_payload), chunk_size):
                    yield large_payload[i:i + chunk_size]
            return StreamingResponse(gen(), media_type="application/json")
        if mode == "declared_over_cap":
            return Response(content=large_payload, media_type="application/json")
        if mode == "partial_206":
            return Response(
                content=large_payload[:2048],
                status_code=206,
                media_type="application/json",
                headers={"Content-Range": f"bytes 0-2047/{len(large_payload)}"},
            )
        if mode == "precompressed":
            gz = gzip.compress(b'{"a":"' + b"z" * 2000 + b'"}')
            return Response(content=gz, media_type="application/json", headers={"Content-Encoding": "gzip"})
        if mode == "error_large":
            return JSONResponse(status_code=400, content={"detail": "bad-" * 400})
        return JSONResponse(content={"ok": True})

    @sub.get("/v1/audit/logs")
    async def audit_excluded():
        return {"items": ["log-" + ("x" * 20)] * 120}

    @sub.get("/v1/status_204")
    async def s204():
        return Response(status_code=204)

    @sub.get("/v1/status_304")
    async def s304():
        return Response(status_code=304)

    @sub.head("/v1/claims")
    async def claims_head():
        return Response(status_code=200, media_type="application/json", headers={"Content-Length": "4096"})

    @sub.get("/v1/chat/stream")
    async def chat_sse():
        async def gen():
            yield b"data: " + (b"hello " * 300) + b"\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")

    @sub.get("/v1/mcp/sse")
    async def mcp_sse():
        async def gen():
            yield b"data: " + (b"event " * 300) + b"\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")

    @sub.get("/v1/documents/1/file")
    async def dl_file():
        return Response(content=b"PDF-" * 600, media_type="application/pdf")

    @sub.get("/v1/documents/1/export")
    async def dl_export():
        return Response(content=b'{"e":"' + b"x" * 2000 + b'"}', media_type="application/json")

    @sub.get("/v1/documents/1/download")
    async def dl_download():
        return Response(content=b'{"d":"' + b"y" * 2000 + b'"}', media_type="application/json")

    @sub.get("/v1/documents/1/extracted-pdf")
    async def dl_epdf():
        return Response(content=b'{"p":"' + b"z" * 2000 + b'"}', media_type="application/json")

    hdr = {"Accept-Encoding": "gzip"}
    async with AsyncClient(transport=ASGITransport(app=sub), base_url="http://test") as client:
        # Compressed eligible response + Vary
        r_ok = await client.get("/v1/claims?mode=large_ok", headers=hdr)
        assert r_ok.status_code == 200
        assert r_ok.headers.get("content-encoding") == "gzip"
        assert "accept-encoding" in r_ok.headers.get("vary", "").lower()
        assert len(r_ok.json()["items"]) == 120

        # Small eligible response still has Vary: Accept-Encoding (PB1-06)
        r_small = await client.get("/v1/claims?mode=small", headers=hdr)
        assert "content-encoding" not in r_small.headers
        assert r_small.headers.get("vary") == "Accept-Encoding"

        # gzip;q=0.0 never emits gzip, still emits Vary: Accept-Encoding
        r_q0 = await client.get("/v1/claims?mode=large_ok", headers={"Accept-Encoding": "gzip;q=0.0"})
        assert "content-encoding" not in r_q0.headers
        assert r_q0.headers.get("vary") == "Accept-Encoding"

        # PB1-R06: Both gzip and identity prohibited -> explicit compatibility override
        # (returns unencoded 200 with Vary: Accept-Encoding; NEVER emits gzip).
        for hdr_val in ("gzip;q=0, identity;q=0", "*;q=0"):
            r_both = await client.get("/v1/claims?mode=large_ok", headers={"Accept-Encoding": hdr_val})
            assert r_both.status_code == 200
            assert "content-encoding" not in r_both.headers
            assert r_both.headers.get("vary") == "Accept-Encoding"
            assert len(r_both.json()["items"]) == 120

        # PB1-04: Explicit HEAD, 204, 304, SSE, MCP, download/export/extracted-pdf pass-through.
        r_head = await client.head("/v1/claims", headers=hdr)
        assert r_head.status_code == 200 and "content-encoding" not in r_head.headers
        r_204 = await client.get("/v1/status_204", headers=hdr)
        assert r_204.status_code == 204 and "content-encoding" not in r_204.headers
        r_304 = await client.get("/v1/status_304", headers=hdr)
        assert r_304.status_code == 304 and "content-encoding" not in r_304.headers
        for excl_path, expected_bytes in [
            ("/v1/chat/stream", b"data: " + (b"hello " * 300) + b"\n\n"),
            ("/v1/mcp/sse", b"data: " + (b"event " * 300) + b"\n\n"),
            ("/v1/documents/1/file", b"PDF-" * 600),
            ("/v1/documents/1/export", b'{"e":"' + b"x" * 2000 + b'"}'),
            ("/v1/documents/1/download", b'{"d":"' + b"y" * 2000 + b'"}'),
            ("/v1/documents/1/extracted-pdf", b'{"p":"' + b"z" * 2000 + b'"}'),
        ]:
            rx = await client.get(excl_path, headers=hdr)
            assert "content-encoding" not in rx.headers, excl_path
            assert rx.content == expected_bytes, excl_path

        # Existing Vary + Cache-Control preserved without duplication
        r_ve = await client.get("/v1/claims?mode=vary_existing", headers=hdr)
        assert r_ve.headers.get("vary") == "Origin, Accept-Encoding"
        assert r_ve.headers.get("cache-control") == "private, no-store"

        r_vd = await client.get("/v1/claims?mode=vary_dup", headers=hdr)
        assert r_vd.headers.get("vary") == "Origin, Accept-Encoding"

        r_vs = await client.get("/v1/claims?mode=vary_star", headers=hdr)
        assert r_vs.headers.get("vary") == "*"

        # PB1-04: Range request & 206 partial content never compressed
        r_range = await client.get("/v1/claims?mode=large_ok", headers={**hdr, "Range": "bytes=0-100"})
        assert "content-encoding" not in r_range.headers

        r_206 = await client.get("/v1/claims?mode=partial_206", headers=hdr)
        assert r_206.status_code == 206
        assert "content-encoding" not in r_206.headers
        assert r_206.headers.get("content-range", "").startswith("bytes 0-2047/")
        assert r_206.content == large_payload[:2048]

        # Pre-compressed never double-compressed
        r_pre = await client.get("/v1/claims?mode=precompressed", headers=hdr)
        assert r_pre.headers.get("content-encoding") == "gzip"
        assert r_pre.json()["a"] == "z" * 2000

        # Error JSON never compressed
        r_err = await client.get("/v1/claims?mode=error_large", headers=hdr)
        assert r_err.status_code == 400
        assert "content-encoding" not in r_err.headers

        # Excluded audit route never compressed
        r_aud = await client.get("/v1/audit/logs", headers=hdr)
        assert r_aud.status_code == 200
        assert "content-encoding" not in r_aud.headers

        # Declared over-cap bypasses buffering completely with exact bytes
        r_decl = await client.get("/v1/claims?mode=declared_over_cap", headers=hdr)
        assert r_decl.status_code == 200
        assert "content-encoding" not in r_decl.headers
        assert r_decl.headers.get("vary") == "Accept-Encoding"
        assert r_decl.content == large_payload

        # Chunked over-cap spills cleanly with exact bytes and bounded buffer
        r_chk = await client.get("/v1/claims?mode=chunked_over_cap", headers=hdr)
        assert r_chk.status_code == 200
        assert "content-encoding" not in r_chk.headers
        assert r_chk.headers.get("vary") == "Accept-Encoding"
        assert r_chk.content == large_payload

    # Direct ASGI memory-boundary & cancellation proof for PB1-03
    huge_chunk = b"X" * (32 * 1024)
    total_chunks = 64  # 2 MiB total vs 64 KiB cap
    async def huge_app(scope, receive, send):
        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"application/json")],
        })
        for i in range(total_chunks):
            await send({"type": "http.response.body", "body": huge_chunk, "more_body": i < total_chunks - 1})

    mw = SelectiveGZipMiddleware(huge_app, minimum_size=1024, max_buffer_bytes=max_buf)
    received_bytes = 0
    start_count = 0
    async def capture_send(msg):
        nonlocal received_bytes, start_count
        if msg["type"] == "http.response.start":
            start_count += 1
        elif msg["type"] == "http.response.body":
            received_bytes += len(msg.get("body", b""))

    tracemalloc.start()
    try:
        await mw(
            {"type": "http", "method": "GET", "path": "/v1/claims", "query_string": b"", "headers": [(b"accept-encoding", b"gzip")]},
            lambda: None,
            capture_send,
        )
        _, peak_mem = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert start_count == 1
    assert received_bytes == len(huge_chunk) * total_chunks
    # Peak memory must remain well below the 2 MiB streamed body size.
    assert peak_mem < 512 * 1024

    # Cancellation during buffering clears state without raising duplicate start
    async def cancelled_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": b"partial", "more_body": True})
        raise asyncio.CancelledError()

    mw_cancel = SelectiveGZipMiddleware(cancelled_app, minimum_size=1024, max_buffer_bytes=max_buf)
    cancel_starts = 0
    async def cancel_send(msg):
        nonlocal cancel_starts
        if msg["type"] == "http.response.start":
            cancel_starts += 1

    with pytest.raises(asyncio.CancelledError):
        await mw_cancel(
            {"type": "http", "method": "GET", "path": "/v1/claims", "query_string": b"", "headers": [(b"accept-encoding", b"gzip")]},
            lambda: None,
            cancel_send,
        )
    assert cancel_starts == 0


async def test_pb1_07_timing_isolation_errors_background_and_streaming():
    await require_disposable_db()
    # Idempotent listener registration
    attach_db_timing_listeners(engine.sync_engine)
    attach_db_timing_listeners(engine.sync_engine)

    # Concurrent isolation + failed SQL separation + background task mutation guard
    async def run_req(delay_s: float, fail_sql: bool):
        stats = {"active": True, "db_ms": 0.0, "db_err_ms": 0.0, "queries": 0, "db_errors": 0}
        tok = db_metrics_var.set(stats)
        try:
            async with AsyncSessionLocal() as db:
                await db.execute(text("SELECT pg_sleep(:d)"), {"d": delay_s})
                if fail_sql:
                    with pytest.raises(Exception):
                        await db.execute(text("SELECT * FROM nonexistent_table_pb107_check"))
        finally:
            stats["active"] = False
            db_metrics_var.reset(tok)
        return stats

    s1, s2 = await asyncio.gather(run_req(0.01, False), run_req(0.02, True))
    assert s1["queries"] == 1 and s1["db_errors"] == 0 and s1["db_ms"] > 0
    assert s2["queries"] == 1 and s2["db_errors"] == 1 and s2["db_err_ms"] > 0
    assert db_metrics_var.get() is None

    # Copied ContextVar referencing inactive dict must NOT mutate completed stats
    snapshot_queries = s1["queries"]
    tok_bg = db_metrics_var.set(s1)
    try:
        async with AsyncSessionLocal() as db:
            await db.execute(text("SELECT 1"))
    finally:
        db_metrics_var.reset(tok_bg)
    assert s1["queries"] == snapshot_queries

    # Verify resp_start on streaming response reflects response-start, NOT full stream sleep
    from app.main import request_id_and_access_log_middleware
    stream_app = FastAPI()
    stream_app.middleware("http")(request_id_and_access_log_middleware)

    @stream_app.get("/v1/slow-stream")
    async def slow_stream():
        async def gen():
            yield b"first"
            await asyncio.sleep(0.25)
            yield b"second"
        return StreamingResponse(gen(), media_type="text/plain")

    async with AsyncClient(transport=ASGITransport(app=stream_app), base_url="http://test") as client:
        t0 = time.perf_counter()
        r = await client.get("/v1/slow-stream")
        full_ms = (time.perf_counter() - t0) * 1000.0
        assert r.status_code == 200 and r.content == b"firstsecond"
        st = r.headers.get("server-timing", "")
        m = re.match(r"^db_hdr;dur=(\d+\.\d{2}), resp_start;dur=(\d+\.\d{2})$", st)
        assert m, f"Unexpected Server-Timing header: {st}"
        resp_start_ms = float(m.group(2))
        assert resp_start_ms < 200.0
        assert full_ms >= 240.0
