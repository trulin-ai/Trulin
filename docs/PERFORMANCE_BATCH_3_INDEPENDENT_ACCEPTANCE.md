# Performance Batch 3 - Final Modal-Scope Acceptance (2026-12-29)

**Verdict: PASS - READY FOR FOUNDER COMMIT APPROVAL.** Expected baseline `HEAD` matched `5975c1e22cfbb82fff8298f79ef76b1be96f959b`.

## Modal-scope correction

Independent source review found `createScopedModalLifecycle` binds each open session to its initial scope. A scope change invalidates pending and rendered sessions; `startLoad` and `retry` reject work for a mismatched or invalidated open, including `A -> B -> A`. The parent closes all 10 protected modal/drawer flags on org/session transitions and closes the inspector on workspace transitions. The SignInModal remains available for normal unauthenticated and session-superseded sign-in flows. All 11 integrations use `ResilientModalBoundary`.

The boundary calls the lifecycle scope sync before deciding what to render, so it returns `null` on a changed scope in the same render and never displays a stale component or loading overlay. That sync mutates only its per-instance lifecycle/controller state; React `setState` and parent `onClose` calls occur in effects. Repeated same-scope renders do not relaunch imports. Cancellation, accessible loading feedback, Escape/Cancel, bounded retry, and runtime error containment remain present.

All six new behavior-level lifecycle tests passed. They assert loader invocations and active/visibility state for pending and rendered org changes, logout/relogin, explicit authorized reopen, same-scope retry/cancel, and rapid `A -> B -> A` invalidation.

## Corrected targeted browser evidence

The initial browser command exited 1 because two harness assertions conflated network requests with module-loader invocations. Chromium correctly reused the fulfilled ES module after the held HTTP chunk was released. A harness-only correction now checks rendered visibility for explicit reopen, checks that already-rendered close remains closed, and labels HTTP chunk request counts accurately. JavaScript loader invocation counts remain established by the six behavior tests.

The corrected real-Chrome run used disposable PostgreSQL 16 + FastAPI and exited **0**. The raw report has **7/7 checks true**, `page_errors=[]`, and seven screenshots:

- Pending org switch: modal/loading closed, releasing the held old-scope chunk did not render it; explicit reopen under the target org rendered successfully.
- Rendered org switch: the existing modal closed and stayed closed; no extra network chunk request occurred.
- Real Sign Out: logout endpoint returned 200, access and refresh tokens were removed, release of the pending chunk did not render the modal, reload remained logged out, relogin did not reopen it, and explicit reopen worked.
- Same-scope chunk abort and Retry recovered successfully.

**Network versus loader distinction:** the report records one HTTP request in the org-switch flow because the module was loaded once and reused from Chromium's module map. It does not claim that the second explicit open caused another network request. The lifecycle tests independently assert that no replacement `loader()` call starts after invalidation.

**Two org-switch 403s:** both raw entries are `/v1/chat/sessions` responses inside the org-switch window. The UI optimistically changes active organization before receiving its new org-scoped JWT; backend tenant checks reject those stale-context chat requests. The report marks these as expected fail-closed transition responses. There were zero unexpected authorization failures and no modal endpoint errors. This is existing tenant isolation behavior, not a PB3 modal regression.

## Final evidence

- Fresh `npm.cmd test`: **54/54 passed, 0 failed**, all nine standard frontend test files.
- Fresh `npm.cmd run build`: **1,911 modules transformed**; entry `index-DRa56-3n.js`: **241.48 kB raw / 61.59 kB gzip**.
- The original modal-scope defect reproduction and all Section 9 source/artifact fingerprints were independently checked. Current browser script/report/log hashes are recorded in Section 9.5 of the implementation report.
- Baseline matched; zero backend modifications; zero staged files; protected frontend hashes unchanged; `git diff --check` passed. Docker cleanup reported exit 0 and zero named-resource matches.
- Accepted PB3 v2 paired benchmark evidence is reused because the correction only affects modal/context handling and the harness assertion. Accepted PB2 backend evidence is reused (**1,670 passed, 0 failed, 10 skipped**); no backend rerun was needed.
- Pre-existing product qualification remains: automatic raw DOCX preview needs OOXML MIME and filename headers from the existing backend download route. Structured-text fallback works; the isolated viewer proof is not end-to-end raw-preview evidence.

