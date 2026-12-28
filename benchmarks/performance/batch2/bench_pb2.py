"""Reproducible Performance Batch 2 benchmark & EXPLAIN (ANALYZE, BUFFERS) harness.

Runs against an explicitly selected disposable PostgreSQL database only.
Measures:
- Live pg_indexes snapshot
- EXPLAIN (ANALYZE, BUFFERS) plans on key queries (10,000+ claim dataset)
- HTTP endpoint p50 / p95 / p99 latency, DB query count, DB ms, response size (QueuePool)
- Concurrent request latency (concurrency=8)
- Canonical response snapshots for semantic equivalence checks
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import statistics
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# Allow running both inside /app container and from repo root
_parents = Path(__file__).resolve().parents
if len(_parents) > 3:
    _backend_dir = _parents[3] / "backend"
    if _backend_dir.exists() and str(_backend_dir) not in sys.path:
        sys.path.insert(0, str(_backend_dir))

from app.core.security import create_access_token
from app.db.enums import ClaimStatus, ConflictStatus, RecordStatus, UserRole
from app.main import app


SEED_SENTINEL = "PB2_BENCH_SEED_V1"
ORG_A_ID = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
ORG_B_ID = uuid.UUID("bbbbbbbb-0000-4000-8000-000000000002")
USER_A_ID = uuid.UUID("aaaaaaaa-1111-4000-8000-000000000001")
SID_A = "pb2-bench-session-a"


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 2)


def _require_disposable_url() -> str:
    url = os.environ.get("DATABASE_URL", "")
    db_name = os.environ.get("TRULIN_DISPOSABLE_DB", "")
    if not db_name or not db_name.startswith(("trulin_test_fresh_", "trulin_test_local_", "trulin_test_cp_", "trulin_test_ci_")):
        raise RuntimeError(f"Refusing to run benchmark: invalid TRULIN_DISPOSABLE_DB={db_name!r}")
    if db_name not in url:
        raise RuntimeError("Refusing to run benchmark: TRULIN_DISPOSABLE_DB not present in DATABASE_URL")
    return url


async def seed_dataset(engine, *, n_claims: int = 10000, n_docs: int = 500, n_conflicts: int = 300, n_audits: int = 1500, n_activities: int = 3000) -> dict[str, Any]:
    """Deterministic multi-org, multi-workspace bulk dataset using raw SQL INSERTs for speed."""
    now = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)
    async with engine.begin() as conn:
        exists = (await conn.execute(text("SELECT count(*) FROM organizations WHERE id = :id"), {"id": ORG_A_ID})).scalar_one()
        if exists:
            # Read back key IDs deterministically
            doc_id = (await conn.execute(text("SELECT id FROM documents WHERE organization_id = :org ORDER BY created_at DESC, id LIMIT 1"), {"org": ORG_A_ID})).scalar_one()
            folder_id = (await conn.execute(text("SELECT id FROM folders WHERE organization_id = :org AND workspace_id = 'ws-a1' ORDER BY id LIMIT 1"), {"org": ORG_A_ID})).scalar_one()
            claim_ids = [r[0] for r in (await conn.execute(text("SELECT id FROM claims WHERE organization_id = :org ORDER BY created_at DESC, id LIMIT 50"), {"org": ORG_A_ID})).all()]
            return {"doc_id": str(doc_id), "folder_id": str(folder_id), "sample_claim_ids": [str(x) for x in claim_ids]}

        # 1. Organizations & Users
        await conn.execute(
            text("""
                INSERT INTO organizations (id, name, slug, status, governance_config)
                VALUES
                  (:org_a, 'PB2 Bench Org A', 'pb2-bench-org-a', 'active',
                   CAST('{"workspaces":[{"id":"ws-a1","name":"WS A1"},{"id":"ws-a2","name":"WS A2"}]}' AS jsonb)),
                  (:org_b, 'PB2 Bench Org B', 'pb2-bench-org-b', 'active',
                   CAST('{"workspaces":[{"id":"ws-b1","name":"WS B1"}]}' AS jsonb))
            """),
            {"org_a": ORG_A_ID, "org_b": ORG_B_ID},
        )
        await conn.execute(
            text("""
                INSERT INTO users (id, organization_id, email, name, role, status, is_verified, active_session_id)
                VALUES (:uid, :org_a, 'pb2-admin@trulin.test', 'PB2 Admin', 'admin', 'active', TRUE, :sid)
            """),
            {"uid": USER_A_ID, "org_a": ORG_A_ID, "sid": SID_A},
        )

        # 2. Folders (4 in ws-a1, 2 in ws-a2, 2 in org_b/ws-b1)
        folders = []
        ws_a1_folders = [uuid.UUID(f"f1000000-0000-4000-8000-00000000000{i}") for i in range(1, 5)]
        ws_a2_folders = [uuid.UUID(f"f2000000-0000-4000-8000-00000000000{i}") for i in range(1, 3)]
        ws_b1_folders = [uuid.UUID(f"f3000000-0000-4000-8000-00000000000{i}") for i in range(1, 3)]
        for idx, fid in enumerate(ws_a1_folders):
            folders.append({"id": fid, "org": ORG_A_ID, "ws": "ws-a1", "name": f"A1-Folder-{idx}"})
        for idx, fid in enumerate(ws_a2_folders):
            folders.append({"id": fid, "org": ORG_A_ID, "ws": "ws-a2", "name": f"A2-Folder-{idx}"})
        for idx, fid in enumerate(ws_b1_folders):
            folders.append({"id": fid, "org": ORG_B_ID, "ws": "ws-b1", "name": f"B1-Folder-{idx}"})
        await conn.execute(
            text("""
                INSERT INTO folders (id, organization_id, workspace_id, name, depth)
                VALUES (:id, :org, :ws, :name, 0)
            """),
            folders,
        )

        # 3. Data sources
        src_a1 = uuid.UUID("d1000000-0000-4000-8000-000000000001")
        src_a2 = uuid.UUID("d2000000-0000-4000-8000-000000000001")
        src_b1 = uuid.UUID("d3000000-0000-4000-8000-000000000001")
        await conn.execute(
            text("""
                INSERT INTO data_sources (id, organization_id, workspace_id, source_type, name, status)
                VALUES
                  (:s1, :oa, 'ws-a1', 'slack', 'PB2 Source A1', 'active'),
                  (:s2, :oa, 'ws-a2', 'slack', 'PB2 Source A2', 'active'),
                  (:s3, :ob, 'ws-b1', 'slack', 'PB2 Source B1', 'active')
            """),
            {"s1": src_a1, "s2": src_a2, "s3": src_b1, "oa": ORG_A_ID, "ob": ORG_B_ID},
        )

        # 4. Documents & DocumentVersions (70% ws-a1, 15% ws-a2, 15% org_b)
        docs_rows = []
        ver_rows = []
        ver_meta: list[tuple[uuid.UUID, uuid.UUID, uuid.UUID, str]] = []  # (ver_id, doc_id, org_id, ws)
        for i in range(n_docs):
            did = uuid.uuid5(ORG_A_ID, f"doc-{i}")
            vid = uuid.uuid5(ORG_A_ID, f"ver-{i}")
            if i < int(n_docs * 0.70):
                org_id, src_id, fid, ws = ORG_A_ID, src_a1, ws_a1_folders[i % len(ws_a1_folders)], "ws-a1"
            elif i < int(n_docs * 0.85):
                org_id, src_id, fid, ws = ORG_A_ID, src_a2, ws_a2_folders[i % len(ws_a2_folders)], "ws-a2"
            else:
                org_id, src_id, fid, ws = ORG_B_ID, src_b1, ws_b1_folders[i % len(ws_b1_folders)], "ws-b1"
            ts = now - timedelta(minutes=n_docs - i)
            st = "active" if i % 10 != 0 else "processing"
            docs_rows.append({
                "id": did, "org": org_id, "fid": fid, "sid": src_id,
                "ext": f"pb2-doc-{i}", "title": f"PB2 Policy Document {i}",
                "status": st, "ts": ts,
            })
            ver_rows.append({
                "id": vid, "did": did, "vnum": 1, "ts": ts,
            })
            ver_meta.append((vid, did, org_id, ws))

        await conn.execute(
            text("""
                INSERT INTO documents (id, organization_id, folder_id, source_id, external_id, title, document_type, status, created_at, updated_at)
                VALUES (:id, :org, :fid, :sid, :ext, :title, 'policy', CAST(:status AS record_status), :ts, :ts)
            """),
            docs_rows,
        )
        await conn.execute(
            text("""
                INSERT INTO document_versions (id, document_id, version_number, is_current, created_at)
                VALUES (:id, :did, :vnum, TRUE, :ts)
            """),
            ver_rows,
        )

        # 5. Claims (10,000 rows), ClaimEvidence (20,000), ClaimValidity (10,000), ClaimTrustScores (10,000)
        # Compact 128-float JSONB embedding on bulk rows keeps seed fast while creating realistic TOAST/JSONB transfer weight (~1.5 KB/claim = ~15 MB)
        emb_json = json.dumps([round((i % 17) * 0.01, 4) for i in range(128)])
        a1_vers = [m for m in ver_meta if m[3] == "ws-a1"]
        a2_vers = [m for m in ver_meta if m[3] == "ws-a2"]
        b1_vers = [m for m in ver_meta if m[3] == "ws-b1"]
        statuses = ("verified", "active", "candidate", "rejected")

        claim_ids_a1: list[uuid.UUID] = []
        BATCH = 1000
        for start in range(0, n_claims, BATCH):
            end = min(n_claims, start + BATCH)
            c_rows, e_rows, v_rows, t_rows = [], [], [], []
            for i in range(start, end):
                cid = uuid.uuid5(ORG_A_ID, f"claim-{i}")
                if i < int(n_claims * 0.70):
                    vid, did, org_id, _ = a1_vers[i % len(a1_vers)]
                    if len(claim_ids_a1) < max(n_conflicts * 2, 1000):
                        claim_ids_a1.append(cid)
                elif i < int(n_claims * 0.85):
                    vid, did, org_id, _ = a2_vers[i % len(a2_vers)]
                else:
                    vid, did, org_id, _ = b1_vers[i % len(b1_vers)]
                ts = now - timedelta(seconds=(n_claims - i) * 5)
                st = statuses[i % len(statuses)]
                c_rows.append({
                    "id": cid, "org": org_id, "vid": vid,
                    "text": f"Policy claim {i}: automated refunds above $2,500 require supervisor review for tier {i % 4}.",
                    "subj": f"Refund Policy {i % 50}", "pred": "requires_review_above",
                    "obj": "$2,500", "status": st, "emb": emb_json, "ts": ts,
                })
                for ev_idx in range(2):
                    eid = uuid.uuid5(cid, f"ev-{ev_idx}")
                    e_rows.append({
                        "id": eid, "cid": cid, "did": did,
                        "etype": "text", "page": (ev_idx + 1),
                        "span": f"Evidence span {ev_idx} for claim {i}", "ts": ts,
                    })
                v_rows.append({
                    "id": uuid.uuid5(cid, "val-0"), "cid": cid,
                    "is_current": True, "vstatus": "current", "ts": ts,
                })
                score = round(0.70 + (i % 29) * 0.01, 4)
                t_rows.append({
                    "id": uuid.uuid5(cid, "trust-0"), "cid": cid,
                    "s": score, "ts": ts,
                })
            await conn.execute(
                text("""
                    INSERT INTO claims (id, organization_id, document_version_id, claim_text, subject, predicate, object, claim_type, status, embedding, embedding_dim, created_at, updated_at)
                    VALUES (:id, :org, :vid, :text, :subj, :pred, :obj, 'policy', CAST(:status AS claim_status), CAST(:emb AS jsonb), 128, :ts, :ts)
                """),
                c_rows,
            )
            await conn.execute(
                text("""
                    INSERT INTO claim_evidence (id, claim_id, document_id, evidence_type, page_number, text_span, created_at)
                    VALUES (:id, :cid, :did, :etype, :page, :span, :ts)
                """),
                e_rows,
            )
            await conn.execute(
                text("""
                    INSERT INTO claim_validity (id, claim_id, is_current, validity_status, created_at)
                    VALUES (:id, :cid, :is_current, :vstatus, :ts)
                """),
                v_rows,
            )
            await conn.execute(
                text("""
                    INSERT INTO claim_trust_scores (id, claim_id, source_score, freshness_score, evidence_score, consistency_score, authority_score, human_score, overall_score, calculated_at)
                    VALUES (:id, :cid, :s, :s, :s, :s, :s, 0.0, :s, :ts)
                """),
                t_rows,
            )

        # 6. Conflicts (n_conflicts HUMAN_REVIEW_REQUIRED in ws-a1)
        cf_rows = []
        for i in range(n_conflicts):
            ca = claim_ids_a1[i * 2]
            cb = claim_ids_a1[i * 2 + 1]
            cf_rows.append({
                "id": uuid.uuid5(ORG_A_ID, f"conflict-{i}"),
                "ca": ca, "cb": cb,
                "ctype": "direct_contradiction", "sev": "high",
                "conf": 0.91, "status": "human_review_required",
                "ts": now - timedelta(seconds=(n_conflicts - i) * 30),
            })
        await conn.execute(
            text("""
                INSERT INTO claim_conflicts (id, claim_a_id, claim_b_id, conflict_type, severity, confidence, resolution_status, created_at)
                VALUES (:id, :ca, :cb, :ctype, :sev, :conf, CAST(:status AS conflict_status), :ts)
            """),
            cf_rows,
        )

        # 7. DecisionEvaluations (80% org_a/ws-a1 visible, 20% org_b)
        dec_rows = []
        verdicts = ("ALLOW", "BLOCK", "REVIEW", "CLARIFY")
        risks = ("LOW", "HIGH", "MEDIUM", "MEDIUM")
        for i in range(n_audits):
            is_a = i < int(n_audits * 0.80)
            org_id = ORG_A_ID if is_a else ORG_B_ID
            cid = claim_ids_a1[i % len(claim_ids_a1)] if is_a else uuid.uuid5(ORG_A_ID, f"claim-{n_claims - 1}")
            v = verdicts[i % 4]
            rk = risks[i % 4]
            ts = now - timedelta(seconds=(n_audits - i) * 10)
            dec_rows.append({
                "id": uuid.uuid5(ORG_A_ID, f"dec-{i}"),
                "aid": f"pb2-aud-{i}",
                "org": org_id,
                "actor": f"agent-{i % 10}",
                "role": "support" if i % 2 == 0 else "billing",
                "prompt": f"Evaluate refund request ${1000 + (i % 50) * 100} for policy {i}",
                "verdict": v, "risk": rk,
                "reasons": json.dumps(["Policy check executed"]),
                "ctx": json.dumps([{"claim_id": str(cid), "claim": "Policy ref"}]),
                "tok": hashlib.sha256(f"pb2-{i}".encode()).hexdigest(),
                "ms": 5 + (i % 25), "ts": ts,
            })
        await conn.execute(
            text("""
                INSERT INTO decision_evaluations (id, audit_id, organization_id, actor_id, actor_role, decision_prompt, verdict, risk_level, reasons, context_items, audit_token, execution_ms, created_at)
                VALUES (:id, :aid, :org, :actor, :role, :prompt, :verdict, :risk, CAST(:reasons AS json), CAST(:ctx AS json), :tok, :ms, :ts)
            """),
            dec_rows,
        )

        # 8. UserActivityLogs
        act_rows = []
        for i in range(n_activities):
            org_id = ORG_A_ID if i < int(n_activities * 0.80) else ORG_B_ID
            ts = now - timedelta(seconds=(n_activities - i) * 8)
            act_rows.append({
                "id": uuid.uuid5(ORG_A_ID, f"act-{i}"),
                "org": org_id,
                "uid": USER_A_ID if org_id == ORG_A_ID else None,
                "uname": "PB2 Admin", "urole": "admin",
                "atype": "mcp_tool:context_trust_search_claims" if i % 2 == 0 else "CONFLICT_RESOLVED",
                "ttype": "claim", "tid": str(i), "ttitle": f"Activity {i}",
                "domain": "MCP", "ts": ts,
            })
        await conn.execute(
            text("""
                INSERT INTO user_activity_logs (id, organization_id, user_id, user_name, user_role, action_type, target_type, target_id, target_title, domain, created_at)
                VALUES (:id, :org, :uid, :uname, :urole, :atype, :ttype, :tid, :ttitle, :domain, :ts)
            """),
            act_rows,
        )

        # Update planner statistics so EXPLAIN ANALYZE reflects real distributions
        await conn.execute(text("ANALYZE"))

    async with engine.connect() as conn:
        doc_id = (await conn.execute(text("SELECT id FROM documents WHERE organization_id = :org AND folder_id = :fid ORDER BY created_at DESC, id LIMIT 1"), {"org": ORG_A_ID, "fid": ws_a1_folders[0]})).scalar_one()
        folder_id = ws_a1_folders[0]
        return {"doc_id": str(doc_id), "folder_id": str(folder_id), "sample_claim_ids": [str(x) for x in claim_ids_a1[:50]]}


async def capture_pg_indexes(engine) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        res = await conn.execute(text("""
            SELECT tablename, indexname, indexdef
            FROM pg_indexes
            WHERE schemaname = 'public'
            ORDER BY tablename, indexname
        """))
        return [{"table": r[0], "index": r[1], "def": r[2]} for r in res.all()]


async def capture_explain_plans(engine, meta: dict[str, Any]) -> dict[str, Any]:
    sample_cids = [uuid.UUID(x) for x in meta["sample_claim_ids"][:50]]
    sample_doc = uuid.UUID(meta["doc_id"])
    sample_folder = uuid.UUID(meta["folder_id"])
    queries: list[tuple[str, str, dict[str, Any]]] = [
        (
            "claims_list_org_created",
            """SELECT id, claim_text, status, created_at FROM claims
               WHERE organization_id = :org
               ORDER BY created_at DESC, id LIMIT 50 OFFSET 0""",
            {"org": ORG_A_ID},
        ),
        (
            "claims_list_org_status_created",
            """SELECT id, claim_text, status, created_at FROM claims
               WHERE organization_id = :org AND status = 'verified'
               ORDER BY created_at DESC, id LIMIT 50 OFFSET 0""",
            {"org": ORG_A_ID},
        ),
        (
            "claim_evidence_by_claim_ids",
            """SELECT id, claim_id, document_id, text_span FROM claim_evidence
               WHERE claim_id = ANY(:cids)""",
            {"cids": sample_cids},
        ),
        (
            "claim_evidence_by_document_id",
            """SELECT id, claim_id, document_id FROM claim_evidence
               WHERE document_id = :did""",
            {"did": sample_doc},
        ),
        (
            "claim_validity_by_claim_ids",
            """SELECT id, claim_id, is_current, validity_status FROM claim_validity
               WHERE claim_id = ANY(:cids)""",
            {"cids": sample_cids},
        ),
        (
            "documents_list_org_status_created",
            """SELECT id, title, status, created_at FROM documents
               WHERE organization_id = :org AND status NOT IN ('inactive', 'deleted')
               ORDER BY created_at DESC, id LIMIT 50 OFFSET 0""",
            {"org": ORG_A_ID},
        ),
        (
            "documents_list_folder_updated",
            """SELECT id, title, status, updated_at FROM documents
               WHERE organization_id = :org AND folder_id = :fid AND status NOT IN ('inactive', 'deleted')
               ORDER BY updated_at DESC, id LIMIT 50 OFFSET 0""",
            {"org": ORG_A_ID, "fid": sample_folder},
        ),
        (
            "conflicts_pending_status_created",
            """SELECT id, claim_a_id, claim_b_id, resolution_status, created_at FROM claim_conflicts
               WHERE resolution_status = 'human_review_required'
               ORDER BY created_at DESC, id LIMIT 50""",
            {},
        ),
        (
            "audit_decision_evaluations_org_created",
            """SELECT id, audit_id, verdict, risk_level, created_at FROM decision_evaluations
               WHERE organization_id = :org
               ORDER BY created_at DESC, id LIMIT 50 OFFSET 0""",
            {"org": ORG_A_ID},
        ),
        (
            "activity_logs_org_created",
            """SELECT id, action_type, target_type, created_at FROM user_activity_logs
               WHERE organization_id = :org
               ORDER BY created_at DESC, id LIMIT 50 OFFSET 0""",
            {"org": ORG_A_ID},
        ),
    ]
    plans: dict[str, Any] = {}
    async with engine.connect() as conn:
        await conn.execute(text("ANALYZE"))
        for name, sql, params in queries:
            res = await conn.execute(text(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}"), params)
            plan_json = res.scalar_one()
            top = plan_json[0]
            plans[name] = {
                "planning_ms": round(float(top.get("Planning Time", 0.0)), 3),
                "execution_ms": round(float(top.get("Execution Time", 0.0)), 3),
                "shared_hit_blocks": top.get("Plan", {}).get("Shared Hit Blocks", 0),
                "shared_read_blocks": top.get("Plan", {}).get("Shared Read Blocks", 0),
                "top_node": top.get("Plan", {}).get("Node Type", ""),
                "plan_json": top,
            }
    return plans


def _canonicalize_payload(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: _canonicalize_payload(v) for k, v in sorted(data.items()) if k not in ("execution_ms", "avg_latency_ms")}
    if isinstance(data, list):
        return [_canonicalize_payload(x) for x in data]
    return data


async def benchmark_endpoints(meta: dict[str, Any], *, iterations: int = 20, concurrency: int = 8) -> tuple[dict[str, Any], dict[str, str]]:
    token = create_access_token(subject=str(USER_A_ID), claims={"session_id": SID_A})
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Workspace-Id": "ws-a1",
        "Accept-Encoding": "gzip",
    }
    endpoints = [
        ("claims_list_50", f"/v1/claims?organization_id={ORG_A_ID}&limit=50&offset=0"),
        ("claims_verified_50", f"/v1/claims?organization_id={ORG_A_ID}&status=verified&limit=50&offset=0"),
        ("claims_lifecycle_summary", f"/v1/claims/lifecycle-summary?organization_id={ORG_A_ID}"),
        ("documents_list_50", f"/v1/documents?organization_id={ORG_A_ID}&limit=50&offset=0"),
        ("folder_documents_50", f"/v1/folders/{meta['folder_id']}/documents?limit=50&offset=0"),
        ("conflicts_pending_50", "/v1/conflicts/pending?limit=50&offset=0"),
        ("audit_logs_50", "/v1/audit/logs?limit=50&offset=0"),
        ("audit_summary", "/v1/audit/summary"),
        ("document_artifacts", f"/v1/documents/{meta['doc_id']}/artifacts"),
    ]
    results: dict[str, Any] = {}
    snapshots: dict[str, str] = {}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for name, path in endpoints:
            # Guard against pathological unindexed O(N*M) baseline queries hanging forever
            try:
                t_w = time.perf_counter()
                r = await asyncio.wait_for(client.get(path, headers=headers), timeout=15.0)
                dt_w = (time.perf_counter() - t_w) * 1000.0
                if r.status_code != 200:
                    raise RuntimeError(f"Warmup failed for {path}: {r.status_code} {r.text[:200]}")
            except asyncio.TimeoutError:
                results[name] = {
                    "path": path,
                    "iterations": 0,
                    "timed_out": True,
                    "timeout_ms": 15000.0,
                    "p50_ms": 15000.0,
                    "p95_ms": 15000.0,
                    "p99_ms": 15000.0,
                    "db_p50_ms": 15000.0,
                    "db_p95_ms": 15000.0,
                    "raw_bytes": 0,
                    "wire_bytes": 0,
                    "sha256_canonical": "",
                }
                continue

            lats, db_ms_list, wire_bytes, raw_bytes = [], [], [], []
            body_hash = ""
            run_iters = iterations if dt_w < 1500.0 else min(3, iterations)
            timed_out = False
            for i in range(run_iters):
                t0 = time.perf_counter()
                try:
                    r = await asyncio.wait_for(client.get(path, headers=headers), timeout=15.0)
                except asyncio.TimeoutError:
                    timed_out = True
                    lats.append(15000.0)
                    db_ms_list.append(15000.0)
                    break
                dt = (time.perf_counter() - t0) * 1000.0
                if r.status_code != 200:
                    raise RuntimeError(f"Bench failed for {name}: {r.status_code}")
                lats.append(dt)
                st = r.headers.get("server-timing", "")
                db_ms = 0.0
                for part in st.split(","):
                    part = part.strip()
                    if part.startswith("db_hdr;dur="):
                        try:
                            db_ms = float(part.split("=", 1)[1])
                        except ValueError:
                            pass
                db_ms_list.append(db_ms)
                raw_bytes.append(len(r.content))
                wire_bytes.append(int(r.headers.get("content-length", len(r.content))))
                if i == 0:
                    canon = json.dumps(_canonicalize_payload(r.json()), sort_keys=True, separators=(",", ":"))
                    body_hash = hashlib.sha256(canon.encode("utf-8")).hexdigest()

            results[name] = {
                "path": path,
                "iterations": len(lats),
                "timed_out": timed_out,
                "p50_ms": _pct(lats, 50),
                "p95_ms": _pct(lats, 95),
                "p99_ms": _pct(lats, 99),
                "db_p50_ms": _pct(db_ms_list, 50),
                "db_p95_ms": _pct(db_ms_list, 95),
                "raw_bytes": int(statistics.median(raw_bytes)) if raw_bytes else 0,
                "wire_bytes": int(statistics.median(wire_bytes)) if wire_bytes else 0,
                "sha256_canonical": body_hash,
            }
            if body_hash:
                snapshots[name] = body_hash

        # Concurrent load slice on top hot endpoints that did not time out
        conc_results: dict[str, Any] = {}
        for name, path in endpoints[:3] + [endpoints[5], endpoints[6]]:
            if results.get(name, {}).get("timed_out"):
                conc_results[name] = {"concurrency": concurrency, "skipped_timeout": True}
                continue
            t_start = time.perf_counter()
            async def _one():
                t0 = time.perf_counter()
                r = await asyncio.wait_for(client.get(path, headers=headers), timeout=15.0)
                if r.status_code != 200:
                    raise RuntimeError(f"Concurrent fail {name}: {r.status_code}")
                return (time.perf_counter() - t0) * 1000.0
            try:
                clats = await asyncio.gather(*[_one() for _ in range(concurrency)])
                total_wall = (time.perf_counter() - t_start) * 1000.0
                conc_results[name] = {
                    "concurrency": concurrency,
                    "wall_ms": round(total_wall, 2),
                    "p50_ms": _pct(list(clats), 50),
                    "p95_ms": _pct(list(clats), 95),
                    "p99_ms": _pct(list(clats), 99),
                }
            except asyncio.TimeoutError:
                conc_results[name] = {"concurrency": concurrency, "timed_out": True}
        results["_concurrent"] = conc_results

    return results, snapshots


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", required=True, choices=("baseline", "optimized"))
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--iterations", type=int, default=20)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--claims", type=int, default=10000)
    parser.add_argument("--docs", type=int, default=500)
    parser.add_argument("--conflicts", type=int, default=300)
    parser.add_argument("--audits", type=int, default=1500)
    parser.add_argument("--activities", type=int, default=3000)
    args = parser.parse_args()

    url = _require_disposable_url()
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Dedicated engine for seeding & EXPLAIN (using explicit connect args)
    connect_args = {"ssl": False} if ("@postgres:" in url or "127.0.0.1" in url or "localhost" in url) else {}
    engine = create_async_engine(url, echo=False, pool_pre_ping=True, connect_args=connect_args)
    try:
        meta = await seed_dataset(
            engine,
            n_claims=args.claims,
            n_docs=args.docs,
            n_conflicts=args.conflicts,
            n_audits=args.audits,
            n_activities=args.activities,
        )
        indexes = await capture_pg_indexes(engine)
        plans = await capture_explain_plans(engine, meta)
        bench, snapshots = await benchmark_endpoints(
            meta, iterations=args.iterations, concurrency=args.concurrency
        )
    finally:
        await engine.dispose()

    payload = {
        "phase": args.phase,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "dataset": {
            "claims": args.claims,
            "docs": args.docs,
            "conflicts": args.conflicts,
            "audits": args.audits,
            "activities": args.activities,
        },
        "index_count": len(indexes),
        "indexes": indexes,
        "explain": {k: {fk: fv for fk, fv in v.items() if fk != "plan_json"} for k, v in plans.items()},
        "endpoints": bench,
        "snapshots": snapshots,
    }
    (out_dir / f"{args.phase}_report.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (out_dir / f"{args.phase}_explain_full.json").write_text(json.dumps(plans, indent=2), encoding="utf-8")
    print(f"PB2_BENCH_DONE phase={args.phase} index_count={len(indexes)}")
    for k, v in bench.items():
        if k == "_concurrent":
            continue
        print(f"  EP {k}: p50={v['p50_ms']}ms p95={v['p95_ms']}ms db_p50={v['db_p50_ms']}ms raw={v['raw_bytes']}B wire={v['wire_bytes']}B")
    for k, v in payload["explain"].items():
        print(f"  SQL {k}: exec={v['execution_ms']}ms hit={v['shared_hit_blocks']} read={v['shared_read_blocks']} top={v['top_node']}")


if __name__ == "__main__":
    asyncio.run(main())
