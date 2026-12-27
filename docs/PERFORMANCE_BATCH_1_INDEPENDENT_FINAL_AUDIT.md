# Trulin Performance Batch 1 Independent Final Audit

**Audit date:** 2026-12-27  
**Scope:** Independent source, test, retained-evidence, benchmark, repository, and disposable-runtime acceptance review.  
**Decision:** **HOLD — TARGETED CORRECTIVE IMPLEMENTATION REQUIRED**  
**Production readiness:** Not granted. TR-014, TR-015, TR-018, and TR-019 remain open. No Batch 2–4 work is authorized by this audit.

## 1. Executive decision

The core backend and frontend changes pass the independent checks completed here. A newly created disposable PostgreSQL service migrated to Alembic head `i6d2e3f4a5b7`, `alembic check` reported no new upgrade operations, the complete non-E2E backend suite passed 1,619 tests, the frontend suite passed 19 tests, the Batch 1 helper suite passed 7 tests, and the production build exited 0.

Acceptance remains on hold for concrete correctness and evidence defects:

- The retained browser report says `catalog_revalidates_after_completion.passed=false` and `all_passed=false`. Its multi-organization scenario returns `passed=true` unconditionally while recording only one organization; it did not exercise an organization switch.
- `authSnapshotRef` is updated in React passive effects. Writing it synchronously inside those effects fixes an internal ordering issue, but does not synchronously invalidate the snapshot at the auth/org/workspace state transition itself. A stale continuation can still run before the passive effect updates the ref. Existing browser delays allow the effects to run before resolution and do not test this narrow window.
- The semantic comparator removes every JSON property named `timestamp` or `ts` at every nesting level. An independently executed adversarial input changed both fields and was accepted as equivalent. It also does not require the expected set of 13 endpoint families, so both snapshots can omit the same family and still pass.
- The benchmark orchestrator archives `HEAD` without checking that it is the required baseline commit. Its pooled comparison has only A and C, so pooled regressions cannot be attributed specifically to gzip. D disables some DB timing collection but retains SQLAlchemy listener calls and response timing, so it is not a clean no-instrumentation control.
- The browser harness and runner are under Git-ignored `verify-artifacts/`; neither is in the proposed durable manifest. The user requires repeatable security regressions from a clean checkout.

These are targeted corrective and evidence assignments. They do not justify silently accepting the current checkpoint. No application or permanent test changes were made during this audit.

## 2. Repository baseline and integrity

- Repository: `B:\Trulin`; branch `main`; HEAD `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`.
- Initial status: 9 modified tracked paths, 23 untracked paths, 0 staged paths: 32 individual paths. This matches the supplied baseline.
- Alembic source head: `i6d2e3f4a5b7`.
- Protected component hashes independently match the expected baseline:
  - `frontend/src/components/CandidateApprovalsStudio.jsx`: `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`
  - `frontend/src/components/PatternApprovalBoard.jsx`: `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`
- The prior final acceptance report hash is `1EA441A42AB6DC996D9E66306BC8088D014F8B5012A3DE671BA989DBC90B0196`, matching its own stated value. The prior independent report hash is `EBC9F8B51C104221A7FA9C7A1DCB4F7CC74EE31E870965B79813BA6CEA69C574`, also matching its stated value. Both files remain unchanged.
- `git diff --check` exited 0 before this report was added. No migration or dependency changes were found in the current Batch 1 paths. Full `git fsck` was not rerun in this audit.
- The audit adds one untracked deliverable, so the final inventory is expected to be 9 modified and 24 untracked paths: 33 total, zero staged. `docs/DEVELOPMENT_STATUS.md` is already one of the modified tracked paths and is updated below.
- No credentials were printed or added to permanent files. `dataset_meta.json` contains benchmark metadata; the report states the JWT is stored separately and removed by the runner. The raw evidence set is ignored and is not part of a commit manifest.

The artifact hash singled out by the request is valid, not malformed: `browser/pb1-r01-browser-report.json` hashes to `4C2F513953EB28662C9B2AE39A924288D3503142AB0F7EC37419207FD7DA50BC`. The ellipsis in the remediation Markdown was a shortened display value, not a corrupt artifact. The exact report’s contents still record a failed scenario.

