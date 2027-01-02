# PQ5 Foundation Independent Acceptance - 2027-01-01

Repository: `B:\Trulin`\
Branch / HEAD: `main` / `38abdd0a15a40e6f59e751c3137077b906a19eb7`\
Independent evidence: `verify-artifacts/pq5-foundation-independent-20270101/`\
Scope: TR-010, TR-011, TR-013 only. No production or provider access; no spending.

## Disposition

| Area | Disposition | Evidence |
|---|---|---|
| TR-010 | **PASS - Python package scope** | 72 production lock entries / 2,134 SHA-256 hashes and 15 test-only entries / 31 hashes; current retained images each report Python 3.11.18, exact lock inventory, no package drift from accepted PQ4-D inventory, `pip check` clean, and no test-only packages in production. |
| TR-011 | **HOLD - canonical runner integration gap** | Current startup policy and rollback matrix passed. The canonical backend run had 2,165 passed, 1 failed, 10 skipped; its sole failure is `test_tr011_start_sh_has_no_silent_migration_fallback` because `/app/start.sh` is absent from the test image and canonical Compose mounts. The four bounded PQ5 tests pass when the current startup script is mounted read-only. |
| TR-013 | **HOLD - downgrade ownership risk** | Fresh/populated upgrades, historical isolation, round-trip, rollback, head check, and schema equivalence passed. A disposable probe showed a pre-existing `chat_sessions` table skipped on upgrade at f7 is dropped by downgrade to e6. |

**Overall: HOLD - PQ5 foundation independent acceptance is not complete.**

## TR-010 - dependency reproducibility

The retained production and test images were independently inspected locally. IDs, tags, creation metadata, platform, and the pinned base digest are in `image_inspection.txt`. Their `pip list` inventories were collected in containers with `--network none` and `--read-only`.

The lock audit parsed every requirement and SHA-256 entry. All 72 production pins and all 15 test-only pins are exact; all locked versions match the installed inventory. The 15 test-only packages are disjoint from production and absent from the production image. Both images report `No broken requirements found.` Production locked versions match the accepted PQ4-D inventory with zero version drift or missing packages. The accepted 13-path source/test/dependency fingerprint manifest matches current files exactly; details are in `source_fingerprints.txt`.

The pinned Python base image and hash-enforced Python package installation establish package-level reproducibility. Debian OS packages are installed after `apt-get update` without a repository snapshot or exact package version lock, so bit-for-bit OS/image reproducibility is not established.

## TR-011 - migration startup and failure handling

The current `backend/start.sh` was mounted read-only into the retained test image. The independent runtime matrix exited 0: invalid `SKIP_MIGRATIONS_ON_START` rejected, behind-head and uninitialized databases rejected when startup migration is skipped, production migration failure refused startup, exact-head database accepted, and shell syntax valid. The corrupt-envelope migration failure preserved Alembic revision state. `test_pq5_foundation_hardening.py` passed 4/4 when `start.sh` was available at `/app/start.sh`.

The full documented backend command was run in the fresh test image against internal-only disposable PostgreSQL. It exited 1: **2,165 passed, 1 failed, 10 skipped, 13 warnings, 5 subtests passed in 251.60s**. The sole failure was `FileNotFoundError: /app/start.sh` in `test_tr011_start_sh_has_no_silent_migration_fallback`. `backend/Dockerfile.test` does not copy `start.sh`, and `docker-compose.test.yml` does not mount it. The captured canonical collection contains 2,176 selected tests; the project config excludes e2e cases. Ten skips were due to absent seeded DOC-057 records (2), absent Microsoft refund corpus (1), absent EPCS PDFs (3), optional BrowserStack module (1), and absent Northbridge DOCX corpus (3). No external service was contacted.

## TR-013 - historical migration

The revision remains `f7a1b5c4d326`, parent `e6f0a4b3c215`; Alembic head remains `n2b3c4d5e6f7`. Runtime matrix checks passed for frozen DDL isolation from live ORM metadata, fresh upgrade, populated historical upgrade with row preservation, later migration behavior, encrypted webhook-secret preservation, `e6 -> f7 -> head` round-trip, and `alembic check`. A separate fresh database reached head and `alembic check` reported no new operations.

