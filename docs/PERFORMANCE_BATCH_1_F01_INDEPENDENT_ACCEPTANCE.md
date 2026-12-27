# Trulin Performance Batch 1 PB1-F01 Independent Acceptance

**Date:** 2026-12-27  
**Reviewer scope:** Read-only independent acceptance of the PB1-F01 correction and confirmation of PB1-F02 through PB1-F06 evidence. No application, test, or runner source was changed during this review.  
**Founder decisions:** PB1-FD-01 and PB1-FD-02 remain approved and were not reopened.

## Final verdict

**HOLD — MATERIAL CORRECTIVE IMPLEMENTATION REQUIRED**

The listed transition paths in `App.jsx` now synchronously invalidate the guard, and the fresh eight-scenario browser run passed. Source inspection found new material PB1-F01 gaps outside those scenarios: an old `/v1/auth/me` result can still overwrite or log out a newer session; the context-clear routine leaves organization-scoped audit summary and personas visible; and a superseded initial workspace request can leave `wsLoadingRef` stuck. These are correctness and tenant-context isolation defects. They were not dynamically reproduced in this run; the source paths and event order below establish the risks.

## Candidate identity and repository integrity

- Branch `main`; HEAD `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`.
- Before this acceptance report, the exact candidate contained **40 paths: 10 tracked modifications, 30 untracked paths, 0 staged paths**. Adding this authorized report makes **41 worktree paths**; the other 40 paths remain the candidate under review. No existing uncommitted changes were overwritten.
- Recomputed the documented sorted `SHA256  relative/path` manifest using the `backend/app`, `frontend/src`, and `frontend/e2e` inventory. It contains **393 files** and hashes to `B6A6EFBB13A879E81D5403C76F2C0B775EE9EE32DC5C00D0A2CE07DB3D5D4A5C`, matching the documented post-correction value. The fresh browser report records this fingerprint.
- Protected files are unchanged: `CandidateApprovalsStudio.jsx` `C2011121236A155D3F8D9B4A2FB8938F938EAEF2A3CEAEB2C33B281A9E6210B8`; `PatternApprovalBoard.jsx` `15BCE9BC265D3ADD7DD401B18372BD344F86344213DB13C5CF463579BD7A760A`.
- The four prior independent records are unchanged: `PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md` `EBC9F8B51C104221A7FA9C7A1DCB4F7CC74EE31E870965B79813BA6CEA69C574`; `PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md` `1EA441A42AB6DC996D9E66306BC8088D014F8B5012A3DE671BA989DBC90B0196`; `PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md` `B5FA39DC30516F457A9EEFC613CE724A0DDBDDB9D5A2157C5A29C101294CAF43`; `PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md` `AB8BB97A49EE56C3C24A8FFB4E78972B09E8D997D89C668B6DF6C82011E5EAD6`.
- `git diff --check` exited `0`; staged path count is `0`.

### Exact 40-path candidate inventory

Tracked modifications (10):

- `backend/app/api/v1/documents.py`
- `backend/app/api/v1/sources.py`
- `backend/app/db/database.py`
- `backend/app/db/repositories/claim_repository.py`
- `backend/app/main.py`
- `docs/DEVELOPMENT_STATUS.md`
- `docs/TESTING_AND_VERIFICATION.md`
- `frontend/src/App.jsx`
- `frontend/src/components/DocumentWorkspaceExplorer.jsx`
- `frontend/src/context/AuthContext.jsx`

Untracked paths (30):