## 3. Independent runtime verification

Docker Desktop and the Engine were available. The canonical `scripts/verify_backend.ps1` invocation was blocked by the host’s PowerShell execution policy (`running scripts is disabled`). No execution-policy change or bypass was attempted. The same isolated operations were run directly with Docker Compose under project `trulin-verify-pb1audit-20261227` and disposable DB `trulin_test_fresh_2026122701`; the project was unique and used only `docker-compose.test.yml`’s synthetic `trulin_test` role, `APP_ENV=test`, and `LLM_PROVIDER=mock`.

Results:

- Backend test image build: exit 0.
- PostgreSQL container: healthy; migration target was the invocation DB, not the development DB or port 5433.
- `alembic upgrade head`: exit 0; `alembic current`: `i6d2e3f4a5b7 (head)`; `alembic check`: `No new upgrade operations detected.`
- `python -m pytest tests --ignore=tests/e2e -rs --tb=short -q`: **1,619 passed, 10 skipped, 5 warnings, 5 subtests passed in 159.91s**, exit 0.
- Cleanup: `docker compose ... down -v` exited 0 and removed the invocation-owned container and network. No command targeted any other project.
- The 10 skips were due to missing optional corpora/database fixtures and the absent BrowserStack Local Python package, as printed by pytest. Five warnings included existing async-mock/resource warnings, short test-only JWT key warning, pytest async fixture configuration warning, and cache write warning caused by the read-only container.
- Frontend: `npm.cmd test` **19/19**, exit 0; `node --test src/utils/batchLoader.test.js src/utils/folderTree.test.js` **7/7**, exit 0; `npm.cmd run build` exit 0 (1,908 modules). Vite retained its existing advisory for the 500.16 kB PDF vendor chunk.
- Authenticated Chrome scenarios were not independently rerun. The retained runner is in an ignored artifact directory and its PowerShell launch is subject to the same host execution restriction. The present report is therefore based on independent source review plus inspection of the stored report, not a fresh browser pass.

## 4. Finding-by-finding reconciliation

### PB1-01 — Authorization-sensitive catalog state (P1)

- **Requirement:** Never reuse permission-sensitive catalog data across auth, user, org, workspace, or token scopes; reject stale success and denial continuations; allow concurrent same-scope deduplication and re-fetch after completion.
- **Implementation:** `batchLoader.js` deduplicates only an in-flight exact `(epoch,user,org,workspace,token)` request and clears only its own promise in `finally`. `App.jsx` uses `cache: 'no-store'`, aborts selected work on transitions, and checks `isResponseFresh()` before state writes. The backend catalog is permission-gated.
- **Tests/evidence:** Helper tests passed 7/7; the full backend suite passed, including catalog revocation coverage. Stored Chrome evidence reports delivered late 200/401/403/404 responses and real UI Sign Out. Its catalog-after-completion check failed (`11 -> 11`), and its multi-org check is not a transition test.
- **Independent assessment:** The no-cache-after-settle property is supported by helper source and unit coverage, but the named browser scenario remains unresolved. More importantly, `authSnapshotRef` transition updates occur in passive effects at `App.jsx` lines 1552–1600 and 2384–2404. Their synchronous assignments are synchronous only after the effect begins. AuthContext logout/token replacement and workspace selection schedule React state updates; an already-resolving promise can run before the relevant passive effect. Current delay-based tests leave enough time for the effect to execute first. Workspace selection also has a layout-effect update to `window.trulinWorkspaceId`, but independent audit/source continuations do not all rely on that value.
- **Limitations:** No immediate server-pushed revocation while an idle screen has no request remains expected. The unresolved concern is the local transition-to-effect interval and missing multi-org UI proof.
- **Severity/decision:** P1, **HOLD**. Add a deterministic real-App test resolving a stale 200 and denial in the transition window, assert state/DOM and token integrity, and exercise a synthetic second organization through the actual UI.

### PB1-02 — `Accept-Encoding` negotiation (P1)

