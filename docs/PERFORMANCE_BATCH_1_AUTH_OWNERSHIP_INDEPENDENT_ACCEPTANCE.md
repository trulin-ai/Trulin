# Performance Batch 1 — Authorization Ownership Final Independent Acceptance

**Date:** 2026-12-27

**Repository:** `B:\Trulin`

**Branch / HEAD:** `main` / `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`

**Verdict: HOLD — MATERIAL CORRECTIVE IMPLEMENTATION REQUIRED**

This read-only acceptance reviewed the current source, frontend regressions, retained benchmark and browser evidence, backend session issuance paths, source fingerprints, and repository integrity. It found material authorization-scoped render gaps in `HomeOverview` and `UserProfileStudio`, and a backend `active_session_id` ordering risk that the synthetic browser/unit tests do not exercise. The accepted gzip performance trade-off and both-prohibited identity compatibility policy were not reopened.

## Scope and authorization

This acceptance did not edit application or test files; run Git mutation commands; access production or the development database; switch branches; stage, commit, push, reset, stash, or clean; change execution policy; or perform Batch 2–4 work. The only intended writes from this acceptance are this report and its entry in `docs/DEVELOPMENT_STATUS.md`. No spending or orchestrator integration occurred. `TR-014`, `TR-015`, `TR-018`, and `TR-019` remain open.

## Material findings

### C1 — Home dashboard values are not owned by the current authorization scope

`frontend/src/components/HomeOverview.jsx:127-142` stores claims, conflicts, escalations, telemetry, audit summary, drift analysis, and quality metrics in unscoped component-local `stats`. The effect at `:150-223` depends on token, organization, and workspace, but does not clear or scope-key `stats` when those inputs change. It only sets state after all nine replacement requests complete. Its `cancelled` flag prevents an old request from writing after effect cleanup; it does not prevent the already-rendered old state from remaining visible during the new scope’s fetches. `App.jsx:4398-4400` keeps the component mounted while the home tab remains active.

This includes `decayed_claims` from `/v1/steward/drift`; that route returns claims filtered by authenticated workspace membership and audit permission (`backend/app/api/v1/drift.py:24-34`). Consequently, Org A or prior-session values can remain visible after a scope transition while Org B/current-session requests are pending. This was identified by direct source inspection; it was not dynamically reproduced in this acceptance.

### C1 — Profile form state can render the previous user’s values on the first transition render

`UserProfileStudio` holds `editName`, `editTitle`, `editDepartment`, `editPhone`, `editBio`, and `editAvatarUrl` in local state (`frontend/src/components/UserProfileStudio.jsx:169-185`). The effect at `:206-225` updates those fields after a user/persona change. The avatar correction now sets the new value directly, but still does so in a passive effect. The component has no authorization-scope `key` at its `App.jsx:5256-5260` consumer. If the profile tab is active during an account/session change, the existing form state can therefore render for the changed props before the effect resets it. `activeAvatarUrl` prefers retained `editAvatarUrl` (`UserProfileStudio.jsx:395`).

The existing Scenario 12 does not assert profile form/avatar isolation. This is a source-level finding, not a fresh browser reproduction.

### C2 — Latest frontend intent does not guarantee the backend’s authoritative active session

The frontend coordinator orders which response may become active, and the unit/browser additions verify both frontend response completion orders. However, both `switch_organization` (`backend/app/api/v1/organizations.py:585-607`) and `accept_invite_direct` (`:1222-1280`) write a new `User.active_session_id` and commit before returning a token. `get_current_user` rejects any token whose `session_id` differs from that row (`backend/app/api/deps.py:84-87`).

For two already-dispatched operations targeting the same membership row, database lock/commit order is not tied to frontend intent. Aborting or discarding the earlier HTTP response does not establish that its server handler stopped before committing. If the later-intent request commits first and the earlier request commits after it, the UI can retain the later token while the database now recognizes the earlier session ID, making the UI’s winning token fail with `SESSION_SUPERSEDED`. The row lock in the switch route serializes writes but does not encode operation intent. This is a source-derived race requiring an actual backend concurrency regression or another server-side ordering/invalidation guarantee; the retained browser race uses synthetic fetch stubs and the helper test only covers frontend ownership.

This acceptance did not reproduce the sequence against a live disposable backend. It is therefore a material correctness risk, not a claimed runtime failure.

### Additional precision gap — transition exemption does not check the HTTP method

`frontend/src/utils/apiClient.js:28-29` exempts requests by URL pathname alone. The correction report describes an exact `POST` exemption, but `applicationFetch` does not inspect `init.method` or `Request.method`. Current backend routes are POST, so this did not independently establish a present exploitable endpoint; pinning the exemption to POST is a narrow corrective action and regression expectation.

## C1–C3 and PB1 evidence reconciliation

