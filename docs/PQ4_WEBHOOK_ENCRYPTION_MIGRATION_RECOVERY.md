# Trulin — PQ4 Webhook Secret Encryption Migration & Recovery Runbook

**Migration:** `m1a2b3c4d5e6` (`down_revision = l9a5b6c7d8e0`)  
**Applies to:** `webhook_subscriptions.secret_token`, `webhook_dispatch_logs.{event_id, attempt_number, delivery_status}`  
**Design principle:** Forward-only secret encryption. **Downgrade never decrypts encrypted secrets back to plaintext.**

---

## 1. Required Encryption-Key Configuration

Outside `development`, `local`, and `test`, `EncryptionService` (`backend/app/core/encryption.py`) fails closed unless explicitly configured:

- Configure **one** of:
  - `CREDENTIAL_ENCRYPTION_KEYS` (JSON object `{"v1":"<>=32-char-secret>","v2":"..."}` or comma-separated `v1:<secret>,v2:<secret>`) plus `CREDENTIAL_ENCRYPTION_ACTIVE_KID` (must exist in keyring), **or**
  - `CREDENTIAL_ENCRYPTION_KEY` (at least 32 characters; not equal to the dev fallback string).
- Keep **all historical keys** that encrypted legacy unprefixed Fernet tokens or older `trulin:v2:<old_kid>:` envelopes present in `CREDENTIAL_ENCRYPTION_KEYS` until migration completes and is verified.
- Never place encryption keys in Git, command history, tickets, logs, or unencrypted documentation.

## 2. Key Compatibility Verification (Before Migration)

1. Confirm the active app environment has the same keyring that created any existing encrypted connector/webhook secrets.
2. Run a read-only dry-run check inside a staging/maintenance shell (without logging secret values):
   - Query `SELECT count(*) FROM webhook_subscriptions WHERE secret_token IS NOT NULL AND btrim(secret_token) <> '';`
   - Run `classify_and_convert_webhook_secret()` in read-only mode against a **restored staging copy** of the backup first to count: `null`, `current_prefixed_valid`, `legacy_fernet_converted`, `plaintext_encrypted`.
   - Any exception indicates corrupt ciphertext or a missing/wrong key — **stop before migrating production**.

## 3. Pre-Migration Backup & Confidential Storage

1. Create a full custom-format PostgreSQL dump immediately prior to maintenance window:
   ```bash
   pg_dump --format=custom --no-owner --no-acl "$DATABASE_URL" -f "pre_m1a2b3c4d5e6_<UTC_TS>.dump"
   ```
2. **Confidentiality notice:** Pre-migration backups contain historical **plaintext** webhook signing secrets (if any existed prior to `m1a2b3c4d5e6`).
   - Store the dump in encrypted-at-rest object storage with strict IAM access controls and explicit retention expiry.
   - Destroy or re-encrypt pre-migration plaintext backups once post-migration verification and retention obligations are satisfied.
3. Record the SHA-256 checksum and file size of the dump (never log dump contents).

## 4. Backup Restoration Verification

Before modifying the target database:
1. Restore the dump into a **separate disposable PostgreSQL 16/pgvector instance** using `pg_restore --no-owner --no-acl --clean --if-exists -d "$DISPOSABLE_DB_URL" <dump_file>`.
2. Confirm `SELECT version_num FROM alembic_version;` equals `l9a5b6c7d8e0` and row counts match `webhook_subscriptions` and `webhook_dispatch_logs`.
3. Rehearse `alembic upgrade m1a2b3c4d5e6` and `alembic check` on that restored copy first.

## 5. Application & Schema Compatibility

| Stage | Old App (pre-PQ4-B) | New App (PQ4-B) |
| --- | --- | --- |
| Schema `l9a5b6c7d8e0` | Compatible | Incompatible (expects encrypted `trulin:v2:` & new dispatch columns) |
| Schema `m1a2b3c4d5e6` | **Incompatible for encrypted secrets** (old app signs with raw column string instead of decrypting) | Compatible |

Execute the migration during a short controlled maintenance window with old webhook dispatchers stopped so no worker delivers a signature using ciphertext as a raw HMAC key.

## 6. Migration Classification Matrix & Transaction Rollback

Inside one PostgreSQL transactional DDL migration (`upgrade()`):
1. `NULL` / empty → preserved untouched.
2. `trulin:v2:...` valid envelope → validated via authenticated decryption; left untouched (no double-encryption).
3. Unprefixed legacy Fernet ciphertext (starting with `gAAAAA`, or padded/unpadded/partially-padded URL-safe base64 with decoded length `>= 73`, `(len - 57) % 16 == 0`, and version byte `0x80`) → authenticated decryption via `EncryptionService` keyring; **re-encrypted once** to `trulin:v2:` preserving the original secret (supports both JSON `{"secret_token": "..."}` and raw UTF-8 secret payloads).
4. Ambiguous Fernet-shaped value (padded/unpadded/partially-padded URL-safe base64 with Fernet envelope length `len >= 73`, `(len - 57) % 16 == 0`, and **any** non-`0x80` version byte, regardless of timestamp bytes or base64 padding presence) → **aborts migration** as ambiguous rather than guessing or encrypting damaged ciphertext as plaintext.
5. Unambiguous historical plaintext (ordinary strings and base64url strings outside Fernet envelope geometry) → encrypted **exactly once** to `trulin:v2:`.
6. Corrupt/truncated ciphertext, ambiguous Fernet-shaped values, or wrong/missing key → raises `RuntimeError` **before any `UPDATE` runs**; PostgreSQL rolls back DDL and DML atomically, leaving `alembic_version = l9a5b6c7d8e0` and all rows unmodified.

