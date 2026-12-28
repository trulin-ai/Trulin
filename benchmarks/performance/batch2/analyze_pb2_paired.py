"""Statistical analysis of paired PB2 benchmark samples.

Uses:
- Conventional Type-7 linear-interpolation quantiles (for even n, p50 averages
  the two central values).
- Explicit separation of:
  1. Descriptive pooled quantiles (NOT used for independent-sample inference).
  2. Paired inference across the n=6 independent trial pairs:
     - Student-t 95% CI on pair-level (opt - base) p50, p95, p99, db_p50, db_p95 differences.
     - Pair-cluster bootstrap (10,000 resamples of the 6 pairs with replacement,
       preserving baseline/optimized pairing and all requests within each selected
       pair) for mean & median of pair-level deltas and cluster-pooled delta quantiles.
- Explicit statistical caution: with only n=6 independent pairs, confidence
  intervals are wide, and intervals crossing zero do NOT prove equivalence or
  absence of regression.
"""

from __future__ import annotations

import json
import math
import random
import statistics
import sys
from collections import defaultdict
from pathlib import Path

# Two-sided 95% Student-t critical values by degrees of freedom (df = n_pairs - 1)
_T95 = {
    1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706,
    6: 2.4469, 7: 2.3646, 8: 2.3060, 9: 2.2622, 10: 2.2281,
}


def pct_linear(vals: list[float], p: float) -> float:
    """Conventional Type-7 linear interpolation quantile."""
    if not vals:
        return 0.0
    s = sorted(vals)
    if len(s) == 1:
        return round(s[0], 4)
    pos = (p / 100.0) * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(s) - 1)
    frac = pos - lo
    return round(s[lo] + (s[hi] - s[lo]) * frac, 4)


def summarize(vals: list[float]) -> dict[str, float]:
    return {
        "n": len(vals),
        "mean": round(statistics.fmean(vals), 4),
        "sd": round(statistics.stdev(vals), 4) if len(vals) > 1 else 0.0,
        "p50": pct_linear(vals, 50),
        "p95": pct_linear(vals, 95),
        "p99": pct_linear(vals, 99),
        "min": round(min(vals), 4),
        "max": round(max(vals), 4),
    }


def paired_t_summary(pair_deltas: list[float]) -> dict[str, object]:
    n = len(pair_deltas)
    df = n - 1
    t_crit = _T95.get(df, 1.96)
    mean_d = statistics.fmean(pair_deltas)
    sd_d = statistics.stdev(pair_deltas) if df > 0 else 0.0
    half_ci = t_crit * (sd_d / math.sqrt(n)) if df > 0 else 0.0
    med_d = pct_linear(pair_deltas, 50)
    return {
        "n_pairs": n,
        "df": df,
        "t_crit_95": t_crit,
        "mean_ms": round(mean_d, 4),
        "median_ms": round(med_d, 4),
        "sd_ms": round(sd_d, 4),
        "t95_ci_ms": [round(mean_d - half_ci, 4), round(mean_d + half_ci, 4)],
        "pairs_opt_higher": sum(1 for d in pair_deltas if d > 0),
        "pairs_opt_lower": sum(1 for d in pair_deltas if d < 0),
        "pairs_equal": sum(1 for d in pair_deltas if d == 0),
    }


