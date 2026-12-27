"""Recomputes controlled benchmark statistics and verifies semantic equivalence."""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare_responses import compare_all  # noqa: E402


def pct(vals: list[float], p: float) -> float:
    s = sorted(vals)
    k = (len(s) - 1) * p
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return round(s[f] + (s[c] - s[f]) * (k - f), 2)


def aggregate_variant(blocks: list[dict]) -> dict:
    endpoints = {}
    for ep in blocks[0]["endpoints"].keys():
        samples = [x for b in blocks for x in b["endpoints"][ep]["samples_ms"]]
        db_p50s = [b["endpoints"][ep]["db_ms_p50"] for b in blocks]
        e0 = blocks[0]["endpoints"][ep]
        endpoints[ep] = {
            "n": len(samples),
            "p50_ms": pct(samples, 0.50),
            "p95_ms": pct(samples, 0.95),
            "p99_ms": pct(samples, 0.99),
            "mean_ms": round(statistics.mean(samples), 2),
            "db_ms_p50": round(statistics.mean(db_p50s), 2),
            "queries_p50": e0["queries_p50"],
            "raw_bytes": e0["raw_bytes"],
            "wire_bytes": e0["wire_bytes"],
            "compression_ratio": e0["compression_ratio"],
            "encodings": e0["encodings"],
            "vary": e0["vary"],
            "errors": sum(b["endpoints"][ep]["errors"] for b in blocks),
            "statuses": sorted({s for b in blocks for s in b["endpoints"][ep]["statuses"]}),
        }
    return {
        "app_source_sha256": blocks[0]["app_source_sha256"],
        "pool_class": blocks[0]["pool_class"],
        "python_version": blocks[0]["python_version"],
        "cpu_user_s": round(sum(b["cpu_user_s"] for b in blocks), 4),
        "cpu_sys_s": round(sum(b["cpu_sys_s"] for b in blocks), 4),
        "peak_rss_kb": max(b["peak_rss_kb"] for b in blocks),
        "endpoints": endpoints,
    }


