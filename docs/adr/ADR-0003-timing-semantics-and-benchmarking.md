# ADR-0003: Request Timing Semantics and Reproducible Benchmarking

- **Status:** Accepted (Batch 1 Corrective Implementation — pending independent re-verification)
- **Date:** 2026-12-26
- **Related Findings:** `PB1-07`, `PB1-08`

## Context

The initial `Server-Timing` header emitted `db;dur=..., total;dur=...`, where `total` was measured around `call_next()` and could misrepresent streaming responses as complete duration rather than time to response start. Failed SQL attempts were also counted as completed `queries` inside `db_metrics_var`. Finally, Batch 0/1 benchmark raw samples were written to session scratch rather than preserved under `verify-artifacts/` with alternating baseline/optimized runs and populated audit/conflict tables.

## Decision

### 1. Explicit Response-Start Timing Semantics (`PB1-07`)
- Emit constant-shape, privacy-safe header:
  `Server-Timing: db_hdr;dur=XX.XX, resp_start;dur=YY.YY`
  - **`db_hdr`:** Cumulative SQLAlchemy cursor execution time for **completed** SQL statements observed in the active request context **up to response start**.
  - **`resp_start`:** Wall-clock duration from middleware entry until `call_next()` returns the response object (headers ready). Explicitly **not** complete streaming body duration.
- **Failed SQL separation:** `handle_error` pops the timing stack and records elapsed time into `db_err_ms` and `db_errors` internally (structured access log only), never into completed `queries`/`db_ms` or the public header (avoiding error-oracle leakage).
- **ContextVar isolation:** Each request allocates a fresh dict with `"active": True`. In `finally`, `db_stats["active"] = False` is set **before** `db_metrics_var.reset(token)`, ensuring even copied `ContextVar` references inside spawned background tasks cannot mutate completed request aggregates.
- **Access log clarity:** Retain `latency_ms` for compatibility alongside explicit `resp_start_ms`, `timing_boundary: "response_start"`, `db_hdr_ms`, `db_queries_hdr`, and `db_errors_hdr`.
- **Zero sensitive leakage:** No SQL text, bind parameters, request IDs, tenant IDs, or resource IDs ever appear in `Server-Timing`.

### 2. Reproducible Alternating Benchmark Protocol (`PB1-08`, updated 2026-12-27)
- Baseline source is extracted cleanly from the **pinned commit** `3718295332f9c1b8c192a724ea02f7ac0cca9ca5` (`git cat-file -e` + `git rev-parse`, fails closed unless `-AllowAlternativeBaseline` is explicitly supplied) into an isolated artifact directory — never mutating the working tree. Writes BOM-free `baseline_identity.json`.
- Each variant block executes in a fresh Python subprocess inside the disposable Docker test container against the exact same invocation-owned disposable PostgreSQL database (`TRULIN_DISPOSABLE_DB` + `current_database()` assertion).
- Pooled runs (`-PooledOnly`, `QueuePool(10, 20)`) alternate **`A → B → C → A → B → C`** (`N = 100` measured requests/endpoint/variant) so compression attribution (`B → C`) is separated from non-gzip changes (`A → B`).
- `compare_responses.py` performs **zero global field stripping** (`ENDPOINT_FIELD_NORMALIZATIONS = {}`), requires the exact `13` expected endpoint families, and passes `12/12` negative/positive self-test controls (`--self-test`). `summarize.py` fails closed on equivalence mismatch or `total_http_errors > 0`.
- Byte counts reported from `ASGITransport` `Content-Length` are **encoded response-body bytes**, not total network wire bytes (headers, framing, TCP/IP, TLS). `D_opt_no_timing` is **not** a clean no-instrumentation control.
- Synthetic seed (`20261226`) populates **non-empty** `DecisionEvaluation` rows (`60`) and `ConflictStatus.HUMAN_REVIEW_REQUIRED` rows (`15`) so `/v1/audit/logs` and `/v1/conflicts/pending` reflect real serialization workloads.
- Retain under `verify-artifacts/`: exact metadata, `pip_freeze.txt`, DB/pool class, source SHA-256 per variant, CPU user/sys seconds (includes warmups), peak RSS (process high-water), and raw per-request sample arrays (`samples_ms`).

## Consequences

- No ambiguity between response-start time and full stream duration.
- Failed SQL attempts and post-response background tasks never corrupt request timing metrics.
- Independent reviewers can audit and recompute every benchmark percentile directly from retained raw JSON artifacts.
