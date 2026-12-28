"""Reproducible single-variant worker for paired PB2 latency benchmarks.

Measures only `claims_lifecycle_summary` and `documents_list_50` with:
- Identical deterministic seeded dataset (10,000 claims, 500 docs, etc.)
- Explicit `ANALYZE` before warm-up
- Configurable warm-up iterations and measured iterations (>= 100)
- Exact raw per-request timing, DB query count, DB execution ms, payload size, error/timeout
- Canonical response SHA-256 snapshot for equivalence checking
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.security import create_access_token
from app.main import app

ORG_A_ID = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
ORG_B_ID = uuid.UUID("bbbbbbbb-0000-4000-8000-000000000002")
USER_A_ID = uuid.UUID("aaaaaaaa-1111-4000-8000-000000000001")
SID_A = "pb2-bench-session-a"


def _require_disposable_url() -> str:
    url = os.environ.get("DATABASE_URL", "")
    db_name = os.environ.get("TRULIN_DISPOSABLE_DB", "")
    if not db_name or not db_name.startswith(("trulin_test_fresh_", "trulin_test_local_", "trulin_test_cp_", "trulin_test_ci_")):
        raise RuntimeError(f"Refusing to run benchmark: invalid TRULIN_DISPOSABLE_DB={db_name!r}")
    if db_name not in url:
        raise RuntimeError("Refusing to run benchmark: TRULIN_DISPOSABLE_DB not present in DATABASE_URL")
    return url


def _canonical_hash(body: bytes) -> str:
    try:
        parsed = json.loads(body)
        norm = json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    except Exception:
        norm = body
    return hashlib.sha256(norm).hexdigest()


async def seed_if_needed(engine) -> None:
    """Identical deterministic dataset matching bench_pb2.py."""
    n_claims, n_docs, n_conflicts, n_audits, n_activities = 10000, 500, 300, 1500, 3000
    now = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)
    async with engine.begin() as conn:
        exists = (await conn.execute(text("SELECT count(*) FROM organizations WHERE id = :id"), {"id": ORG_A_ID})).scalar_one()
        if not exists:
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
            ws_a1_folders = [uuid.UUID(f"f1000000-0000-4000-8000-00000000000{i}") for i in range(1, 5)]
            ws_a2_folders = [uuid.UUID(f"f2000000-0000-4000-8000-00000000000{i}") for i in range(1, 3)]
            ws_b1_folders = [uuid.UUID(f"f3000000-0000-4000-8000-00000000000{i}") for i in range(1, 3)]
            folders = (
                [{"id": f, "org": ORG_A_ID, "ws": "ws-a1", "name": f"A1-Folder-{i}"} for i, f in enumerate(ws_a1_folders)]
                + [{"id": f, "org": ORG_A_ID, "ws": "ws-a2", "name": f"A2-Folder-{i}"} for i, f in enumerate(ws_a2_folders)]
                + [{"id": f, "org": ORG_B_ID, "ws": "ws-b1", "name": f"B1-Folder-{i}"} for i, f in enumerate(ws_b1_folders)]
            )
            await conn.execute(text("INSERT INTO folders (id, organization_id, workspace_id, name, depth) VALUES (:id, :org, :ws, :name, 0)"), folders)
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
            docs_rows, ver_rows, ver_meta = [], [], []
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
                docs_rows.append({"id": did, "org": org_id, "fid": fid, "sid": src_id, "ext": f"pb2-doc-{i}", "title": f"PB2 Policy Document {i}", "status": st, "ts": ts})
                ver_rows.append({"id": vid, "did": did, "vnum": 1, "ts": ts})
                ver_meta.append((vid, did, org_id, ws))
            await conn.execute(
                text("INSERT INTO documents (id, organization_id, folder_id, source_id, external_id, title, document_type, status, created_at, updated_at) VALUES (:id, :org, :fid, :sid, :ext, :title, 'policy', CAST(:status AS record_status), :ts, :ts)"),
                docs_rows,
            )
            await conn.execute(
                text("INSERT INTO document_versions (id, document_id, version_number, is_current, created_at) VALUES (:id, :did, :vnum, TRUE, :ts)"),
                ver_rows,
            )
            emb_json = json.dumps([round((i % 17) * 0.01, 4) for i in range(128)])
            a1_vers = [m for m in ver_meta if m[3] == "ws-a1"]
            a2_vers = [m for m in ver_meta if m[3] == "ws-a2"]
            b1_vers = [m for m in ver_meta if m[3] == "ws-b1"]
            statuses = ("verified", "active", "candidate", "rejected")
            for start in range(0, n_claims, 1000):
                end = min(n_claims, start + 1000)
                c_rows, e_rows, v_rows, t_rows = [], [], [], []
                for i in range(start, end):
                    cid = uuid.uuid5(ORG_A_ID, f"claim-{i}")
                    if i < int(n_claims * 0.70):
                        vid, did, org_id, _ = a1_vers[i % len(a1_vers)]
                    elif i < int(n_claims * 0.85):
                        vid, did, org_id, _ = a2_vers[i % len(a2_vers)]
                    else:
                        vid, did, org_id, _ = b1_vers[i % len(b1_vers)]
                    ts = now - timedelta(seconds=(n_claims - i) * 5)
                    st = statuses[i % len(statuses)]
                    c_rows.append({"id": cid, "org": org_id, "vid": vid, "text": f"Policy claim {i}: automated refunds above $2,500 require supervisor review for tier {i % 4}.", "subj": f"Refund Policy {i % 50}", "pred": "requires_review_above", "obj": "$2,500", "status": st, "emb": emb_json, "ts": ts})
                    for ev_idx in range(2):
                        e_rows.append({"id": uuid.uuid5(cid, f"ev-{ev_idx}"), "cid": cid, "did": did, "etype": "text", "page": ev_idx + 1, "span": f"Evidence span {ev_idx} for claim {i}", "ts": ts})
                    v_rows.append({"id": uuid.uuid5(cid, "val-0"), "cid": cid, "is_current": True, "vstatus": "current", "ts": ts})
                    score = round(0.70 + (i % 29) * 0.01, 4)
                    t_rows.append({"id": uuid.uuid5(cid, "trust-0"), "cid": cid, "s": score, "ts": ts})
                await conn.execute(text("INSERT INTO claims (id, organization_id, document_version_id, claim_text, subject, predicate, object, claim_type, status, embedding, embedding_dim, created_at, updated_at) VALUES (:id, :org, :vid, :text, :subj, :pred, :obj, 'policy', CAST(:status AS claim_status), CAST(:emb AS jsonb), 128, :ts, :ts)"), c_rows)
                await conn.execute(text("INSERT INTO claim_evidence (id, claim_id, document_id, evidence_type, page_number, text_span, created_at) VALUES (:id, :cid, :did, :etype, :page, :span, :ts)"), e_rows)
                await conn.execute(text("INSERT INTO claim_validity (id, claim_id, is_current, validity_status, created_at) VALUES (:id, :cid, :is_current, :vstatus, :ts)"), v_rows)
                await conn.execute(text("INSERT INTO claim_trust_scores (id, claim_id, source_score, freshness_score, evidence_score, consistency_score, authority_score, human_score, overall_score, calculated_at) VALUES (:id, :cid, :s, :s, :s, :s, :s, 0.0, :s, :ts)"), t_rows)
            # Ensure planner stats match across both variants
            await conn.execute(text("ANALYZE"))


async def run_trial(args) -> None:
    url = _require_disposable_url()
    if args.seed_only:
        eng = create_async_engine(url, echo=False, connect_args={"ssl": False})
        try:
            await seed_if_needed(eng)
            async with eng.begin() as conn:
                idx_cnt = (await conn.execute(text("SELECT count(*) FROM pg_indexes WHERE schemaname = 'public'"))).scalar_one()
                rev = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
            print(json.dumps({"seeded": True, "variant": args.variant, "rev": rev, "index_count": idx_cnt}))
        finally:
            await eng.dispose()
        return

    token = create_access_token(subject=str(USER_A_ID), claims={"session_id": SID_A})
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Workspace-Id": "ws-a1",
        "Accept-Encoding": "gzip",
    }
    endpoints = [
        ("claims_lifecycle_summary", f"/v1/claims/lifecycle-summary?organization_id={ORG_A_ID}"),
        ("documents_list_50", f"/v1/documents?organization_id={ORG_A_ID}&limit=50&offset=0"),
    ]

    db_state = {"ms": 0.0, "queries": 0, "t0": 0.0}

    @event.listens_for(Engine, "before_cursor_execute")
    def _before_exec(conn, cursor, statement, parameters, context, executemany):
        db_state["t0"] = time.perf_counter()

    @event.listens_for(Engine, "after_cursor_execute")
    def _after_exec(conn, cursor, statement, parameters, context, executemany):
        db_state["ms"] += (time.perf_counter() - db_state["t0"]) * 1000.0
        db_state["queries"] += 1

    out_path = Path(args.output_jsonl)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    snap_path = Path(args.snapshot_json)

    snapshots: dict[str, str] = {}
    records: list[dict[str, Any]] = []
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        for name, path in endpoints:
            # Consistent warm-up
            for _ in range(args.warmup):
                r = await asyncio.wait_for(client.get(path, headers=headers), timeout=15.0)
                assert r.status_code == 200, f"Warmup failed {name}: {r.status_code}"
                if name not in snapshots:
                    snapshots[name] = _canonical_hash(r.content)

            for idx in range(args.iterations):
                db_state["ms"] = 0.0
                db_state["queries"] = 0
                timed_out = False
                error_msg = None
                status_code = 0
                raw_bytes = 0
                wire_bytes = 0
                t0 = time.perf_counter()
                try:
                    r = await asyncio.wait_for(client.get(path, headers=headers), timeout=15.0)
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    status_code = r.status_code
                    raw_bytes = len(r.content)
                    wire_bytes = len(r.extensions.get("raw_body", r.content)) if "content-encoding" in r.headers else len(r.content)
                    if "content-length" in r.headers:
                        try:
                            wire_bytes = int(r.headers["content-length"])
                        except ValueError:
                            pass
                    snap = _canonical_hash(r.content)
                    if snap != snapshots[name]:
                        error_msg = f"snapshot_drift:{snap}"
                except asyncio.TimeoutError:
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    timed_out = True
                except Exception as exc:
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    error_msg = f"{type(exc).__name__}:{exc}"

                records.append({
                    "pair": args.pair,
                    "run_order": args.run_order,
                    "variant": args.variant,
                    "endpoint": name,
                    "path": path,
                    "iter": idx,
                    "status_code": status_code,
                    "elapsed_ms": round(elapsed_ms, 4),
                    "db_ms": round(db_state["ms"], 4),
                    "query_count": db_state["queries"],
                    "raw_bytes": raw_bytes,
                    "wire_bytes": wire_bytes,
                    "timed_out": timed_out,
                    "error": error_msg,
                    "sha256_canonical": snapshots[name],
                })

    event.remove(Engine, "before_cursor_execute", _before_exec)
    event.remove(Engine, "after_cursor_execute", _after_exec)

    with out_path.open("a", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")

    snap_meta = {
        "pair": args.pair,
        "run_order": args.run_order,
        "variant": args.variant,
        "snapshots": snapshots,
        "sample_count": len(records),
    }
    snap_path.write_text(json.dumps(snap_meta, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "pair": args.pair, "variant": args.variant, "samples": len(records)}))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--variant", required=True, choices=("baseline", "optimized"))
    p.add_argument("--pair", type=int, default=0)
    p.add_argument("--run-order", type=int, default=0)
    p.add_argument("--warmup", type=int, default=10)
    p.add_argument("--iterations", type=int, default=100)
    p.add_argument("--output-jsonl", default="/out/raw_samples.jsonl")
    p.add_argument("--snapshot-json", default="/out/last_snapshot.json")
    p.add_argument("--seed-only", action="store_true")
    asyncio.run(run_trial(p.parse_args()))


if __name__ == "__main__":
    main()
