# MCP and Agent Hub — Targeted Final Independent Acceptance

**Date:** 2026-12-28  
**Baseline:** `main` at `1a1a31cd0bfbfb06b514480798e482f27549d0b3`  
**Verdict: PASS — READY FOR FOUNDER COMMIT APPROVAL**

## Acceptance result

Section 9's malformed monetary value correction closes the final material finding from the prior targeted review. The current evaluator marks unparseable values under recognized monetary keys, and malformed scalar elements in monetary arrays, as ambiguous. Ambiguity routes tier-3 calls to `REQUIRE_REVIEW` before permit issuance, independent of actor role. Non-finite values remain blocked.

The reviewed regression `test_middleware_malformed_monetary_values_fail_closed` contains **23 malformed payloads**, including direct values, nested objects, arrays, malformed totals, and valid-plus-malformed combinations. It runs every case as `support`, `finance`, and `admin` and asserts both a non-`PERMIT` verdict and `permit_token is None`. It also confirms positive exposure remains accumulated when a parent total is malformed.

The `_NON_MONETARY_SUFFIXES` exclusions keep metadata such as `charge_id`, `refund_reason`, and method/status/code descriptors out of amount parsing. The retained regression confirms valid metadata alongside a valid amount still permits under the threshold. Monetary fields such as `amount`, `refund_amount`, and `amount_cents` do not end in excluded metadata suffixes and continue through the guard.

Existing financial behavior remains covered: Decimal aggregation over nested items and arrays, dollar/cents normalization, duplicate representation handling, conservative review for inconsistent totals, mixed currency review, negative-value non-offset, NaN/Infinity blocking, and the `$2,500.00` permit / `$2,500.01` review boundary. The final regression checks below, at, and above threshold; finance's above-threshold allowance remains for valid unambiguous values. Ambiguity is checked without role exemption, so finance and admin cannot receive permits for malformed inputs.

## Retained verification evidence

The following results are retained implementation-run evidence. They were inspected and their artifact hashes recalculated during this acceptance; the full backend suite was not rerun independently for this review.

- **Canonical backend:** `1,665 passed, 0 failed, 10 skipped, 5 warnings, 5 subtests passed`; Alembic check found no new upgrade operations at head `i6d2e3f4a5b7`. `COLLECT_EXIT=0` with 1,675 collected nodes, including the malformed-value regression. The ten skips are the documented pre-seeded database, external corpus, and optional BrowserStack prerequisites.
- **Fingerprints:** `EXEC_SOURCE_SHA256=E9E386A4FE7130B5FAF7DE08E1D38B3B065DA036DCA8D51A261D19E778D4AC13` (412 files); `TEST_FIXTURE_SHA256=4E18873AF012A5E685B0E3EB750D9BBBF9BCF83239530B9FF39BFE05AAA9DF2E` (977); `SOURCE_CONTENT_SHA256=BF06439401A3C1644CF5B9C7B8A9426E3CD99EA154228F1BC755BFF916056329` (1,465); `TEST_INVENTORY_SHA256=B6F07F421AFC1C08E9BA0E57D92BF944B31CB022CBAF9C9B51F09900F765CAE1` (1,675 collected nodes). Current hashes for `mcp_middleware_service.py` and `test_mcp_agent_hub_completion.py` match their retained source-manifest entries.
- **Artifact hashes:** `pre_fix_repro.log` `2D4D2C6A4FF6B696203F3BD26421BDCA9EAA6018048428F85CE92BC6F22F5788`; `fingerprint.txt` `F3724BB2066ECF60E0956DFEC160E79C2485224E6C19F85CCA8E912E7566230F`; `migrations.log` `5FE7CA602EE257549D345EE155D8753FC06D44B24043679A0613942CCAC171B1`; `pytest_run.log` `55B29DB94AE7307FBB1363AAF784BACD0F77EE670AA6E242C72BFF5953C1A761`; `source_manifest.sha256` `6ED2A9341E9BBB15765CC13A367B5AAC9EF89BC7AC4683737FE64C31A7ED8BEC`.
- **Docker cleanup:** `docker_cleanup_listing.txt` SHA-256 `144584776B9EF6629F06A366B0D076E311D7E52892F0AE52FA038B9995F97E49`. All four raw container, network, volume, and image listings report exit code 0 and `MATCH_COUNT=0` for the verification project filters.
- `git diff --check` was rerun for this documentation update and exited 0. No application or test files were changed during this independent acceptance.

## Reused evidence and boundaries

Previously accepted evidence remains valid for permit expiry at equality and afterward, the `adjudication_coverage_rate` API/UI contract, HITL effective-role and tenant/SoD checks, PostgreSQL telemetry documentation, and the authenticated 15/15 HITL browser run. The final guard correction made no frontend changes, so frontend tests (**20/20**), the production build (1,908 modules), and both prior browser reports were reused rather than rerun.

External MCP proxy execution remains intentionally fail-closed. Dedicated Agent CRUD remains a documented future capability. Neither is a defect in this accepted local batch. Real-provider qualification and the pre-existing MongoDB production blocker remain separate production qualification boundaries.

**Next action:** founder review and commit approval for the accepted local MCP and Agent Hub batch. No commit, push, deployment, production access, or spending was performed as part of this acceptance.