- `backend/app/core/perf_middleware.py`
- `backend/scripts/seed_pb1_multiorg_e2e.py`
- `backend/tests/unit/test_performance_batch1.py`
- `benchmarks/performance/batch1/README.md`
- `benchmarks/performance/batch1/benchmark.py`
- `benchmarks/performance/batch1/compare_responses.py`
- `benchmarks/performance/batch1/dataset.py`
- `benchmarks/performance/batch1/memory_profile.py`
- `benchmarks/performance/batch1/run.ps1`
- `benchmarks/performance/batch1/summarize.py`
- `docs/PERFORMANCE_BASELINE.md`
- `docs/PERFORMANCE_BATCH_1.md`
- `docs/PERFORMANCE_BATCH_1_CORRECTIVE_REGISTER.md`
- `docs/PERFORMANCE_BATCH_1_F01_TRANSITION_CORRECTION.md`
- `docs/PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md`
- `docs/PERFORMANCE_BATCH_1_FINAL_EVIDENCE_REMEDIATION.md`
- `docs/PERFORMANCE_BATCH_1_FINAL_TARGETED_CORRECTIONS.md`
- `docs/PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md`
- `docs/PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md`
- `docs/PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md`
- `docs/PERFORMANCE_OPTIMIZATION_PLAN.md`
- `docs/adr/ADR-0001-auth-sensitive-client-caching.md`
- `docs/adr/ADR-0002-bounded-security-aware-compression.md`
- `docs/adr/ADR-0003-timing-semantics-and-benchmarking.md`
- `frontend/e2e/pb1_security_and_multiorg.mjs`
- `frontend/src/utils/batchLoader.js`
- `frontend/src/utils/batchLoader.test.js`
- `frontend/src/utils/folderTree.js`
- `frontend/src/utils/folderTree.test.js`
- `scripts/run_pb1_browser_e2e.ps1`

This report is the one separately authorized documentation addition, so the resulting worktree count is 41. The existing `DEVELOPMENT_STATUS.md` change remains within the 40-path candidate and is updated below as requested.

## Finding A1 — stale session verification can write after token replacement

**Classification:** A — material security/correctness blocker.  
**Source:** `frontend/src/context/AuthContext.jsx:331–376`, especially `:335–370`.

The `verifySession` effect starts `/v1/auth/me` using the token captured by that render. It has no abort/cleanup or captured guard generation. After the fetch resolves, a successful response is parsed and then writes `user`, `ctl_user`, `organization`, and `ctl_org` without checking that the captured token and auth generation are still current. Its `401`/`403`/`404` branch likewise has no freshness check after the response or `res.json()`; it can call `refreshSessionToken()` or `logout(false)` after a newer token has replaced the old one.

The deterministic event ordering is: start `/auth/me` with token A; receive token B and synchronously invalidate the guard; then deliver A's old success or denial. A stale success can persist A's profile and organization while B remains the active token. A stale `403`/`404` can clear B's session. The fresh browser suite exercises late application data responses during token replacement, but it does not hold or deliver `/v1/auth/me` responses. This finding is source-level; it was **not dynamically reproduced** in this acceptance run.

`refreshMyOrganizations()` at `frontend/src/context/AuthContext.jsx:687–712` has the same missing token/generation checks after its parallel requests and JSON parses. A delayed result can update `myOrganizations` or invitations after the auth context changes.

**Required correction:** bind these auth requests to an immutable captured token/user/epoch; abort or discard superseded requests; check freshness after fetch and every parse and immediately before React and local-storage writes, refresh, or logout. Add real browser regressions holding old `/auth/me` success and denial replies across replacement with another token.

## Finding A2 — context invalidation leaves organization-scoped state rendered

**Classification:** A — material tenant-context correctness blocker.  
**Source:** `frontend/src/App.jsx:1686–1698`; `auditSummary` state at `:1557–1567`, rendered at `:4611–4671`; organization personas are loaded by `fetchPersonas()` at `:1918–1936`.

`transitionProtectedContext()` calls `clearProtectedWorkspaceState()` before scheduling the new scope. That clear resets documents, claims, sources, conflicts, audit logs, totals, lineage, and the catalog. It does **not** clear `auditSummary` or `personas`. The audit view renders organization decision counts, rates, risk counts, and financial totals from `auditSummary`; `fetchPersonas()` stores an organization member list in `personas`. On an organization switch the prior values therefore remain available under the newly selected organization until new responses arrive, and can remain if those requests fail or are denied. The current Chrome scenarios check document sentinels and late replies, not these retained values. This is source-level evidence; it was **not dynamically reproduced** here.

**Required correction:** clear or scope-key these organization-protected values synchronously on organization/user transitions, then add an Org A → Org B regression that verifies old audit summary and member data are absent before and after a failed/denied B response. Workspace-only transitions may retain organization-wide data only if that behavior is explicitly intended and verified.

## Finding A3 — superseded workspace load can strand `wsLoadingRef`

**Classification:** A — material functional correctness blocker.  
**Source:** `frontend/src/App.jsx:1173–1219`, `:1244–1272`, and `:2608–2631`.

