/**
 * Authorization-safe helpers for parallel workspace boot loading.
 *
 * PB1-01 / PB1-F01 security design:
 * - NO cross-request caching of permission-dependent catalog responses.
 * - In-flight deduplication ONLY, strictly bound to the exact active
 *   auth/user/org/workspace/token context in memory.
 * - Once a request settles (fulfilled or rejected), the entry is removed
 *   immediately so every subsequent request revalidates with the backend.
 * - Never persists or serializes raw tokens.
 * - `authTransitionGuard` provides a SYNCHRONOUS invalidation boundary called
 *   directly inside event handlers, BroadcastChannel listeners, storage listeners,
 *   and auth lifecycle transitions — never waiting for React passive effects.
 */

export function createAuthTransitionGuard() {
  let state = { epoch: 0, userId: null, orgId: null, workspaceId: null, token: null };
  const listeners = new Set();

  return {
    getSnapshot() {
      return state;
    },
    invalidate(next = {}) {
      state = {
        epoch: state.epoch + 1,
        userId: next.userId !== undefined ? next.userId : state.userId,
        orgId: next.orgId !== undefined ? next.orgId : state.orgId,
        workspaceId: next.workspaceId !== undefined ? next.workspaceId : state.workspaceId,
        token: next.token !== undefined ? next.token : state.token,
      };
      for (const listener of listeners) {
        try {
          listener(state);
        } catch {
          // Listener errors must never block synchronous epoch invalidation.
        }
      }
      return state;
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    resetForTest(initial = {}) {
      state = {
        epoch: initial.epoch ?? 0,
        userId: initial.userId ?? null,
        orgId: initial.orgId ?? null,
        workspaceId: initial.workspaceId ?? null,
        token: initial.token ?? null,
      };
      return state;
    },
  };
}

export const authTransitionGuard = createAuthTransitionGuard();

export function isSameAuthScope(a, b) {
  if (!a || !b) return false;
  if (!a.userId || !a.orgId || !a.workspaceId || !a.token) return false;
  return (
    a.epoch === b.epoch &&
    a.userId === b.userId &&
    a.orgId === b.orgId &&
    a.workspaceId === b.workspaceId &&
    a.token === b.token
  );
}

export function createInFlightDeduper() {
  let activeScope = null;
  let activePromise = null;

  return {
    run(scope, taskFn) {
      if (!scope || !scope.userId || !scope.orgId || !scope.workspaceId || !scope.token) {
        return Promise.resolve().then(taskFn);
      }
      if (activePromise && isSameAuthScope(activeScope, scope)) {
        return activePromise;
      }
      const runScope = {
        epoch: scope.epoch,
        userId: scope.userId,
        orgId: scope.orgId,
        workspaceId: scope.workspaceId,
        token: scope.token,
      };
      let raw;
      try {
        raw = taskFn();
      } catch (err) {
        return Promise.reject(err);
      }
      const promise = Promise.resolve(raw).finally(() => {
        // Always clear on settle so the next request revalidates with the backend.
        if (activePromise === promise) {
          activePromise = null;
          activeScope = null;
        }
      });
      activeScope = runScope;
      activePromise = promise;
      return promise;
    },
    clear() {
      activePromise = null;
      activeScope = null;
    },
    hasInFlight() {
      return activePromise !== null;
    },
  };
}

export function createRequestOwner() {
  let nextId = 0;
  let activeId = null;

  return {
    begin() {
      nextId += 1;
      activeId = nextId;
      return activeId;
    },
    isActive(id) {
      return id !== null && activeId === id;
    },
    release(id) {
      if (id !== null && activeId === id) {
        activeId = null;
        return true;
      }
      return false;
    },
    hasActive() {
      return activeId !== null;
    },
    clear() {
      activeId = null;
    },
  };
}

export function createOrgTransitionCoordinator() {
  const owner = createRequestOwner();
  const controllers = new Set();

  return {
    begin(accountEpoch, baseEmail = null, kind = 'switch_org') {
      const opId = owner.begin();
      const controller = new AbortController();
      controllers.add(controller);
      return {
        opId,
        accountEpoch,
        baseEmail: baseEmail ? String(baseEmail).toLowerCase() : null,
        kind,
        controller,
        signal: controller.signal,
      };
    },
    isLatest(op, currentAccountEpoch) {
      if (!op || op.signal?.aborted) return false;
      if (op.accountEpoch !== currentAccountEpoch) return false;
      return owner.isActive(op.opId);
    },
    isAccountActive(op, currentAccountEpoch) {
      if (!op || op.signal?.aborted) return false;
      return op.accountEpoch === currentAccountEpoch;
    },
    settle(op) {
      if (!op) return false;
      controllers.delete(op.controller);
      return owner.release(op.opId);
    },
    hasActive() {
      return owner.hasActive();
    },
    abortAll() {
      owner.clear();
      for (const ctrl of controllers) {
        try {
          ctrl.abort();
        } catch {
          // Ignore individual abort errors.
        }
      }
      controllers.clear();
    },
  };
}

/**
 * Token-free authorization scope descriptor for render-time ownership checks (C1).
 * Raw authentication tokens are intentionally excluded so scope objects are safe
 * to store in React state and compare synchronously on the very first render.
 */
export function buildAuthorizationScope({
  sessionEpoch = 0,
  userId = null,
  orgId = null,
  workspaceId = undefined,
} = {}) {
  const scope = {
    sessionEpoch: Number.isInteger(sessionEpoch) ? sessionEpoch : 0,
    userId: userId || null,
    orgId: orgId || null,
  };
  if (workspaceId !== undefined) {
    scope.workspaceId = normalizeWorkspaceId(workspaceId);
  }
  return scope;
}

export function matchesAuthorizationScope(storedScope, liveScope, { includeWorkspace = false } = {}) {
  if (!storedScope || !liveScope) return false;
  if (!liveScope.userId || !liveScope.orgId) return false;
  if (storedScope.sessionEpoch !== liveScope.sessionEpoch) return false;
  if (storedScope.userId !== liveScope.userId) return false;
  if (storedScope.orgId !== liveScope.orgId) return false;
  if (includeWorkspace) {
    if (normalizeWorkspaceId(storedScope.workspaceId) !== normalizeWorkspaceId(liveScope.workspaceId)) {
      return false;
    }
  }
  return true;
}

export const EMPTY_SCOPED_VALUE = Object.freeze({ data: null, scope: null });

export function createScopedValue(data, scope) {
  return {
    data,
    scope: scope ? buildAuthorizationScope(scope) : null,
  };
}

export function readScopedValue(scoped, liveScope, fallback, opts = {}) {
  if (!scoped || !matchesAuthorizationScope(scoped.scope, liveScope, opts)) {
    return fallback;
  }
  return scoped.data;
}

/**
 * Session-scoped lifecycle tracker (A1 / C2).
 *
 * Tracks two distinct epochs:
 * - `sessionEpoch`: increments on EVERY token/user replacement, relogin, logout,
 *   cross-tab auth event, AND same-session org switch (guaranteeing C1 first-render
 *   isolation for protected state).
 * - `accountEpoch`: increments ONLY on real account-session boundaries (login,
 *   relogin, logout, SESSION_SUPERSEDED, cross-tab AUTH_LOGIN/AUTH_LOGOUT/storage),
 *   remaining stable across same-session org-switch token rotations so overlapping
 *   `switchOrganization()` / `acceptInvitation()` calls can be ordered strictly by
 *   latest user intent via `createOrgTransitionCoordinator()`.
 */
export function createSessionLifecycleTracker() {
  let sessionEpoch = 0;
  let accountEpoch = 0;
  let activeToken = null;
  let activeUserId = null;

  return {
    getSnapshot() {
      return { sessionEpoch, accountEpoch, token: activeToken, userId: activeUserId };
    },
    sync(token = null, userId = null) {
      const nextTok = token || null;
      const nextUid = userId || null;
      if (nextTok !== activeToken || nextUid !== activeUserId) {
        sessionEpoch += 1;
        activeToken = nextTok;
        activeUserId = nextUid;
      }
      return { sessionEpoch, accountEpoch, token: activeToken, userId: activeUserId };
    },
    invalidate(token = null, userId = null, opts = {}) {
      sessionEpoch += 1;
      if (!opts.preserveAccountSession) {
        accountEpoch += 1;
      }
      activeToken = token || null;
      activeUserId = userId || null;
      return { sessionEpoch, accountEpoch, token: activeToken, userId: activeUserId };
    },
    capture(tokenOverride, userIdOverride, signal) {
      const tok = tokenOverride !== undefined ? (tokenOverride || null) : activeToken;
      const uid = userIdOverride !== undefined ? (userIdOverride || null) : activeUserId;
      return { sessionEpoch, accountEpoch, token: tok, userId: uid, signal };
    },
    isCurrent(captured, liveToken) {
      if (!captured) return false;
      if (captured.signal?.aborted) return false;
      if (captured.sessionEpoch !== sessionEpoch) return false;
      if (captured.token !== activeToken) return false;
      if (liveToken !== undefined && (liveToken || null) !== (captured.token || null)) return false;
      if (captured.userId && activeUserId && captured.userId !== activeUserId) return false;
      return true;
    },
    isAccountCurrent(captured) {
      if (!captured) return false;
      if (captured.signal?.aborted) return false;
      return captured.accountEpoch === accountEpoch;
    },
    resetForTest(initial = {}) {
      sessionEpoch = initial.sessionEpoch ?? 0;
      accountEpoch = initial.accountEpoch ?? 0;
      activeToken = initial.token ?? null;
      activeUserId = initial.userId ?? null;
      return { sessionEpoch, accountEpoch, token: activeToken, userId: activeUserId };
    },
  };
}

export const sessionLifecycle = createSessionLifecycleTracker();

export const CLIENT_TAB_ID =
  typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : `tab-${Date.now()}-${Math.random().toString(36).slice(2)}`;

export function normalizeWorkspaceId(workspaceId) {
  if (!workspaceId || workspaceId === 'all') return null;
  return workspaceId;
}

export function captureAuthContext(guard = authTransitionGuard, overrides = {}) {
  const snap = guard.getSnapshot();
  return {
    epoch: overrides.epoch !== undefined ? overrides.epoch : snap.epoch,
    userId: overrides.userId !== undefined ? overrides.userId : snap.userId,
    orgId: overrides.orgId !== undefined ? overrides.orgId : snap.orgId,
    workspaceId: normalizeWorkspaceId(
      overrides.workspaceId !== undefined ? overrides.workspaceId : snap.workspaceId
    ),
    token: overrides.token !== undefined ? overrides.token : snap.token,
    signal: overrides.signal,
  };
}

export function isAuthDeniedStatus(status) {
  return status === 401 || status === 403;
}

export function isResponseFresh(captured, current, liveWorkspaceId = undefined) {
  if (!captured || !current) return false;
  if (captured.signal?.aborted) return false;
  if (liveWorkspaceId !== undefined) {
    if (normalizeWorkspaceId(liveWorkspaceId) !== normalizeWorkspaceId(captured.workspaceId)) {
      return false;
    }
  }
  return (
    captured.epoch === current.epoch &&
    captured.orgId === current.orgId &&
    normalizeWorkspaceId(captured.workspaceId) === normalizeWorkspaceId(current.workspaceId) &&
    captured.token === current.token &&
    (captured.userId === undefined || current.userId === undefined || captured.userId === current.userId)
  );
}

export function isProtectedResponseFresh(captured, guard = authTransitionGuard, liveWorkspaceId = undefined) {
  return isResponseFresh(captured, guard.getSnapshot(), liveWorkspaceId);
}

export async function runParallelNamed(namedTasks) {
  const entries = Object.entries(namedTasks);
  const settled = await Promise.allSettled(entries.map(([, fn]) => Promise.resolve().then(fn)));
  const out = {};
  entries.forEach(([key], idx) => {
    out[key] = settled[idx];
  });
  return out;
}