- **Requirement:** Parse quality values, wildcard, duplicates, malformed values, and multiple headers; never gzip when prohibited.
- **Implementation:** Strict qvalue parser and explicit `gzip` precedence exist in `perf_middleware.py`; both-prohibited requests intentionally receive identity as a compatibility override.
- **Tests/evidence:** 28 parameter cases plus live ASGI cases are in `test_performance_batch1.py`; the complete backend suite passed. ADR-0002 and the middleware docstring state the override.
- **Limitations:** This behavior does not strictly honor `identity;q=0`; it is a documented compatibility choice. It is not evidence of strict 406 semantics.
- **Severity/decision:** P1, **PASS WITH DOCUMENTED OVERRIDE**. A founder may still choose a stricter protocol contract; no such choice is assumed.

### PB1-03 — Bounded compression memory (P1)

- **Requirement:** Bound response staging, preserve bytes on overflow/cancellation, and describe memory limits accurately.
- **Implementation:** Staging in `body_chunks` is capped at 262,144 bytes; declared oversized bodies bypass staging and unknown-length bodies spill to pass-through. Exception/cancellation cleanup is present. Successful compression joins staged chunks and allocates gzip output.
- **Tests/evidence:** Full backend suite passed, including bounded-body and cancellation tests. Retained profile shows traced peak deltas of roughly 2.25x and 3.65x payload for two near-cap cases at concurrency 1; it reports RSS separately.
- **Limitations:** This is a staging cap, not a total-memory or global bound. `tracemalloc` excludes native zlib allocations. `ru_maxrss` is a process high-water metric, and subtracting two high-water readings can understate incremental/native allocation. The async harness creates overlapping request staging but runs synchronous compression on one event loop; it does not demonstrate simultaneous gzip allocations. Multiple worker processes can overlap independently. GIL behavior must not be described as a global memory bound.
- **Severity/decision:** P1, **PASS FOR STAGING CAP; PARTIAL FOR PEAK-MEMORY CHARACTERIZATION**. The report’s correction is directionally sound; do not make a total memory-bound claim.

### PB1-04 — Range, status, and transport exclusions (P1)

- **Requirement:** Do not gzip ranges/partial content, HEAD, no-content/not-modified, streams, MCP, or file/download responses; preserve exact bytes and response framing.
- **Implementation:** Middleware bypasses Range requests, non-200 statuses, Content-Range, HEAD/204/304, non-JSON, pre-encoded, stream, MCP, and download/export suffixes.
- **Tests/evidence:** Full backend suite passed with the live ASGI coverage described in the remediation report. Source and tests cover the named cases.
- **Limitations:** No independent Chrome transport matrix was rerun; MCP security execution is out of scope and remains unverified under TR-019.
- **Severity/decision:** P1, **PASS FOR THE INSPECTED COMPRESSION CONTRACT**; this is not a production or MCP acceptance.

### PB1-05 — Authenticated compression side-channel policy (P2)

- **Requirement:** Avoid compression where secret and attacker-controlled reflected content can share a response; review actual response shapes.
- **Implementation:** An explicit GET allowlist excludes auth, audit, chat, MCP, webhook, Merkle, users, organizations, mutations, errors, credential/preview routes, and non-empty catalog search.
- **Tests/evidence:** Backend tests passed; source inspection confirms the allowlist and source credential redaction. Claims, documents, artifacts, and catalog metadata can contain tenant-controlled text; some source metadata exposes credential-state/key identifiers, though not raw credentials in the reviewed schemas.
- **Limitations:** No exploit-oracle test or comprehensive paired-secret/reflection review was executed. The allowlist lowers exposure but is not proof that every permitted response is free of a secret/reflection pairing.
- **Severity/decision:** P2, **PARTIAL / RESIDUAL REVIEW REQUIRED**. No exploit was demonstrated. Do not silently close the security concern.

### PB1-06 — `Vary` and cache behavior (P2)

- **Requirement:** Mark eligible representations with `Vary: Accept-Encoding` even when identity is sent; preserve existing Vary tokens and private/no-store controls.
- **Implementation:** `_ensure_vary_accept_encoding()` merges/deduplicates values and preserves `*`; catalog remains `private, no-store`, and client fetch requests use `cache: 'no-store'`.
- **Tests/evidence:** Live middleware tests are part of the backend suite, which passed; source review confirms the behavior.
- **Limitations:** This says nothing about downstream deployment proxy configuration.
- **Severity/decision:** P2, **PASS** for the Batch 1 source and test contract.