The automatic workspace load sets `wsLoadingRef.current = true` at `:1174`. If a cross-tab `WORKSPACE_CHANGED` arrives while that request is pending, the handler invalidates the guard at `:1248`. The original workspace load then returns at `:1194` or `:1197` because its captured context is stale, without resetting `wsLoadingRef`. The cross-tab handler can load and select the next workspace at `:1264–1271`, but does not clear the flag. Effect #3 returns early whenever the flag is true (`:2611`), so the new workspace's health/conflict and audit loads can remain suppressed. The fresh cross-tab scenario starts after workspace loading has completed and does not exercise this overlap. This is source-level event-order evidence; it was **not dynamically reproduced**.

**Required correction:** make workspace-load ownership/generation explicit and ensure every completion, cancellation, and supersession path releases only its own loading state. Add a browser regression that sends a cross-tab change while the initial `/workspaces` response is held, then verifies the new context loads and can recover after a failed request.

## Finding B1 — browser regression does not exercise every required condition

**Classification:** B — material evidence gap for the requested coverage. The 8/8 result below is real, but the harness does not establish all requested cases.

- Scenario 5 constructs another `BroadcastChannel` object **in the same page** and posts without `sourceTabId`; it exercises the listener, but is not a second browser tab and does not verify the production source-tab ID path end to end.
- The eight scenarios do not deliver a stale `404` response into an application continuation. The helper test checks `404` freshness logic in isolation; that does not test the `App.jsx` writer path.
- The suite does not cover the stale `/v1/auth/me` writer (Finding A1), old audit/persona state clearing (A2), or an overlapping workspace-list load (A3). Workspace creation's deferred JSON case and the existing stale 200/401/403 cases did pass.
- A component remount, explicit failed-create recovery, and same-context request behavior are not dynamically covered by these eight scenarios. Source inspection found the main guard snapshots cloned before adding request signals and found `'all'`/`null` normalization consistently applied to the guard and live workspace value; the specific pending cases still require focused runtime assertions.

**Required evidence after correction:** add a real second page/tab message, delayed stale 404, delayed auth-session success and denial, workspace-load overlap/recovery, and retained-state checks to the durable suite. Keep positive same-context and recovery controls.

## Finding B2 — restricted policy prevented invocation of the `.ps1` entry points

**Classification:** B — runner-entry-point limitation, mitigated for this run by equivalent direct execution. `Get-ExecutionPolicy` returned `Restricted`. Neither `scripts/run_pb1_browser_e2e.ps1` nor `scripts/verify_backend.ps1` was invoked, and no policy change or bypass was attempted. The browser suite was run through its documented Docker/Node setup with the exact checked-in E2E module; the full backend suite and Alembic checks were run through direct Docker Compose. Both used fresh uniquely named disposable projects and verified `current_database()` before migration/test execution.

The checked-in browser runner's source fingerprint code includes `backend/app` and `frontend/src`, but omits `frontend/e2e`. For the fresh direct browser run, the original sorted manifest algorithm was applied to the documented three-directory, 393-file inventory and the resulting `B6A6…D4A5C` fingerprint was explicitly passed to the E2E module. The resulting report therefore binds the browser run to the harness source. The previous retained correction report has the expected SHA-256 but embeds the runner's narrower fingerprint; it is treated as historical evidence, not as the fresh independent result.

## Fresh independent verification

