/**
 * Pure retryable dynamic-import controller for lazy-loaded modals and drawers.
 *
 * React.lazy() permanently caches rejected promises. Recreating the lazy
 * wrapper per attempt ensures Retry genuinely re-invokes the loader while a
 * bounded maxRetries cap prevents infinite loops. Generation tokens ensure
 * stale completions after close, logout, org switch, or workspace switch are
 * ignored.
 */

export const DEFAULT_MAX_MODAL_RETRIES = 3;

export function createRetryableImportController(
  loader,
  { maxRetries = DEFAULT_MAX_MODAL_RETRIES } = {}
) {
  let state = {
    status: 'idle', // 'idle' | 'loading' | 'loaded' | 'error'
    attempt: 0,
    error: null,
    resolved: null,
    scopeKey: null,
  };
  let generation = 0;

  function canRetry() {
    return state.attempt <= maxRetries;
  }

  function snapshot() {
    return {
      ...state,
      retriesRemaining: Math.max(0, maxRetries - Math.max(0, state.attempt - 1)),
      canRetry: state.status === 'error' && state.attempt <= maxRetries,
    };
  }

  function cancel(nextScopeKey = null) {
    generation += 1;
    state = {
      status: 'idle',
      attempt: 0,
      error: null,
      resolved: null,
      scopeKey: nextScopeKey,
    };
    return snapshot();
  }

  async function load({ scopeKey = null, isRetry = false } = {}) {
    if (isRetry && state.attempt > maxRetries) {
      return snapshot();
    }
    if (state.scopeKey !== scopeKey) {
      state.attempt = 0;
      state.resolved = null;
      state.error = null;
      state.scopeKey = scopeKey;
    }
    const nextAttempt = isRetry ? state.attempt + 1 : Math.max(1, state.attempt || 1);
    const runGen = ++generation;
    state = {
      status: 'loading',
      attempt: nextAttempt,
      error: null,
      resolved: null,
      scopeKey,
    };

    try {
      const mod = await loader();
      // Drop stale resolution if cancelled, closed, or auth/workspace scope changed.
      if (runGen !== generation || state.scopeKey !== scopeKey) {
        return { stale: true, ...snapshot() };
      }
      state = {
        status: 'loaded',
        attempt: nextAttempt,
        error: null,
        resolved: mod,
        scopeKey,
      };
      return snapshot();
    } catch (err) {
      if (runGen !== generation || state.scopeKey !== scopeKey) {
        return { stale: true, ...snapshot() };
      }
      state = {
        status: 'error',
        attempt: nextAttempt,
        error: err,
        resolved: null,
        scopeKey,
      };
      return snapshot();
    }
  }

  return {
    load,
    retry: (scopeKey = state.scopeKey) => load({ scopeKey, isRetry: true }),
    cancel,
    canRetry,
    snapshot,
  };
}

/**
 * Scope-bound open-session lifecycle for lazy modals and drawers.
 *
 * Prevents an open request started under scope A from carrying over,
 * reloading, or rendering under scope B — even if the parent leaves isOpen=true
 * across logout, account switch, org switch, or workspace switch, and even on
 * rapid A -> B -> A transitions before isOpen explicitly resets to false.
 *
 * A fresh close (isOpen=false) followed by a fresh user-triggered open
 * (isOpen=true) is required to bind a new scope and invoke loader() again.
 */
export function createScopedModalLifecycle(
  loader,
  { maxRetries = DEFAULT_MAX_MODAL_RETRIES } = {}
) {
  const controller = createRetryableImportController(loader, { maxRetries });
  let openedScopeKey = null;
  let invalidated = false;
  let wasOpen = false;

  function sync({ isOpen, scopeKey = null }) {
    if (!isOpen) {
      const hadActive = wasOpen || openedScopeKey !== null || invalidated;
      openedScopeKey = null;
      invalidated = false;
      wasOpen = false;
      if (hadActive) {
        controller.cancel(scopeKey);
      }
      return {
        active: false,
        shouldLoad: false,
        invalidated: false,
        justInvalidated: false,
        openedScopeKey: null,
        snapshot: controller.snapshot(),
      };
    }

    // Fresh open (false -> true): bind this open request exclusively to scopeKey.
    if (!wasOpen) {
      wasOpen = true;
      openedScopeKey = scopeKey;
      invalidated = false;
      return {
        active: true,
        shouldLoad: true,
        invalidated: false,
        justInvalidated: false,
        openedScopeKey,
        snapshot: controller.snapshot(),
      };
    }

    // Already invalidated while awaiting parent close (also blocks A -> B -> A revival).
    if (invalidated) {
      return {
        active: false,
        shouldLoad: false,
        invalidated: true,
        justInvalidated: false,
        openedScopeKey: null,
        snapshot: controller.snapshot(),
      };
    }

    // Scope changed while modal was pending or already rendered: invalidate immediately.
    if (openedScopeKey !== scopeKey) {
      openedScopeKey = null;
      invalidated = true;
      controller.cancel(scopeKey);
      return {
        active: false,
        shouldLoad: false,
        invalidated: true,
        justInvalidated: true,
        openedScopeKey: null,
        snapshot: controller.snapshot(),
      };
    }

    // Unchanged open session under its original scope.
    return {
      active: true,
      shouldLoad: false,
      invalidated: false,
      justInvalidated: false,
      openedScopeKey,
      snapshot: controller.snapshot(),
    };
  }

  async function startLoad({ scopeKey = null } = {}) {
    if (!wasOpen || invalidated || openedScopeKey !== scopeKey) {
      return { stale: true, blockedByScope: true, ...controller.snapshot() };
    }
    const res = await controller.load({ scopeKey, isRetry: false });
    if (invalidated || openedScopeKey !== scopeKey) {
      return { stale: true, blockedByScope: true, ...controller.snapshot() };
    }
    return res;
  }

  async function retry({ scopeKey = null } = {}) {
    if (!wasOpen || invalidated || openedScopeKey !== scopeKey) {
      return { stale: true, blockedByScope: true, ...controller.snapshot() };
    }
    const res = await controller.retry(scopeKey);
    if (invalidated || openedScopeKey !== scopeKey) {
      return { stale: true, blockedByScope: true, ...controller.snapshot() };
    }
    return res;
  }

  function cancelPending(scopeKey = null) {
    controller.cancel(scopeKey);
    return controller.snapshot();
  }

  function getState() {
    return {
      wasOpen,
      openedScopeKey,
      invalidated,
      active: wasOpen && !invalidated && openedScopeKey !== null,
      snapshot: controller.snapshot(),
    };
  }

  return {
    sync,
    startLoad,
    retry,
    cancelPending,
    getState,
    canRetry: controller.canRetry,
    snapshot: controller.snapshot,
  };
}
