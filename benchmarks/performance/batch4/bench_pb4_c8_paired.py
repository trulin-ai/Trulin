"""PB4 FIX 2: Single-trial worker for alternating paired c=8 benchmark.

Runs inside a Docker container against the shared seeded PostgreSQL 16 database
with identical resource limits, QueuePool(10, 20), auth/workspace context, and
Accept-Encoding: gzip negotiation. Writes raw per-request samples plus per-trial
summary metrics (RPS, p50/p95/p99, DB time, pool stats, CPU, RSS, errors/timeouts).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from sqlalchemy import text

sys.path.insert(0, "/app")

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
from app.db.models.decision_evaluation import DecisionEvaluation
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.hitl_escalation import HitlEscalation
from app.db.models.organization import Organization
from app.db.models.user import User
from app.main import app

ORG_ID = uuid.UUID("10000000-0000-4000-8000-000000000001")
USER_ID = uuid.UUID("10000000-1111-4000-8000-000000000001")
VIEWER_ID = uuid.UUID("10000000-1111-4000-8000-000000000002")
WS_ID = "ws-pb4-c8"
FOLDER_ID = uuid.UUID("10000000-2222-4000-8000-000000000001")
SRC_ID = uuid.UUID("10000000-3333-4000-8000-000000000001")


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
    return round(s[f] + (s[c] - s[f]) * (k - f), 3)


def _parse_db_ms(hdr: str) -> float:
    for part in (hdr or "").split(","):
        p = part.strip()
        if p.startswith("db_hdr;dur="):
            try:
                return float(p.split("=", 1)[1])
            except ValueError:
                return 0.0
    return 0.0


def _pool_stats() -> dict:
    pool = engine.sync_engine.pool
    try:
        return {
            "type": type(pool).__name__,
            "pool_size": pool.size(),
            "checked_in": pool.checkedin(),
            "checked_out": pool.checkedout(),
            "overflow": pool.overflow(),
        }
    except Exception:
        return {"type": type(pool).__name__}


async def seed_if_needed() -> None:
    async with AsyncSessionLocal() as db:
        cnt = (await db.execute(text("SELECT count(*) FROM documents"))).scalar() or 0
        if cnt >= 500:
            return
        base_ts = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
        pw = get_password_hash("Pb4C8Pass!9")
        db.add(Organization(
            id=ORG_ID, name="PB4 C8 Org", slug="pb4-c8-org",
            status=OrganizationStatus.ACTIVE, setup_completed=True,
            governance_config={"setup_completed": True, "workspaces": [{"id": WS_ID, "name": "C8 WS"}]},
        ))
        db.add_all([
            User(
                id=USER_ID, organization_id=ORG_ID, email="pb4-c8-admin@example.com",
                name="PB4 C8 Admin", hashed_password=pw, role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE, is_verified=True, active_session_id="pb4-c8-adm",
            ),
            User(
                id=VIEWER_ID, organization_id=ORG_ID, email="pb4-c8-viewer@example.com",
                name="PB4 C8 Viewer", hashed_password=pw, role=UserRole.VIEWER,
                status=RecordStatus.ACTIVE, is_verified=True, active_session_id="pb4-c8-vwr",
            ),
        ])
        await db.flush()
        db.add_all([
            Folder(id=FOLDER_ID, organization_id=ORG_ID, workspace_id=WS_ID, name="C8 Folder", depth=0),
            DataSource(
                id=SRC_ID, organization_id=ORG_ID, workspace_id=WS_ID, name="C8 Source",
                source_type="file", source_family=SourceFamily.DOCUMENT,
                source_intent=SourceIntent.GOVERNANCE_POLICY, external_id="c8-src-1",
                authority_level=85, status=RecordStatus.ACTIVE,
            ),
        ])
        await db.flush()

        body_8k = (
            "Section 4.2 Refund Policy: Automated refunds above $2,500 require supervisor approval. "
            "All transactions must preserve audit evidence and workspace scope lineage. "
        ) * 52
        body_8k = body_8k[:8192]

        docs, versions = [], []
        first_ver_id, first_doc_id = None, None
        for i in range(500):
            did = uuid.UUID(f"10000000-4444-4000-8000-{i:012d}")
            ts = base_ts + timedelta(seconds=i)
            docs.append(Document(
                id=did, organization_id=ORG_ID, source_id=SRC_ID, folder_id=FOLDER_ID,
                external_id=f"c8://doc/{i}", title=f"C8 Policy Document {i}",
                document_type="policy", content_uri=body_8k, content_hash=f"{i:064x}",
                status=RecordStatus.ACTIVE, created_at=ts, updated_at=ts,
            ))
            for vnum in (1, 2, 3):
                vid = uuid.UUID(f"10000000-5555-4000-{vnum:04d}-{i:012d}")
                if i == 0 and vnum == 3:
                    first_ver_id, first_doc_id = vid, did
                versions.append(DocumentVersion(
                    id=vid, document_id=did, version_number=vnum,
                    content_uri=f"[v{vnum} doc={i}] " + body_8k,
                    content_hash=f"{(i * 10 + vnum):064x}",
                    is_current=(vnum == 3), created_at=ts + timedelta(seconds=vnum),
                ))
        db.add_all(docs)
        await db.flush()
        db.add_all(versions)
        await db.flush()

        # Seed 200 claims & 1 pending HITL escalation for bootstrap verification
        claims, evs, vals, tss = [], [], [], []
        for i in range(200):
            cid = uuid.UUID(f"10000000-6666-4000-8000-{i:012d}")
            ts = base_ts + timedelta(seconds=i)
            claims.append(Claim(
                id=cid, organization_id=ORG_ID, document_version_id=first_ver_id,
                claim_text=f"C8 Claim {i}", status=ClaimStatus.VERIFIED, created_at=ts, updated_at=ts,
            ))
            evs.append(ClaimEvidence(
                id=uuid.uuid4(), claim_id=cid, document_id=first_doc_id,
                evidence_type="direct_quote", text_span=f"Span {i}",
            ))
            vals.append(ClaimValidity(id=uuid.uuid4(), claim_id=cid, is_current=True))
            tss.append(ClaimTrustScore(
                id=uuid.uuid4(), claim_id=cid, source_score=0.9, freshness_score=0.9,
                evidence_score=0.9, consistency_score=0.85, authority_score=0.85, overall_score=0.88,
            ))
        db.add_all(claims)
        await db.flush()
        db.add_all(evs)
        db.add_all(vals)
        db.add_all(tss)
        db.add(DecisionEvaluation(
            id=uuid.uuid4(), organization_id=ORG_ID, audit_id="c8-aud-1",
            actor_id="bot", actor_role="developer", decision_prompt="p", verdict="REQUIRE_REVIEW",
            audit_token="c8-tok-1", context_items=[{"claim_id": str(claims[0].id), "claim_version": str(first_ver_id)}],
        ))
        await db.flush()
        db.add(HitlEscalation(
            id=uuid.uuid4(), organization_id=ORG_ID, audit_id="c8-aud-1",
            actor_id="bot", actor_role="developer", action_prompt="p", status="PENDING",
        ))
        db.add(ClaimConflict(
            id=uuid.uuid4(), claim_a_id=claims[0].id, claim_b_id=claims[1].id,
            conflict_type="contradiction", severity="high", confidence=0.9,
            resolution_status=ConflictStatus.DETECTED, created_at=base_ts,
        ))
        await db.commit()

    async with engine.connect() as conn:
        ac = await conn.execution_options(isolation_level="AUTOCOMMIT")
        await ac.execute(text("ANALYZE"))


async def run_trial(variant: str, pair: int, run_order: int, out_dir: str, concurrency: int = 8, total_reqs: int = 64) -> None:
    if variant == "seed":
        await seed_if_needed()
        print("SEED_C8_OK")
        return

    token = create_access_token(
        subject=str(USER_ID),
        claims={
            "email": "pb4-c8-admin@example.com",
            "role": UserRole.ADMIN.value,
            "org_id": str(ORG_ID),
            "name": "PB4 C8 Admin",
            "session_id": "pb4-c8-adm",
        },
    )
    viewer_token = create_access_token(
        subject=str(VIEWER_ID),
        claims={
            "email": "pb4-c8-viewer@example.com",
            "role": UserRole.VIEWER.value,
            "org_id": str(ORG_ID),
            "name": "PB4 C8 Viewer",
            "session_id": "pb4-c8-vwr",
        },
    )
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Organization-Id": str(ORG_ID),
        "X-Workspace-Id": WS_ID,
        "Accept-Encoding": "gzip",
    }
    viewer_headers = {
        "Authorization": f"Bearer {viewer_token}",
        "X-Organization-Id": str(ORG_ID),
        "X-Workspace-Id": WS_ID,
        "Accept-Encoding": "gzip",
    }
    path = f"/v1/documents?organization_id={ORG_ID}&limit=50"

    rss_before = _rss_mb()
    cpu_before = os.times()
    samples = []
    errors = 0
    timeouts = 0
    raw_bytes_sample = 0
    wire_bytes_sample = 0
    encoding_sample = "none"
    peak_checked_out = 0

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        timeout=15.0,
    ) as client:
        # Warm-up wave (8 concurrent requests)
        await asyncio.gather(*(client.get(path, headers=headers) for _ in range(concurrency)))

        sem = asyncio.Semaphore(concurrency)
        t_wall0 = time.perf_counter()

        async def worker(idx: int):
            nonlocal errors, timeouts, raw_bytes_sample, wire_bytes_sample, encoding_sample, peak_checked_out
            async with sem:
                ps_during = _pool_stats()
                if ps_during.get("checked_out", 0) > peak_checked_out:
                    peak_checked_out = ps_during.get("checked_out", 0)
                t0 = time.perf_counter()
                try:
                    resp = await client.get(path, headers=headers)
                    wall_ms = (time.perf_counter() - t0) * 1000.0
                    db_ms = _parse_db_ms(resp.headers.get("server-timing", ""))
                    if resp.status_code != 200:
                        errors += 1
                    else:
                        raw_bytes_sample = len(resp.content)
                        cl = resp.headers.get("content-length")
                        wire_bytes_sample = int(cl) if cl and cl.isdigit() else len(resp.content)
                        encoding_sample = resp.headers.get("content-encoding", "none")
                    samples.append({
                        "pair": pair,
                        "run_order": run_order,
                        "variant": variant,
                        "req_idx": idx,
                        "status": resp.status_code,
                        "wall_ms": round(wall_ms, 3),
                        "db_ms": round(db_ms, 3),
                    })
                except httpx.TimeoutException:
                    timeouts += 1
                    errors += 1

        await asyncio.gather(*(worker(i) for i in range(total_reqs)))
        wall_s = time.perf_counter() - t_wall0

        # Refresh authorized bootstrap timing + viewer omission check in optimized mode
        bootstrap_metrics = None
        if variant == "optimized":
            bs_lat = []
            for _ in range(10):
                tb = time.perf_counter()
                rb = await client.get("/v1/context/bootstrap", headers=headers)
                assert rb.status_code == 200
                bs_lat.append((time.perf_counter() - tb) * 1000.0)
            rb_adm = (await client.get("/v1/context/bootstrap", headers=headers)).json()
            rb_vwr = (await client.get("/v1/context/bootstrap", headers=viewer_headers)).json()
            rh_adm = (await client.get("/v1/hitl/summary", headers=headers)).json()
            bootstrap_metrics = {
                "p50_ms": _pct(bs_lat, 50),
                "p95_ms": _pct(bs_lat, 95),
                "admin_pending_hitl_count": rb_adm.get("pending_hitl_count"),
                "hitl_summary_pending_count": rh_adm.get("pending_count"),
                "viewer_has_pending_hitl_count": "pending_hitl_count" in rb_vwr,
            }

    cpu_after = os.times()
    rss_after = _rss_mb()
    ok_lat = [s["wall_ms"] for s in samples if s["status"] == 200]
    ok_db = [s["db_ms"] for s in samples if s["status"] == 200]
    ok_count = len(ok_lat)

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    with (out_path / "raw_c8_samples.jsonl").open("a", encoding="utf-8") as fh:
        for s in samples:
            fh.write(json.dumps(s) + "\n")

    trial = {
        "pair": pair,
        "run_order": run_order,
        "variant": variant,
        "concurrency": concurrency,
        "total_requests": total_reqs,
        "ok_requests": ok_count,
        "errors": errors,
        "timeouts": timeouts,
        "wall_s": round(wall_s, 4),
        "rps": round(ok_count / max(wall_s, 0.001), 2),
        "p50_ms": _pct(ok_lat, 50),
        "p95_ms": _pct(ok_lat, 95),
        "p99_ms": _pct(ok_lat, 99),
        "db_p50_ms": _pct(ok_db, 50),
        "raw_bytes": raw_bytes_sample,
        "wire_bytes": wire_bytes_sample,
        "encoding": encoding_sample,
        "peak_pool_checked_out": peak_checked_out,
        "pool_after": _pool_stats(),
        "cpu_user_s": round(cpu_after.user - cpu_before.user, 3),
        "cpu_sys_s": round(cpu_after.system - cpu_before.system, 3),
        "rss_before_mb": rss_before,
        "rss_after_mb": rss_after,
        "bootstrap_metrics": bootstrap_metrics,
    }
    with (out_path / "trial_summaries.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(trial) + "\n")
    print(json.dumps({
        "pair": pair, "order": run_order, "variant": variant,
        "rps": trial["rps"], "p50_ms": trial["p50_ms"], "p95_ms": trial["p95_ms"],
        "db_p50_ms": trial["db_p50_ms"], "errors": errors, "wire_bytes": wire_bytes_sample,
    }))


if __name__ == "__main__":
    v_arg = sys.argv[1]
    p_arg = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    o_arg = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    d_arg = sys.argv[4] if len(sys.argv) > 4 else "/out"
    asyncio.run(run_trial(v_arg, p_arg, o_arg, d_arg))