| Check | Result | Evidence / qualification |
|---|---|---|
| `npm.cmd test` | **19/19**, exit `0` | Fresh run in `frontend/`; duration 223.76 ms. |
| Batch 1 helper tests | **11/11**, exit `0` | `node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js`; includes A→B→A and live workspace mismatch helper controls. |
| Frontend production build | Exit `0` | 1,908 modules; `index-cfVP1n55.js` 436.99 kB / 97.45 kB gzip; existing 500.16 kB PDF vendor chunk warning. |
| Comparator controls | **12/12**, exit `0` | Fresh `python benchmarks/performance/batch1/compare_responses.py --self-test`. |
| Durable Chrome E2E | **8/8**, exit `0` | Direct equivalent invocation; `all_passed=true`, no page errors, unexpected console errors, or HTTP 5xx. Report SHA-256 `B4CE106D15C7ECB86B8DCDC9544F70F7FB7AC19B7CEEF4D83AB4F115B88AAACF`; source fingerprint `B6A6EFBB13A879E81D5403C76F2C0B775EE9EE32DC5C00D0A2CE07DB3D5D4A5C`. Scenarios include F02 revalidation `1→2→3`, multi-org late replies, token replacement, cross-tab listener stimulus, real Back/Forward, deferred create JSON, and UI sign-out. Finding B1 limits its coverage. |
| Alembic and backend | **1,619 passed, 10 skipped, 5 warnings, 5 subtests**, `PYTEST_EXIT=0` | Fresh direct Docker Compose project `trulin-verify-pb1acc-20261227c`; database `trulin_test_fresh_2612271532`; `APP_ENV=test`, `LLM_PROVIDER=mock`, internal PostgreSQL port 5432. `current_database()` matched before migration. `alembic upgrade head`, `alembic current` (`i6d2e3f4a5b7`), and `alembic check` all exited `0`; check reported no new upgrade operations. Pytest completed in 111.55 s. |
| Cleanup | Exit `0`; no invocation resources remain | Fresh browser project `trulin-e2e-pb1acc-20261227a` / DB `trulin_test_fresh_2612271515` and backend project `trulin-verify-pb1acc-20261227c` / DB above. Post-run Docker inventory found no matching containers, networks, volumes, or images. Zero `.token` files under the new evidence directory. No port 5433 or production DB access. |
| `git diff --check` | Exit `0` | Fresh final check; staged count remains `0`. |

The backend evidence hashes are: `pytest-run.log` `4303EFB0DB05CE5630688F33DA82F2F89DC3C5EF84004345D6CAC2B03934A835`; `alembic-upgrade.log` `635E68BF3670E833C06AC1038255473A8FF5171E3EC8047D8C38280A4AF0CB05`; `alembic-current.log` `550A5F18109841C7F25D50C42FDDE7FD4E4BBCCFA9542ECE9C49C5514C40EA75`; `alembic-check.log` `764B08C76C2885DF34B1EABE955772EB49348598C8C674A3673556E98D0ED1ED`.

One initial backend wrapper attempt stopped on PowerShell's native-stderr handling; its invocation-owned image was explicitly removed. The successful rerun used a new project/database and exited cleanly. It did not contact any existing database.

## PB1-F02 through PB1-F06 and founder trade-offs

- Fresh comparator self-controls pass 12/12. Independently reran the retained benchmark summarizer without rerunning the expensive benchmark. The baseline resolves to pinned commit `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`; retained pooled A/B/C evidence is 3,900 requests, zero HTTP errors, and B/C each 13/13 equivalent across the exact 13 endpoint families. This is artifact recomputation, not a new benchmark run.
- The F01 changes are frontend-only. No backend compression, timing, comparator, or benchmark implementation changed. The recorded gzip CPU/tail trade-off remains accepted under PB1-FD-01. The identity compatibility override remains approved under PB1-FD-02; no strict 406 behavior was introduced. The fresh backend suite includes the current compression and live ASGI negotiation regressions.
- The older retained F01 report at `verify-artifacts/pb1-f01-transition-20261227/browser/pb1-multiorg-report.json` hashes to the requested `DF2B5E9AAD8365D4DDDA041FB634F793023ECEF9588D126CB23237E5510C65D5`; the fresh independent report is the separately preserved artifact listed above.

## Remaining scope and exact next action

`TR-014`, `TR-015`, `TR-018`, and `TR-019` remain open. Performance Batch 1 acceptance does not establish production readiness. No application/test changes, Git staging, commits, pushes, deployment, production database access, Batch 2–4 work, orchestrator integration, or paid services were performed.

**Next action:** make a narrowly scoped, separately authorized PB1-F01 correction for findings A1–A3, then add and run the missing real cross-tab, delayed 404, old `/auth/me` success/denial, protected summary/persona clearing, and overlapping workspace-load recovery regressions. On a PowerShell host whose existing policy permits the project runners, rerun the documented runners with fresh names, for example:

```powershell
.\scripts\run_pb1_browser_e2e.ps1 -ProjectName "trulin-e2e-pb1fix-20261227a" -DisposableDb "trulin_test_fresh_2612271540" -OutputDir "verify-artifacts\pb1-f01-final-20261227\browser"
.\scripts\verify_backend.ps1 -ProjectName "trulin-verify-pb1fix-20261227a" -DisposableDb "trulin_test_fresh_2612271541" -OutputDir "verify-artifacts\pb1-f01-final-20261227\backend-verify"
```

Do not alter or bypass this host's execution policy to run those scripts.