An independent schema-only dump from a fresh current migration was compared with the accepted pre-TR013 baseline snapshot. Both contain 35 tables; there are zero semantic table-definition differences and zero non-table DDL differences. The raw table-column order differences are consistent with historical `ALTER TABLE` order. The fail-closed guard in `d18a6c3f907b` is unchanged from HEAD.

The downgrade ownership probe is a blocker: a schema-compatible `chat_sessions` table and marker row created at `e6f0a4b3c215` survived the f7 upgrade because the migration treated the table as already present. Downgrading f7 to e6 then dropped that table. The current downgrade unconditionally drops all nine names in `MISSING_CORE_TABLES`; it does not track which tables this upgrade created. This behavior must be resolved or explicitly accepted before TR-013 can pass.

## Repository and evidence integrity

- Real Git index was empty. No staging, commits, pushes, application changes, or test changes were made during independent verification.
- No frontend files are changed, so a frontend build is not applicable to this batch. Both protected frontend components are byte-identical to HEAD. All three unrelated PB3 scripts remain untracked and were preserved. Previously accepted PQ1-PQ4 source and evidence were not modified; the canonical backend selection provided broad regression coverage, but a separate full PQ1-PQ4 requalification was not performed.
- The two pre-existing dirty PQ4-D historical logs and unrelated PQ4-A audit/planning material were preserved.
- Historical manifest audit: 28 manifests contain **683** entries, three more than the request's stated 680. Five entries do not match their recorded hashes; the exact paths and expected/actual digests are in `manifest_audit.txt`. The PQ5 local manifest (14 entries) and PQ5 completion manifest (19 entries) both verify completely.
- The separate independent evidence directory contains sanitized logs, image/package inventories, schema comparisons, fingerprints, the ownership probe, and `SHA256SUMS.txt`.

Required follow-up: correct the f7 downgrade ownership behavior or provide a bounded accepted ownership model; make the canonical runner expose `backend/start.sh` to the regression test; resolve historical manifest count/hash discrepancies without overwriting the preserved evidence. No PQ5 implementation or production-readiness claim is made here.


## PQ5 Foundation Targeted Corrections ? 2027-01-01

This section records the targeted correction pass after the original independent HOLD above. It preserves that independent report and does not convert it into an independent acceptance.

- **TR-011 correction verified:** `backend/Dockerfile.test` copies the current `start.sh`; `docker-compose.test.yml` mounts it at `/app/start.sh` read-only. The built canonical test image contains the same SHA-256 as `backend/start.sh`; shell syntax and `pip check` pass. The complete canonical suite now includes and passes `test_tr011_start_sh_has_no_silent_migration_fallback`.
- **TR-013 correction verified:** migration `f7a1b5c4d326` records created/preserved ownership for all nine target tables and all 28 indexes in a checksummed `alembic_version` table comment. A downgrade without a valid ownership record refuses before DDL; recorded migration-owned tables are dropped, pre-existing tables/data survive, f7-created indexes on pre-existing tables are removed, and the previous Alembic comment is restored. Revision IDs and ancestry are unchanged.
- **Regression coverage:** the populated and empty pre-existing table cases, mixed ownership, owned-table downgrade, ambiguous legacy refusal with data/revision preservation, and fresh later migration chain all passed in the complete run.
- **Fresh canonical backend suite:** 2,180 tests collected; 2,170 passed, 0 failed, 10 skipped, 12 warnings, 5 subtests passed in 287.28s; exit 0. Fresh `alembic upgrade head`, `alembic current` (`n2b3c4d5e6f7`), and `alembic check` passed.
- **Schema comparison:** fresh corrected PostgreSQL 16 schema has the same 35 application tables and identical schema SQL statements after excluding one intentional `COMMENT ON TABLE public.alembic_version` ownership record. No relational schema changes were introduced by the ownership mechanism.
- **TR-010:** accepted lock files and package inventory are unchanged. The previous accepted 13-path fingerprint comparison has 11 exact matches; the two intended differences are the f7 ownership correction and test-image startup-script packaging.
- **PQ4-D artifact reconciliation:** 28 historical manifests contain 683 entries, not 680. All 17 curated Git blobs match their manifest. Five current worktree hash differences resolve to three CRLF conversions and two preserved logs with trailing whitespace on five lines; no original evidence or manifest was rewritten.
- **Evidence:** `verify-artifacts/pq5-foundation-correction-20270101/`, including canonical runner logs, corrected schema dump, manifest reconciliation, and `SHA256SUMS.txt`.
- **Disposition:** targeted corrections are verified and ready for independent requalification. This remains distinct from independent acceptance and production readiness.