This final review changed only browser-harness assertions and acceptance documentation; it made no application-code changes. No staging, commit, push, deployment, production access, or spending occurred. The prior HOLD entries below are historical and superseded by this final acceptance.

---

# Performance Batch 3 Ã¢â‚¬â€ Targeted Final Acceptance (2026-12-29)

**Verdict: HOLD Ã¢â‚¬â€ MATERIAL CORRECTIONS REQUIRED.** Baseline `HEAD` matched `5975c1e22cfbb82fff8298f79ef76b1be96f959b`. This consolidated review reuses the corrected v2 benchmark and retained browser evidence, independently inspected relevant source and fixtures, and freshly ran the frontend suite and production build. No application code was changed in this review.

## Material PB3 finding

### Open lazy modals can reopen after a protected-context transition

`ResilientModalBoundary` cancels an import when `scopeKey` changes, but its effect immediately starts another import whenever `isOpen` remains true. In `App.jsx`, most protected modal `isOpen` values are independent local flags (including RBAC, HITL, organization settings, webhook, ROI, and compliance); `clearProtectedOrgState` does not clear those flags. Logout and organization transitions therefore change the scope while leaving the modal open flag set. Once the new loader resolves, the boundary passes the component to the new context. This does not preserve the required invariant that a modal opened under one session or organization cannot reappear under another.

The retained cross-tab check held an RBAC chunk across `AUTH_LOGOUT` and observed no stale heading 600 ms after releasing it, but the report is not sufficient to close this source-level path: it injects an event directly, records `token_cleared=false`, does not reload, and does not establish that every still-open modal flag is closed before the boundary starts a replacement import. This is a PB3 regression in modal scope handling and a security-sensitive UI isolation defect. It is not evidence of a backend authorization bypass; modal requests remain subject to backend authorization. Correct the open-state/scope transition behavior and add a focused regression that changes scope while the modal is open and verifies no modal UI or old-context action is available after logout and organization/workspace changes.

## Findings accepted