def main() -> None:
    out_dir = Path(sys.argv[1])
    meta = json.loads((out_dir / "dataset_meta.json").read_text(encoding="utf-8"))

    variants: dict[str, list[dict]] = {}
    for p in sorted(out_dir.glob("raw_*.json")):
        blk = json.loads(p.read_text(encoding="utf-8"))
        key = f"{blk['variant']}__{blk['pool_mode']}"
        variants.setdefault(key, []).append(blk)

    agg = {k: aggregate_variant(v) for k, v in sorted(variants.items())}

    # Semantic equivalence across ALL variants against A_baseline (requires exact 13 families).
    equiv = {}
    base_snap_path = out_dir / "snap_A_baseline.json"
    if base_snap_path.exists():
        base_snap = json.loads(base_snap_path.read_text(encoding="utf-8"))
        for other in ("B_opt_no_gzip", "C_opt_gzip", "D_opt_no_timing"):
            op = out_dir / f"snap_{other}.json"
            if op.exists():
                equiv[other] = compare_all(base_snap, json.loads(op.read_text(encoding="utf-8")))

    baseline_meta = {}
    if (out_dir / "baseline_identity.json").exists():
        baseline_meta = json.loads((out_dir / "baseline_identity.json").read_text(encoding="utf-8-sig"))

    total_errors = sum(
        ep_data["errors"]
        for v in agg.values()
        for ep_data in v["endpoints"].values()
    )

    summary = {
        "dataset": meta["dataset_counts"],
        "database": meta["database"],
        "pg_version": meta["pg_version"],
        "baseline_identity": baseline_meta,
        "total_http_errors": total_errors,
        "variants": agg,
        "semantic_equivalence": equiv,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print("=== BASELINE IDENTITY ===")
    if baseline_meta:
        print(f"  pinned={baseline_meta.get('pinned_commit')} resolved={baseline_meta.get('resolved_commit')} alternative={baseline_meta.get('is_alternative')}")
    print(f"=== TOTAL HTTP ERRORS: {total_errors} ===")

    print("=== SEMANTIC EQUIVALENCE ===")
    all_equiv = True
    for k, v in equiv.items():
        print(f"  {k}: equivalent={v['equivalent']} endpoints={v['endpoint_count']}/{v['expected_endpoint_count']} mismatches={len(v['mismatches'])}")
        if not v["equivalent"]:
            all_equiv = False
            print(json.dumps(v["mismatches"], indent=2))
    if equiv and not all_equiv:
        raise SystemExit(1)
    if total_errors > 0:
        raise SystemExit(1)

    print("\n=== NULLPOOL COMPARISON (N=100/variant) ===")
    a = agg.get("A_baseline__nullpool")
    b = agg.get("B_opt_no_gzip__nullpool")
    c = agg.get("C_opt_gzip__nullpool")
    d = agg.get("D_opt_no_timing__nullpool")
    if a and b and c:
        print(f"CPU user: A={a['cpu_user_s']}s B={b['cpu_user_s']}s C={c['cpu_user_s']}s" + (f" D={d['cpu_user_s']}s" if d else ""))
        print(f"CPU sys : A={a['cpu_sys_s']}s B={b['cpu_sys_s']}s C={c['cpu_sys_s']}s" + (f" D={d['cpu_sys_s']}s" if d else ""))
        print(f"Peak RSS: A={a['peak_rss_kb']}KB B={b['peak_rss_kb']}KB C={c['peak_rss_kb']}KB" + (f" D={d['peak_rss_kb']}KB" if d else ""))
        for ep in a["endpoints"]:
            ae, be, ce = a["endpoints"][ep], b["endpoints"][ep], c["endpoints"][ep]
            de = d["endpoints"][ep] if d else None
            dstr = f" D={de['p95_ms']:6.2f}" if de else ""
            print(f"{ep:25s} p50 A={ae['p50_ms']:6.2f} B={be['p50_ms']:6.2f} C={ce['p50_ms']:6.2f} | p95 A={ae['p95_ms']:6.2f} B={be['p95_ms']:6.2f} C={ce['p95_ms']:6.2f}{dstr} | db A={ae['db_ms_p50']:5.1f} C={ce['db_ms_p50']:5.1f} q={ce['queries_p50']:2d} | body {ae['wire_bytes']:6d}->{ce['wire_bytes']:6d} ({ce['encodings'][0]})")

    ap = agg.get("A_baseline__pooled")
    bp = agg.get("B_opt_no_gzip__pooled")
    cp = agg.get("C_opt_gzip__pooled")
    if ap and cp:
        print("\n=== POOLED COMPARISON (QueuePool 10/20, N=100/variant) ===")
        if bp:
            print(f"CPU user: A={ap['cpu_user_s']}s B={bp['cpu_user_s']}s C={cp['cpu_user_s']}s")
            print(f"CPU sys : A={ap['cpu_sys_s']}s B={bp['cpu_sys_s']}s C={cp['cpu_sys_s']}s")
            print(f"Peak RSS: A={ap['peak_rss_kb']}KB B={bp['peak_rss_kb']}KB C={cp['peak_rss_kb']}KB")
        for ep in ap["endpoints"]:
            ae, ce = ap["endpoints"][ep], cp["endpoints"][ep]
            if bp:
                be = bp["endpoints"][ep]
                print(f"{ep:25s} p50 A={ae['p50_ms']:6.2f} B={be['p50_ms']:6.2f} C={ce['p50_ms']:6.2f} | p95 A={ae['p95_ms']:6.2f} B={be['p95_ms']:6.2f} C={ce['p95_ms']:6.2f} | p99 A={ae['p99_ms']:6.2f} B={be['p99_ms']:6.2f} C={ce['p99_ms']:6.2f} | body {ae['wire_bytes']:6d}->{ce['wire_bytes']:6d}")
            else:
                print(f"{ep:25s} p50 A={ae['p50_ms']:6.2f} C={ce['p50_ms']:6.2f} | p95 A={ae['p95_ms']:6.2f} C={ce['p95_ms']:6.2f} | p99 A={ae['p99_ms']:6.2f} C={ce['p99_ms']:6.2f} | db A={ae['db_ms_p50']:5.1f} C={ce['db_ms_p50']:5.1f}")


if __name__ == "__main__":
    main()