## PQ5 Foundation Targeted Independent Requalification — 2027-01-02

- **Current disposition:** **HOLD — PQ5 FOUNDATION TARGETED CORRECTION REQUIRED.** TR-011 and historical artifact integrity pass within this scope; TR-010 remains preserved as accepted for Python package reproducibility. TR-013 fails the object-identity downgrade criterion.
- **Baseline and scope:** `main`, `HEAD=38abdd0a15a40e6f59e751c3137077b906a19eb7`; independently checked only TR-011, TR-013, historical evidence integrity, and applicable TR-010 preservation. No product source or existing test was edited.
- **Canonical verification:** `scripts/verify_backend.ps1`, unique disposable PostgreSQL/Compose project `trulin-verify-pq5-independent-20270102`. Fresh Alembic upgrade/current/check exit 0 at `n2b3c4d5e6f7`; 2,180 selected tests collected, 2,170 passed, 0 failed, 10 skipped, 12 warnings, 5 subtests passed; exit 0. All eight PQ5 foundation and ownership regressions were collected and executed. Logs and fingerprint are in `verify-artifacts/pq5-foundation-requalification-independent-20270102/`.
- **TR-011: PASS.** The canonical test image contains the current `/app/start.sh`; image and repository SHA-256 is `05508d48c70387496630e1912c0bf8ae3ee9d3a97cce8893536596529fbd8c80`. `bash -n` and `pip check` exit 0. The canonical startup regression passed in the full suite. A stale correction summary contains the conflicting `05508d48ab...` value; file bytes, both canonical source manifests, and the independent read-only image probe all establish the `05508d48c703...` value. The accepted fail-closed startup runtime matrix remains applicable because `backend/start.sh` did not change after that matrix.
- **TR-013: HOLD.** The four migration regressions pass, including populated and empty pre-existing table preservation, f7-created indexes on a preserved table, ambiguous legacy refusal with row/revision preservation, and fresh upgrade/downgrade/re-upgrade to head. Missing/malformed/checksum-damaged records fail closed in an additional decoder probe. A non-null pre-existing `alembic_version` comment was independently confirmed to restore exactly after downgrade. However, metadata stores names only; it does not store or validate PostgreSQL table/index identities. Two disposable PostgreSQL probes demonstrated destructive behavior: after replacing a migration-created table with a same-name table and the expected index names, downgrade removed the replacement table and marker row; after replacing a migration-created index on preserved `chat_sessions` with the same index name on `organizations(name)`, downgrade removed that replacement index. These are reproducible object-identity violations. Do not accept TR-013 until ownership records and downgrade checks bind and validate object identities and target relations.
- **Schema/transitions:** Current fresh upgrade/current/check pass. The retained corrected schema comparison reports 35 application tables and 299 equivalent DDL statements after excluding only the ownership comment. Supported downgrade/re-upgrade ownership regression passes. Revision ancestry remains unchanged.
- **TR-010 preserved:** Accepted package-scope PASS remains unchanged. The canonical test image's 87 locked package versions (72 production, 15 test-only) match its `pip freeze` 87/87; `pip check` is clean. No full TR-010 qualification was repeated.
- **Historical evidence integrity: PASS.** Recount is 28 manifests / 683 entries; 680 was an arithmetic/reporting discrepancy. All 17 curated manifest entries match committed Git blobs. The five raw worktree differences are exactly three CRLF conversions and two trailing-whitespace-only log differences. Raw worktree hashes remain distinct where those formatting differences exist. The correction manifest independently verifies 24/24; provenance reconciliation is retained.
- **Hygiene:** Runner and probe stacks used unique project/database names and were removed. The exact runner image and `test_tmp` volume were removed. No matching containers, networks, or remaining volumes were present after cleanup. The actual Git index remains untouched; no staging, commit, push, branch change, production DB access, or spend occurred. One unintended Docker Hub image lookup was attempted after the temporary local image had been removed; the registry denied the missing repository and no image was pulled. Subsequent image use specified `--pull=never`. Existing unrelated modifications and PB3 scripts remain preserved.
- **Evidence:** `verify-artifacts/pq5-foundation-requalification-independent-20270102/` includes exact runner logs, source/package fingerprints, startup hash reconciliation, historical manifest audit, supplementary migration probe source/results, commands, and a verified SHA-256 manifest.
- **Remaining blocker:** Correct and independently requalify f7 ownership identity for tables and indexes, including same-name replacement refusal that preserves replacement data/index and revision state. Re-run the eight PQ5 regressions and canonical backend runner afterward. Do not claim full PQ5 qualification or production readiness.