### PB1-07 — Timing semantics and listener lifecycle (P2)

- **Requirement:** Name response timing boundaries accurately, separate failed SQL from successful query counts, and avoid cross-request context leakage.
- **Implementation:** `db_hdr` and `resp_start` name the measured boundaries; failed queries are separate; listeners attach idempotently and use an inactive guard before context reset.
- **Tests/evidence:** Full backend suite passed, including Batch 1 timing lifecycle coverage.
- **Limitations:** `resp_start` is neither client-observed TTFB nor full stream duration. The claimed instrumentation CPU attribution uses a D variant that still invokes event listeners and keeps response timing. CPU/RSS block totals include warm-up and all requests, and container variability is uncontrolled.
- **Severity/decision:** P2, **PARTIAL**. Runtime lifecycle tests pass; instrumentation overhead is not isolated by the submitted D control.

### PB1-08 — Benchmark reproducibility and semantic acceptance (P2)

- **Requirement:** Durable harness, identical controlled datasets/context, raw samples, reproducible percentiles, semantic equivalence, and fail-closed acceptance.
- **Implementation:** Seven durable files exist under `benchmarks/performance/batch1`. Raw evidence has A/B/C/D NullPool blocks and A/C pooled blocks, 50 samples per block, 5 warmups, 13 endpoint families, and shared seeded data. `summarize.py` exits nonzero on semantic mismatch.
- **Tests/evidence:** I ran `compare_responses.py --self-test` (6/6 controls, exit 0) and `summarize.py` against retained raw artifacts (exit 0); all retained endpoint p50/p95/p99 values recomputed. The four snapshots have identical bytes. Reported raw sample count is 2,600 across NullPool variants; pooled comparison contributes another 1,300 requests. All recorded statuses were 200 and errors 0.
- **Defects/limitations:** Comparator’s universal `timestamp`/`ts` removal was independently disproved by an adversarial audit record: changed values returned an empty mismatch list. `compare_all()` compares the union of keys but does not assert a fixed 13-family set. `run.ps1` archives whatever `HEAD` is at reproduction time, with no check for `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`; a future checkout can silently benchmark a different baseline. HTTP timeout exceptions abort a block rather than being counted as samples, and the proposed README error threshold is not enforced by `summarize.py`. Four variants are not equivalent configuration controls in every dimension: B/C are compared only under NullPool, while pooled runs compare A/C only.
- **Severity/decision:** P2, **HOLD** until comparator normalization is endpoint/field-specific, required endpoint families are asserted, and the baseline is pinned/fail-closed. The benchmark infrastructure itself is durable; the browser suite is not.

### PB1-09 — Projection/code hygiene and embedding deferral (P2)

- **Requirement:** Remove unused imports and prove deferred embedding projections preserve behavior while reducing payload/ORM work.
- **Implementation:** The unused `defer` imports are removed; repository/API projections defer embeddings where response paths do not need them.
- **Tests/evidence:** Full backend suite passed, including projection/equivalence tests; static review found no regression in the audited call sites.
- **Limitations:** This audit did not capture live SQL projection plans or independently measure DB I/O reduction.
- **Severity/decision:** P2, **PASS FOR TESTED BEHAVIOR; PERFORMANCE MAGNITUDE UNQUANTIFIED**.

## 5. RV-01 through RV-06 reconciliation

