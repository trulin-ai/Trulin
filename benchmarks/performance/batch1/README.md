# Trulin Performance Batch 1 — Durable Benchmark Infrastructure

Version-controlled, reproducible benchmark harness for **Performance Batch 1** (`PB1-R02`, `PB1-R03`, `PB1-R04`, `PB1-R05`).

## Files

- `dataset.py`: Deterministic synthetic dataset seeder (`seed=20261226`), including `15` `HUMAN_REVIEW_REQUIRED` conflicts and `60` `DecisionEvaluation` rows. Enforces `TRULIN_DISPOSABLE_DB` (`trulin_test_*`) and verifies PostgreSQL `current_database()`.
- `compare_responses.py`: Strict endpoint-specific semantic equivalence comparator across the exact 13 required benchmark endpoint families (`--self-test` runs the 12-case negative/positive control). Zero global field stripping (`ENDPOINT_FIELD_NORMALIZATIONS = {}`).
- `benchmark.py`: Runs isolated variants (`A_baseline`, `B_opt_no_gzip`, `C_opt_gzip`, `D_opt_no_timing`) under `NullPool` and `QueuePool(10, 20)` (`A/B/C` pooled alternating `ap1 -> bp1 -> cp1 -> ap2 -> bp2 -> cp2`), plus a real TCP loopback `uvicorn` probe. Note: `D_opt_no_timing` disables `db_metrics_var` collection only and is **not** a clean no-instrumentation control.
- `memory_profile.py`: Characterizes `SelectiveGZipMiddleware` allocations at concurrency `1, 5, 10, 20`. Note: `tracemalloc` excludes native zlib allocations, and `ru_maxrss` is a process high-water metric.
- `summarize.py`: Recomputes `p50`/`p95`/`p99`/mean/DB/query/encoded response-body byte metrics from raw JSON blocks, prints `baseline_identity`, validates strict `13/13` semantic equivalence, and fails closed on `total_http_errors > 0`.
- `run.ps1`: Fail-closed PowerShell orchestrator pinned to `3718295332f9c1b8c192a724ea02f7ac0cca9ca5` (`-AllowAlternativeBaseline` required to override), `-PooledOnly`, `-VerifyBaselinePinOnly`, Docker collision refusal, BOM-free `baseline_identity.json`, cleanup in `finally`, and automatic deletion of ephemeral JWT files.

## Dependencies

Uses the repository's existing test container image (`backend/Dockerfile.test`, `backend/requirements.txt`, `backend/constraints-test.txt`). No additional packages required.

## Reproduction Command

```powershell
.\benchmarks\performance\batch1\run.ps1
```

## Negative-Control Check (No Docker Needed)

```powershell
python benchmarks/performance/batch1/compare_responses.py --self-test
```

## Evidence Retention & Hygiene

- Generated raw JSONs, logs, and reports write to `verify-artifacts/` (Git-ignored by policy).
- Ephemeral `dataset_meta.token` and extracted `baseline_src/` are deleted immediately in `finally`.
- Never commit databases, credentials, JWTs, or raw screenshots.

## Proposed Acceptance Thresholds (For Founder Review)

| Metric | Proposed Threshold | Rationale |
|---|---|---|
| Semantic equivalence | 100% identical across all 13 endpoints | Zero functional or tenant-scope drift allowed |
| Error rate | `0` unexpected non-200 responses | Correctness gate |
| Eligible large JSON wire savings | `>= 75%` reduction | Primary payload transfer objective |
| Non-compression CPU/DB regression | `<= 5%` p50, `<= 10%` p95 (pooled) | Absorbs minor timing/noise without hiding regressions |
| Compression trade-off (gzip enabled) | `<= 8 ms` p50 CPU cost on ~70 KB JSON | Net win on any connection slower than ~70 Mbps |
| Staging buffer cap | `<= 256 KiB` per request (`body_chunks`) | Caps staging only; not a global RSS bound |
