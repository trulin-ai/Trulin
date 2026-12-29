"""Pair-level and pair-cluster bootstrap analyzer for PB4 FIX 2 c=8 benchmark.

Material-regression threshold (defined prior to evaluating final results):
- Throughput regression if pair-cluster bootstrap 95% CI upper bound for
  (optimized - baseline) RPS lies below -10% of baseline median trial RPS, OR
- Latency regression if pair-cluster bootstrap 95% CI lower bound for
  (optimized - baseline) p50_ms lies above +15% of baseline median trial p50_ms.
Note: with n=6 independent pairs, a 95% CI spanning zero does NOT prove equivalence.
"""

from __future__ import annotations

import json
import math
import random
import statistics
import sys
from pathlib import Path


def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    k = (len(s) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def pair_cluster_bootstrap(deltas: list[float], resamples: int = 10000, seed: int = 20261229) -> dict:
    rng = random.Random(seed)
    n = len(deltas)
    means = []
    meds = []
    for _ in range(resamples):
        draw = [deltas[rng.randrange(n)] for _ in range(n)]
        means.append(statistics.fmean(draw))
        meds.append(statistics.median(draw))
    return {
        "mean_95ci": [round(pct(means, 2.5), 3), round(pct(means, 50.0), 3), round(pct(means, 97.5), 3)],
        "median_95ci": [round(pct(meds, 2.5), 3), round(pct(meds, 50.0), 3), round(pct(meds, 97.5), 3)],
    }


def main() -> None:
    art_dir = Path(sys.argv[1])
    trials = [json.loads(line) for line in (art_dir / "trial_summaries.jsonl").read_text().splitlines() if line.strip()]
    samples = [json.loads(line) for line in (art_dir / "raw_c8_samples.jsonl").read_text().splitlines() if line.strip()]

    by_pair: dict[int, dict[str, dict]] = {}
    for t in trials:
        by_pair.setdefault(t["pair"], {})[t["variant"]] = t
    pair_ids = sorted(by_pair.keys())

    # Pooled descriptive stats (non-independent requests; descriptive only)
    pooled = {}
    for v in ("baseline", "optimized"):
        vs = [s["wall_ms"] for s in samples if s["variant"] == v and s["status"] == 200]
        pooled[v] = {
            "n_requests": len(vs),
            "p50_ms": round(pct(vs, 50), 3),
            "p95_ms": round(pct(vs, 95), 3),
            "p99_ms": round(pct(vs, 99), 3),
        }

    metrics = ("rps", "p50_ms", "p95_ms", "p99_ms", "db_p50_ms", "rss_after_mb")
    paired = {}
    for m in metrics:
        b_vals = [float(by_pair[p]["baseline"][m]) for p in pair_ids]
        o_vals = [float(by_pair[p]["optimized"][m]) for p in pair_ids]
        deltas = [round(o - b, 3) for b, o in zip(b_vals, o_vals)]
        mean_d = statistics.fmean(deltas)
        sd_d = statistics.stdev(deltas) if len(deltas) > 1 else 0.0
        # t_crit for df=5 (two-sided 95%) = 2.5706
        t_crit = 2.5706 if len(deltas) == 6 else 1.96
        half = t_crit * sd_d / math.sqrt(len(deltas)) if len(deltas) > 0 else 0.0
        boot = pair_cluster_bootstrap(deltas)
        b_med = statistics.median(b_vals)
        o_med = statistics.median(o_vals)
        paired[m] = {
            "baseline_values": b_vals,
            "optimized_values": o_vals,
            "pair_deltas_opt_minus_base": deltas,
            "baseline_median_of_trials": round(b_med, 3),
            "optimized_median_of_trials": round(o_med, 3),
            "median_delta_pct": round(((o_med - b_med) / b_med) * 100.0, 2) if b_med else 0.0,
            "mean_delta": round(mean_d, 3),
            "t95_ci": [round(mean_d - half, 3), round(mean_d + half, 3)],
            "cluster_boot": boot,
        }

    # Evaluate pre-defined material regression threshold
    base_rps_med = paired["rps"]["baseline_median_of_trials"]
    base_p50_med = paired["p50_ms"]["baseline_median_of_trials"]
    rps_thresh = -0.10 * base_rps_med
    p50_thresh = 0.15 * base_p50_med
    rps_regressed = paired["rps"]["cluster_boot"]["mean_95ci"][2] < rps_thresh
    p50_regressed = paired["p50_ms"]["cluster_boot"]["mean_95ci"][0] > p50_thresh

    opt_boot = [t["bootstrap_metrics"] for t in trials if t["variant"] == "optimized" and t.get("bootstrap_metrics")]
    bs_p50s = [b["p50_ms"] for b in opt_boot]

    summary = {
        "n_pairs": len(pair_ids),
        "pairs": pair_ids,
        "total_measured_requests": len(samples),
        "total_errors": sum(t["errors"] for t in trials),
        "total_timeouts": sum(t["timeouts"] for t in trials),
        "quantile_method": "Type-7 linear interpolation",
        "bootstrap_method": "Pair-cluster bootstrap (10,000 resamples of n=6 pairs, seed=20261229)",
        "material_regression_threshold": {
            "rps_mean_95ci_upper_below": round(rps_thresh, 3),
            "p50_ms_mean_95ci_lower_above": round(p50_thresh, 3),
            "rps_material_regression_detected": rps_regressed,
            "p50_material_regression_detected": p50_regressed,
        },
        "pooled_descriptive_only": pooled,
        "paired_inference": paired,
        "refreshed_bootstrap_summary": {
            "trials": len(bs_p50s),
            "p50_ms_median": round(statistics.median(bs_p50s), 3) if bs_p50s else None,
            "p50_ms_range": [min(bs_p50s), max(bs_p50s)] if bs_p50s else None,
            "sample": opt_boot[-1] if opt_boot else None,
        },
        "caveat": "With n=6 independent pairs, confidence intervals spanning zero do NOT prove performance equivalence.",
    }
    out_file = art_dir / "paired_c8_summary.json"
    out_file.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps({
        "n_pairs": summary["n_pairs"],
        "total_errors": summary["total_errors"],
        "rps_base_med": base_rps_med,
        "rps_opt_med": paired["rps"]["optimized_median_of_trials"],
        "rps_delta_pct": paired["rps"]["median_delta_pct"],
        "rps_boot_mean_95ci": paired["rps"]["cluster_boot"]["mean_95ci"],
        "p50_base_med": base_p50_med,
        "p50_opt_med": paired["p50_ms"]["optimized_median_of_trials"],
        "p50_delta_pct": paired["p50_ms"]["median_delta_pct"],
        "p50_boot_mean_95ci": paired["p50_ms"]["cluster_boot"]["mean_95ci"],
        "material_regression": rps_regressed or p50_regressed,
        "bootstrap_p50_med_ms": summary["refreshed_bootstrap_summary"]["p50_ms_median"],
    }, indent=2))


if __name__ == "__main__":
    main()