| Finding | Requirement and evidence | Severity / decision |
|---|---|---|
| RV-01 Delivered stale response | The new report demonstrates many delivered late replies and real UI Sign Out, but one required catalog-after-completion check fails. Passive-effect timing leaves a transition window. A single-org check does not execute org switching. | P1, **HOLD** |
| RV-02 Both encodings prohibited | Parser and live ASGI test implement documented identity compatibility override, not strict `identity;q=0` honoring. | P1, **PASS WITH OVERRIDE** |
| RV-03 Compression side-channel | Reviewed allowlist narrows risk; no exploit demonstrated; response pairing review is incomplete for tenant-controlled content and credential-state metadata. | P2, **PARTIAL** |
| RV-04 Latency regressions | Raw samples reproduce pooled A/C deltas; pooled B is absent, so compression attribution is not established. Proposed thresholds are new and founder approval is absent. | P2, **HOLD FOR EVIDENCE AND FOUNDER TRADE-OFF** |
| RV-05 Durable benchmark reproducibility | Benchmark suite is now tracked in proposed source paths. Browser harness/runner remain ignored and are absent from a clean checkout. | P2, **PARTIAL** |
| RV-06 Manifest reconciliation | Initial inventory is exactly 32 paths (9 modified, 23 untracked, 0 staged). Audit report increases it to 33; status update changes an already-modified path. | P2, **PASS WITH 33-PATH ACCOUNTING** |

## 6. PB1-R01 through PB1-R06 reconciliation

| Remediation | Independent decision |
|---|---|
| PB1-R01 Auth freshness / browser | **HOLD.** Report hash is valid; report has `all_passed=false`, failed catalog revalidation, and an unconditional one-org “pass.” Passive-effect update gap remains. |
| PB1-R02 Semantic comparator | **HOLD.** Existing six controls pass and real snapshots compare 13/13, but independent timestamp/ts adversarial input is accepted and endpoint completeness is not enforced. |
| PB1-R03 Benchmark controls | **PARTIAL.** Raw percentiles recompute. Pooled regressions remain A/C-only; no pooled B/C control or reliable instrumentation-only attribution. |
| PB1-R04 Durable benchmark suite | **PASS WITH BASELINE PIN GAP.** Seven benchmark source files are durable. `run.ps1` uses current HEAD rather than asserting the required baseline hash. |
| PB1-R05 Memory/concurrency | **PARTIAL.** Staging cap and temporary Python copies are correctly distinguished. Native zlib memory is outside tracemalloc, high-water RSS delta is limited, and async concurrency does not model simultaneous compression work. |
| PB1-R06 HTTP cases | **PASS FOR TESTED CASES.** Full backend suite passed live response tests for prohibited encodings and the listed protocol/route exclusions. This does not authorize production or close TR-019. |

## 7. Authorization freshness and UI transitions

The actual Sign Out handler clears React auth state and browser storage in `AuthContext.jsx`; the retained browser report says it clicked the real UI button and delivered a held 200 afterward. Its delayed response is therefore materially better than the older localStorage-only test. Workspace late 200 and late 401/403/404 continuations are also recorded as delivered in the stored report.

The remaining race is the point before passive effects execute. `AuthContext.logout()`, its BroadcastChannel token replacement, and workspace `setActiveWorkspace()` schedule React state changes. `App.jsx` updates `authSnapshotRef` in passive effects; the assigned values are synchronous only within those effects. An async continuation already queued before the effect executes can still observe the old context. The report’s 1.8-second/other multi-hundred-millisecond delays verify post-effect rejection, not transition-window rejection. Stale HTTP 200 plus 401/403/404 are not enough without a transition-window control.

The catalog scenario’s stored `11 -> 11` failure does not by itself prove an application caching defect. The harness calls `switchWorkspace('Alpha Policy')` but never records/asserts that helper’s boolean result; after the preceding token BroadcastChannel event the workspace may already have reset to Alpha. The source’s in-flight deduper clears the settled promise. This makes a harness sequencing defect plausible, but there is no independent successful revalidation control in the stored run. Keep the scenario open until it explicitly triggers and observes a subsequent catalog request in the same scope.

The multi-org scenario is not a scenario: it reports `passed: true` regardless of membership count, records one organization, and never uses its declared `ORG_B_ID`. No actual UI organization transition is established. A synthetic second organization and membership fixture must exercise the dropdown/state transition and late-response protection through the real application.

## 8. Durable browser regression infrastructure

`git check-ignore` identifies the following required scripts under ignored `verify-artifacts/`:

- `verify-artifacts/pb1-final-evidence-20261227/browser/pb1_r01_verify.mjs`
- `verify-artifacts/pb1-final-evidence-20261227/browser/run_pb1_r01_browser.ps1`

