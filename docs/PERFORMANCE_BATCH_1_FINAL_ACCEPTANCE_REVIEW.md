# Trulin Performance Batch 1 Final Acceptance Review

**Review date:** 2026-12-26  
**Scope:** Independent corrective-source review, locally executable frontend/backend unit regressions, retained-artifact audit, and repository integrity. Application and existing test files were not edited.

## 1. Executive verdict

**HOLD — ENVIRONMENTAL OR EVIDENCE BLOCKER**

The corrective source materially addresses the original cache and compression defects. Frontend checks and non-database compression regressions pass, and the saved benchmark statistics recompute exactly from 2,600 retained samples. This review cannot accept the checkpoint because Docker Engine access is denied, so the canonical disposable-PostgreSQL verifier and required authenticated Chrome run could not be repeated. The saved browser report marks the delayed-logout scenario passed while also recording `delayed_fulfilled: false`; it did not prove delivery of a late response or click the UI Sign Out action. The retained benchmark files are Git-ignored and do not establish response-body semantic equivalence. A 256 KiB staging cap is present, but the claimed 25 MiB per-100-request memory bound does not account for temporary join/compression copies.

No commit or production authorization is granted. TR-014, TR-015, TR-018, and TR-019 remain open.

## 2. Repository baseline and manifest

- Repository: `B:\Trulin`; branch `main`; HEAD `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`.
- Staged files: 0.
- Before adding this final review deliverable, `git status --short --branch --untracked-files=all` showed 8 modified paths and 14 untracked paths: exactly 22 proposed implementation/evidence files. Adding this requested review creates a 23rd current worktree path (8 modified + 15 untracked). The grouped porcelain display discrepancy is the untracked `docs/adr/` directory when untracked expansion is omitted. This review deliverable is separately listed and is not part of the original 22-file corrective manifest.
- Protected hashes match the requested values and corrective report:
  - `frontend/src/components/CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`
  - `frontend/src/components/PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`
- The original independent review remains unchanged relative to the hash recorded in the backend verification source manifest (`EBC9F8B51C104221A7FA9C7A1DCB4F7CC74EE31E870965B79813BA6CEA69C574`).
- `git diff --check`: exit 0. `git fsck --no-reflogs --full`: no corruption or missing objects reported; dangling historical objects were reported and left untouched.
- Current executable Python source hashes independently recompute to the optimized benchmark identity: 301 files, `AD8DF5AE3452A7F1CD1C394D59FD64A7DD413DBD1A7F249A129EF549139AB0A0`. The archived baseline snapshot recomputes to 300 files, `A7AB52807B893A67B49F2B3ED41D5AF698AD043283CB58D5B1EDBFCDA32F5BCD`.

### Exact proposed 22-file manifest

```text
backend/app/api/v1/documents.py
backend/app/api/v1/sources.py
backend/app/core/perf_middleware.py
backend/app/db/database.py
backend/app/db/repositories/claim_repository.py
backend/app/main.py
backend/tests/unit/test_performance_batch1.py
docs/DEVELOPMENT_STATUS.md
docs/PERFORMANCE_BASELINE.md
docs/PERFORMANCE_BATCH_1.md
docs/PERFORMANCE_BATCH_1_CORRECTIVE_REGISTER.md
docs/PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md
docs/PERFORMANCE_OPTIMIZATION_PLAN.md
docs/adr/ADR-0001-auth-sensitive-client-caching.md
docs/adr/ADR-0002-bounded-security-aware-compression.md
docs/adr/ADR-0003-timing-semantics-and-benchmarking.md
frontend/src/App.jsx
frontend/src/components/DocumentWorkspaceExplorer.jsx
frontend/src/utils/batchLoader.js
frontend/src/utils/batchLoader.test.js
frontend/src/utils/folderTree.js
frontend/src/utils/folderTree.test.js
```

Separate acceptance-review deliverable: `docs/PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md` (23rd current worktree path). Whether to include this review in any later documentation commit is for the founder to decide.

