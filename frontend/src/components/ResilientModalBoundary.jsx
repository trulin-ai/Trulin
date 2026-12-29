import React, { useEffect, useRef, useState } from 'react';
import {
  createScopedModalLifecycle,
  DEFAULT_MAX_MODAL_RETRIES,
} from '../utils/lazyModalRecovery.js';

/**
 * Accessible, scope-bound lazy-modal loader and chunk-error recovery boundary.
 *
 * - Renders an accessible loading dialog while the dynamic import is pending
 *   (with a Close button and Escape support so users are never stuck).
 * - Catches chunk-load rejections inside a modal-scoped dialog instead of
 *   bubbling into the root ErrorBoundary (which offers localStorage.clear()).
 * - Recreates the loader invocation on Retry (capped at maxRetries) so Retry
 *   genuinely reattempts the dynamic import rather than reusing a rejected
 *   React.lazy promise.
 * - Binds each open session (isOpen: false -> true) to the exact scopeKey
 *   present when opened. If scopeKey changes while pending OR already rendered
 *   (logout, account change, org switch, or workspace switch), synchronously
 *   renders null, cancels any pending import, refuses to start a replacement
 *   import (including on rapid A -> B -> A transitions), and notifies onClose
 *   so the parent resets isOpen before a fresh user interaction can reopen it.
 */