Those files are absent from a clean source checkout and from the proposed permanent manifest. Their fixture/orchestration dependencies also need durable treatment: synthetic multi-org seed setup, deferred-fetch controls, and report assertions that fail when a helper did not actually switch context. Add a reviewed permanent browser regression module/runner and deterministic synthetic fixture under an appropriate tracked test path. Do not broadly change ignore rules or add retained credentials/screenshots.

## 9. Semantic equivalence audit

The comparator checks HTTP status and decoded JSON body equality, with explicit ID/pagination checks for endpoint families. Full normalized body equality preserves record identities, tenant/workspace fields, claims/evidence, conflicts, audit fields, and list order except for fields removed during normalization. The live snapshots cover 13 families; B, C, and D each compare equivalent to A in retained data. The six self-controls include status, content, scope, order, pagination, and positive-identical cases.

I independently ran this adversarial case: identical audit IDs and `created_at`, but different `timestamp` and `ts`. `compare_endpoint()` returned `[]` (equivalent). This is a semantic false negative. Global stripping is not justified by the comment that only future health timestamps may be nondeterministic. If a genuine health timestamp is volatile, normalization must be scoped to that endpoint and key; audit/business timestamps and security-relevant fields must remain compared. `compare_all()` must also require the exact expected set of 13 endpoint keys.

The benchmark runner’s exit path fails when `summarize.py` sees semantic mismatches, so comparator mismatches do fail acceptance. The comparator currently has the defects above, and README’s proposed error-rate threshold is not enforced as a hard gate. The six reported controls were independently reproduced; the additional timestamp adversarial control failed as described.

## 10. Benchmark methodology and recomputed statistics

- Baseline A source archive is created from `git archive HEAD`; this checkout is at the required hash, but the runner does not assert that hash. Future reproducibility is therefore not pinned.
- Synthetic dataset is seeded once and shared by all variants. Authorization token, org, and workspace metadata are reused. Dependencies/runtime are from one test image and Python 3.11 container; pooled mode is explicitly `QueuePool(pool_size=10,max_overflow=20,pool_pre_ping=True)`, which matches the non-test engine’s pool size and overflow settings in `database.py` but does not include all production deployment variability.
- Each endpoint has five unmeasured warmups per block and 50 measured requests per block. NullPool A/B/C/D have two blocks each (100 samples/variant/endpoint); pooled has two A and two C blocks (100 each). Runs alternate A/B/C/D and pooled A/C. Four snapshots are identical byte-for-byte and represent the same read-only data.
- Percentiles use linear interpolation at `(n-1)*p`; independent `summarize.py` recomputation exited 0 and reproduced the retained p50/p95/p99 outputs. All stored HTTP statuses were 200 and recorded error counts were zero. HTTP exceptions/timeouts abort rather than being retained as per-request samples.
- `db_ms` is the sum of successful cursor-execute durations collected by listeners; it excludes failed SQL and is not full ORM/request time. End-to-end ASGI latency includes app/DB serialization but no external client network. Loopback is actual TCP through uvicorn. The 10 Mbps/40 ms WAN figures are arithmetic models, not measured WAN performance.
- `wire_bytes` is derived from HTTP `Content-Length` (encoded response-body size when gzip is active), not total network wire bytes including headers, HTTP framing, TCP/IP, TLS, or retransmits. ASGITransport is in-process; its byte counts are not WAN wire measurements. Use “encoded response-body bytes” in acceptance claims.
- `resource.getrusage(RUSAGE_SELF)` CPU/RSS values include warmup and measured work. Peak RSS is process high-water, not middleware-only allocation. `tracemalloc` does not include all native compression allocations.
- D replaces `db_metrics_var` with a no-op object, but SQLAlchemy event listeners still run, call `.get()`, and take branches; response timing middleware remains. The observed NullPool user CPU difference (B 33.99 s vs D 28.49 s) is a process/block difference, includes warmups, and cannot be called a clean instrumentation-only cost or reliably apportioned per query.

### Performance regression classification

