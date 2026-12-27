"""Controlled multi-variant benchmark runner (PB1-R02, PB1-R03, PB1-R04).

Variants supported (each executed in a clean subprocess):
- A_baseline     : Isolated `git archive HEAD backend/app` snapshot (zero working-tree edits)
- B_opt_no_gzip  : Current optimized source with SelectiveGZipMiddleware removed in-process
- C_opt_gzip     : Current optimized source with exact production middleware stack
- D_opt_no_timing: Current optimized source with compression AND timing listeners bypassed

Pool modes:
- nullpool : Default APP_ENV=test NullPool
- pooled   : Production-like QueuePool (pool_size=10, max_overflow=20) on disposable local DB

Also supports `http_loopback` mode measuring client-observed latency over real TCP loopback
(uvicorn) with representative endpoints.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import resource
import socket
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from httpx import ASGITransport, AsyncClient
from sqlalchemy import event

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from compare_responses import canonical_digest  # noqa: E402
from dataset import seed_dataset  # noqa: E402


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * p
    f = int(k)
    c = min(f + 1, len(s) - 1)
    if f == c:
        return round(s[f], 3)
    return round(s[f] + (s[c] - s[f]) * (k - f), 3)


def sha256_dir(root: Path) -> tuple[str, int]:
    lines: list[str] = []
    for p in sorted(root.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        rel = p.relative_to(root).as_posix()
        digest = hashlib.sha256(p.read_bytes()).hexdigest().upper()
        lines.append(f"{digest}  {rel}")
    manifest = ("\n".join(lines) + "\n").encode("utf-8")
    return hashlib.sha256(manifest).hexdigest().upper(), len(lines)


def _endpoint_map(org_id: str, doc_id: str) -> dict[str, str]:
    return {
        "health": "/v1/health",
        "auth_me": "/v1/auth/me",
        "documents_50": f"/v1/documents?organization_id={org_id}&limit=50",
        "claims_50": f"/v1/claims?organization_id={org_id}&limit=50",
        "claims_lifecycle_summary": f"/v1/claims/lifecycle-summary?organization_id={org_id}",
        "folders_flat": f"/v1/folders?organization_id={org_id}&tree=false",
        "folders_tree": f"/v1/folders?organization_id={org_id}&tree=true",
        "sources_50": f"/v1/sources?organization_id={org_id}&limit=50",
        "sources_catalog": "/v1/sources/catalog",
        "conflicts_pending": f"/v1/conflicts/pending?organization_id={org_id}",
        "audit_logs_100": f"/v1/audit/logs?organization_id={org_id}&limit=100",
        "audit_summary": f"/v1/audit/summary?organization_id={org_id}",
        "document_artifacts": f"/v1/documents/{doc_id}/artifacts",
    }


def _configure_pool(pool_mode: str) -> str:
    """Optionally swap NullPool -> QueuePool inside this benchmark subprocess only."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from app.core.config import settings
    from app.db import database as db_mod

    if pool_mode == "pooled":
        new_engine = create_async_engine(
            settings.database_url,
            echo=False,
            pool_pre_ping=True,
            pool_size=10,
            max_overflow=20,
        )
        # Re-attach timing listeners if present in this variant
        try:
            from app.core.perf_middleware import attach_db_timing_listeners
            attach_db_timing_listeners(new_engine.sync_engine)
        except Exception:
            pass
        db_mod.engine = new_engine
        db_mod.AsyncSessionLocal = async_sessionmaker(
            bind=new_engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return type(db_mod.engine.sync_engine.pool).__name__


def _apply_variant_overrides(app: Any, variant: str) -> None:
    if variant in ("B_opt_no_gzip", "D_opt_no_timing"):
        app.user_middleware = [
            m for m in app.user_middleware
            if getattr(m.cls, "__name__", "") != "SelectiveGZipMiddleware"
        ]
        app.middleware_stack = app.build_middleware_stack()
    if variant == "D_opt_no_timing":
        try:
            from app.core import perf_middleware
            # Bypass per-query stack pushes inside listener without removing SQLAlchemy hooks
            class _NoopVar:
                def get(self): return None
                def set(self, v): return None
                def reset(self, t): return None
            perf_middleware.db_metrics_var = _NoopVar()
        except Exception:
            pass


def _attach_harness_query_counter(sync_engine: Any) -> dict[str, Any]:
    counter = {"enabled": False, "queries": 0, "db_ms": 0.0, "_stack": []}

    @event.listens_for(sync_engine, "before_cursor_execute")
    def _before(conn, cursor, stmt, params, ctx, execmany):
        if counter["enabled"]:
            counter["_stack"].append(time.perf_counter())

    @event.listens_for(sync_engine, "after_cursor_execute")
    def _after(conn, cursor, stmt, params, ctx, execmany):
        if counter["enabled"] and counter["_stack"]:
            counter["db_ms"] += (time.perf_counter() - counter["_stack"].pop()) * 1000.0
            counter["queries"] += 1

    @event.listens_for(sync_engine, "handle_error")
    def _err(ctx):
        if counter["enabled"] and counter["_stack"]:
            counter["_stack"].pop()

    return counter


async def run_block(
    label: str,
    variant: str,
    pool_mode: str,
    app_root: Path,
    meta: dict[str, Any],
    n_samples: int,
    warmup: int,
    out_path: Path,
    snap_path: Path | None,
) -> None:
    sys.path.insert(0, str(app_root))
    os.environ["APP_ENV"] = "test"
    os.environ["LLM_PROVIDER"] = "mock"
    from app.db import database as db_mod
    from app.main import app

    pool_class = _configure_pool(pool_mode)
    _apply_variant_overrides(app, variant)
    qcounter = _attach_harness_query_counter(db_mod.engine.sync_engine)

    org_id = meta["org_id"]
    doc_id = meta["doc_id"]
    headers = {
        "Authorization": f"Bearer {meta['token']}",
        "X-Workspace-Id": meta["workspace_id"],
        "Accept-Encoding": "gzip",
    }
    endpoints = _endpoint_map(org_id, doc_id)
    src_hash, src_files = sha256_dir(app_root / "app")
    r_before = resource.getrusage(resource.RUSAGE_SELF)
    results: dict[str, Any] = {}
    snapshots: dict[str, dict[str, Any]] = {}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://bench") as client:
        for name, path in endpoints.items():
            for _ in range(warmup):
                r_w = await client.get(path, headers=headers)
                if r_w.status_code != 200:
                    raise RuntimeError(f"Warmup failed for {name}: HTTP {r_w.status_code}")

            samples_ms: list[float] = []
            db_ms_samples: list[float] = []
            query_counts: list[int] = []
            raw_bytes_list: list[int] = []
            wire_bytes_list: list[int] = []
            statuses: set[int] = set()
            encodings: set[str] = set()
            varies: set[str] = set()
            cache_controls: set[str] = set()
            server_timings: list[str] = []
            errors = 0

            for idx in range(n_samples):
                qcounter["queries"] = 0
                qcounter["db_ms"] = 0.0
                qcounter["_stack"].clear()
                qcounter["enabled"] = True
                t0 = time.perf_counter()
                r = await client.get(path, headers=headers)
                dt = round((time.perf_counter() - t0) * 1000.0, 3)
                qcounter["enabled"] = False

                samples_ms.append(dt)
                db_ms_samples.append(round(qcounter["db_ms"], 3))
                query_counts.append(qcounter["queries"])
                statuses.add(r.status_code)
                if r.status_code != 200:
                    errors += 1
                raw_bytes_list.append(len(r.content))
                enc = r.headers.get("content-encoding", "none")
                encodings.add(enc)
                if "content-length" in r.headers:
                    try:
                        wire_bytes_list.append(int(r.headers["content-length"]))
                    except ValueError:
                        wire_bytes_list.append(len(r.content))
                else:
                    wire_bytes_list.append(len(r.content))
                if "vary" in r.headers:
                    varies.add(r.headers["vary"])
                if "cache-control" in r.headers:
                    cache_controls.add(r.headers["cache-control"])
                if "server-timing" in r.headers and len(server_timings) < 3:
                    server_timings.append(r.headers["server-timing"])
                if idx == 0 and snap_path is not None:
                    snapshots[name] = {"status": r.status_code, "body": r.json()}

            raw_med = int(statistics.median(raw_bytes_list))
            wire_med = int(statistics.median(wire_bytes_list))
            results[name] = {
                "path": path.replace(org_id, "<ORG_ID>").replace(doc_id, "<DOC_ID>"),
                "statuses": sorted(statuses),
                "errors": errors,
                "n": n_samples,
                "samples_ms": samples_ms,
                "db_ms_p50": percentile(db_ms_samples, 0.50),
                "db_ms_p95": percentile(db_ms_samples, 0.95),
                "queries_p50": int(statistics.median(query_counts)),
                "p50_ms": percentile(samples_ms, 0.50),
                "p95_ms": percentile(samples_ms, 0.95),
                "p99_ms": percentile(samples_ms, 0.99),
                "raw_bytes": raw_med,
                "wire_bytes": wire_med,
                "compression_ratio": round(wire_med / raw_med, 4) if raw_med else 1.0,
                "encodings": sorted(encodings),
                "vary": sorted(varies),
                "cache_control": sorted(cache_controls),
                "server_timing_samples": server_timings,
                "semantic_sha256": canonical_digest(snapshots[name]["status"], snapshots[name]["body"]) if name in snapshots else None,
            }

    r_after = resource.getrusage(resource.RUSAGE_SELF)
    if pool_mode == "pooled":
        await db_mod.engine.dispose()

    payload = {
        "label": label,
        "variant": variant,
        "pool_mode": pool_mode,
        "pool_class": pool_class,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "app_source_sha256": src_hash,
        "app_source_py_files": src_files,
        "python_version": platform.python_version(),
        "cpu_user_s": round(r_after.ru_utime - r_before.ru_utime, 4),
        "cpu_sys_s": round(r_after.ru_stime - r_before.ru_stime, 4),
        "peak_rss_kb": int(r_after.ru_maxrss),
        "endpoints": results,
    }
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    if snap_path is not None:
        snap_path.write_text(json.dumps(snapshots, indent=2), encoding="utf-8")


async def run_http_loopback(meta: dict[str, Any], n_samples: int, out_path: Path) -> None:
    """Measure client-observed latency over real TCP loopback via uvicorn (gzip on)."""
    import httpx

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    env = os.environ.copy()
    env["APP_ENV"] = "test"
    env["LLM_PROVIDER"] = "mock"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        base_url = f"http://127.0.0.1:{port}"
        ready = False
        async with httpx.AsyncClient(timeout=5.0) as hc:
            for _ in range(40):
                try:
                    r = await hc.get(f"{base_url}/ready")
                    if r.status_code == 200:
                        ready = True
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.25)
            if not ready:
                raise RuntimeError("Loopback uvicorn failed readiness check")

            headers = {
                "Authorization": f"Bearer {meta['token']}",
                "X-Workspace-Id": meta["workspace_id"],
                "Accept-Encoding": "gzip",
            }
            org_id = meta["org_id"]
            subset = {
                "health": "/v1/health",
                "claims_50": f"/v1/claims?organization_id={org_id}&limit=50",
                "documents_50": f"/v1/documents?organization_id={org_id}&limit=50",
                "sources_catalog": "/v1/sources/catalog",
                "conflicts_pending": f"/v1/conflicts/pending?organization_id={org_id}",
                "audit_logs_100": f"/v1/audit/logs?organization_id={org_id}&limit=100",
            }
            results = {}
            for name, path in subset.items():
                for _ in range(3):
                    await hc.get(f"{base_url}{path}", headers=headers)
                samples = []
                raw_b = 0
                wire_b = 0
                enc = "none"
                for _ in range(n_samples):
                    t0 = time.perf_counter()
                    r = await hc.get(f"{base_url}{path}", headers=headers)
                    samples.append(round((time.perf_counter() - t0) * 1000.0, 3))
                    raw_b = len(r.content)
                    enc = r.headers.get("content-encoding", "none")
                    wire_b = int(r.headers.get("content-length", len(r.content)))
                # Simulated 10 Mbps / 40 ms RTT WAN estimate (explicitly labeled modeled, not measured)
                modeled_wan_p50_ms = round(percentile(samples, 0.50) + 40.0 + (wire_b * 8.0 / 10_000_000.0) * 1000.0, 2)
                results[name] = {
                    "n": n_samples,
                    "p50_ms": percentile(samples, 0.50),
                    "p95_ms": percentile(samples, 0.95),
                    "p99_ms": percentile(samples, 0.99),
                    "raw_bytes": raw_b,
                    "wire_bytes": wire_b,
                    "encoding": enc,
                    "modeled_10mbps_40msrtt_p50_ms": modeled_wan_p50_ms,
                }
        out_path.write_text(json.dumps({
            "transport": "tcp_loopback_uvicorn",
            "host": "127.0.0.1",
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "modeled_wan_note": "Modeled RTT/bandwidth added arithmetically to measured loopback p50; NOT measured over WAN.",
            "endpoints": results,
        }, indent=2), encoding="utf-8")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