- **Connector icon fallback:** stable candidate order is used by both `ConnectorIcon` and the six Node behavior tests. Failed URLs are marked attempted per connector, so they cannot loop; switching connector IDs resets attempts. Unclassified image errors are transient for 60 seconds, and `onLoad` clears transient cache state. Browser image error events do not expose HTTP status, and the component correctly does not infer 404/410 from them. The cache API permanently suppresses only an explicitly supplied 404/410 status; no runtime status-aware classifier is wired, so current image events stay transient. The tests exercise the actual `buildCandidateUrls`/`selectNextCandidateUrl`/failure-cache logic called by the component.
- **Benchmark methodology:** `raw_samples_v2.jsonl` has 24 rows: six alternating pairs Ãƒâ€” baseline/optimized Ãƒâ€” cold/warm. The v2 harness contains no Playwright route interception; hashed assets and synthetic API fixtures use one local server, with APIs `private, no-store` and assets immutable. CDP and server counters in retained rows support genuine warm cache: 0 JS transfer, 0 network encoded bytes, 0 asset server requests, 3 memory-cache JS assets, and 0 network JS assets for each warm load. Destination-ready `doc_nav_ready_ms` replaces the fixed wait. `startup_longtask_blocking_ms` is explicitly a custom navigation-start-to-app-ready long-task blocking sum, not standard TBT. Pair-cluster bootstrap uses six trial pairs. V1 warm-cache and fixed-delay navigation claims are explicitly superseded in implementation Section 8. No new benchmark cycle was needed.
- **Lazy loading other than the scope defect:** loading and error UI are accessible; Cancel/Escape, bounded retries, fresh loader invocation, and runtime containment are implemented and covered by three utility behavior tests plus retained delayed-chunk and abort/retry browser evidence. `OrganizationSettingsModal` has no current UI opener; workspace settings routes to the settings studio. `SignInModal` is reachable from the session-superseded dialog; normal unauthenticated routing uses `AuthLandingView`. These are baseline wiring facts, not PB3 regressions.
- **Live Connectors:** the original false result was a test-fixture defect. The first fixture had `setup_completed` unset and hit the onboarding gate; the corrected fixture sets it true. The retained run shows the hub and 108-connector wizard loaded, records 51 non-vacuous Iconify requests and zero dead requests.
- **DOCX qualification:** the real upload/download path renders extracted structured text but does not load `DocxRawViewer`: the unchanged backend download response uses `application/octet-stream` and attachment disposition. The isolated OOXML proof establishes only that the viewer and vendor render when proper MIME and filename metadata are supplied. Comparison to the accepted PB2 baseline and unchanged backend confirms this is a pre-existing product limitation, not a PB3 regression. Keep automatic raw DOCX preview as a product qualification backlog item.
- **Logout token observation:** the browser test injected `AUTH_LOGOUT` without executing the initiating tab's logout path, so its `token_cleared=false` is an incomplete-event fixture result. Actual `logout()` synchronously invalidates client guards, removes access and refresh tokens from shared localStorage, then broadcasts `AUTH_LOGOUT`; the existing accepted PB2 session lifecycle evidence covers server-side logout revocation. Therefore no usable token is restored on reload in the real logout contract. This resolves the token observation, separately from the modal scope defect above.

## Fresh checks and evidence integrity

- `npm.cmd test`: **48/48 passed, 0 failed**. Standard script includes all nine intended test files, including icon fallback/recovery, lazy recovery, and PB3 checks.
- `npm.cmd run build`: **1,911 modules transformed**, exit 0. Entry `index-BYqE6wGF.js`: 239.47 kB raw / 61.13 kB gzip. Existing large PDF vendor chunk advisory remains. No production dependencies were added for PB3.
- Independently recomputed SHA-256 values for all 23 source/evidence items listed in implementation Section 8.3 matched. Raw evidence has 24 rows. Docker cleanup listing records exit 0 and zero `pb3-corr` matches across containers, networks, volumes, and images.
- `HEAD` matches expected baseline; zero backend modifications; zero staged files; `git diff --check` exit 0; protected frontend hashes match the Section 8.3 values. PB2 backend evidence is reused as authorized: 1,670 passed, 0 failed, 10 skipped (not rerun in this review).
- The browser report is **26/28**, not a full pass: the DOCX raw-vendor assertion is the documented pre-existing product limitation, and the logout lazy-modal check is insufficient to close the scope defect. The retained interactive screenshots and logs are inspected evidence, not freshly executed in this acceptance.

## Classification and next step

- **Actual PB3 regression:** protected lazy modal may reload/reopen after session or organization scope changes.
- **Genuine backend/session security blocker:** none established by this review; the cross-tab token observation was caused by an injected incomplete event and is resolved by the initiating logout contract plus accepted PB2 session evidence.
- **Pre-existing product qualification:** raw DOCX viewer is bypassed by current backend download MIME/disposition; structured text fallback works.
- **Optional follow-up:** expose or remove the unreachable `OrganizationSettingsModal` opener; these are not acceptance blockers.

Next: correct modal open-state handling at logout and organization/workspace transitions, add focused behavior coverage, and repeat targeted lazy-modal acceptance. No broad benchmark or backend rerun is required. No application code, staging, commit, push, deployment, production access, or spend occurred in this acceptance.



---

# Performance Batch 3 Ã¢â‚¬â€ Independent Acceptance

