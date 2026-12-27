# Trulin — Production-Grade Performance Optimization Plan

Updated after **Batch 0 (baseline measurement)** and **Batch 1 (safe, zero-schema-change optimizations)** on `main` (`3718295332f9c1b8c192a724ea02f7ac0cca9ca5`). Every design decision reflects verified source code and actual PostgreSQL metadata rather than assumptions.

---

## Scope & Sequencing

| Batch | Scope | Schema Change | Status |
|---|---|---|---|
| **Batch 0** | Isolated synthetic baseline, index inspection, bundle sizes | No | Complete (`docs/PERFORMANCE_BASELINE.md`) |
| **Batch 1** | Allowlist-gated bounded GZip, strict RFC `Accept-Encoding` (with documented compatibility override), `Vary`, `Claim.embedding` deferral, `Server-Timing` (`db_hdr`/`resp_start`), `private, no-store` catalog + in-flight-only deduplication, parallel race-safe boot loading, single flat folder fetch | No | Final evidence remediation complete — ready for independent final acceptance ([PERFORMANCE_BATCH_1_FINAL_EVIDENCE_REMEDIATION.md](file:///b:/Trulin/docs/PERFORMANCE_BATCH_1_FINAL_EVIDENCE_REMEDIATION.md)) |
| **Batch 2** | Forward Alembic migration for missing FK & composite sort indexes (`claim_evidence`, `claim_validity`, `claims`, `documents`, plus `conflict_repository.py` `Claim.embedding` deferral and `/v1/audit/logs` query tuning), verified via `EXPLAIN (ANALYZE, BUFFERS)` at 10k+ rows | Yes | Not started |
| **Batch 3** | Tenant-safe client tab cache (SWR / keyed TTL), tab-scoped lazy loading, hover prefetch, broken Iconify 404 cleanup | No | Not started |
| **Batch 4** | Workspace bootstrap endpoint, slim `Document` list version join, keyset cursor pagination, extracting `claims.embedding` out of hot table | Yes | Not started |

---

## Corrections Made After Batch 0/1 Source Verification

Three assumptions from the initial pre-Batch-0 draft were corrected upon inspecting the live codebase and PostgreSQL catalog:

1. **`GET /v1/sources/catalog` is authenticated and permission-gated** (`Depends(workspace_access(Permission.SOURCES_READ))`), not a public static endpoint.
   - **Correction:** Backend sets `Cache-Control: private, no-store`; frontend caches the catalog in memory only inside an authenticated scope keyed by `${userId}:${orgId}:${workspaceId}` (requiring non-null `token`) and clears it on logout, org switch, or workspace switch.
   - **`GET /v1/auth/permissions/matrix` was intentionally NOT cached** due to open security finding `TR-015`.
2. **`FolderTreeNode` omits `created_by`, `created_at`, and `updated_at`** compared to `FolderResponse`.
   - **Correction:** `DocumentWorkspaceExplorer.jsx` fetches `GET /v1/folders?tree=false` **once** (preserving every field and exact server ordering) and constructs the nested tree client-side via `buildFolderTreeFromFlat()`.
3. **`document_versions` already has a partial unique index for `is_current = true`** (`uq_current_document_version`).
   - **Correction:** Removed from the Batch 2 index migration list; Batch 2 focuses strictly on verified missing indexes (`claim_evidence`, `claim_validity`, composite sort indexes on `claims` and `documents`).

---

## Non-Negotiable Security Guardrails

- **No cross-tenant or cross-workspace caching:** Every cache key includes authenticated user, org, and workspace identity and is cleared on logout, org switch, workspace switch, or `SESSION_SUPERSEDED`.
- **No shared/public HTTP caching on authenticated responses:** Authenticated endpoints remain `private, no-store` where cache headers are set.
- **Fail-closed authorization preserved:** `claim_folder_scope()`, `folder_scope`, and workspace membership checks are untouched.
- **Streaming/SSE/MCP/downloads excluded from compression buffering:** `SelectiveGZipMiddleware` skips `/v1/mcp`, `/v1/chat/stream`, `/v1/chat/sessions/`, `/file`, `/export`, `/download`, `/extracted-pdf`, `/stream`, `/events`, `/sse`, `HEAD`, non-JSON content types, already-encoded responses, and payloads `< 1024 B`.
- **Privacy-safe observability:** `Server-Timing` reports aggregate `db;dur=...` and `total;dur=...` only — never SQL statements, bind parameters, or tenant/resource IDs.

---

## Target Latency Budgets (Warm Cache / Co-located Region)

| Metric | Target (p50) | Target (p95) |
|---|---|---|
| Initial authenticated app shell (after login) | `< 400 ms` | `< 900 ms` |
| Tab switch (warm cache) | `< 50 ms` | `< 150 ms` |
| Tab switch (cold fetch, 50 rows) | `< 180 ms` | `< 450 ms` |
| `GET /v1/documents` / `GET /v1/claims` (50 rows) | `< 60 ms` | `< 180 ms` |
| Document detail open | `< 150 ms` | `< 400 ms` |
| `GET /v1/sources/catalog` (repeat in session) | `< 10 ms` (memory cache) | `< 30 ms` |

*Note: Free-tier Render cold starts (~50s) and cross-region network hops are hosting/infrastructure latencies separate from application query/serialization latencies.*