def main() -> None:
    cmd = sys.argv[1]
    if cmd == "seed":
        out = Path(sys.argv[2])
        meta = asyncio.run(seed_dataset(20261226))
        tok = meta.pop("token")
        out.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        out.with_suffix(".token").write_text(tok, encoding="utf-8")
    elif cmd == "run":
        label, variant, pool_mode = sys.argv[2], sys.argv[3], sys.argv[4]
        app_root, meta_path = Path(sys.argv[5]), Path(sys.argv[6])
        n_samples, warmup = int(sys.argv[7]), int(sys.argv[8])
        out_path = Path(sys.argv[9])
        snap_path = Path(sys.argv[10]) if len(sys.argv) > 10 and sys.argv[10] != "-" else None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["token"] = meta_path.with_suffix(".token").read_text(encoding="utf-8").strip()
        asyncio.run(run_block(label, variant, pool_mode, app_root, meta, n_samples, warmup, out_path, snap_path))
    elif cmd == "loopback":
        meta_path, n_samples, out_path = Path(sys.argv[2]), int(sys.argv[3]), Path(sys.argv[4])
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["token"] = meta_path.with_suffix(".token").read_text(encoding="utf-8").strip()
        asyncio.run(run_http_loopback(meta, n_samples, out_path))
    else:
        raise SystemExit(f"Unknown command: {cmd}")


if __name__ == "__main__":
    main()
