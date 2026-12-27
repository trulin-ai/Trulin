# Performance Batch 1 Targeted Acceptance Addendum

**Date:** 2026-12-27  
**Purpose:** Record founder decisions PB1-FD-01 and PB1-FD-02 and the independent standards assessment of HTTP content negotiation.  
**Implementation scope:** Documentation only. No middleware or test implementation was changed for this addendum.

## PB1-FD-01 — Gzip performance trade-off

The founder has accepted the documented gzip CPU and tail-latency trade-offs in principle in exchange for the measured reduction in encoded response-body size. Retain the existing gzip implementation, subject to independent security and correctness acceptance.

The performance trade-off alone is no longer an unresolved founder decision and must not by itself trigger another optimization cycle. This decision does not waive the remaining independent acceptance gates: auth freshness and browser regressions, compression security review, HTTP protocol tests, comparator correctness, reproducible benchmark evidence, and other findings in the independent audit still require their own acceptance. A material correctness or security defect remains actionable.

## PB1-FD-02 — Both-prohibited `Accept-Encoding`

### Standards assessment

[RFC 9110 §12.5.3](https://www.rfc-editor.org/rfc/rfc9110.html#section-12.5.3) defines `identity` as no content coding. It is acceptable by default except when the request explicitly excludes it with `identity;q=0`, or with `*;q=0` and no more-specific identity entry. A qvalue of zero means “not acceptable.” For a non-empty `Accept-Encoding` field where no available representation is acceptable, the origin server **SHOULD** send an unencoded representation unless identity is indicated as unacceptable.

When both gzip and identity are explicitly prohibited, the current Trulin middleware sends the identity representation and does not emit gzip. That is a deliberate compatibility override: it does not honor the client's stated coding preference. RFC 9110 does not impose a MUST-level requirement to return 406 in this case. Section 12.4.3 notes that a server may disregard a client's preference; section 15.5.7 defines 406 for a server that is unwilling to provide a default representation. Therefore, the current fallback is permitted as a server policy, but it is not strict content-negotiation behavior.

### Compatibility assessment

- The override preserves normal API success behavior for clients that send contradictory or unusually restrictive coding preferences. Clients that send standard browser `Accept-Encoding` values are not expected to encounter this edge case.
- A client that explicitly excludes both available codings may reject or mishandle the identity response. Returning 406 would communicate that no acceptable representation is available, but callers would need to handle an error for a request whose application resource itself may be valid.
- If strict behavior is selected, a bodyless 406 is the least ambiguous response: it avoids sending a representation using a coding the client rejected. A generated JSON error body would itself be identity-coded and could contradict the same preference.

### Security assessment

The current override never enables gzip in this case, so it does not create a compression-length side channel. Returning 406 instead would not materially improve confidentiality; it would change availability and protocol signaling for the affected request. Authorization, tenant scope, `Vary`, and cache controls remain separate requirements and are not relaxed by either choice.

### Independent recommendation

**Recommendation at the time:** retain the identity compatibility override for the Trulin API and describe it as non-strict negotiation. The founder subsequently approved this choice in PB1-FD-02 below.

### Earlier conditional implementation guidance (superseded by PB1-FD-02 approval)

- **If the founder retains the override:** no implementation correction is required by the standard alone. Keep the current live ASGI regression for both `gzip;q=0, identity;q=0` and `*;q=0`, asserting status, absence of `Content-Encoding`, exact identity body, and `Vary: Accept-Encoding`. Keep ADR-0002 explicit that this is not strict preference honoring.
- **If the founder chooses strict negotiation:** make a separately authorized corrective change that returns a bodyless 406 for the both-prohibited condition before response compression; add live tests for explicit identity exclusion, wildcard exclusion, and variants with a more-specific identity allowance. No such implementation change is authorized or made in this addendum.

## Acceptance status

At the time this assessment was first written, PB1-FD-01 resolved the performance trade-off question and PB1-FD-02 remained pending. The founder later approved both decisions in the final section below. Gzip remains subject to independent security and correctness acceptance. No unrelated security finding is closed; no implementation, orchestrator, Git, deployment, Batch 2–4, or spending authorization is implied.

## Final founder approvals and independent acceptance continuation (2026-12-27)

This section supersedes the earlier pending-decision wording above.

- **PB1-FD-01 — APPROVED.** Retain the existing gzip implementation and accept the documented CPU and tail-latency trade-offs in exchange for encoded response-body size reductions, subject to independent security and correctness acceptance. The trade-off alone is not grounds to reopen optimization.
- **PB1-FD-02 — APPROVED.** Retain the documented identity compatibility override when both gzip and identity are prohibited. This is an intentional non-strict negotiation policy. Do not introduce strict HTTP 406 behavior. Preserve the live ASGI regression coverage and explicit ADR-0002 description.

### Independent acceptance verdict

**HOLD — MATERIAL CORRECTIVE IMPLEMENTATION REQUIRED.** This is due to a PB1-F01 authorization freshness gap found by source inspection. The synchronous guard is invalidated by the primary workspace dropdown and organization-switch handlers, but other active-workspace transitions do not invalidate it before scheduling state changes: cross-tab `WORKSPACE_CHANGED` handling (`frontend/src/App.jsx:1164–1172`), browser history `popstate` (`:1315–1335`), and creation/automatic selection of a workspace (`:1483–1494`). These paths can leave already-started response continuations comparing against the old guard snapshot until React's passive effect runs. The response handlers also have post-JSON freshness checks that do not recheck the live workspace id. The retained E2E covers the dropdown and organization-switch routes, not these paths. This is a concrete stale protected-state write risk; it was not dynamically reproduced in this acceptance run. Corrective implementation and focused regressions are required before commit approval.

### Independent verification performed

- **Canonical disposable backend equivalent:** Direct Docker Compose verification used the uniquely named project `trulin-verify-pb1final2-20261227` and disposable database `trulin_test_fresh_2026122702`. Alembic upgrade/current/check completed successfully; the full non-E2E suite reported **1,619 passed, 10 skipped, 5 warnings, 5 subtests passed in 175.95s**, `PYTEST_EXIT=0`, and overall command exit `0`. The invocation-owned container, network, and volume were removed; `CLEANUP_EXIT=0`. The canonical PowerShell verifier itself was not invoked because host execution policy blocks it; no bypass was attempted.
- **Frontend:** `npm.cmd test` passed **19/19**; the Batch 1 helper tests passed **8/8**; `npm.cmd run build` exited `0` (1,908 modules; main bundle 432.42 kB raw / 96.56 kB gzip; existing large PDF vendor chunk advisory). These were independently executed in this acceptance continuation.
- **Comparator:** `compare_responses.py --self-test` passed **12/12** negative and positive controls, including nested and audit timestamp changes, tenant scope, record identity, pagination, ordering, status, omitted family, and all-13 identical responses.
- **Retained pooled benchmark evidence:** Independently reran the summarizer on retained raw artifacts. Baseline identity resolves and pins `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`; pooled `QueuePool(10,20)`, `N=100` per variant; A/B/C total **3,900 requests**, **0 HTTP errors**, B and C each **13/13** semantically equivalent endpoint families. This verifies retained evidence and recomputes its summaries; it is not a fresh benchmark execution. Gzip latency trade-offs remain accepted under PB1-FD-01.
- **Retained browser evidence:** The saved report says `all_passed=true`, covers late 200/401/403/404 responses, token replacement, UI sign-out, catalog revalidation counts `1→2→3`, and two-organization isolation. This remains historical implementation-run evidence, not an independently rerun browser test. The PowerShell browser runner was not invoked under the execution-policy restriction.
- **Compression and negotiation:** Independently inspected the allowlist, buffering/spill behavior, range/status/streaming bypasses, `Vary`, qvalue parser, and both-prohibited branch. The complete backend suite freshly passed the existing middleware and live ASGI regressions, including the approved identity override. No defect was found in the approved negotiation behavior. The 256 KiB staging cap is not a total-process-memory bound, as already documented; it is not by itself reopened as an optimization decision.
- **Integrity:** Worktree inventory is the original **38-path candidate plus the separately authorized new `docs/PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md`** (39 worktree paths total; 10 tracked modifications and 29 untracked paths). The edits to `docs/DEVELOPMENT_STATUS.md` are within the candidate and authorized documentation scope. Staged path count is **0**. `git diff --check` exited `0`. Protected component SHA-256 values remain `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8` and `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`. All three prior independent audit reports were hash-checked and preserved unchanged.

No application implementation or test files were changed during this acceptance continuation. `TR-014`, `TR-015`, `TR-018`, and `TR-019` remain open. No Git state operation, deployment, production database access, Batch 2–4 work, orchestrator integration, or paid operation occurred. **Exact next action:** make a narrowly scoped, separately authorized PB1-F01 correction that synchronously invalidates the guard on every active-workspace transition path and add regressions for cross-tab, browser history, and workspace creation; then rerun targeted browser and full acceptance checks. Until then, do not grant founder commit approval.