## 3. PB1 acceptance matrix

| Finding | Independent assessment | Verdict |
|---|---|---|
| **PB1-01 Authorization-sensitive catalog state** | `createInFlightDeduper()` compares epoch, user, organization, workspace, and token; it removes only its own settled promise, so an old promise cannot clear a newer entry. `App.jsx` clears protected state and aborts boot/source/audit work on auth/org/workspace transitions. Every later catalog fetch uses `cache: 'no-store'`; the route depends on `workspace_access(SOURCES_READ)`. Helper tests passed and test-file evidence describes positive, session-replacement, workspace-revocation, and org-deactivation cases. However the canonical DB test was not rerun here. The prior browser report proves neither late delivery (`delayed_fulfilled=false`) nor UI logout (it removes localStorage directly). A pure `isResponseFresh()` helper test rejects changed token/epoch even when its signal is not aborted, but no deterministic integration test demonstrates the actual delayed response path through `App.jsx` state mutation. The documented boundary—idle already-rendered state cannot receive instantaneous remote revocation without a request/session-sync event—is accurate. | **PARTIAL — runtime acceptance blocked** |
| **PB1-02 Accept-Encoding correctness** | Independent run of 28 qvalue cases passed: zero/fractional values, gzip exclusion, wildcard precedence, identity, duplicates, malformed values, multiple headers, and empty/missing fields. The test checks `both_prohibited` in the parser but not a live ASGI response for that case. The middleware deliberately sends identity when both gzip and identity are prohibited. RFC 9110 §12.5.3 says identity is normally acceptable unless excluded and recommends an unencoded response unless identity is unacceptable; the RFC also recognizes that a server may disregard preferences rather than send 406. This is a documented compatibility override, not strict preference honoring; document it as such and test the actual response. | **PASS WITH DOCUMENTED OVERRIDE; HTTP response test remains** |
| **PB1-03 Bounded compression memory** | Source enforces a 256 KiB staging-body cap, bypasses declared oversize bodies, and spills unknown/chunked bodies at overflow. The ASGI regression checks exact overflow output, one response start, cancellation cleanup, and a `tracemalloc` ceiling for an over-cap pass-through path. Independent 16-request ASGI measurement with 245,754-byte responses recorded 658,196 bytes peak traced delta above preallocated body inputs and byte-exact gzip output. That measurement is a narrow workload, not a process-wide bound. In the compressing path, `b''.join(body_chunks)` creates a second body copy and `gzip.compress()` allocates output; the 256 KiB cap does not bound those temporary copies or total app-plus-middleware memory. The ADR's “~25 MiB for 100 concurrent” estimate therefore describes only the nominal staging payload, not peak resident memory. | **PARTIAL — staging bound passes; peak-memory claim needs correction/measurement** |
| **PB1-04 Partial content and excluded transports** | The allowlist restricts requests to GET; Range requests bypass; 206/Content-Range, 204/304, non-JSON, and pre-encoded responses bypass. The isolated regression passed exact-byte checks for a 206 response and chunked overflow; source route exclusions cover MCP, SSE, exports/downloads and extracted PDF. The test suite does not independently exercise every listed HEAD/204/304/download/SSE path with exact byte comparison, and the browser artifact is not an independent current run. | **PARTIAL — source and focused regression pass; full transport matrix not rerun** |
| **PB1-05 Compression security policy** | The eight-route GET allowlist excludes authentication, MCP, audit, webhook, Merkle, chat, user, organization, mutations, errors, and reflected catalog search. Static schema inspection confirms `_mask_source_response()` redacts credential values, but source responses retain `credentials_configured` and `credential_key_id`; document artifacts and claims include potentially user-controlled tenant text. No raw JWT or credential field was found in the allowed response schemas inspected. The explicit allowlist reduces known BREACH pairings but does not prove there is no sensitive/reflected-content combination, particularly in source metadata and document/claim content. No live response-shape or exploit-oracle test ran. | **PARTIAL — no exploit demonstrated; residual pairing review remains** |
| **PB1-06 Vary and cache behavior** | `_ensure_vary_accept_encoding()` merges and de-duplicates existing Vary tokens, preserves `*`, and applies to eligible 200 JSON whether compressed or not. Isolated ASGI regression passed existing, duplicate, wildcard, small, q=0, and Cache-Control preservation checks. Catalog remains `private, no-store`; client uses `cache: 'no-store'`. | **PASS — source and isolated runtime test** |
| **PB1-07 Timing semantics** | Header names now distinguish `db_hdr` from `resp_start`; comments/logs define response-start boundary, failed SQL is separate, and ContextVar dictionaries are marked inactive before reset. Listener registration is idempotent per engine identity. The historical backend suite includes a concurrency/error/background/streaming test, but it was not independently rerun because it requires PostgreSQL. No isolated instrumentation-overhead comparison exists. | **PARTIAL — source semantics sound; DB lifecycle/overhead not independently verified** |
| **PB1-08 Benchmark reproducibility** | Four raw blocks each contain 13 endpoint families × 50 samples; combined baseline/optimized counts are 100 each and 2,600 requests total. The benchmark summary was independently recomputed from raw timing samples with all 13 endpoint p50/p95/p99 values matching and 0 reported HTTP errors. Source hashes, one shared `pip_freeze.txt`, PostgreSQL 16.15, Python 3.11.18, NullPool, deterministic seed, and populated 15-conflict/60-decision datasets are present. The harness does not store or compare response-body hashes/semantics, does not assert every response is 200 (its error counter only counts >=400), does not record per-request query counts, and has no compression-disabled control. Artifacts are Git-ignored. | **PARTIAL — statistics reproducible locally; equivalence and durable retention missing** |
| **PB1-09 Code hygiene / embeddings** | The two unused `defer` imports are removed from unrelated source handlers; required `defer()` uses remain in source/document projections and the repository. Existing callers were statically reviewed. Deferred-vs-full response equivalence and SQL projection runtime tests are in the backend suite, but were not independently rerun against PostgreSQL. | **PARTIAL — static hygiene pass; DB/ORM runtime blocked** |