def pair_cluster_bootstrap(
    pair_clusters: list[tuple[list[float], list[float], float, float]],
    *,
    n_boot: int = 10000,
    seed: int = 20261228,
) -> dict[str, list[float]]:
    """Resample entire trial pairs (base_vals, opt_vals, pair_d_p50, pair_d_p95) with replacement."""
    rng = random.Random(seed)
    k = len(pair_clusters)
    mean_d_p50, med_d_p50 = [], []
    mean_d_p95, med_d_p95 = [], []
    pooled_d_p50, pooled_d_p95 = [], []

    for _ in range(n_boot):
        chosen = [pair_clusters[rng.randrange(k)] for _ in range(k)]
        d50 = [c[2] for c in chosen]
        d95 = [c[3] for c in chosen]
        mean_d_p50.append(statistics.fmean(d50))
        med_d_p50.append(pct_linear(d50, 50))
        mean_d_p95.append(statistics.fmean(d95))
        med_d_p95.append(pct_linear(d95, 50))
        b_pool: list[float] = []
        o_pool: list[float] = []
        for b_vals, o_vals, _, _ in chosen:
            b_pool.extend(b_vals)
            o_pool.extend(o_vals)
        pooled_d_p50.append(pct_linear(o_pool, 50) - pct_linear(b_pool, 50))
        pooled_d_p95.append(pct_linear(o_pool, 95) - pct_linear(b_pool, 95))

    def _ci(arr: list[float]) -> list[float]:
        return [pct_linear(arr, 2.5), pct_linear(arr, 50.0), pct_linear(arr, 97.5)]

    return {
        "n_boot": [n_boot],
        "seed": [seed],
        "mean_pair_delta_p50_95ci_ms": _ci(mean_d_p50),
        "median_pair_delta_p50_95ci_ms": _ci(med_d_p50),
        "mean_pair_delta_p95_95ci_ms": _ci(mean_d_p95),
        "median_pair_delta_p95_95ci_ms": _ci(med_d_p95),
        "cluster_pooled_delta_p50_95ci_ms": _ci(pooled_d_p50),
        "cluster_pooled_delta_p95_95ci_ms": _ci(pooled_d_p95),
    }


