# Trulin Product Qualification Batch 1 — Independent Acceptance

**Decision: PASS — READY FOR FOUNDER COMMIT APPROVAL**
**Review date:** 2026-12-29
**Repository baseline:** `main`, `3fb48d14cf1ed9d1db5e7e038a0083c039e6d3fe`

## Scope and evidence standard

Reviewed the PQ1 plan, matrix, implementation report, changed source and tests, browser report v3 and screenshots, canonical backend logs, migrations output, cleanup listing, and the retained SHA-256 manifest. The reported canonical suites/build and Chrome run were inspected as retained evidence; they were not rerun during this independent review. Source behavior and report/hash consistency were independently inspected. No application files were changed and no production service or external provider was accessed.

## Finding-by-finding acceptance

| Finding | Result | Independent review |
| --- | --- | --- |
| PQ1-D1 mobile sign-in | Accepted | The responsive layout places the sign-in panel first and permits vertical scrolling. Retained real-Chrome evidence at 390×844 measures the sign-in control at x=39, width=312, height=48, with `in_viewport=true`. |
| PQ1-D2 fabricated document text | Accepted | The OP-204 fallback is removed and empty content renders an explicit unavailable message. Browser evidence renders a real policy without OP-204 text. The new Node regression checks source patterns; it is not a component-render test, so missing-content UI behavior is supported by direct source inspection rather than a dedicated browser case. |
| PQ1-D3 lineage hash, trust, and version content | Accepted | Fake hash/trust values and the fabricated draft banner are removed; absent scores render as unavailable. The fetch selects `is_current` version content when available. Repository update logic synchronizes `Document.content_uri` with the new current version, supporting the component's top-level-first fallback. This was verified by source tracing, not a dedicated stale-version browser regression. |
| PQ1-D4 empty dashboard metrics | Accepted | The UI gates allow rate and latency on recorded decisions, uses an honest empty label, and removes the static sparklines. The live empty-organization browser scenario confirms no fabricated 100% and the honest empty state. |
| PQ1-D5 webhook latency claim | Accepted | The unsupported `< 50ms` statement is removed and replaced with `Async Queue`; the retained browser scenario confirms the label and absence of the SLA claim. |
| PQ1-D6 empty audit summary and crypto indicator | Accepted | Empty audit totals now return zero rate and latency. `cryptographic_token_verified=true` is consistent with this endpoint's required authenticated request: `workspace_access` depends on `active_member`, which resolves through `get_current_user`; that calls `decode_token` and rejects invalid or superseded access tokens. The field is not consumed by the frontend and the report does not claim an audit-row measurement. The integration test exercises the API response, including this contract. |
| PQ1-D7 persisted abstentions | Accepted | The exemption requires the exact server abstention metadata and no evidence references, and still requires a visible authorized workspace. Messages with evidence references remain on the existing evidence authorization path. The persisted integration test covers authorized abstention visibility, spoofed/unscoped messages, and a different workspace; browser evidence confirms the legitimate abstention renders. No tenant or evidence-revocation bypass was found. |
| PQ1-D8 empty quality metrics | Accepted | The quality monitor returns `None` when no total or cited events exist, the API regression checks `citation_accuracy: null`, and the dashboard treats it as absent. |

The added frontend test file contains source-pattern assertions rather than React behavior tests. That limitation is recorded above; retained Chrome evidence independently covers mobile sign-in, the empty dashboard, webhook wording, and chat rendering. API persistence/scope behavior is exercised by the retained backend integration test. No result is represented as runtime-tested where only source inspection was available.

## Verification reconciliation

- **Backend retained run:** canonical log reports 1,675 passed, 0 failed, 10 skipped; 1,685 collected nodes; migration head `j7e3f4a5b6c8`. The retained run's exit markers and logs were inspected, not executed again.
- **Frontend retained run:** 59 passed, 0 failed. **Production build:** 1,911 modules; reported entry bundle 241.86 kB raw / 61.65 kB gzip. These are implementation-run results, inspected in the report.
- **Browser retained run:** 10/11 scenarios passed, with zero HTTP 5xx, unexpected 4xx, page errors, or console errors. The failed F1 scenario attempted a workspace token using the UI's `ws_<hex>` workspace identifier while the route requires a root-folder UUID. The same report records successful organization-scoped token creation, no raw token exposure, and successful revoke. This is the documented **PQ4 MCP workspace-token contract defect**, not a PQ1 exit-gate failure or reason to weaken authorization. It remains visible as a failure and is not described as a fully passing browser suite.
- **Hash verification:** all 19 SHA-256 entries in the implementation manifest matched the current corresponding files/artifacts. Protected component hashes match the recorded values. The backend fingerprint and test inventory values match the retained fingerprint record.
- **Browser scope:** the report demonstrates the mobile sign-in, signup/setup, invite/RBAC, empty dashboard, upload/detail/workspace isolation, mocked-provider chat, webhook label, and logout journeys. Mock extraction and mock LLM behavior are not evidence of real provider qualification.
- **Hygiene:** expected baseline HEAD is exact; no files are staged; protected `CandidateApprovalsStudio.jsx` and `PatternApprovalBoard.jsx` hashes match; all three unrelated untracked PB3 scripts remain present; Docker cleanup artifact reports zero matches; `git diff --check` exits 0 (with a line-ending normalization notice for `docs/DEVELOPMENT_STATUS.md`).

## Qualification boundaries and documentation finding

The matrix has **22 feature rows** (lines 11–32). Independent recount found that the implementation summary had grouped audit export and webhooks into one row, causing its implemented-but-unverified total to be short by one. The matrix classifications were unchanged; the summary now reports 8 functional, 4 partially implemented, 4 implemented-but-unverified, 3 simulated/mock, 2 external qualification required, 1 not implemented, and 0 broken (22 total). Mocked/simulated extraction, chat, and MCP proxy capabilities are labeled accordingly; live connectors remain externally unqualified; rows marked implemented-but-unverified retain their stated visual or delivery gaps. The roles/member-management row accurately qualifies role enforcement evidence, while its full UI CRUD click-through remains deferred to PQ6.

Deferred findings remain:

- Raw DOCX inline preview: PQ2; current structured-text fallback works, but backend MIME/disposition prevents automatic raw inline preview.
- MCP workspace-token identifier contract: PQ4.
- Google-only authentication UX and automatic demo seeding during registration: PQ5.
- Real provider traffic and real LLM behavior are not qualified by mock or simulated scenarios.

This acceptance is not a production-readiness declaration. No budget was spent. No staging, commit, push, deployment, or application change occurred.

## Next action

Founder approval is recorded for a local PQ1 commit. The documentation-only row-count and classification-total correction is complete; this did not change any accepted feature classification.