## 4. RV-01 through RV-06 reconciliation

- **RV-01 — Delivered late response:** The prior browser report has `delayed_fulfilled: false`, yet the scenario's `passed` expression checks only that the sentinel text is absent. It also removes localStorage instead of clicking Sign Out. That browser scenario is a false positive for late delivery and real logout. The helper unit test independently verifies that `isResponseFresh()` rejects a changed token/epoch without relying on an aborted signal, but it does not deliver a stale success/error through the App state-mutating path. **Not accepted; add deterministic integration coverage and rerun browser with a real Sign Out action.**
- **RV-02 — Both encodings prohibited:** The parser recognizes the state. The middleware sends identity rather than 406. RFC 9110 permits a server to disregard preferences rather than send 406, so this is a documented compatibility exception, not strict negotiation. **Acceptable only as an explicit override; add a response-level regression and avoid claiming strict compliance for this case.** [RFC 9110 §12.5.3](https://www.rfc-editor.org/rfc/rfc9110.html#section-12.5.3)
- **RV-03 — Compression side-channel:** The allowlist meaningfully excludes token, auth, audit-token, prompt/reflection, MCP, and error responses. It does not by itself prove safety for routes containing masked credential-state metadata or untrusted tenant text. **Residual risk; no exploit proven and no comprehensive current runtime assessment.**
- **RV-04 — Latency regressions:** Recomputed p95 values remain higher for all five noted endpoints: catalog `46.46→64.06 ms` (+17.60 ms, +37.9%); audit logs `210.27→232.23 ms` (+21.96 ms, +10.4%); audit summary `127.20→140.71 ms` (+13.51 ms, +10.6%); documents `62.92→69.22 ms` (+6.30 ms, +10.0%); health `18.92→20.33 ms` (+1.41 ms, +7.5%). Alternating 100-sample variants improve comparability, but no compression-off control, pooled DB/network-latency run, baseline query timing, or response-equivalence proof exists. These are observed regressions, not classified as noise or an acceptable trade-off. **Unresolved.**
- **RV-05 — Durable benchmark reproducibility:** Raw samples and scripts currently exist under `verify-artifacts/pb1-corrective-20261226/benchmarks/`, but `git check-ignore` confirms raw samples and browser report are ignored. Those files are not part of the 22-file proposed manifest; a fresh checkout will not contain the benchmark inputs/results. **Evidence-retention gap.**
- **RV-06 — Manifest reconciliation:** Expanded status before this requested review yielded 8 tracked modifications + 14 untracked individual files = 22 proposed corrective paths. This review adds one separate deliverable, making the current worktree 8 modified + 15 untracked = 23 paths. Directory grouping explains the original apparent count discrepancy. No staged files or protected-file differences. **Pass for the original 22-file manifest; separate review deliverable disclosed.**

## 5. HTTP protocol, memory, and compression findings

The strict parser's test matrix passed. Duplicate gzip entries use a conservative local policy where any explicit zero disallows gzip; wildcard handling and explicit gzip precedence are implemented. Both-prohibited behavior is an intentional compatibility override and currently returns identity rather than 406.

The middleware's buffer limit bounds bytes accumulated in `body_chunks`; it is not a hard cap on temporary memory. Successful compression constructs a joined full-body copy and a gzip output while staged chunks are still live until cleared. The measured concurrent probe above demonstrates byte-exact output for one compressible workload and observed temporary overhead, but it is not a bound for all payload entropy, chunking, worker counts, or concurrent response bodies. Peak process memory is not controlled by the per-request constant.

Range and status bypasses are statically present. The over-cap multi-chunk test confirms byte-exact pass-through; a 206 test confirms its selected bytes and Content-Range. Existing compression, content length, Vary handling, and error exclusions passed focused ASGI tests. A full transport/content-length matrix was not rerun.

## 6. Timing lifecycle

The reported fields are `db_hdr` (successful cursor execute durations up to response start) and `resp_start` (middleware time through response-start availability, including response construction and, for eligible JSON, compression buffering/compression). They are not client-observed TTFB or complete stream duration. Failed SQL attempts are logged separately and are excluded from successful query count. The inactive flag prevents copied ContextVars from mutating completed request state. Historical regression coverage exists for concurrency and streaming, but no current PostgreSQL-backed rerun or separate instrumentation-overhead experiment was possible.

## 7. Benchmark and performance evidence

Independent recomputation read the four raw JSON blocks without rewriting them. Each block contains 650 endpoint samples (13 × 50); baseline blocks and optimized blocks each sum to 1,300 measured requests, 2,600 total. All summarized percentiles matched exactly; all four blocks report NullPool, Python 3.11.18, 13 endpoints, and zero errors. The same seeded DB metadata reports 1 organization, 2 workspaces, 10 folders, 10 sources, 30 documents, 200 claims, 400 evidence rows, 15 human-review conflicts, and 60 decision evaluations.

The five p95 increases above are reproducible in the retained samples. Since the comparison does not separate instrumentation from application/SQL cost, has no compression-off control, and lacks response-body equivalence, it cannot establish whether the differences are material regressions, acceptable compression/observability costs, or residual variance. The benchmark script measures per-process CPU and max RSS over warm-up plus measured blocks; those values are not per-request CPU or middleware-only memory. No production-like pool or network latency was measured.

## 8. Backend, database, browser, and frontend results

### Current independent execution

- `npm.cmd test`: **19 passed**, exit 0.
- `node --test src/utils/batchLoader.test.js src/utils/folderTree.test.js`: **7 passed**, exit 0.
- `npm.cmd run build`: exit 0, Vite 5.4.21; existing warning remains for chunks over 500 kB. Main JS is 429.65 kB raw / 95.91 kB gzip.
- Targeted no-DB backend checks (`test_pb1_02_accept_encoding_negotiation`, `test_pb1_05_route_allowlist_policy`, `test_pb1_03_04_06_bounded_buffer_range_vary_and_cancellation`) run with `APP_ENV=test`, mock provider, and an explicitly named disposable identity: **30 passed**, exit 0. These tests did not connect to PostgreSQL.
- Docker CLI 29.7.2 is installed; `docker version` failed to connect to `npipe:////./pipe/docker_engine` with permission denied (exit 1). No escalation or permission bypass was attempted. `chrome` was not on PATH. No canonical backend run or browser journey was executed in this review.

### Historical implementation-agent evidence (not independent acceptance)

The local artifacts record canonical verifier `1,619 passed, 10 skipped, 5 warnings, 5 subtests passed in 161.80s`, migration head `i6d2e3f4a5b7`, and `alembic check` clean. The 10 skips are two seeded DOC-057 cases, four absent EPCS/Microsoft corpus cases, one missing BrowserStack optional import, and three absent Northbridge corpus cases. Warnings include three unawaited `AsyncMock` coroutine warnings, one short HMAC key warning in a negative OIDC test, and a pytest cache warning from the read-only mount. A pytest-asyncio fixture-loop-scope deprecation warning also appears before the summary. This saved run is historical; database identity and current run were not independently confirmed here.

The stored Chrome report records 12 scenarios and synthetic data. It does not record an application source fingerprint. It reports 0 unexpected 5xx/page errors in its generated summary, but its stale/logout scenario is invalid as described in RV-01; it also lacks a real UI Sign Out click and does not cover all required organization-switch/revocation cases. Existing screenshots/network data are implementation-agent evidence only, not an independent current browser run.

## 9. Security, evidence hygiene, and remaining risks

- **TR-014:** OPEN; development identity fallback acceptance is outside this batch.
- **TR-015:** OPEN; full route authentication-policy matrix not established here.
- **TR-018:** CRITICAL/OPEN; previous targeted evidence does not establish repository-wide tenant isolation and this review did not run the DB suite.
- **TR-019:** CRITICAL/OPEN; compression exclusion is not MCP execution authorization proof.
- A credential/JWT-shaped pattern scan over retained JSON, logs, text and scripts found no matching files. `dataset_meta.token` is absent. This is a pattern check, not a secret-scanner certification.
- The `verify-artifacts/pb1-corrective-20261226` evidence directory is Git-ignored. It currently contains benchmark raw samples/scripts, browser report/scripts/screenshots, and backend logs/fingerprints; none are in the proposed manifest. Retain a sanitized, policy-approved evidence subset or explicitly accept that a fresh checkout cannot reproduce the reported results.
- No Neon/Render/provider access, connector calls, paid services, schema changes, migrations, staging, commit, push, branch change, or unrelated Docker cleanup was performed. Additional spend by this review: ₹0.

## 10. Final acceptance requirements

Before founder commit approval, run the canonical verifier in a Docker-capable environment with fresh invocation-owned disposable PostgreSQL, explicit `APP_ENV=test`/`LLM_PROVIDER=mock`, actual `current_database()` identity evidence, current Alembic head and consistency check. Run authenticated Chrome with real UI logout, organization/workspace/session transitions, revocation, and a late success and late error that actually reach the stale-response guard; record source fingerprints and sanitized evidence. Add response-level coverage for both encodings prohibited. Clarify the 256 KiB staging versus peak-memory claim and measure a representative compression path. Complete the allowlist response-shape/side-channel review. Preserve benchmark scripts, raw timing samples, metadata, and recomputation output in an accepted evidence-retention location; add status/body semantic comparison and a compression-disabled control or state why they cannot be provided. Reassess all five p95 increases with the limitations above.

**Final decision: HOLD — ENVIRONMENTAL OR EVIDENCE BLOCKER.** This review does not authorize staging or commit. Await founder decision.