def main() -> None:
    jsonl_path = Path(sys.argv[1])
    out_path = Path(sys.argv[2])
    rows = [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    by_ep_var_pair: dict[tuple[str, str, int], list[dict]] = defaultdict(list)
    by_ep_var: dict[tuple[str, str], list[dict]] = defaultdict(list)
    endpoints = sorted({r["endpoint"] for r in rows})
    pairs = sorted({r["pair"] for r in rows})

    for r in rows:
        by_ep_var_pair[(r["endpoint"], r["variant"], r["pair"])].append(r)
        by_ep_var[(r["endpoint"], r["variant"])].append(r)

    report: dict = {
        "pairs_included": pairs,
        "n_pairs": len(pairs),
        "total_samples": len(rows),
        "quantile_method": "Type-7 linear interpolation",
        "bootstrap_method": "Pair-cluster bootstrap (resampling whole paired trials with replacement; preserves baseline/optimized pairing and within-run dependence)",
        "inference_caveat": (
            f"Only n={len(pairs)} independent paired trials exist, producing wide confidence intervals "
            "and sensitivity to individual trial spikes (including pair 2, retained in every statistic). "
            "Confidence intervals crossing zero do NOT prove equivalence or absence of regression."
        ),
        "endpoints": {},
    }

    for ep in endpoints:
        per_pair = []
        d_p50, d_p95, d_p99 = [], [], []
        d_db_p50, d_db_p95 = [], []
        clusters = []

        for p in pairs:
            b_rows = by_ep_var_pair[(ep, "baseline", p)]
            o_rows = by_ep_var_pair[(ep, "optimized", p)]
            b_ok = [r for r in b_rows if r["status_code"] == 200 and not r["timed_out"] and not r["error"]]
            o_ok = [r for r in o_rows if r["status_code"] == 200 and not r["timed_out"] and not r["error"]]
            b_lat = [r["elapsed_ms"] for r in b_ok]
            o_lat = [r["elapsed_ms"] for r in o_ok]
            bs = summarize(b_lat)
            os_ = summarize(o_lat)
            bdb = summarize([r["db_ms"] for r in b_ok])
            odb = summarize([r["db_ms"] for r in o_ok])
            dp50 = round(os_["p50"] - bs["p50"], 4)
            dp95 = round(os_["p95"] - bs["p95"], 4)
            dp99 = round(os_["p99"] - bs["p99"], 4)
            ddbp50 = round(odb["p50"] - bdb["p50"], 4)
            ddbp95 = round(odb["p95"] - bdb["p95"], 4)
            d_p50.append(dp50)
            d_p95.append(dp95)
            d_p99.append(dp99)
            d_db_p50.append(ddbp50)
            d_db_p95.append(ddbp95)
            clusters.append((b_lat, o_lat, dp50, dp95))
            per_pair.append({
                "pair": p,
                "first_variant": "baseline" if b_rows[0]["run_order"] < o_rows[0]["run_order"] else "optimized",
                "baseline": {**bs, "db_p50": bdb["p50"], "db_p95": bdb["p95"], "db_p99": bdb["p99"], "queries": sorted({r["query_count"] for r in b_ok}), "failures": len(b_rows) - len(b_ok), "timeouts": sum(1 for r in b_rows if r["timed_out"])},
                "optimized": {**os_, "db_p50": odb["p50"], "db_p95": odb["p95"], "db_p99": odb["p99"], "queries": sorted({r["query_count"] for r in o_ok}), "failures": len(o_rows) - len(o_ok), "timeouts": sum(1 for r in o_rows if r["timed_out"])},
                "delta_p50_ms": dp50,
                "delta_p50_pct": round((dp50 / bs["p50"]) * 100.0, 2) if bs["p50"] else 0.0,
                "delta_p95_ms": dp95,
                "delta_p95_pct": round((dp95 / bs["p95"]) * 100.0, 2) if bs["p95"] else 0.0,
                "delta_p99_ms": dp99,
                "delta_p99_pct": round((dp99 / bs["p99"]) * 100.0, 2) if bs["p99"] else 0.0,
                "delta_db_p50_ms": ddbp50,
                "delta_db_p95_ms": ddbp95,
                "snapshot_equal": ({r["sha256_canonical"] for r in b_ok} == {r["sha256_canonical"] for r in o_ok}),
            })

        b_all = [r for r in by_ep_var[(ep, "baseline")] if r["status_code"] == 200 and not r["timed_out"] and not r["error"]]
        o_all = [r for r in by_ep_var[(ep, "optimized")] if r["status_code"] == 200 and not r["timed_out"] and not r["error"]]
        b_sum = summarize([r["elapsed_ms"] for r in b_all])
        o_sum = summarize([r["elapsed_ms"] for r in o_all])
        b_db_sum = summarize([r["db_ms"] for r in b_all])
        o_db_sum = summarize([r["db_ms"] for r in o_all])

        cluster_boot = pair_cluster_bootstrap(clusters, n_boot=10000, seed=20261228)

        report["endpoints"][ep] = {
            "per_pair": per_pair,
            "descriptive_pooled": {
                "note": "Descriptive summary across all 600 requests per variant; requests within a trial are not independent.",
                "baseline": {**b_sum, "db_p50": b_db_sum["p50"], "db_p95": b_db_sum["p95"], "db_p99": b_db_sum["p99"], "queries": sorted({r["query_count"] for r in b_all}), "raw_bytes": sorted({r["raw_bytes"] for r in b_all}), "wire_bytes": sorted({r["wire_bytes"] for r in b_all}), "failures": len(by_ep_var[(ep, "baseline")]) - len(b_all), "timeouts": sum(1 for r in by_ep_var[(ep, "baseline")] if r["timed_out"])},
                "optimized": {**o_sum, "db_p50": o_db_sum["p50"], "db_p95": o_db_sum["p95"], "db_p99": o_db_sum["p99"], "queries": sorted({r["query_count"] for r in o_all}), "raw_bytes": sorted({r["raw_bytes"] for r in o_all}), "wire_bytes": sorted({r["wire_bytes"] for r in o_all}), "failures": len(by_ep_var[(ep, "optimized")]) - len(o_all), "timeouts": sum(1 for r in by_ep_var[(ep, "optimized")] if r["timed_out"])},
                "pooled_delta_p50_ms": round(o_sum["p50"] - b_sum["p50"], 4),
                "pooled_delta_p50_pct": round(((o_sum["p50"] - b_sum["p50"]) / b_sum["p50"]) * 100.0, 2) if b_sum["p50"] else 0.0,
                "pooled_delta_p95_ms": round(o_sum["p95"] - b_sum["p95"], 4),
                "pooled_delta_p95_pct": round(((o_sum["p95"] - b_sum["p95"]) / b_sum["p95"]) * 100.0, 2) if b_sum["p95"] else 0.0,
                "pooled_delta_p99_ms": round(o_sum["p99"] - b_sum["p99"], 4),
                "pooled_delta_p99_pct": round(((o_sum["p99"] - b_sum["p99"]) / b_sum["p99"]) * 100.0, 2) if b_sum["p99"] else 0.0,
                "pooled_delta_db_p50_ms": round(o_db_sum["p50"] - b_db_sum["p50"], 4),
                "pooled_delta_db_p95_ms": round(o_db_sum["p95"] - b_db_sum["p95"], 4),
                "snapshot_equal": ({r["sha256_canonical"] for r in b_all} == {r["sha256_canonical"] for r in o_all}),
                "baseline_snapshots": sorted({r["sha256_canonical"] for r in b_all}),
                "optimized_snapshots": sorted({r["sha256_canonical"] for r in o_all}),
            },
            "paired_inference": {
                "pair_deltas_p50_ms": d_p50,
                "pair_deltas_p95_ms": d_p95,
                "pair_deltas_p99_ms": d_p99,
                "p50": paired_t_summary(d_p50),
                "p95": paired_t_summary(d_p95),
                "p99": paired_t_summary(d_p99),
                "db_p50": paired_t_summary(d_db_p50),
                "db_p95": paired_t_summary(d_db_p95),
                "pair_cluster_bootstrap": cluster_boot,
            },
        }

    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    for ep, data in report["endpoints"].items():
        dp = data["descriptive_pooled"]
        pi = data["paired_inference"]
        cb = pi["pair_cluster_bootstrap"]
        print(f"=== {ep} ===")
        print(f"  DESCRIPTIVE POOLED (n=600 each, not independent): p50 {dp['baseline']['p50']} -> {dp['optimized']['p50']} ({dp['pooled_delta_p50_ms']:+.4f}ms / {dp['pooled_delta_p50_pct']:+.2f}%) | p95 {dp['baseline']['p95']} -> {dp['optimized']['p95']} ({dp['pooled_delta_p95_ms']:+.4f}ms / {dp['pooled_delta_p95_pct']:+.2f}%) | p99 {dp['baseline']['p99']} -> {dp['optimized']['p99']} | eq={dp['snapshot_equal']}")
        print(f"  PAIRED p50 (n=6): deltas={pi['pair_deltas_p50_ms']} | mean={pi['p50']['mean_ms']:+.4f} t95={pi['p50']['t95_ci_ms']} | cluster_boot_mean95={cb['mean_pair_delta_p50_95ci_ms']} cluster_boot_med95={cb['median_pair_delta_p50_95ci_ms']} cluster_pooled95={cb['cluster_pooled_delta_p50_95ci_ms']}")
        print(f"  PAIRED p95 (n=6): deltas={pi['pair_deltas_p95_ms']} | mean={pi['p95']['mean_ms']:+.4f} t95={pi['p95']['t95_ci_ms']} | cluster_boot_mean95={cb['mean_pair_delta_p95_95ci_ms']} cluster_boot_med95={cb['median_pair_delta_p95_95ci_ms']} cluster_pooled95={cb['cluster_pooled_delta_p95_95ci_ms']}")
        print(f"  PAIRED p99 (n=6): deltas={pi['pair_deltas_p99_ms']} | mean={pi['p99']['mean_ms']:+.4f} t95={pi['p99']['t95_ci_ms']}")
        for pp in data["per_pair"]:
            print(f"    pair {pp['pair']} (first={pp['first_variant']:9s}): p50 {pp['baseline']['p50']:6.2f}->{pp['optimized']['p50']:6.2f} ({pp['delta_p50_ms']:+6.2f}) | p95 {pp['baseline']['p95']:6.2f}->{pp['optimized']['p95']:6.2f} ({pp['delta_p95_ms']:+6.2f}) | p99 {pp['baseline']['p99']:6.2f}->{pp['optimized']['p99']:6.2f} ({pp['delta_p99_ms']:+6.2f})")


if __name__ == "__main__":
    main()