> **Conservative classification policy & limitation:** Timestamp-byte heuristics were removed in PQ4-B Corrective Pass 3 because damaged version+timestamp headers still preserve Fernet envelope geometry and can otherwise be silently encrypted as literal plaintext. Padding loss also cannot authorize plaintext fallback; missing trailing `=` padding is restored strictly during structural classification without modifying stored values. Legitimate plaintext secrets whose base64url representation collides with Fernet envelope geometry (`len >= 73` and `(len - 57) % 16 == 0`) intentionally fail closed for operator resolution.

## 7. Failure Detection

- Non-zero `alembic upgrade` exit code.
- Error messages are sanitized (never print secret values or raw ciphertext) and explicitly identify: missing/invalid keyring, corrupt `trulin:v2:` envelope, undecryptable legacy Fernet token, or malformed payload.
- Verify `SELECT version_num FROM alembic_version;` remains `l9a5b6c7d8e0` after rollback.

## 8. Recovery Scenarios

### Scenario A — Migration fails and rolls back
1. Leave the database at `l9a5b6c7d8e0`. **Do not** run `alembic stamp`.
2. Diagnose and correct the reported cause (e.g., supply missing historical key in `CREDENTIAL_ENCRYPTION_KEYS`, or resolve corrupt row using out-of-band operator rotation after backing up).
3. Re-run `alembic upgrade m1a2b3c4d5e6` and verify `alembic check`.

### Scenario B — Migration succeeds, then new application fails to start / function
1. Because `m1a2b3c4d5e6` encrypts `secret_token` and **deliberately refuses** plaintext-restoring downgrade (and refuses truncating ciphertext > 255 chars), do **not** run `alembic downgrade` to revert to the old application.
2. Prefer **forward-repair** of the new application while keeping `m1a2b3c4d5e6`.
3. If immediate rollback to the old application is strictly required:
   - Stop all writers/workers.
   - Restore the verified **pre-migration** backup (`pre_m1a2b3c4d5e6_<UTC_TS>.dump`) into the target database (confirming `alembic_version = l9a5b6c7d8e0`).
   - Note any writes occurring between backup and restore must be reconciled.
   - Restart the pre-PQ4-B application.

### Scenario C — Key-loss consequences
- Losing **all** copies of the encryption key that encrypted `webhook_subscriptions.secret_token` renders those signing secrets **permanently unrecoverable** (fail-closed decryption blocks unsigned/wrong-key delivery).
- Recovery requires rotating/replacing each affected webhook's signing secret (`PATCH /v1/webhooks/{id}` with `secret_action="replace"` and a new key/secret shared with the receiver) — never bypassing decryption.

### Scenario D — Ambiguous Fernet-shaped values (including damaged version, timestamp damage, missing padding, or colliding plaintext)
- **Why timestamp heuristics were removed:** A legacy Fernet token damaged in both its version byte and upper timestamp bytes still matches Fernet envelope geometry (`decoded_len >= 73`, `(decoded_len - 57) % 16 == 0`). Timestamp plausibility cannot prove that a value was originally plaintext.
- **Why padding loss cannot authorize plaintext fallback:** Stripping trailing `=` padding from a damaged Fernet token preserves the underlying envelope geometry and must never downgrade it into the plaintext encryption path.
- **Why colliding plaintext stops migration:** A legitimate base64url plaintext secret whose decoded length matches Fernet envelope geometry (`>= 73` and `(len - 57) % 16 == 0`) is indistinguishable by value alone from damaged ciphertext. Failing closed protects signing-secret integrity until an operator resolves it explicitly.
- **How to identify affected records without exposing secrets:** In a restricted maintenance session on a staging copy of the backup, run `classify_and_convert_webhook_secret()` per row and print **only** non-sensitive identifiers: `(id, organization_id, classification_or_error_category, char_length(secret_token))` — never print `secret_token` or raw ciphertext.
- **Approved recovery paths:**
  1. Restore the original authenticated value from a verified, known-good confidential backup, **or**
  2. Obtain explicit operator authorization to replace the affected subscription's signing secret with a newly generated shared secret (coordinating receiver update).
- **Prohibited actions:** Never mutate ciphertext bytes to force decryption, never guess the original secret, never encrypt ambiguous ciphertext as plaintext, never bypass classification with an unrestricted override, and never run `alembic stamp` to bypass the failed migration.
- **Verification before reapplying:** Re-run the read-only classification dry run on the staging copy confirming zero failing rows, verify receiver HMAC compatibility for any rotated secret, then proceed with Section 9.

## 9. Safe Reapplication After Remediation

1. Verify `CREDENTIAL_ENCRYPTION_KEYS` and `CREDENTIAL_ENCRYPTION_ACTIVE_KID`.
2. Confirm clean backup exists and `alembic_version = l9a5b6c7d8e0`.
3. Run `alembic upgrade head`, `alembic current` (`m1a2b3c4d5e6 (head)`), and `alembic check` (`No new upgrade operations detected.`).
4. Run a controlled webhook delivery smoke test (`POST /v1/webhooks/{id}/test` against a verified receiver) confirming valid `X-CTL-Signature` and sanitized diagnostic metadata.