- **C1:** Full-scope synchronous readers for App-level audit summary, personas, and active persona are present. The current source does not extend that ownership to HomeOverview’s local dashboard state or UserProfileStudio’s local form state. C1 is not accepted.
- **C2:** `createOrgTransitionCoordinator` is present and its 15-case helper suite passes. Scenario 13/14 are useful frontend response-order and invitation-state regressions, but use synthetic fetch behavior; they do not prove backend `active_session_id` remains aligned with the UI winner under concurrent commits. C2 is not accepted pending backend semantics and runtime coverage.
- **C3 / browser report:** The retained JSON contains 14 scenarios, all marked passed, with zero recorded page errors, unexpected console errors, or HTTP 5xx. Its SHA-256 is `B358767F77538FD60C62A6B07DC51471270BC831486EEC5C7E8443BEF301F72C`; its embedded 393-file source fingerprint matches a fresh recomputation: `150A97948ABBD9C27020EAA0CC61C3700B3687D0A9E060DD570DCA2EF9D6B69E`. This is integrity verification of historical evidence, not a fresh browser run. Scenario 12’s MutationObserver samples DOM after mutation notifications; it is not an instrumented React commit hook and does not itself prove that every transient committed DOM state was sampled before passive effects. It supports the recorded observations but cannot close the uncovered profile/dashboard consumers.
- **PB1-F02–F06 retained benchmark:** The retained benchmark pins baseline commit `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`, reports 3,900 historical requests and zero recorded HTTP errors. This acceptance reran the comparator against the retained snapshots; B and C each matched all 13 endpoint families. The request load itself was not rerun. The current comparator self-test passed 12/12 controls.
- **PB1-FD-01 / PB1-FD-02:** Both remain approved. No defect found here in the approved gzip trade-off or both-prohibited identity compatibility override. Strict HTTP 406 behavior remains intentionally unimplemented; existing live ASGI regression and ADR-0002 remain the recorded basis.

## Verification performed in this acceptance

| Check | Result | Evidence class |
|---|---:|---|
| `npm.cmd test` | 19/19 passed, exit 0 | Fresh execution |
| `node --test src/utils/folderTree.test.js src/utils/batchLoader.test.js` | 15/15 passed, exit 0 | Fresh execution |
| `npm.cmd run build` | Exit 0; 1,908 modules; main bundle 445.52 kB / 99.67 kB gzip | Fresh execution; existing PDF vendor chunk warning at 500.16 kB |
| Comparator `--self-test` | 12/12 controls passed, exit 0 | Fresh execution |
| Comparator on retained A→B and A→C snapshots | 13/13 endpoint families equivalent for each pair | Fresh artifact recomputation; benchmark itself historical |
| 393-file fingerprint | `150A9794…D6B69E`, exact full digest above | Fresh recomputation |
| Historical browser report | 14/14 scenarios marked passed; report digest matches recorded hash | Historical artifact inspected and hash-checked; not a fresh browser run |
| Backend full verifier / fresh browser run | Not executed | Environmental/evidence limitation below |
| `git diff --check` plus untracked report whitespace scan | Exit 0; no trailing whitespace | Fresh execution after documentation write |

The full backend suite was not run. Ordinary Docker access failed with named-pipe permission denied, and automatic review rejected an elevated retry because the user explicitly prohibited permission/sandbox bypasses. The PowerShell execution policy is `Restricted`; no `.ps1` runner was invoked or bypassed. No disposable database or Docker resource was created by this acceptance. This is a verification blocker, separate from the material source findings.

## Repository integrity

- Branch and HEAD remain `main` / `3718295332f9c1b8c192a724ea02f7ac0cca9ca5`.
- Before this report: 13 modified tracked paths, 34 untracked paths, zero staged paths (47 worktree paths). The previously authorized documentation additions are included in that inventory; they are not unexplained implementation drift. This report adds one untracked documentation path; the authorized status update changes an already modified documentation path.
- The six prior independent audit reports were checked against their recorded SHA-256 values and all matched: `PERFORMANCE_BATCH_1_INDEPENDENT_REVIEW.md`, `PERFORMANCE_BATCH_1_FINAL_ACCEPTANCE_REVIEW.md`, `PERFORMANCE_BATCH_1_INDEPENDENT_FINAL_AUDIT.md`, `PERFORMANCE_BATCH_1_TARGETED_ACCEPTANCE.md`, `PERFORMANCE_BATCH_1_F01_INDEPENDENT_ACCEPTANCE.md`, and `PERFORMANCE_BATCH_1_AUTH_LIFECYCLE_INDEPENDENT_ACCEPTANCE.md`.
- Protected `CandidateApprovalsStudio.jsx` and `PatternApprovalBoard.jsx` were not touched by this acceptance. No Git state mutation was performed.

## Required next action

Keep this batch on hold. Correct authorization-scope rendering for HomeOverview and UserProfileStudio, and define/enforce backend session issuance ordering for overlapping same-membership operations (including committed invitation acceptance). Add regressions for the first rendered frame and for backend commit ordering. Then rerun the targeted browser and full backend acceptance using only normally available, verified disposable test infrastructure. Preserve the approved gzip and HTTP compatibility decisions and keep TR-014, TR-015, TR-018, and TR-019 open.