export default function ResilientModalBoundary({
  loader,
  isOpen,
  label = 'dialog',
  scopeKey = 'default',
  onClose,
  maxRetries = DEFAULT_MAX_MODAL_RETRIES,
  componentProps = {},
}) {
  const [viewState, setViewState] = useState({
    status: 'idle',
    attempt: 0,
    error: null,
    Component: null,
    scopeKey,
  });
  const [lifecycle] = useState(() => createScopedModalLifecycle(loader, { maxRetries }));
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  // Synchronous render-time scope check prevents any transient frame of stale
  // modal UI or loading overlay before passive effects flush, and blocks
  // replacement loads when isOpen remains true across a scope change.
  const syncResult = lifecycle.sync({ isOpen: Boolean(isOpen), scopeKey });
  const isScopeActive = syncResult.active;
  const isScopeInvalidated = syncResult.invalidated;

  useEffect(() => {
    if (!isOpen) {
      lifecycle.cancelPending(scopeKey);
      setViewState({ status: 'idle', attempt: 0, error: null, Component: null, scopeKey });
      return undefined;
    }

    if (isScopeInvalidated || !isScopeActive) {
      lifecycle.cancelPending(scopeKey);
      setViewState({ status: 'idle', attempt: 0, error: null, Component: null, scopeKey });
      if (typeof onCloseRef.current === 'function') {
        onCloseRef.current();
      }
      return undefined;
    }

    let cancelled = false;
    setViewState({ status: 'loading', attempt: 1, error: null, Component: null, scopeKey });

    lifecycle.startLoad({ scopeKey }).then((res) => {
      if (cancelled || res?.stale || res?.blockedByScope) return;
      if (res.status === 'loaded') {
        const Comp = res.resolved?.default || null;
        if (!Comp) {
          setViewState({
            status: 'error',
            attempt: res.attempt,
            error: new Error(`Failed to resolve ${label} module export.`),
            Component: null,
            scopeKey,
          });
          return;
        }
        setViewState({ status: 'loaded', attempt: res.attempt, error: null, Component: Comp, scopeKey });
      } else if (res.status === 'error') {
        setViewState({ status: 'error', attempt: res.attempt, error: res.error, Component: null, scopeKey });
      }
    });

    return () => {
      cancelled = true;
      lifecycle.cancelPending(scopeKey);
    };
  }, [isOpen, isScopeActive, isScopeInvalidated, scopeKey, label, lifecycle]);

  useEffect(() => {
    if (!isOpen || !isScopeActive || viewState.status === 'loaded') return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape' && typeof onCloseRef.current === 'function') {
        onCloseRef.current();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isOpen, isScopeActive, viewState.status]);

  if (!isOpen || !isScopeActive || isScopeInvalidated) return null;

  // Guard render synchronously if cached viewState belongs to a previous scope.
  if (viewState.scopeKey !== scopeKey) return null;

  if (viewState.status === 'loaded' && viewState.Component) {
    const LoadedComponent = viewState.Component;
    return (
      <ModalRuntimeErrorBoundary label={label} onClose={onClose} resetKey={`${scopeKey}:${viewState.attempt}`}>
        <LoadedComponent {...componentProps} />
      </ModalRuntimeErrorBoundary>
    );
  }

  const handleRetry = () => {
    if (!isScopeActive || isScopeInvalidated || viewState.attempt > maxRetries) return;
    setViewState((prev) => ({ ...prev, status: 'loading', error: null }));
    lifecycle.retry({ scopeKey }).then((res) => {
      if (res?.stale || res?.blockedByScope) return;
      if (res.status === 'loaded') {
        const Comp = res.resolved?.default || null;
        if (!Comp) {
          setViewState({
            status: 'error',
            attempt: res.attempt,
            error: new Error(`Failed to resolve ${label} module export.`),
            Component: null,
            scopeKey,
          });
          return;
        }
        setViewState({ status: 'loaded', attempt: res.attempt, error: null, Component: Comp, scopeKey });
      } else if (res.status === 'error') {
        setViewState({ status: 'error', attempt: res.attempt, error: res.error, Component: null, scopeKey });
      }
    });
  };

  const canRetry = viewState.status === 'error' && viewState.attempt <= maxRetries;

  return (
    <div
      role={viewState.status === 'error' ? 'alertdialog' : 'dialog'}
      aria-modal="true"
      aria-busy={viewState.status === 'loading'}
      aria-label={viewState.status === 'error' ? `${label} failed to load` : `Loading ${label}`}
      data-testid={viewState.status === 'error' ? 'lazy-modal-error' : 'lazy-modal-loading'}
      style={{
        position: 'fixed',
        inset: 0,
        backgroundColor: 'rgba(15, 23, 42, 0.45)',
        backdropFilter: 'blur(4px)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 99990,
        padding: '16px',
      }}
    >
      <div
        style={{
          width: '100%',
          maxWidth: '420px',
          backgroundColor: '#FFFFFF',
          borderRadius: '14px',
          border: viewState.status === 'error' ? '1px solid #FECACA' : '1px solid #E2E8F0',
          boxShadow: '0 20px 50px rgba(15, 23, 42, 0.22)',
          padding: '24px',
          textAlign: 'center',
          fontFamily: 'Inter, sans-serif',
        }}
      >
        {viewState.status === 'error' ? (
          <>
            <h3 style={{ margin: '0 0 8px 0', fontSize: '1.05rem', fontWeight: 700, color: '#0F172A' }}>
              Could not load {label}
            </h3>
            <p style={{ margin: '0 0 18px 0', fontSize: '0.82rem', color: '#475569', lineHeight: 1.5 }}>
              {canRetry
                ? 'A network or module loading error occurred. You can retry without losing your session.'
                : 'Multiple load attempts failed. Close this dialog or refresh the page when your connection stabilizes.'}
            </p>
            <div style={{ display: 'flex', gap: '10px', justifyContent: 'center' }}>
              {canRetry && (
                <button
                  type="button"
                  onClick={handleRetry}
                  data-testid="lazy-modal-retry"
                  style={{
                    padding: '9px 18px',
                    borderRadius: '8px',
                    border: 'none',
                    background: 'linear-gradient(135deg, #FFAB4A 0%, #EA580C 100%)',
                    color: '#FFFFFF',
                    fontSize: '0.82rem',
                    fontWeight: 700,
                    cursor: 'pointer',
                  }}
                >
                  Retry
                </button>
              )}
              {typeof onClose === 'function' && (
                <button
                  type="button"
                  onClick={onClose}
                  data-testid="lazy-modal-close"
                  style={{
                    padding: '9px 16px',
                    borderRadius: '8px',
                    border: '1px solid #CBD5E1',
                    backgroundColor: '#FFFFFF',
                    color: '#334155',
                    fontSize: '0.82rem',
                    fontWeight: 600,
                    cursor: 'pointer',
                  }}
                >
                  Close
                </button>
              )}
            </div>
          </>
        ) : (
          <>
            <div
              aria-hidden="true"
              style={{
                width: '28px',
                height: '28px',
                margin: '0 auto 12px auto',
                borderRadius: '50%',
                border: '3px solid #E2E8F0',
                borderTopColor: '#EA580C',
                animation: 'spin 0.8s linear infinite',
              }}
            />
            <div style={{ fontSize: '0.88rem', fontWeight: 600, color: '#0F172A', marginBottom: '12px' }}>
              Loading {label}…
            </div>
            {typeof onClose === 'function' && (
              <button
                type="button"
                onClick={onClose}
                data-testid="lazy-modal-cancel"
                style={{
                  padding: '6px 14px',
                  borderRadius: '7px',
                  border: '1px solid #CBD5E1',
                  backgroundColor: '#FFFFFF',
                  color: '#475569',
                  fontSize: '0.78rem',
                  fontWeight: 600,
                  cursor: 'pointer',
                }}
              >
                Cancel
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
}

class ModalRuntimeErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }

  componentDidUpdate(prevProps) {
    if (prevProps.resetKey !== this.props.resetKey && this.state.hasError) {
      this.setState({ hasError: false, error: null });
    }
  }

  render() {
    if (this.state.hasError) {
      return (
        <div
          role="alertdialog"
          aria-modal="true"
          aria-label={`${this.props.label} error`}
          data-testid="lazy-modal-runtime-error"
          style={{
            position: 'fixed',
            inset: 0,
            backgroundColor: 'rgba(15, 23, 42, 0.45)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 99990,
            padding: '16px',
          }}
        >
          <div
            style={{
              width: '100%',
              maxWidth: '420px',
              backgroundColor: '#FFFFFF',
              borderRadius: '14px',
              border: '1px solid #FECACA',
              padding: '24px',
              textAlign: 'center',
            }}
          >
            <h3 style={{ margin: '0 0 8px 0', fontSize: '1.05rem', fontWeight: 700, color: '#0F172A' }}>
              {this.props.label} encountered an error
            </h3>
            <p style={{ margin: '0 0 18px 0', fontSize: '0.82rem', color: '#475569' }}>
              Your session is safe. Close this dialog and try again.
            </p>
            {typeof this.props.onClose === 'function' && (
              <button
                type="button"
                onClick={this.props.onClose}
                style={{
                  padding: '9px 18px',
                  borderRadius: '8px',
                  border: '1px solid #CBD5E1',
                  backgroundColor: '#FFFFFF',
                  color: '#334155',
                  fontSize: '0.82rem',
                  fontWeight: 600,
                  cursor: 'pointer',
                }}
              >
                Close
              </button>
            )}
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