## TR-013 v2 Independent Requalification ? 2027-01-02 (Superseding Disposition)

**Disposition: HOLD ? PQ5 FOUNDATION TARGETED CORRECTION REQUIRED.** The independent targeted run (14 passed), Alembic checks, canonical backend suite (2,176 passed, 10 skipped, 12 warnings; 5 subtests; exit 0), and actual PostgreSQL custom-format dump/restore drill succeeded. Those passes do not clear two independently reproduced downgrade safety failures: (1) an index can be renamed and replaced under its old name on another table between identity validation and name-based DROP; the replacement was deleted; (2) changing only a column default leaves the v2 table definition fingerprint unchanged and downgrade drops the changed table. See `verify-artifacts/pq5-tr013-identity-independent-20270102/`. Requalification requires atomic index identity validation/destruction and a table fingerprint covering material defaults, followed by rerunning targeted and full suites and the boundary probes. Docker cleanup is unverified because the engine denied session access.


## TR-013 v3 Transactional Safety Independent Requalification ? 2027-01-02

**Disposition: HOLD ? PQ5 FOUNDATION TARGETED CORRECTION REQUIRED.** The v3 source and ownership-test SHA-256 values match the reported values. All 16 targeted PQ5 tests passed. The independent full-downgrade transaction probe forced the post-drop guard after earlier DDL and confirmed full rollback with the row, revision, original renamed index and replacement index preserved. A real `pg_dump`/`pg_restore` drill refused downgrade on the restored database, preserved its data/revision/table, and allowed forward upgrade. Fresh Alembic checks passed at `n2b3c4d5e6f7`; independent schema dump matches the retained v3 schema after normalizing per-run ownership comments. The full canonical backend run collected 2,188 tests and finished with 2,177 passed, 10 skipped, and one failure: `tests/integration/test_pq2_lifecycle_consistency.py::test_pq2_migration_k8f4a5b6c7d9_blocks_downgrade_when_pending_exists` expects older refusal wording while the migration returns the current fail-closed message. This out-of-scope failure was not changed; the complete suite is therefore not green. Evidence: `verify-artifacts/pq5-tr013-txsafety-independent-20270102/`.


## PQ5 Foundation Final Independent Verification ? 2027-01-02

**PASS ? PQ5 FOUNDATION INDEPENDENT ACCEPTANCE COMPLETE.** The three test-only corrections pass independently: the two MCP suites remove only their exact test-issued permit/consumed JTI rows in `finally` while retaining authorization assertions; the original PQ2 refusal-message assertion is unchanged, and the migration guard test verifies pending row/table/revision preservation. The two MCP modules passed 15/15 with zero remaining issued/consumed permits, bound HITL escalations or human reviews. The original PQ2 test passed immediately afterward and again after the full canonical run on the same database. Canonical backend result: **2,178 passed, 0 failed, 10 skipped, 12 warnings, 5 subtests passed**, 2,188 collected. After canonical execution and the reused-database PQ2 rerun, permit/bound-HITL/pending-cleanup counts remained zero; `alembic current` and `check` passed at `n2b3c4d5e6f7`. Eight prior PQ5 manifests and the nine-entry canonical correction manifest verify completely. Evidence: `verify-artifacts/pq5-foundation-final-independent-20270102/`. This accepts the PQ5 foundation scope only, not complete PQ5 qualification or production readiness.
