# Trulin Live Connector Completion Batch — Independent Acceptance

**Date:** 2026-12-28  
**Baseline:** `main` at `af0174df3d04340fc0283314b765dfa0e1d1740d`  
**Verdict: PASS — READY FOR FOUNDER COMMIT APPROVAL**

This is the targeted independent re-review of Section 7’s GitHub multi-batch correction, its shared sync-engine changes, and the four new persisted regressions. The previous continuation finding is closed. This verdict accepts the local implementation evidence; it does not qualify any connector against a real provider or authorize production use.

## GitHub continuation and inventory

- **Snapshot binding and restart:** `GitHubConnector.sync()` derives its snapshot key from active branch, Git tree SHA (with a deterministic path/blob fallback), and a digest of the selected-asset scope. It deduplicates paths and uses deterministic sort order. A continuation is resumed only when branch and snapshot key match and the cursor path still precedes entries in the current tree. Changed trees, changed selection, malformed cursors, and non-resumable cursors restart from index zero with a warning.
- **Content binding:** every selected tree entry’s blob SHA is used in the same-origin GitHub Blobs API URL. The request does not use a moving branch URL for content. `ingest_markdown()` derives the stable external identity from `github://{repo}/{path}`. Thus traversal identity and fetched content both come from the pinned tree listing.
- **Cross-batch identity accumulation:** each actually returned document is upserted as a source-scoped `ConnectorAsset` under its exact external asset ID and tagged with the snapshot key. The final run unions current-page IDs with active source assets tagged for that same immutable tree and selection. The 65-entry persisted regression uses a deterministic ordered tree and verifies the two disjoint SHA ranges (`000–049`, `050–064`), no overlap, the 65-document final inventory, removal of the old asset, and a subsequent sync starting at item 000. Source inspection confirms the asset IDs are generated from each exact tree path; the persisted mismatch regression removes a specific prior-page asset and proves that the final run fails closed instead of treating the count as sufficient.
- **Marker reuse:** snapshot markers are source/org scoped and tied to an immutable tree SHA plus selection digest. A retry of the same snapshot may reuse successful prior-page assets because those exact path/blob identities remain members of that same snapshot. A different tree or selection has a different key and cannot reuse those markers. Earlier blob errors are carried in the continuation; a terminal run with cumulative errors clears the continuation but does not reconcile deletions or advance freshness. I found no path where an abandoned marker for a different snapshot can satisfy the current snapshot’s inventory.
- **Freshness, deletion, and atomicity:** no authoritative deletion occurs on a partial, errored, incremental, or non-authoritative inventory. A terminal successful run checks accumulated inventory before reconciliation. If the accumulated set is short, it clears the continuation while preserving `last_synced_at` and returns partial. On success, reconciliation, continuation removal, `last_synced_at` advancement, and `last_snapshot_id` checkpoint update occur in the same database transaction. A terminal incomplete scan clears stale continuation so the next run starts from zero.
- **Interrupted work and worker fencing:** a timeout during a later page fails the run and rolls back page writes; the prior continuation and freshness timestamp remain. The next run resumes the same snapshot and can finish. Existing post-fetch and pre-publication fencing remains in the shared engine, so a stale/cancelled worker rolls back before reconciliation or checkpoint publication.

## Four persisted GitHub regressions

Section 7’s canonical collection lists all four new tests in `test_live_connector_completion.py`:

1. `test_github_multibatch_persisted_completion_reconciliation_and_subsequent_sync` — two-batch identity coverage, no early deletion, final reconciliation/checkpoint clearance, then a clean new scan.
2. `test_github_snapshot_change_mid_scan_restarts_safely_and_reconciles` — changed tree discards the old cursor and reconciles only the new 20-entry tree.
3. `test_github_interrupted_sync_and_earlier_blob_error_recover_safely` — cumulative blob failure refuses deletion/freshness advancement; an interrupted terminal page preserves continuation and can later finish.
4. `test_github_accumulated_count_mismatch_fails_closed` — removal of one exact prior-page asset causes a partial result, no deletion, unchanged freshness, and continuation reset.