**Date:** 2026-12-28
**Baseline:** `5975c1e22cfbb82fff8298f79ef76b1be96f959b` (matched)
**Verdict: HOLD Ã¢â‚¬â€ MATERIAL CORRECTIONS REQUIRED**

## Consolidated findings

### 1. Connector icon fallback selection fails after a preferred URL errors

In `frontend/src/components/ConnectorIcon.jsx`, `candidates` is filtered against `FAILED_ICON_URLS` before `failedCount` indexes it (around lines 303Ã¢â‚¬â€œ323). On a preferred URL error, `handleError` adds that URL to the set and increments the index. The next render removes the failed preferred URL, so the vendor fallback shifts to index 0 while `failedCount` is 1. `currentUrl` is therefore undefined and `CategoryFallback` renders; the valid vendor fallback is skipped. Any error, including transient network failure, is cached for the rest of the page session.

**Required correction:** select the first non-failed candidate from the stable original mapping (or keep the candidate list stable while advancing), and distinguish confirmed permanent 404 responses from transient errors before session-negative-caching a URL. Add behavior-level tests that fail the preferred icon, observe the vendor fallback, and cover a transient failure/retry policy. This is a functional defect in the stated fallback behavior.

### 2. Required interactive browser coverage is missing

Retained `browser_e2e_report.json` is **13/14**, with `live_connectors_loaded=false`. The run never recorded an imported `LiveConnectorsHub` or `ConnectDataSourceWizard` chunk. `zero_dead_iconify_requests=true` is consequently vacuous: `iconify_requests` is empty. The report has no screenshots, URL/state assertion, or DOM evidence to distinguish a locator/setup issue from an application navigation or lazy-load failure.

The run also did not open the `Connect Data Source` wizard, an actual binary PDF or DOCX preview, or the newly lazy-loaded sign-in, organization setup/settings, or HITL modals. Static Vite chunk presence and source-pattern checks do not establish these interactive paths or preserve their callbacks and authorization-scoped state through module loading.

The critical modal Suspense boundaries use `fallback={null}`. On a slow chunk request, sign-in, organization setup/settings, and HITL actions have no visible pending state. A rejected lazy import reaches the app-wide error boundary in `frontend/src/main.jsx`, rather than a modal-scoped retry; the root fallback offers a reload action that clears local storage. This error path was not exercised.

**Required targeted evidence:** a disposable authenticated browser run that proves Live Connectors navigation, wizard opening, and actual binary PDF and DOCX preview rendering; open and dismiss or complete the critical sign-in, organization setup/settings, and HITL modal flows. Capture the visible state and loaded chunk for each. Resolve the 13th failed check based on the observed browser result. No unrelated browser matrix is required.

**Required loading/failure correction:** show an accessible pending state for the critical modal chunks and provide a scoped retry/error path for failed chunk loads. Add delayed-chunk and rejected-chunk behavior coverage without weakening PB1 authentication-transition protections.

### 3. Warm-cache benchmark did not have an active HTTP cache