| Metric | Retained pooled A → C | Independent classification |
|---|---:|---|
| Documents p95 | 22.38 → 27.51 ms (+5.13 ms, +22.9%) | Observed tail regression; p50 improved 15.56 → 14.42 ms and encoded body fell 24,643 → 4,003 B. No pooled B means compression attribution is unresolved. Founder must decide whether the payload trade-off warrants this observed tail. |
| Documents p99 | 29.15 → 34.22 ms (+5.07 ms, +17.4%) | Observed tail regression; not classifiable as noise from this evidence. |
| Source catalog p95 | 14.31 → 14.47 ms (+0.16 ms, +1.1%) | Small absolute observed increase; not isolated to compression. Encoded body fell 67,711 → 9,998 B. |
| Source catalog p99 | 16.34 → 18.16 ms (+1.82 ms, +11.1%) | Observed tail increase; one 100-sample A/C run pair does not establish noise or cause. |
| Pending conflicts p99 | 130.89 → 133.33 ms (+2.44 ms, +1.9%) | Small absolute observed increase; p50/p95 improved and body fell 86,076 → 8,684 B. Attribution still unavailable. |
| Timing CPU | B 33.99 s vs D 28.49 s (NullPool blocks) | D is not a true timing-off control; includes warmups and process-level variance. Do not assert a per-query instrumentation overhead. |

The README thresholds are proposed new criteria, not pre-existing approved product requirements. The observed data are not founder approval. No founder performance trade-off is granted in this report.

## 11. Memory, protocol, and compression security

The staging cap and overflow behavior are implemented. Large declared content bypasses staging; unknown/chunked content spills when a next chunk would exceed the cap. Temporary join and compressed output coexist during compression. Concurrent slow consumers can retain staged chunks while awaiting downstream sends; cancellation/exception cleanup exists in the code and was covered by backend tests. Synchronous compression runs on the event loop and serializes coroutine progress for that worker during the call; separate processes can compress concurrently. Native zlib allocations are not fully captured by tracemalloc. The sample harness does not establish a global RSS bound.

The protocol review found explicit paths for `Accept-Encoding`, identity compatibility override, Range, 206/Content-Range, Vary, SSE, MCP, downloads/exports, HEAD, 204, 304, and pre-encoded content. Full backend tests passed. Compression is GET-only and route-allowlisted, but authenticated response bodies may include untrusted tenant text. There is no demonstrated exploit, and the current audit does not claim a complete BREACH/length-oracle proof. TR-019 remains open.

## 12. Evidence fingerprint reconciliation

- The browser report’s actual SHA-256 is the valid 64-hex digest listed above. Its own JSON has `all_passed:false`; its hash integrity does not turn that result into a pass.
- The remediation document’s displayed browser hash uses an ellipsis abbreviation, which explains the apparent malformed value. No artifact hash mismatch was found for the inspected browser report.
- Raw artifact SHA-256 values independently recomputed from files match the values recorded in the remediation document where full values are supplied: summary JSON `D2FA57A533BB6D7CCC8B7C11D054BA833093931EBD8CCFB96E4E656C35137C5A`; loopback `AACCEF7CB403F7EDEAB184EDA9DD821027F9476532DEA635024D5AAB0B69CA99`; memory `163A1383775A96EA89ACB4A5013722E1D717BB3D56C3B85776DF3967D5B309B2`; negative control `73C32FAED353EDF99F42E950F9A58B864D00B1D6D7294B3C913D669EEC4FFF73`.
- Benchmark harness file hashes were independently computed individually; no harness-level digest is stored in the run summary. Raw snapshots A/B/C/D hash identically (`303187114D69BF9A490E7B9CEF3F1A2CAA9DC0C7AB7E8F22C9F9B82DCA2FE76E`).
- The stored backend fingerprint file and its raw logs were hashed, but its historical source/test/dependency manifest was not regenerated by the blocked canonical PowerShell script. The current independent full backend run passed against current mounted source and the disposable DB, but does not create a new canonical fingerprint artifact.
- The browser script’s report fingerprint is provided through runner environment; the ignored runner and source-manifest procedure are not durable. It cannot be treated as current executable-source proof without rerunning from a clean checkout.
- Previous independent report hashes match. No fingerprint evidence closes the `timestamp` comparator defect or failed browser scenario.

## 13. Complete backend, browser, and database result