The retained canonical backend run is **1,657 passed, 0 failed, 10 skipped**, with five warnings and five subtests. Alembic reached `i6d2e3f4a5b7` and reported no new upgrade operations. This is retained Antigravity implementation evidence, not a fresh independent test execution.

## Artifact and repository integrity

I independently recomputed and matched the pre-fix reproduction and all five final backend artifact hashes against Section 7:

| Artifact | SHA-256 |
|---|---|
| `pre_fix_repro.log` | `5662D3961DE6A868073B8A53A0DB08A3B570A696317E5991D45BF5F2B70CEC09` |
| `fingerprint.txt` | `5FDDB4FC47E7D2476EFDD34D8A1FD220975E7C517C31DE74CEB63111A693FDE2` |
| `migrations.log` | `95EE825ED9240B0449042F3D94332C0676ABD239B54D903416B76B0C802822C2` |
| `pytest_collect.log` | `2BD2DF11A4D823BE58379B5C5AD38BDD0F0171008415A7AC6D286ADF764A150E` |
| `pytest_run.log` | `E7E52D8D67F4C02DC5B39A0A750118446B097C1CCF131594FC1A8C25272B8DA4` |
| `source_manifest.sha256` | `71D1500D0A684DC74DE6C4BB522D9A8F526DEF3A687F7A220371BD30F5EE93E0` |

The manifest records the expected baseline HEAD and current hashes for `github_connector.py`, `sync_engine.py`, and `test_live_connector_completion.py`; each matches the current file. It also records 1,667 collected nodes and the expected source/test fingerprints. The retained pre-fix log reproduces the stale continuation and repeated 15-file final batch on run 3.

Section 7 reports zero remaining `ghfix*`/`ghrepro*` containers, networks, volumes, and images, zero `.token` files, zero staged files, and a clean `git diff --check`. Docker Engine access was denied in this review session, so I did not independently query current Docker resources or rerun the four database-backed tests. These cleanup statements and test results remain historical implementation evidence. No test, application, Git, or infrastructure mutation was made during this re-review.

## Shared sync-engine impact

The new snapshot parameters are optional. Non-GitHub connectors do not provide `snapshot_id`, so they do not enter the snapshot-marker query or GitHub-specific reconciliation path. Existing shared deletion gates for incomplete, incremental, and non-authoritative inventories remain in place. The only runtime checks not freshly executed here are covered by the retained full canonical backend suite and unchanged prior evidence; no regression to Jira, Slack, Confluence, PostgreSQL, or MongoDB was found in the reviewed diff/control flow.

## Connector qualification boundary

| Connector | Local implementation acceptance | Real-provider qualification |
|---|---|---|
| GitHub | **PASS** for the reviewed local correction and retained evidence. | Pending; intercepted traffic is not provider qualification. |
| Jira | Prior local completion evidence remains reusable; not reopened. | Pending. |
| Slack | Prior local completion evidence remains reusable; not reopened. | Pending. |
| Confluence | Prior local completion evidence remains reusable; not reopened. | Pending. |
| PostgreSQL | Prior disposable-test evidence remains reusable; not reopened. | Pending. |
| MongoDB | Local bounded-sampling behavior remains accepted for this batch. | **Blocked** until replica-topology-aware controlled egress and live Atlas/replica TLS qualification. |

Real-provider qualification remains required for all six connectors before production qualification. The ten documented backend skips, pre-existing external Iconify 404s, and LC-22’s documented partial status remain unchanged. No accepted PB1 or security-closure finding was reopened.

**Verdict: PASS — READY FOR FOUNDER COMMIT APPROVAL.** The GitHub continuation correction closes the prior local material finding. The next work is founder review/commit approval and separately authorized real-provider qualification; MongoDB’s production blocker remains open.