`benchmarks/performance/batch3/bench_pb3.mjs` installs a catch-all `context.route('**/*', ...)` in every measurement context before both the warm-up navigation and the measured reload. Playwright documents that enabling request routing disables HTTP cache ([BrowserContext API](https://playwright.dev/docs/api/class-browsercontext)). Thus the second navigation in `cacheMode === 'warm'` is not an HTTP-cache-warm run. The retained summaryÃ¢â‚¬â„¢s cold and warm `initial_js_transfer_bytes` are exactly identical for each variant on every pair (baseline `158,461`, optimized `116,339`), consistent with the disabled cache. Warm-cache timing, memory, LCP/DCL, and related claims are not accepted as warm-cache evidence.

**Required targeted evidence:** rerun only the warm-cache browser samples using a fixture strategy that leaves ChromiumÃ¢â‚¬â„¢s HTTP cache enabled (for example, serve deterministic API fixtures from the local server rather than installing a Playwright route). Retain per-resource transfer/cache evidence showing repeat JS assets are memory/disk cached. Keep the six-pair alternating design; no full benchmark expansion is needed.

### 4. Navigation and TBT labels overstate what the harness measures

`doc_nav_ms` is measured as elapsed click time plus a fixed 600 ms wait; the harness does not wait for or assert the destination viewÃ¢â‚¬â„¢s loaded state. The retained warm p50 increase is `+22.5 ms`; paired mean delta is `+35.17 ms`, with pair-bootstrap 95% CI `[+10.83, +62.67] ms`. This is a reproducible signal in the recorded samples, but the fixed-delay measurement is not a completion-time measurement, and the invalid warm-cache setup prevents interpreting it as a warm-cache navigation penalty.

The `tbt_ms` observer sums `max(long-task duration Ã¢Ë†â€™ 50 ms)` from navigation start until the harness captures metrics after `networkidle` and an additional 300 ms. That is a custom startup-interval long-task blocking sum, not the standard Total Blocking Time window. **Required correction:** label it as the custom interval metric, or implement/document a standard TBT measurement. For `doc_nav_ms`, wait on a deterministic content-ready signal and measure through that signal in the targeted corrected browser run.

## Findings that passed review

- Baseline HEAD is the expected PB2 commit. The eight changed source/test/benchmark file hashes listed in the implementation report match current files; all seven retained artifact hashes match the report.
- A fresh local `npm.cmd test` run passed **20/20**. The explicit `node --test src/utils/batchLoader.test.js src/utils/folderTree.test.js src/utils/pb3Optimizations.test.js` run passed **19/19**. Together, **39/39** passed. The PB3 tests are source-text assertions, not React/browser behavior tests, and the package `test` script excludes all three of these supplementary files. They should be converted/augmented with behavioral tests and included in the standard test command so the coverage runs in ordinary CI.
- A fresh `npm.cmd run build` passed and transformed **1,908 modules**. The build produced separate lazy viewer chunks and kept `pdf-vendor`/`docx-vendor` out of the entry chunk graph. Retained raw bundle artifacts support the reported raw bundle reductions. Gzip figures vary slightly by compressor/settings: retained optimized bundle records `59,107` bytes for the entry while the current Vite build reports `59.27 kB`; document the compression method when comparing exact gzip totals. Bundle reduction itself is clear; browser timing benefits remain less certain.
- `prefetchTabChunk` invokes only mapped dynamic JavaScript imports, coalesces repeat hover/focus attempts with a set, and deletes a failed prefetch entry to permit another attempt. Inspection found no API fetch in the prefetch function. No changes to PB1 auth transition helpers or `AuthContext` were present; ADR-0001Ã¢â‚¬â„¢s no persistent permission-sensitive response cache remains respected by the inspected PB3 change.
- PDF/DOCX lazy component branches retain their existing `fileHref`/byte props and are reached only through the existing `DocumentReader` view conditions. No static change to document authorization was found. Interactive binary validation is still required as above.
- `Outfit` is not referenced by application CSS/source; the remaining page typography uses Inter/Newsreader/Playfair/JetBrains Mono. The removed connector IDs no longer occur in the mapping. `decoding="async"` is a browser hint and showed no static concern.
- The retained browser report has zero recorded page errors and HTTP 5xx, but that does not close the missing workflow checks. Docker cleanup lists containers, networks, volumes, and images with exit 0 and zero matches. No backend files changed; PB2 backend evidence remains accepted and reused. The protected component hashes match their accepted values. No files were staged.

## Minimum next action

Fix `ConnectorIcon` fallback selection and negative-cache policy, add behavioral tests to the standard frontend test command, then run the focused browser checks listed above and correct the warm-cache harness/measurement labels. Reuse the retained cold-cache and PB2 evidence; do not rerun the backend suite or broad browser matrix.
