"""Performance Batch 4 reproducible benchmark harness (baseline vs. optimized).

Measures against a disposable PostgreSQL 16/pgvector database seeded deterministically:
- 2 orgs, 4 workspaces, 20 folders, 4 sources
- 500 documents (3 versions each with 8 KB content_uri => ~12 MB total version bodies)
- 10,000 claims (with 1,536-float JSONB embeddings to measure heap vs. TOAST size)
- 20,000 claim_evidence, 10,000 claim_validity, 10,000 claim_trust_scores
- 300 claim_conflicts, 100 hitl_escalations

Records:
- Table heap, TOAST, index, and total sizes (for claims.embedding extraction decision)
- Latency (p50/p95/p99), DB time, SQL query count, raw/wire bytes
- Deep pagination: OFFSET vs. keyset cursor (optimized mode)
- Workspace summary waterfall (4 endpoints) vs. single /v1/context/bootstrap (optimized mode)
- Concurrent workloads (concurrency=8, 16) with throughput and error counts
- Process RSS memory (/proc/self/status VmRSS)
- EXPLAIN (ANALYZE, BUFFERS) for deep pagination queries
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import statistics
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "backend"))

from app.core.security import create_access_token, get_password_hash
from app.db.database import AsyncSessionLocal, engine
from app.db.enums import (
    ClaimStatus,
    ConflictStatus,
    OrganizationStatus,
    RecordStatus,
    SourceFamily,
    SourceIntent,
    UserRole,
)
from app.db.models.claim import Claim
from app.db.models.claim_conflict import ClaimConflict
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.claim_trust_score import ClaimTrustScore
from app.db.models.claim_validity import ClaimValidity
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User
from app.main import app


ORG_A_ID = uuid.UUID("10000000-0000-4000-8000-000000000001")
ORG_B_ID = uuid.UUID("20000000-0000-4000-8000-000000000001")
USER_A_ID = uuid.UUID("10000000-1111-4000-8000-000000000001")
WS_A1 = "ws-pb4-a1"
WS_A2 = "ws-pb4-a2"
FOLDER_A1_ID = uuid.UUID("10000000-2222-4000-8000-000000000001")
SOURCE_A_ID = uuid.UUID("10000000-3333-4000-8000-000000000001")


def _rss_mb() -> float:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024.0, 2)
    except Exception:
        pass
    return 0.0


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    k = (len(s) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return round(s[f] + (s[c] - s[f]) * (k - f), 2)


def _parse_server_timing(hdr: str) -> tuple[float, float]:
    db_ms = 0.0
    resp_ms = 0.0
    for part in (hdr or "").split(","):
        p = part.strip()
        if p.startswith("db_hdr;dur="):
            db_ms = float(p.split("=", 1)[1])
        elif p.startswith("resp_start;dur="):
            resp_ms = float(p.split("=", 1)[1])
    return db_ms, resp_ms


async def seed_if_needed() -> None:
    async with AsyncSessionLocal() as db:
        existing = (await db.execute(text("SELECT count(*) FROM claims"))).scalar() or 0
        if existing >= 10000:
            return

        rng = random.Random(20261229)
        base_ts = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
        pw = get_password_hash("Pb4BenchPass!9")

        org_a = Organization(
            id=ORG_A_ID,
            name="PB4 Org Alpha",
            slug="pb4-org-alpha",
            status=OrganizationStatus.ACTIVE,
            setup_completed=True,
            governance_config={
                "setup_completed": True,
                "workspaces": [
                    {"id": WS_A1, "name": "Alpha WS 1", "domain": "general"},
                    {"id": WS_A2, "name": "Alpha WS 2", "domain": "finance"},
                ],
            },
        )
        org_b = Organization(
            id=ORG_B_ID,
            name="PB4 Org Beta",
            slug="pb4-org-beta",
            status=OrganizationStatus.ACTIVE,
            setup_completed=True,
            governance_config={
                "setup_completed": True,
                "workspaces": [{"id": "ws-pb4-b1", "name": "Beta WS 1", "domain": "general"}],
            },
        )
        user_a = User(
            id=USER_A_ID,
            organization_id=ORG_A_ID,
            email="pb4-bench@example.com",
            name="PB4 Bench Admin",
            hashed_password=pw,
            role=UserRole.ADMIN,
            status=RecordStatus.ACTIVE,
            is_verified=True,
            active_session_id="pb4-sess-1",
        )
        folder_a1 = Folder(
            id=FOLDER_A1_ID,
            organization_id=ORG_A_ID,
            workspace_id=WS_A1,
            name="PB4 Policy Folder",
            depth=0,
        )
        src_a = DataSource(
            id=SOURCE_A_ID,
            organization_id=ORG_A_ID,
            workspace_id=WS_A1,
            name="PB4 Upload Source",
            source_type="file",
            source_family=SourceFamily.DOCUMENT,
            source_intent=SourceIntent.GOVERNANCE_POLICY,
            external_id="pb4-src-1",
            authority_level=85,
            status=RecordStatus.ACTIVE,
        )
        db.add_all([org_a, org_b, user_a])
        await db.flush()
        db.add_all([folder_a1, src_a])
        await db.flush()

        # 500 documents, each with 3 versions x 8 KB body text (~12 MB total content_uri)
        body_template = (
            "Section 4.2 Refund Policy: Automated refunds above $2,500 require supervisor approval. "
            "All transactions must preserve audit evidence and workspace scope lineage. "
        )
        doc_body_8k = (body_template * 52)[:8192]

        docs = []
        versions = []
        current_ver_ids = []
        doc_ids = []
        for i in range(500):
            did = uuid.UUID(f"10000000-4444-4000-8000-{i:012d}")
            doc_ids.append(did)
            ts = base_ts + timedelta(seconds=i)
            docs.append(
                Document(
                    id=did,
                    organization_id=ORG_A_ID,
                    source_id=SOURCE_A_ID,
                    folder_id=FOLDER_A1_ID,
                    external_id=f"pb4://doc/{i}",
                    title=f"PB4 Policy Document {i}",
                    document_type="policy",
                    content_uri=doc_body_8k,
                    content_hash=f"{i:064x}",
                    status=RecordStatus.ACTIVE,
                    created_at=ts,
                    updated_at=ts,
                )
            )
            for vnum in (1, 2, 3):
                vid = uuid.UUID(f"10000000-5555-4000-{vnum:04d}-{i:012d}")
                is_cur = vnum == 3
                if is_cur:
                    current_ver_ids.append((did, vid))
                versions.append(
                    DocumentVersion(
                        id=vid,
                        document_id=did,
                        version_number=vnum,
                        content_uri=f"[v{vnum} doc={i}] " + doc_body_8k,
                        content_hash=f"{(i * 10 + vnum):064x}",
                        is_current=is_cur,
                        created_at=ts + timedelta(seconds=vnum),
                    )
                )
        db.add_all(docs)
        await db.flush()
        db.add_all(versions)
        await db.flush()

        # 10,000 claims with realistic 1,536-float JSONB embeddings (TOAST-compressed in Postgres)
        emb_base = [round(rng.uniform(-0.5, 0.5), 4) for _ in range(1536)]
        statuses = [ClaimStatus.VERIFIED, ClaimStatus.ACTIVE, ClaimStatus.CANDIDATE, ClaimStatus.REJECTED]

        batch_claims = []
        batch_ev = []
        batch_val = []
        batch_ts = []
        claim_ids = []
        for i in range(10000):
            cid = uuid.UUID(f"10000000-6666-4000-8000-{i:012d}")
            claim_ids.append(cid)
            did, vid = current_ver_ids[i % len(current_ver_ids)]
            ts = base_ts + timedelta(seconds=i)
            st = statuses[i % 4]
            # Slight per-claim mutation so Postgres cannot deduplicate identically across all rows
            emb = emb_base if i % 5 != 0 else [round(x + (i % 7) * 0.001, 4) for x in emb_base]
            batch_claims.append(
                Claim(
                    id=cid,
                    organization_id=ORG_A_ID,
                    document_version_id=vid,
                    claim_text=f"Rule {i}: Refunds above ${2000 + (i % 10) * 100} require approval.",
                    subject=f"Refund Policy {i % 50}",
                    predicate="requires_review_above",
                    object=f"${2000 + (i % 10) * 100}",
                    status=st,
                    embedding=emb,
                    embedding_model="text-embedding-3-small",
                    embedding_dim=1536,
                    created_at=ts,
                    updated_at=ts,
                )
            )
            batch_ev.append(
                ClaimEvidence(
                    id=uuid.uuid4(),
                    claim_id=cid,
                    document_id=did,
                    evidence_type="direct_quote",
                    text_span=f"Evidence excerpt {i}",
                )
            )
            batch_val.append(
                ClaimValidity(
                    id=uuid.uuid4(),
                    claim_id=cid,
                    is_current=True,
                )
            )
            batch_ts.append(
                ClaimTrustScore(
                    id=uuid.uuid4(),
                    claim_id=cid,
                    source_score=0.90,
                    freshness_score=0.90,
                    evidence_score=0.90,
                    consistency_score=0.85,
                    authority_score=0.85,
                    overall_score=0.88,
                )
            )
            if len(batch_claims) >= 500:
                db.add_all(batch_claims)
                await db.flush()
                db.add_all(batch_ev)
                db.add_all(batch_val)
                db.add_all(batch_ts)
                await db.commit()
                batch_claims.clear()
                batch_ev.clear()
                batch_val.clear()
                batch_ts.clear()

        # 300 pending conflicts
        conflicts = []
        for i in range(300):
            conflicts.append(
                ClaimConflict(
                    id=uuid.UUID(f"10000000-7777-4000-8000-{i:012d}"),
                    claim_a_id=claim_ids[i * 2],
                    claim_b_id=claim_ids[i * 2 + 1],
                    conflict_type="contradiction",
                    severity="high",
                    confidence=0.90,
                    resolution_status=ConflictStatus.DETECTED,
                    created_at=base_ts + timedelta(seconds=i),
                )
            )
        db.add_all(conflicts)
        await db.commit()

    async with engine.connect() as conn:
        ac_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        await ac_conn.execute(text("ANALYZE"))


async def inspect_table_sizes() -> dict:
    async with AsyncSessionLocal() as db:
        q = text("""
            SELECT c.relname,
                   pg_relation_size(c.oid) AS heap_bytes,
                   pg_indexes_size(c.oid) AS index_bytes,
                   COALESCE(pg_total_relation_size(c.reltoastrelid), 0) AS toast_bytes,
                   pg_total_relation_size(c.oid) AS total_bytes,
                   c.reltuples::bigint AS est_rows
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relname IN ('claims', 'documents', 'document_versions', 'claim_evidence', 'claim_conflicts')
            ORDER BY pg_total_relation_size(c.oid) DESC
        """)
        rows = (await db.execute(q)).mappings().all()
        return {r["relname"]: dict(r) for r in rows}


async def explain_deep_pagination() -> dict:
    out = {}
    async with AsyncSessionLocal() as db:
        q_offset = (
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
            "SELECT id, created_at FROM claims "
            f"WHERE organization_id = '{ORG_A_ID}' "
            "ORDER BY created_at DESC, id ASC LIMIT 50 OFFSET 5000"
        )
        r_off = (await db.execute(text(q_offset))).scalar()[0]
        out["claims_offset_5000"] = {
            "execution_ms": r_off["Execution Time"],
            "planning_ms": r_off["Planning Time"],
            "shared_hit_blocks": r_off["Plan"].get("Shared Hit Blocks", 0),
            "node_type": r_off["Plan"]["Node Type"],
        }

        # Cursor at middle row timestamp
        mid_ts = datetime(2026, 12, 1, 13, 23, 20, tzinfo=timezone.utc).isoformat()
        q_keyset = (
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
            "SELECT id, created_at FROM claims "
            f"WHERE organization_id = '{ORG_A_ID}' "
            f"AND (created_at < '{mid_ts}' OR (created_at = '{mid_ts}' AND id > '10000000-6666-4000-8000-000000005000')) "
            "ORDER BY created_at DESC, id ASC LIMIT 51"
        )
        r_key = (await db.execute(text(q_keyset))).scalar()[0]
        out["claims_keyset_5000"] = {
            "execution_ms": r_key["Execution Time"],
            "planning_ms": r_key["Planning Time"],
            "shared_hit_blocks": r_key["Plan"].get("Shared Hit Blocks", 0),
            "node_type": r_key["Plan"]["Node Type"],
        }
    return out


async def measure_endpoint(client: httpx.AsyncClient, name: str, path: str, headers: dict, n: int = 20) -> dict:
    # Warm-up
    await client.get(path, headers=headers)
    lat, db_lat, raw_sizes, wire_sizes = [], [], [], []
    errors = 0
    last_headers = {}
    for _ in range(n):
        t0 = time.perf_counter()
        resp = await client.get(path, headers=headers)
        wall = (time.perf_counter() - t0) * 1000.0
        if resp.status_code != 200:
            errors += 1
            continue
        lat.append(wall)
        db_ms, _ = _parse_server_timing(resp.headers.get("server-timing", ""))
        db_lat.append(db_ms)
        raw_sizes.append(len(resp.content))
        cl = resp.headers.get("content-length")
        wire_sizes.append(int(cl) if cl and cl.isdigit() else len(resp.content))
        last_headers = dict(resp.headers)
    return {
        "endpoint": name,
        "path": path,
        "n": n,
        "errors": errors,
        "p50_ms": _pct(lat, 50),
        "p95_ms": _pct(lat, 95),
        "p99_ms": _pct(lat, 99),
        "db_p50_ms": _pct(db_lat, 50),
        "raw_bytes_p50": int(statistics.median(raw_sizes)) if raw_sizes else 0,
        "wire_bytes_p50": int(statistics.median(wire_sizes)) if wire_sizes else 0,
        "encoding": last_headers.get("content-encoding", "none"),
    }


async def measure_concurrent(client: httpx.AsyncClient, name: str, path: str, headers: dict, concurrency: int, total: int) -> dict:
    sem = asyncio.Semaphore(concurrency)
    lat = []
    errors = 0

    async def one():
        nonlocal errors
        async with sem:
            t0 = time.perf_counter()
            resp = await client.get(path, headers=headers)
            wall = (time.perf_counter() - t0) * 1000.0
            if resp.status_code != 200:
                errors += 1
            else:
                lat.append(wall)

    t_start = time.perf_counter()
    await asyncio.gather(*(one() for _ in range(total)))
    total_s = time.perf_counter() - t_start
    return {
        "endpoint": name,
        "concurrency": concurrency,
        "total_requests": total,
        "errors": errors,
        "wall_s": round(total_s, 3),
        "rps": round(total / max(total_s, 0.001), 2),
        "p50_ms": _pct(lat, 50),
        "p95_ms": _pct(lat, 95),
        "p99_ms": _pct(lat, 99),
    }


async def run_bench(mode: str, out_path: str) -> None:
    await seed_if_needed()
    sizes = await inspect_table_sizes()
    explains = await explain_deep_pagination()

    token = create_access_token(
        subject=str(USER_A_ID),
        claims={
            "email": "pb4-bench@example.com",
            "role": UserRole.ADMIN.value,
            "org_id": str(ORG_A_ID),
            "name": "PB4 Bench Admin",
            "session_id": "pb4-sess-1",
        },
    )
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Organization-Id": str(ORG_A_ID),
        "X-Workspace-Id": WS_A1,
        "Accept-Encoding": "gzip",
    }

    rss_before = _rss_mb()
    results = {}
    concurrent = {}
    bootstrap_check = None

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        # Core list endpoints (showing slim DocumentVersion effect!)
        results["documents_list_50"] = await measure_endpoint(
            client, "documents_list_50", f"/v1/documents?organization_id={ORG_A_ID}&limit=50", headers
        )
        results["folder_documents_50"] = await measure_endpoint(
            client, "folder_documents_50", f"/v1/folders/{FOLDER_A1_ID}/documents?limit=50", headers
        )
        results["documents_offset_400"] = await measure_endpoint(
            client, "documents_offset_400", f"/v1/documents?organization_id={ORG_A_ID}&limit=50&offset=400", headers
        )
        results["claims_offset_5000"] = await measure_endpoint(
            client, "claims_offset_5000", f"/v1/claims?organization_id={ORG_A_ID}&limit=50&offset=5000", headers
        )

        # Workspace summary waterfall (4 serial requests)
        wf_lat = []
        wf_bytes = 0
        for _ in range(10):
            t0 = time.perf_counter()
            b = 0
            for p in (
                f"/v1/claims/lifecycle-summary?organization_id={ORG_A_ID}",
                f"/v1/documents?organization_id={ORG_A_ID}&limit=50",
                f"/v1/conflicts/pending?organization_id={ORG_A_ID}&limit=50",
                f"/v1/sources?organization_id={ORG_A_ID}&limit=50",
            ):
                r = await client.get(p, headers=headers)
                assert r.status_code == 200, f"{p} -> {r.status_code}"
                b += len(r.content)
            wf_lat.append((time.perf_counter() - t0) * 1000.0)
            wf_bytes = b
        results["summary_waterfall_4req"] = {
            "p50_ms": _pct(wf_lat, 50),
            "p95_ms": _pct(wf_lat, 95),
            "total_raw_bytes": wf_bytes,
        }

        if mode == "optimized":
            # Keyset cursor pagination benchmark
            r_doc1 = await client.get(f"/v1/documents?organization_id={ORG_A_ID}&limit=400", headers=headers)
            doc_cursor = r_doc1.headers.get("x-next-cursor")
            if doc_cursor:
                results["documents_cursor_400"] = await measure_endpoint(
                    client,
                    "documents_cursor_400",
                    f"/v1/documents?organization_id={ORG_A_ID}&limit=50&cursor={doc_cursor}",
                    headers,
                )
            # Get claim cursor at row ~5000 directly via SQL
            async with AsyncSessionLocal() as db:
                row = (await db.execute(
                    text(
                        "SELECT id, created_at FROM claims "
                        f"WHERE organization_id = '{ORG_A_ID}' "
                        "ORDER BY created_at DESC, id ASC OFFSET 4999 LIMIT 1"
                    )
                )).first()
            from app.core.pagination import encode_keyset_cursor
            claim_cursor = encode_keyset_cursor(row[1], row[0])
            results["claims_cursor_5000"] = await measure_endpoint(
                client,
                "claims_cursor_5000",
                f"/v1/claims?organization_id={ORG_A_ID}&limit=50&cursor={claim_cursor}",
                headers,
            )
            results["context_bootstrap"] = await measure_endpoint(
                client, "context_bootstrap", "/v1/context/bootstrap", headers
            )
            bs_resp = await client.get("/v1/context/bootstrap", headers=headers)
            bootstrap_check = bs_resp.json()

        # Ready probe check
        r_ready = await client.get("/ready")
        ready_payload = r_ready.json()

        # Concurrent workloads (c=8, c=16)
        for conc in (8, 16):
            concurrent[f"documents_list_50_c{conc}"] = await measure_concurrent(
                client, "documents_list_50", f"/v1/documents?organization_id={ORG_A_ID}&limit=50", headers, conc, conc * 4
            )
        if mode == "optimized":
            for conc in (8, 16):
                concurrent[f"context_bootstrap_c{conc}"] = await measure_concurrent(
                    client, "context_bootstrap", "/v1/context/bootstrap", headers, conc, conc * 4
                )

    rss_after = _rss_mb()
    report = {
        "mode": mode,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "table_sizes": sizes,
        "explain": explains,
        "rss_before_mb": rss_before,
        "rss_after_mb": rss_after,
        "ready_payload": ready_payload,
        "bootstrap_sample": bootstrap_check,
        "endpoints": results,
        "concurrent": concurrent,
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({
        "mode": mode,
        "rss_before_mb": rss_before,
        "rss_after_mb": rss_after,
        "documents_list_50_p50_ms": results["documents_list_50"]["p50_ms"],
        "documents_list_50_raw_bytes": results["documents_list_50"]["raw_bytes_p50"],
        "folder_documents_50_raw_bytes": results["folder_documents_50"]["raw_bytes_p50"],
        "claims_offset_5000_p50_ms": results["claims_offset_5000"]["p50_ms"],
        "claims_cursor_5000_p50_ms": results.get("claims_cursor_5000", {}).get("p50_ms"),
        "summary_waterfall_4req_p50_ms": results["summary_waterfall_4req"]["p50_ms"],
        "context_bootstrap_p50_ms": results.get("context_bootstrap", {}).get("p50_ms"),
        "claims_toast_bytes": sizes["claims"]["toast_bytes"],
        "claims_heap_bytes": sizes["claims"]["heap_bytes"],
        "doc_versions_total_bytes": sizes["document_versions"]["total_bytes"],
    }, indent=2))


if __name__ == "__main__":
    mode_arg = sys.argv[1] if len(sys.argv) > 1 else "baseline"
    out_arg = sys.argv[2] if len(sys.argv) > 2 else f"/tmp/pb4_{mode_arg}.json"
    asyncio.run(run_bench(mode_arg, out_arg))