Canonical verifier script: **blocked by PowerShell execution policy**, not Docker Engine. Equivalent direct Docker Compose build, disposable PostgreSQL startup, Alembic upgrade/current/check, and full backend pytest operations completed successfully as recorded in Section 3. No development DB, port 5433, live connector, live provider, Neon, Render, BrowserStack, or paid service was accessed.

Frontend and helper suites/build passed. Browser evidence is historical retained evidence only: several delayed responses are reported delivered, real UI Sign Out is reported clicked, but the report overall fails; catalog revalidation fails; organization switching was not performed. No fresh Chrome run is claimed.

## 14. Remaining defects by severity and required correction

**P1:**

- Auth/org/workspace snapshot can remain stale until passive effects execute. Add transition-synchronous invalidation and a deterministic App-level response test that resolves during the transition window.
- Catalog-after-completion scenario has no passing independent result. Fix its setup to prove a new request is triggered and counted.
- Actual multi-org UI transition is untested and currently falsely marked passed. Seed a synthetic second organization/membership and assert the real UI transition and stale-response protections.
- Correct comparator timestamp/ts normalization and enforce exact 13 endpoint families; make adversarial timestamp and omitted-family controls fail.

**P2:**

- Pin the benchmark baseline hash in `run.ps1` and fail before work if HEAD differs, or implement an explicit immutable baseline source mechanism.
- Add pooled B/C targeted controls (and preferably no-timing controls with the listener and response middleware actually disabled) before assigning pooled latency changes to gzip/timing.
- Preserve and run browser regression harnesses from tracked source paths; do not rely on ignored scripts.
- Complete the allowed-route secret/reflection response-shape review; do not claim comprehensive side-channel safety.
- Clarify encoded response-body bytes vs total wire bytes and revise CPU/RSS instrumentation claims.

**Open independent security findings (not closed here):** TR-014, TR-015, TR-018, TR-019.

## 15. Revised proposed manifest and founder decisions

The exact current permanent-path candidate after this audit is the following 33-path inventory. It is a manifest of existing user changes plus the two authorized audit documentation deliverables, not commit authorization. The ignored raw artifact directory is excluded.

```text
backend/app/api/v1/documents.py
backend/app/api/v1/sources.py
backend/app/core/perf_middleware.py
backend/app/db/database.py
backend/app/db/repositories/claim_repository.py
backend/app/main.py
backend/tests/unit/test_performance_batch1.py
benchmarks/performance/batch1/README.md
benchmarks/performance/batch1/benchmark.py
benchmarks/performance/batch1/compare_responses.py
benchmarks/performance/batch1/dataset.py
benchmarks/performance/batch1/memory_profile.py
benchmarks/performance/batch1/run.ps1
benchmarks/performance/batch1/summarize.py
docs/DEVELOPMENT_STATUS.md
docs/PERFORMANCE_BASELINE.md
docs/PERFORMANCE_BATCH_1.md
docs/PERFORMANCE_BATCH_1_CORRECTIVE_REGISTER.md
docs/PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md
docs/PERFORMANCE_BATCH_1_FINAL_EVIDENCE_REMEDIATION.md
docs/PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md
docs/PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md
docs/PERFORMANCE_OPTIMIZATION_PLAN.md
docs/TESTING_AND_VERIFICATION.md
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

This manifest still lacks the durable browser acceptance suite and its synthetic multi-organization fixture. Those should be added as a corrective assignment before any founder commit decision. The previous independent reports were preserved verbatim; no protected component is included.

Founder decisions still required:

- Whether proposed README latency thresholds become approved requirements.
- Whether measured documents/catalog tail increases are accepted after a valid pooled B/C attribution control.
- Whether the documented identity response when both codings are prohibited remains the product protocol choice.
- Whether a later 33-path candidate plus browser-test additions is ready for commit review after corrections. This audit grants no commit, production, or Batch 2–4 approval.

## 16. Cleanup and budget reconciliation

The disposable PostgreSQL project `trulin-verify-pb1audit-20261227` and its invocation-owned volume/network were removed with cleanup exit 0. No other Docker resources were targeted. No invocation-owned browser process/session or benchmark Docker stack was created. No paid service or additional expenditure occurred: **₹0**.

**Final verdict: HOLD — TARGETED CORRECTIVE IMPLEMENTATION REQUIRED**
