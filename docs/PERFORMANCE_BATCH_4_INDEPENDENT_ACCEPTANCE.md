# Performance Batch 4 - Independent Acceptance

**Verdict: PASS — READY FOR FOUNDER COMMIT APPROVAL.** Baseline `HEAD` is `cdf489fe804589c6dfa96be41affa581bf12a721`; parent is accepted PB3 commit `194cd0909cdabe554a414b2fa155da73fa31a8bb`. PB4 changes remain unstaged. This is a targeted final review; the reviewer did not modify or execute application code, tests, a benchmark, a database, or Docker operations.

## Authorization correction

The retained pre-fix reproduction records a viewer receiving `403` from `/v1/hitl/summary` while `/v1/context/bootstrap` returned a pending count of `1`, including an escalation from a different workspace. The corrected bootstrap checks `DECISIONS_AUDIT` before constructing or executing the protected HITL count. Without that permission, it omits `pending_hitl_count` and omits that name from `available_sections`; it does not return a fabricated zero.

For authorized callers, bootstrap reuses `hitl._tickets(db, scope)`, the same organization and workspace visible-decision predicate used by `/v1/hitl/summary`, and filters exact status `PENDING`, matching the summary semantics. The persisted fixture covers an in-scope pending ticket, approved ticket, other-workspace tickets, an unbound decision, lowercase legacy status, a second organization, an unauthorized viewer/developer, a workspace-restricted auditor, and an empty workspace. It asserts exact parity with `/v1/hitl/summary`, restricted-workspace rejection, empty counts, and auth failures. The original defect and its cross-workspace aspect are directly covered.

The additional aggregate gates match the role permission matrix: `claims_lifecycle` is calculated only for `CLAIMS_READ`, and `pending_conflicts_count` only for `CONFLICTS_READ`; each field is added to `available_sections` only when returned. The registered roles that have `SOURCES_READ` also currently have both read permissions, so the integration fixture exercises unavailable HITL fields while static inspection confirms the other gates. Documents and sources remain available under the endpoint's required `SOURCES_READ`. `sources_count` now counts `workspace_sources(db, scope)`, which excludes inactive/deleted sources and sources spanning inaccessible folders. `Cache-Control: private, no-store` remains on the response.

## Corrected c=8 evidence

Baseline identity matches the pinned `HEAD` above. Corrected source identity is retained as `EXEC_SOURCE_SHA256=0F7CB3684180B89C4B5CA2852C706DA0A3F887D75C5443141FC3859FAE2F15C1`; the changed context source hash is `BFDCD55C8F488B3DEE719DBDF8B6FCC7507DCA066C9A071D3E3FB3160A83ED89`. The retained run is explicitly reported as the pinned baseline versus the final PB4 source.

The paired harness uses one shared seeded disposable PostgreSQL 16 database, identical 2 CPU / 2 GB container limits, `APP_ENV=staging`, `AsyncAdaptedQueuePool(pool_size=10, max_overflow=20)`, request URL/auth/workspace, `Accept-Encoding: gzip`, 8-request warm-up, concurrency 8, and 64 measured requests for each run. Pair order alternates baseline/optimized then optimized/baseline. All 12 trial summaries and all 768 raw request rows are retained. Reviewer inspection and recomputation confirmed 768 HTTP 200 samples, zero errors, zero timeouts, 12 trials of 64 samples, and optimization wins for throughput and p50 in each of six pairs. Peak checked-out connections were 7 in every trial.

The percentile calculation is Type-7 linear interpolation. Reported values are medians of six per-trial metrics, not pooled-request percentiles. Pair-cluster bootstrap resamples the six paired differences 10,000 times with seed `20261229`. The predeclared material-regression thresholds are an RPS mean-difference 95% CI upper bound below -10% of baseline median (`-2.796 rps`), or p50 mean-difference CI lower bound above +15% of baseline median (`+42.388 ms`). Neither threshold was crossed. The reviewer independently recomputed all trial p50/p95/p99 values, six paired medians, and bootstrap mean/median intervals from the raw and trial files; all matched the retained summary.

| Metric (median trial value) | Baseline | Optimized | Change |
| --- | ---: | ---: | ---: |
| Throughput | 27.960 rps | 54.925 rps | +96.44% |
| p50 | 282.586 ms | 127.633 ms | -54.83% |
| p95 | 472.051 ms | 249.802 ms | -47.08% |
| Database p50 | 186.988 ms | 80.320 ms | -57.05% |
| RSS after trial | 160.520 MB | 131.365 MB | -18.16% |

The run-order throughput shift is real in the retained values: early pairs ran at lower absolute rates than later pairs, and its cause is unidentified. No host-jitter cause is claimed. The relative c=8 regression is resolved by the paired evidence: all six within-pair comparisons improve, and the paired throughput and p50 bootstrap intervals point toward improvement. The p50 Student t interval includes zero; that does not establish equivalence.

Payload reduction is deterministic for the compared list semantics: each baseline response is `1,710,301 B` uncompressed; the optimized response is `70,351 B` raw and `3,401 B` gzip. The intentional difference is removal of large version bodies from list responses. These byte counts do not depend on timing inference. The optimized bootstrap was measured in all six optimized trials: median p50 `55.513 ms`, range `46.544-98.340 ms`; its admin pending count matched `/v1/hitl/summary` at `1`, and the viewer field was absent.

## Final verification and evidence provenance

- The retained canonical backend run reports `1,674 passed, 0 failed, 10 skipped, 6 warnings, 5 subtests passed`; collection reports 1,684 nodes. These are inspected retained execution results, not a suite rerun during this acceptance.
- Retained migrations report head `j7e3f4a5b6c8` and `No new upgrade operations detected.`
- The 13 correction source/artifact SHA-256 entries in Section 6.3 were independently recomputed and all matched. The retained final source fingerprint reports 420 executable source files; the fingerprint itself and test inventory hash were inspected.
- Frontend diff is empty. Protected component hashes match the Section 6.3 values: `CandidateApprovalsStudio.jsx` `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`; `PatternApprovalBoard.jsx` `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`.
- Zero staged files. All three untracked superseded PB3 scripts are present. Retained Docker cleanup reports zero matches for containers, networks, volumes, and images, with exit 0. `git diff --check` exited 0 (Git prints existing LF/CRLF normalization warnings).
- Accepted PB3 frontend evidence (`54/54` tests, 1,911-module build, 241.48 kB raw / 61.59 kB gzip entry) and unaffected PB4 evidence are reused. The reviewer independently inspected source/tests/artifacts and recomputed the c=8 summaries; no application test suite was executed.

The pre-existing raw DOCX preview MIME/disposition limitation remains in the product qualification backlog. No previously accepted PB2/PB3 finding is reopened.
