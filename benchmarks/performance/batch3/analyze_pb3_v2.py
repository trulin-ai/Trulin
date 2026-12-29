"""Pair-cluster statistical analysis for PB3 v2 no-intercept Chrome benchmarks."""

from __future__ import annotations

import json
import math
import random
import statistics
import sys
from collections import defaultdict
from pathlib import Path

_T95 = {1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706, 6: 2.4469}

METRICS = [
    "initial_js_count",
    "initial_js_transfer_bytes",
    "initial_js_decoded_bytes",
    "js_network_encoded_bytes",
    "server_asset_requests_during_load",
    "js_from_disk_cache",
    "js_from_memory_cache",
    "js_from_network",
    "app_ready_ms",
    "dcl_ms",
    "lcp_ms",
    "cls",
    "startup_longtask_blocking_ms",
    "used_js_heap_mb",
    "doc_nav_ready_ms",
]


def pct_linear(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    pos = (p / 100.0) * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(s) - 1)
    return round(s[lo] + (s[hi] - s[lo]) * (pos - lo), 4)


def cluster_boot_mean_ci(deltas: list[float], n_boot: int = 10000, seed: int = 20261228) -> list[float]:
    rng = random.Random(seed)
    k = len(deltas)
    means = [statistics.fmean([deltas[rng.randrange(k)] for _ in range(k)]) for _ in range(n_boot)]
    return [pct_linear(means, 2.5), pct_linear(means, 50.0), pct_linear(means, 97.5)]


def main() -> None:
    jsonl_path = Path(sys.argv[1])
    out_path = Path(sys.argv[2])
    rows = [json.loads(l) for l in jsonl_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    by_mode_var_pair = defaultdict(dict)
    pairs = sorted({r["pair"] for r in rows})
    modes = sorted({r["cache_mode"] for r in rows})
    for r in rows:
        by_mode_var_pair[(r["cache_mode"], r["variant"])][r["pair"]] = r

    report = {
        "total_samples": len(rows),
        "pairs": pairs,
        "cache_modes": modes,
        "quantile_method": "Type-7 linear interpolation",
        "bootstrap_method": "Pair-cluster bootstrap (10,000 resamples of n=6 trial pairs, seed=20261228)",
        "tbt_note": "startup_longtask_blocking_ms sums max(0, longtask.duration - 50) from navigation start to app_ready_ms; it is NOT standard Core Web Vitals FCP->TTI TBT.",
        "caveat": "Only n=6 independent pairs exist; intervals crossing zero do not prove equivalence or absence of regression.",
        "results": {},
    }

    for mode in modes:
        mode_res = {"metrics": {}, "flags": {}}
        b_rows = [by_mode_var_pair[(mode, "baseline")][p] for p in pairs]
        o_rows = [by_mode_var_pair[(mode, "optimized")][p] for p in pairs]
        mode_res["flags"] = {
            "baseline_doc_nav_failures": sum(1 for r in b_rows if r["doc_nav_failed"]),
            "optimized_doc_nav_failures": sum(1 for r in o_rows if r["doc_nav_failed"]),
            "baseline_doc_loaded_pdf_vendor": any(r["doc_loaded_pdf_vendor"] for r in b_rows),
            "optimized_doc_loaded_pdf_vendor": any(r["doc_loaded_pdf_vendor"] for r in o_rows),
            "baseline_doc_loaded_docx_vendor": any(r["doc_loaded_docx_vendor"] for r in b_rows),
            "optimized_doc_loaded_docx_vendor": any(r["doc_loaded_docx_vendor"] for r in o_rows),
            "baseline_page_errors": sum(r["page_errors"] for r in b_rows),
            "optimized_page_errors": sum(r["page_errors"] for r in o_rows),
        }
        print(f"\n=== CACHE MODE: {mode.upper()} (n={len(pairs)} pairs) ===")
        print(f"  FLAGS: {mode_res['flags']}")
        for m in METRICS:
            bv = [float(r[m]) for r in b_rows if r[m] is not None]
            ov = [float(r[m]) for r in o_rows if r[m] is not None]
            if len(bv) != len(pairs) or len(ov) != len(pairs):
                mode_res["metrics"][m] = {"incomplete": True, "base_n": len(bv), "opt_n": len(ov)}
                print(f"  {m:34s}: INCOMPLETE base_n={len(bv)} opt_n={len(ov)}")
                continue
            deltas = [round(o - b, 4) for b, o in zip(bv, ov)]
            mu = statistics.fmean(deltas)
            sd = statistics.stdev(deltas) if len(deltas) > 1 else 0.0
            t_crit = _T95.get(len(deltas) - 1, 1.96)
            half = t_crit * sd / math.sqrt(len(deltas))
            b_p50, o_p50 = pct_linear(bv, 50), pct_linear(ov, 50)
            pct = round(((o_p50 - b_p50) / b_p50) * 100.0, 2) if b_p50 else 0.0
            ci = cluster_boot_mean_ci(deltas)
            mode_res["metrics"][m] = {
                "baseline_p50": b_p50,
                "baseline_p95": pct_linear(bv, 95),
                "optimized_p50": o_p50,
                "optimized_p95": pct_linear(ov, 95),
                "delta_p50_pct": pct,
                "pair_deltas": deltas,
                "mean_delta": round(mu, 4),
                "t95_ci": [round(mu - half, 4), round(mu + half, 4)],
                "cluster_boot_mean_95ci": ci,
            }
            print(f"  {m:34s}: p50 {b_p50:10.2f} -> {o_p50:10.2f} ({pct:+6.2f}%) | mean_d={mu:+9.2f} boot95={ci}")
        report["results"][mode] = mode_res

    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
