# ADR-0001: Authorization-Sensitive Client Caching and In-Flight Deduplication

- **Status:** Accepted (Batch 1 Corrective Implementation — pending independent re-verification)
- **Date:** 2026-12-26
- **Related Findings:** `PB1-01`, `TR-014`, `TR-015`, `TR-018`

## Context

Batch 1 originally cached `GET /v1/sources/catalog` in browser memory keyed by `${userId}:${orgId}:${workspaceId}` (requiring a token to be non-null, but omitting the token/session version and expiration from the key). Although the server sets `Cache-Control: private, no-store` and requires `Depends(workspace_access(Permission.SOURCES_READ))`, reusing that cached entry across requests prevented revalidation after same-user token replacement, session superseding, membership revocation, or permission downgrade.

## Decision

1. **Zero cross-request client caching** of permission-dependent catalog responses (`GET /v1/sources/catalog`).
2. **In-flight deduplication only** via `createInFlightDeduper()` in `frontend/src/utils/batchLoader.js`:
   - Deduplicates **only** concurrent requests sharing the exact active tuple `(epoch, userId, orgId, workspaceId, token)` in RAM.
   - Removes the entry unconditionally in `.finally()` so every subsequent request revalidates with the backend.
   - Never formats raw tokens into string keys, `localStorage`, `sessionStorage`, logs, or diagnostic artifacts.
3. **Fail-closed HTTP response policy:**
   - Preserve `Cache-Control: private, no-store` on `GET /v1/sources/catalog`.
   - Frontend sends `cache: 'no-store'` on catalog requests.
4. **Immediate state invalidation:**
   - Abort in-flight requests, bump `bootEpochRef`, clear `catalogDeduperRef`, and clear protected workspace state (`catalogConnectors`, `catalogCategories`, `dbDocuments`, `dbClaims`, `dataSources`, `conflicts`, `auditLogs`, `auditTotal`, `selectedAuditLineage`) on logout, org change, workspace change, **same-user token change**, and HTTP `401`.
   - On catalog HTTP `403`, clear `catalogConnectors`, `catalogCategories`, and `dataSources` immediately.
   - Guard independent callers (`fetchSources()`, `fetchAuditLogs()`) with the same `AbortController` + `isResponseFresh()` checks as the boot loader.

## Authorization Freshness Boundary

- **Synchronous transition guard (`PB1-F01`, updated 2026-12-27):** Passive React `useEffect` updates alone leave a window where an already-queued promise continuation can read a stale `authSnapshotRef` before the effect runs. `createAuthTransitionGuard()` / `authTransitionGuard` in `frontend/src/utils/batchLoader.js` updates the epoch and active scope **synchronously** inside every transition event handler (`AuthContext.jsx`: `handleAuthSuccess`, `logout`, `BroadcastChannel`, `storage`; `App.jsx`: `handleSwitchWorkspace`, `handleSwitchOrganization`, `onLaunchSetupWizard`, `onOpenOrgSettings`) before React schedules state updates. Fetch continuations compare against `authTransitionGuard.getSnapshot()`.
- **Full token-free render ownership (`C1`, updated 2026-12-27):** Protected org-level state (`auditSummary`, `personas`, `activePersona`) in `App.jsx`, dashboard state (`statsState` incl. `/v1/steward/drift`) in `HomeOverview.jsx` (including `workspaceId`), and profile form/avatar state (`draftState`, `profileSavedState`) in `UserProfileStudio.jsx` are wrapped in `createScopedValue(data, buildAuthorizationScope(...))` and read synchronously via `readScopedValue(...)` during render (never embedding raw tokens in scope descriptors), paired with authorization-scope React `key` remounting at their `App.jsx` consumers. Profile/avatar mutations await `PATCH /v1/users/{id}` and verify `sessionLifecycle.isCurrent()` / `isActive(mutId)` before mutating user state or showing success toasts. On any same-org token replacement, same-org user replacement, org switch, or logout, mismatched data is withheld on the very first committed React render before passive effects flush.
- **Dual-epoch organization transition ordering & backend session lock consistency (`C2`, updated 2026-12-27):** `createSessionLifecycleTracker()` separates `sessionEpoch` (bumped on every token/user/org transition for render isolation) from `accountEpoch` (bumped only on real account-session boundaries). `createOrgTransitionCoordinator()` plus single-tab FIFO promise serialization (`orgTransitionChainRef` and in-memory `latestCommittedTokenRef` in `AuthContext.jsx`) orders overlapping `switchOrganization()` and `acceptInvitation()` calls strictly by latest user intent while preserving committed server-side invitation acceptance mutations (`myInvitations` removal and live-token org refresh) if superseded as the active organization. `applicationFetch()` exempts strictly `POST` requests to `/v1/organizations/{id}/switch` and `/v1/organizations/invites/{id}/accept-direct` from post-send token-rotation aborts (never `GET` or other paths). On the backend (`organizations.py`), `switch_organization` and `accept_invite_direct` acquire ascending deadlock-free `SELECT ... FOR UPDATE` locks (`populate_existing=True`) across `Organization`, pending `OrganizationInvite`, and sorted `User` rows and re-verify `caller_row.status == ACTIVE` and `caller_row.active_session_id == expected_caller_session_id` under lock (`401 SESSION_SUPERSEDED` if superseded/logged out while waiting).
- **Guaranteed:** Every non-concurrent request revalidates identity, active session, organization membership, workspace membership, and `SOURCES_READ` permission at the backend. Stale responses from prior epochs, tokens, users, orgs, or workspaces are dropped before updating React state.
- **Explicit limitation:** This design does **not** provide instantaneous push-based remote revocation for an already-rendered screen sitting idle until the next request or session-sync event fires.

## Consequences

- Slight increase in authenticated `/v1/sources/catalog` requests when switching workspaces or re-booting (mitigated by `SelectiveGZipMiddleware` reducing wire payload by ~85%).
- Eliminates client-side stale permission-dependent catalog reuse after token rotation or revocation.
