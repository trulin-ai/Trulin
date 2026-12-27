import React, { createContext, useContext, useState, useEffect, useRef } from 'react';
import { authTransitionGuard, CLIENT_TAB_ID, createOrgTransitionCoordinator, sessionLifecycle } from '../utils/batchLoader.js';

const AuthContext = createContext(null);

export const DEFAULT_ENTERPRISE_PERSONAS = [
  {
    id: '22222222-2222-2222-2222-222222222222',
    name: 'Sarah Chen',
    email: 'sarah.chen@ssfa.com',
    role: 'admin',
    title: 'Administrator',
    department: 'Risk, Trust & Security',
    organization_name: 'SSFA Capital Holdings',
    organization_id: '11111111-1111-1111-1111-111111111111',
    avatar_url: 'https://api.dicebear.com/7.x/bottts/svg?seed=Sarah'
  },
  {
    id: '33333333-3333-3333-3333-333333333333',
    name: 'Marcus Vance',
    email: 'marcus.vance@ssfa.com',
    role: 'data_owner',
    title: 'Principal Data Steward',
    department: 'Enterprise Data Platform',
    organization_name: 'SSFA Capital Holdings',
    organization_id: '11111111-1111-1111-1111-111111111111',
    avatar_url: 'https://api.dicebear.com/7.x/bottts/svg?seed=Marcus'
  },
  {
    id: '44444444-4444-4444-4444-444444444444',
    name: 'Elena Rostova',
    email: 'elena.rostova@ssfa.com',
    role: 'reviewer',
    title: 'Lead Risk Auditor',
    department: 'Independent Governance & Oversight',
    organization_name: 'SSFA Capital Holdings',
    organization_id: '11111111-1111-1111-1111-111111111111',
    avatar_url: 'https://api.dicebear.com/7.x/bottts/svg?seed=Elena'
  },
  {
    id: '55555555-5555-5555-5555-555555555555',
    name: 'Alex Vance',
    email: 'alex.vance@ssfa.com',
    role: 'developer',
    title: 'Autonomous Systems Engineer',
    department: 'AI Operations & Platform Engineering',
    organization_name: 'SSFA Capital Holdings',
    organization_id: '11111111-1111-1111-1111-111111111111',
    avatar_url: 'https://api.dicebear.com/7.x/bottts/svg?seed=Alex'
  },
  {
    id: '66666666-6666-6666-6666-666666666666',
    name: 'Devin Zhao',
    email: 'devin.zhao@regulatory-watch.org',
    role: 'viewer',
    title: 'Compliance Observer',
    department: 'Regulatory Assurance & Oversight',
    organization_name: 'SSFA Capital Holdings',
    organization_id: '11111111-1111-1111-1111-111111111111',
    avatar_url: 'https://api.dicebear.com/7.x/bottts/svg?seed=Devin'
  }
];

export const getOrCreateDeviceId = () => {
  if (typeof window === 'undefined') return 'device_client';
  try {
    let id = localStorage.getItem('ctl_device_id');
    if (!id) {
      id = 'dev_' + (typeof crypto !== 'undefined' && crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(36).substring(2, 15));
      localStorage.setItem('ctl_device_id', id);
    }
    return id;
  } catch {
    return 'dev_default';
  }
};

export function AuthProvider({ children }) {
  const [token, setToken] = useState(() => localStorage.getItem('ctl_token') || null);
  const [user, setUser] = useState(() => {
    try {
      const saved = localStorage.getItem('ctl_user');
      return saved ? JSON.parse(saved) : null;
    } catch {
      return null;
    }
  });
  const [organization, setOrganization] = useState(() => {
    try {
      const saved = localStorage.getItem('ctl_org');
      return saved ? JSON.parse(saved) : null;
    } catch {
      return null;
    }
  });

  const [myOrganizations, setMyOrganizations] = useState(() => {
    try {
      const saved = localStorage.getItem('ctl_my_orgs');
      return saved ? JSON.parse(saved) : [];
    } catch {
      return [];
    }
  });
  const [myInvitations, setMyInvitations] = useState(() => {
    try {
      const saved = localStorage.getItem('ctl_my_invitations');
      return saved ? JSON.parse(saved) : [];
    } catch {
      return [];
    }
  });
  const [isNewUser, setIsNewUser] = useState(false);

  const [personas, setPersonas] = useState([]);
  const [ssoProviders, setSsoProviders] = useState([]);
  const [rbacMatrix, setRbacMatrix] = useState(null);
  const [permissions, setPermissions] = useState([]);
  const [isLoading, setIsLoading] = useState(true);
  const [isAuthModalOpen, setIsAuthModalOpen] = useState(false);
  const [authModalTab, setAuthModalTab] = useState('login'); // 'login' | 'sso' | 'register' | 'personas'
  const [deviceId] = useState(() => getOrCreateDeviceId());
  const [sessionSupersededNotice, setSessionSupersededNotice] = useState(null);
  const [ssoError, setSsoError] = useState(null);
  const oauthExchangeStartedRef = useRef(false);
  const verifyAbortRef = useRef(null);
  const orgsAbortRef = useRef(null);
  const orgTransitionsRef = useRef(createOrgTransitionCoordinator());
  // FIFO chain serializes same-session org switches & invite acceptances so server commit
  // order matches frontend intent order (eliminating same-membership active_session_id races).
  const orgTransitionChainRef = useRef(Promise.resolve());
  const latestCommittedTokenRef = useRef(null);
  const latestCommittedUserIdRef = useRef(null);
  const sessionInitRef = useRef(false);

  if (!sessionInitRef.current) {
    sessionInitRef.current = true;
    sessionLifecycle.sync(token || null, user?.id || null);
  }

  const abortSessionRequests = ({ preserveOrgTransitions = false } = {}) => {
    if (verifyAbortRef.current) {
      verifyAbortRef.current.abort();
      verifyAbortRef.current = null;
    }
    if (orgsAbortRef.current) {
      orgsAbortRef.current.abort();
      orgsAbortRef.current = null;
    }
    if (!preserveOrgTransitions) {
      orgTransitionsRef.current.abortAll();
      latestCommittedTokenRef.current = null;
      latestCommittedUserIdRef.current = null;
    }
  };

  // Broadcast sync events to all other tabs on this device (tagged with CLIENT_TAB_ID
  // so separate BroadcastChannel instances in the same tab ignore self-echoes).
  const broadcastSyncEvent = (type, payload) => {
    try {
      if (typeof BroadcastChannel !== 'undefined') {
        const bc = new BroadcastChannel('ctl_sync_channel');
        bc.postMessage({ type, payload, sourceTabId: CLIENT_TAB_ID });
        bc.close();
      }
    } catch (err) {
      console.warn('Broadcast sync error:', err);
    }
  };

  // Multi-tab synchronization on the same device
  useEffect(() => {
    let channel = null;
    if (typeof BroadcastChannel !== 'undefined') {
      try {
        channel = new BroadcastChannel('ctl_sync_channel');
        channel.onmessage = (event) => {
          const { type, payload, sourceTabId } = event.data || {};
          if (sourceTabId && sourceTabId === CLIENT_TAB_ID) return;
          if (type === 'AUTH_LOGIN') {
            if (payload?.token) {
              const nextUid = payload.user?.id || null;
              const nextOid = payload.organization?.id || payload.user?.organization_id || null;
              const curSession = sessionLifecycle.getSnapshot();
              const curGuard = authTransitionGuard.getSnapshot();
              const isDuplicateAuthEcho =
                curSession.token === payload.token &&
                curSession.userId === nextUid &&
                curGuard.token === payload.token &&
                curGuard.userId === nextUid &&
                (!nextOid || curGuard.orgId === nextOid);
              if (!isDuplicateAuthEcho) {
                abortSessionRequests();
                sessionLifecycle.invalidate(payload.token, nextUid);
                authTransitionGuard.invalidate({
                  userId: nextUid,
                  orgId: nextOid,
                  workspaceId: null,
                  token: payload.token,
                });
              }
              setToken(payload.token);
              setUser(payload.user);
              if (payload.organization) setOrganization(payload.organization);
              if (payload.myOrganizations) setMyOrganizations(payload.myOrganizations);
              setIsAuthModalOpen(false);
              setSessionSupersededNotice(null);
            }
          } else if (type === 'AUTH_LOGOUT') {
            abortSessionRequests();
            sessionLifecycle.invalidate(null, null);
            authTransitionGuard.invalidate({ userId: null, orgId: null, workspaceId: null, token: null });
            setToken(null);
            setUser(null);
            setOrganization(null);
            setMyOrganizations([]);
            setMyInvitations([]);
            setSimulatedRole(null);
          } else if (type === 'USER_UPDATED') {
            if (payload) setUser(payload);
          } else if (type === 'SESSION_SUPERSEDED') {
            abortSessionRequests();
            sessionLifecycle.invalidate(null, null);
            authTransitionGuard.invalidate({ userId: null, orgId: null, workspaceId: null, token: null });
            setSessionSupersededNotice(
              'Your account was signed into on another device. In compliance with enterprise security policy, this session has been closed.'
            );
            logout(false);
          }
        };
      } catch (err) {
        console.warn('BroadcastChannel sync init error:', err);
      }
    }

    // Fallback: storage event listener for cross-tab sync
    const handleStorage = (e) => {
      if (e.key === 'ctl_token') {
        if (!e.newValue) {
          abortSessionRequests();
          sessionLifecycle.invalidate(null, null);
          authTransitionGuard.invalidate({ userId: null, orgId: null, workspaceId: null, token: null });
          setToken(null);
          setUser(null);
          setOrganization(null);
          setMyOrganizations([]);
          setMyInvitations([]);
          setSimulatedRole(null);
        } else {
          let nextUserId = null;
          let nextOrgId = null;
          try {
            const u = JSON.parse(localStorage.getItem('ctl_user') || 'null');
            if (u) nextUserId = u.id || null;
            const o = JSON.parse(localStorage.getItem('ctl_org') || 'null');
            if (o) nextOrgId = o.id || null;
          } catch {}
          const curSession = sessionLifecycle.getSnapshot();
          const curGuard = authTransitionGuard.getSnapshot();
          const isDuplicateStorageEcho =
            curSession.token === e.newValue &&
            curSession.userId === nextUserId &&
            curGuard.token === e.newValue &&
            curGuard.userId === nextUserId &&
            (!nextOrgId || curGuard.orgId === nextOrgId);
          if (!isDuplicateStorageEcho) {
            abortSessionRequests();
            sessionLifecycle.invalidate(e.newValue, nextUserId);
            authTransitionGuard.invalidate({ userId: nextUserId, orgId: nextOrgId, workspaceId: null, token: e.newValue });
          }
          setToken(e.newValue);
          try {
            const u = JSON.parse(localStorage.getItem('ctl_user') || 'null');
            if (u) setUser(u);
            const o = JSON.parse(localStorage.getItem('ctl_org') || 'null');
            if (o) setOrganization(o);
          } catch {}
        }
      } else if (e.key === 'ctl_user') {
        try {
          if (e.newValue) setUser(JSON.parse(e.newValue));
        } catch {}
      }
    };
    window.addEventListener('storage', handleStorage);

    return () => {
      if (channel) channel.close();
      window.removeEventListener('storage', handleStorage);
    };
  }, []);

  // 1. Fetch available personas, SSO providers, and RBAC matrix
  const refreshPersonas = async () => {
    if (!import.meta.env.DEV || import.meta.env.VITE_ENABLE_DEV_IDENTITIES !== 'true') return [];
    try {
      const res = await fetch('/v1/auth/personas');
      if (res.ok) {
        const data = await res.json();
        if (Array.isArray(data) && data.length > 0) {
          setPersonas(data);
          return data;
        }
      }
    } catch (err) {
      console.warn('Failed to fetch personas, using defaults:', err);
    }
    return DEFAULT_ENTERPRISE_PERSONAS;
  };

  useEffect(() => {
    let cancelled = false;
    async function initAuth() {
      try {
        const [, ssoRes] = await Promise.all([
          refreshPersonas(),
          fetch('/v1/auth/sso/providers').catch(() => null),
        ]);
        if (!cancelled && ssoRes && ssoRes.ok) {
          const ssoData = await ssoRes.json();
          setSsoProviders(ssoData);
        }
      } catch (err) {
        console.warn('Failed to init auth metadata:', err);
      } finally {
        if (!cancelled) setIsLoading(false);
      }
    }
    initAuth();
    return () => { cancelled = true; };
  }, []);

  // Load RBAC matrix only once authenticated (avoids blocking sign-in screen).
  useEffect(() => {
    if (!token || rbacMatrix) return;
    let cancelled = false;
    fetch('/v1/auth/permissions/matrix')
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!cancelled && data) setRbacMatrix(data);
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [token, rbacMatrix]);

  const [simulatedRole, setSimulatedRole] = useState(null);

  // Compute effectiveRole (only admin users can simulate other roles)
  const userActualRole = (user?.role || 'admin').toLowerCase();
  const effectiveRole = (userActualRole === 'admin' && simulatedRole) ? simulatedRole.toLowerCase() : userActualRole;

  // Update granted permissions whenever effectiveRole or rbacMatrix changes
  useEffect(() => {
    if (!user && !simulatedRole) {
      setPermissions([]);
      return;
    }
    const roleKey = effectiveRole;
    if (rbacMatrix?.roles?.[roleKey]?.permissions) {
      setPermissions(rbacMatrix.roles[roleKey].permissions);
    } else {
      // Local fallback until matrix finishes loading
      if (roleKey === 'admin') {
        setPermissions(['sources:read', 'sources:sync', 'sources:manage', 'claims:read', 'claims:extract', 'claims:edit', 'claims:delete', 'conflicts:read', 'conflicts:resolve', 'conflicts:override', 'decisions:evaluate', 'decisions:audit', 'org:settings', 'org:members', 'org:invite']);
      } else if (roleKey === 'data_owner') {
        setPermissions(['sources:read', 'sources:sync', 'sources:manage', 'claims:read', 'claims:extract', 'claims:edit', 'conflicts:read', 'decisions:evaluate', 'decisions:audit']);
      } else if (roleKey === 'reviewer') {
        setPermissions(['sources:read', 'claims:read', 'conflicts:read', 'conflicts:resolve', 'decisions:evaluate', 'decisions:audit']);
      } else if (roleKey === 'developer') {
        setPermissions(['sources:read', 'claims:read', 'conflicts:read', 'decisions:evaluate']);
      } else {
        setPermissions(['sources:read', 'claims:read', 'conflicts:read']);
      }
    }
  }, [user, simulatedRole, rbacMatrix, effectiveRole]);

  const refreshSessionToken = async (expectedSession = null) => {
    const refreshToken = localStorage.getItem('ctl_refresh_token');
    if (!refreshToken) return false;
    const req = expectedSession || sessionLifecycle.capture(token || null, user?.id || null);
    try {
      const res = await fetch('/v1/auth/refresh', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: refreshToken }),
        signal: req.signal,
      });
      if (!sessionLifecycle.isCurrent(req, localStorage.getItem('ctl_token'))) return false;
      if (localStorage.getItem('ctl_refresh_token') !== refreshToken) return false;
      if (!res.ok) return false;
      const data = await res.json();
      if (!sessionLifecycle.isCurrent(req, localStorage.getItem('ctl_token'))) return false;
      if (localStorage.getItem('ctl_refresh_token') !== refreshToken) return false;
      if (!data?.access_token) return false;
      handleAuthSuccess(data);
      return true;
    } catch {
      return false;
    }
  };

  // 2. Validate token and load user profile if token exists (with silent refresh fallback)
  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    if (verifyAbortRef.current) {
      verifyAbortRef.current.abort();
    }
    const controller = new AbortController();
    verifyAbortRef.current = controller;
    // A1: Sync session tracker without bumping epoch when only unrelated workspace state changed.
    sessionLifecycle.sync(token, user?.id || null);
    const req = sessionLifecycle.capture(token, user?.id || null, controller.signal);

    const isStillCurrent = () =>
      !cancelled && sessionLifecycle.isCurrent(req, localStorage.getItem('ctl_token'));

    async function verifySession() {
      try {
        const res = await fetch('/v1/auth/me', {
          headers: {
            Authorization: `Bearer ${token}`,
            'X-Device-Id': deviceId,
          },
          signal: controller.signal,
        });
        if (!isStillCurrent()) return;
        if (res.ok) {
          const profile = await res.json();
          if (!isStillCurrent()) return;
          sessionLifecycle.sync(token, profile?.id || null);
          setUser(profile);
          localStorage.setItem('ctl_user', JSON.stringify(profile));
          if (profile.organization_id) {
            const orgData = {
              id: profile.organization_id,
              name: profile.organization_name || 'Enterprise Tenant'
            };
            setOrganization(orgData);
            localStorage.setItem('ctl_org', JSON.stringify(orgData));
          }
        } else if (res.status === 401 || res.status === 403 || res.status === 404) {
          let isSuperseded = false;
          try {
            const errJson = await res.json();
            if (!isStillCurrent()) return;
            if (errJson?.detail && typeof errJson.detail === 'string' && errJson.detail.includes('SESSION_SUPERSEDED')) {
              isSuperseded = true;
              setSessionSupersededNotice(
                'Your account was signed into on another device. In compliance with enterprise security policy, only one active device session is permitted.'
              );
              broadcastSyncEvent('SESSION_SUPERSEDED');
            }
          } catch {
            if (!isStillCurrent()) return;
          }
          if (!isStillCurrent()) return;
          if (res.status === 401 && !isSuperseded) {
            const refreshed = await refreshSessionToken(req);
            if (refreshed || !isStillCurrent()) return;
          }
          if (!isStillCurrent()) return;
          logout(false);
        }
      } catch (err) {
        if (err?.name === 'AbortError' || !isStillCurrent()) return;
        console.warn('Error verifying session:', err);
      } finally {
        if (verifyAbortRef.current === controller) {
          verifyAbortRef.current = null;
        }
      }
    }
    verifySession();
    return () => {
      cancelled = true;
      controller.abort();
      if (verifyAbortRef.current === controller) {
        verifyAbortRef.current = null;
      }
    };
  }, [token, deviceId]);

  // 3. Handle live OIDC authorization-code redirect callback (e.g. /auth/callback?code=...&state=...)
  useEffect(() => {
    if (typeof window === 'undefined' || oauthExchangeStartedRef.current) return;
    const params = new URLSearchParams(window.location.search);
    const code = params.get('code');
    const state = params.get('state');
    const oauthErr = params.get('error');
    if (oauthErr) {
      oauthExchangeStartedRef.current = true;
      setSsoError(params.get('error_description') || 'Google sign-in was cancelled or denied.');
      window.history.replaceState({}, document.title, '/');
      return;
    }
    if (code) {
      oauthExchangeStartedRef.current = true;
      async function exchangeCode() {
        try {
          setIsLoading(true);
          setSsoError(null);
          const redirectUri = window.location.origin + window.location.pathname;
          const res = await fetch('/v1/auth/sso/callback', {
            method: 'POST',
            credentials: 'include',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              provider: 'google',
              code,
              state,
              redirect_uri: redirectUri,
              device_id: deviceId,
            })
          });
          if (res.ok) {
            const data = await res.json();
            handleAuthSuccess(data);
            window.history.replaceState({}, document.title, '/');
          } else {
            const err = await res.json().catch(() => ({}));
            setSsoError(err.detail || 'Google sign-in verification failed.');
            console.error('OAuth callback failed:', err);
            window.history.replaceState({}, document.title, '/');
          }
        } catch (err) {
          setSsoError('Unable to reach authentication server during Google sign-in.');
          console.error('OAuth callback network error:', err);
          window.history.replaceState({}, document.title, '/');
        } finally {
          setIsLoading(false);
        }
      }
      exchangeCode();
    }
  }, [deviceId]);

  const handleAuthSuccess = (data, opts = {}) => {
    const { access_token, refresh_token, user: userData, organizations: orgs, pending_invitations: invites, is_new_user } = data;
    abortSessionRequests({ preserveOrgTransitions: Boolean(opts.preserveAccountSession) });
    sessionLifecycle.invalidate(access_token || null, userData?.id || null, {
      preserveAccountSession: Boolean(opts.preserveAccountSession),
    });
    authTransitionGuard.invalidate({
      userId: userData?.id || null,
      orgId: opts.activeOrgId || userData?.organization_id || (Array.isArray(orgs) && orgs[0]?.id) || null,
      workspaceId: null,
      token: access_token || null,
    });
    setToken(access_token);
    setUser(userData);
    localStorage.setItem('ctl_token', access_token);
    if (refresh_token) {
      localStorage.setItem('ctl_refresh_token', refresh_token);
    }
    localStorage.setItem('ctl_user', JSON.stringify(userData));
    let orgData = null;
    if (userData && userData.organization_id) {
      orgData = {
        id: userData.organization_id,
        name: userData.organization_name || 'Enterprise Tenant'
      };
      setOrganization(orgData);
      localStorage.setItem('ctl_org', JSON.stringify(orgData));
      localStorage.setItem('context_layer_active_org_id', userData.organization_id);
    }
    if (orgs && Array.isArray(orgs)) {
      setMyOrganizations(orgs);
      localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
      if (!orgData && orgs.length > 0) {
        setOrganization(orgs[0]);
        localStorage.setItem('ctl_org', JSON.stringify(orgs[0]));
      }
    }
    if (invites && Array.isArray(invites)) {
      setMyInvitations(invites);
      localStorage.setItem('ctl_my_invitations', JSON.stringify(invites));
    }
    if (is_new_user !== undefined) {
      setIsNewUser(Boolean(is_new_user));
    }
    setIsAuthModalOpen(false);
    setSessionSupersededNotice(null);

    // Multi-tab broadcast
    broadcastSyncEvent('AUTH_LOGIN', {
      token: access_token,
      user: userData,
      organization: orgData || (orgs && orgs[0]) || null,
      myOrganizations: orgs || [],
    });
  };

  const login = async (email, password) => {
    const res = await fetch('/v1/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password, device_id: deviceId })
    });
    if (!res.ok) {
      const err = await res.json();
      throw new Error(err.detail || 'Sign in failed. Check your credentials.');
    }
    const data = await res.json();
    handleAuthSuccess(data);
    return data;
  };

  const register = async (formData) => {
    const res = await fetch('/v1/auth/register', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...formData, device_id: deviceId })
    });
    if (!res.ok) {
      const err = await res.json();
      throw new Error(err.detail || 'Registration failed.');
    }
    const data = await res.json();
    handleAuthSuccess(data);
    return data;
  };

  const loginAsPersona = async (persona) => {
    try {
      const res = await fetch('/v1/auth/persona-login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: persona.id, device_id: deviceId })
      });
      if (res.ok) {
        const data = await res.json();
        handleAuthSuccess(data);
        setSimulatedRole(null);
        return data;
      }
    } catch (err) {
      console.warn('Persona quick-login error:', err);
    }
    // Fallback: set local persona
    setUser(persona);
    setSimulatedRole(null);
    localStorage.setItem('ctl_user', JSON.stringify(persona));
    setIsAuthModalOpen(false);
  };

  const loginWithSSO = async (provider, customOptions = {}) => {
    try {
      setSsoError(null);
      const currentRedirectUri = `${window.location.origin}/auth/callback`;
      const authRes = await fetch(
        `/v1/auth/sso/authorize/${encodeURIComponent(provider)}?redirect_uri=${encodeURIComponent(currentRedirectUri)}`,
        { credentials: 'include' }
      );
      if (!authRes.ok) {
        const err = await authRes.json().catch(() => ({}));
        throw new Error(err.detail || `Failed to initiate ${provider} SSO authorization`);
      }
      const authData = await authRes.json();

      if (!authData.is_sandbox && authData.authorization_url && !customOptions.sandboxEmail) {
        window.location.href = authData.authorization_url;
        return;
      }

      throw new Error('Verified SSO is unavailable for this provider.');
    } catch (err) {
      setSsoError(err.message || 'SSO authentication failed.');
      console.error('SSO login error:', err);
      throw err;
    }
  };

  const loginWithCorporateDomain = async (corporateEmail, fullName, organizationName) => {
    const res = await fetch('/v1/auth/sso/sandbox-login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        provider: 'sso',
        corporate_email: corporateEmail,
        full_name: fullName || undefined,
        organization_name: organizationName || undefined,
        device_id: deviceId,
      })
    });
    if (!res.ok) {
      const err = await res.json();
      throw new Error(err.detail || 'Corporate domain SSO failed.');
    }
    const data = await res.json();
    handleAuthSuccess(data);
    return data;
  };

  const enqueueOrgTransition = (taskFn) => {
    const run = orgTransitionChainRef.current.then(taskFn, taskFn);
    orgTransitionChainRef.current = run.catch(() => {});
    return run;
  };

  const switchOrganization = async (orgId) => {
    const snap = sessionLifecycle.getSnapshot();
    const op = orgTransitionsRef.current.begin(snap.accountEpoch, user?.email || null, 'switch_org');
    return enqueueOrgTransition(async () => {
      try {
        if (!orgTransitionsRef.current.isLatest(op, sessionLifecycle.getSnapshot().accountEpoch)) {
          return { appliedAsActive: false, superseded: true };
        }
        // Prefer any in-memory rotated token from a superseded same-membership switch within
        // the same account session so subsequent queued switches never send a revoked token.
        const requestToken =
          latestCommittedTokenRef.current ||
          localStorage.getItem('ctl_token') ||
          token ||
          null;
        const headers = { 'Content-Type': 'application/json' };
        if (requestToken) {
          headers['Authorization'] = `Bearer ${requestToken}`;
        }
        const res = await fetch(`/v1/organizations/${orgId}/switch`, {
          method: 'POST',
          headers,
          body: JSON.stringify({}),
          signal: op.signal,
        });
        if (!orgTransitionsRef.current.isAccountActive(op, sessionLifecycle.getSnapshot().accountEpoch)) {
          return { appliedAsActive: false, superseded: true };
        }
        if (!res.ok) {
          let errDetail = 'Failed to switch organization';
          try {
            const err = await res.json();
            if (err?.detail) errDetail = err.detail;
          } catch {
            // Keep default error message if body is not JSON.
          }
          if (!orgTransitionsRef.current.isLatest(op, sessionLifecycle.getSnapshot().accountEpoch)) {
            return { appliedAsActive: false, superseded: true };
          }
          if (res.status === 401) {
            if (typeof errDetail === 'string' && errDetail.includes('SESSION_SUPERSEDED')) {
              setSessionSupersededNotice(
                'Your account was signed into on another device. In compliance with enterprise security policy, this session has been closed.'
              );
              broadcastSyncEvent('SESSION_SUPERSEDED');
            }
            logout(false);
          }
          throw new Error(errDetail);
        }
        const data = await res.json();
        const liveAccountEpoch = sessionLifecycle.getSnapshot().accountEpoch;
        if (!orgTransitionsRef.current.isAccountActive(op, liveAccountEpoch)) {
          return { appliedAsActive: false, superseded: true };
        }
        // Record in-memory rotated token if this committed request rotated the current user row.
        const curUserId = latestCommittedUserIdRef.current || user?.id || null;
        if (data?.access_token && data?.user?.id && curUserId && data.user.id === curUserId) {
          latestCommittedTokenRef.current = data.access_token;
          latestCommittedUserIdRef.current = data.user.id;
        }
        if (!orgTransitionsRef.current.isLatest(op, liveAccountEpoch)) {
          return { appliedAsActive: false, superseded: true };
        }
        latestCommittedTokenRef.current = null;
        latestCommittedUserIdRef.current = null;
        handleAuthSuccess(
          {
            access_token: data.access_token,
            refresh_token: data.refresh_token,
            user: data.user,
          },
          {
            preserveAccountSession: true,
            activeOrgId: data.active_organization?.id || data.user?.organization_id || orgId,
          }
        );
        if (data.active_organization) {
          const orgObj = {
            id: data.active_organization.id,
            name: data.active_organization.name,
            slug: data.active_organization.slug,
            domain_whitelist: data.active_organization.domain_whitelist || [],
            member_count: data.active_organization.member_count || 0
          };
          setOrganization(orgObj);
          localStorage.setItem('ctl_org', JSON.stringify(orgObj));
          localStorage.setItem('context_layer_active_org_id', data.active_organization.id);
        }
        await refreshMyOrganizations({ tokenOverride: data.access_token, userIdOverride: data.user?.id || null });
        return { ...data, appliedAsActive: true, superseded: false };
      } catch (err) {
        if (err?.name === 'AbortError' || !orgTransitionsRef.current.isLatest(op, sessionLifecycle.getSnapshot().accountEpoch)) {
          return { appliedAsActive: false, superseded: true };
        }
        throw err;
      } finally {
        orgTransitionsRef.current.settle(op);
      }
    });
  };

  const completeOrganizationSetup = async (payload) => {
    const snap = sessionLifecycle.getSnapshot();
    const req = sessionLifecycle.capture(token || null, user?.id || null);
    const op = orgTransitionsRef.current.begin(snap.accountEpoch, user?.email || null, 'setup_wizard');
    return enqueueOrgTransition(async () => {
      try {
        const startAccountEpoch = sessionLifecycle.getSnapshot().accountEpoch;
        if (
          !orgTransitionsRef.current.isAccountActive(op, startAccountEpoch) ||
          (!latestCommittedTokenRef.current && !sessionLifecycle.isCurrent(req, localStorage.getItem('ctl_token')))
        ) {
          return { appliedAsActive: false, superseded: true };
        }
        const requestToken =
          latestCommittedTokenRef.current ||
          localStorage.getItem('ctl_token') ||
          token ||
          null;
        const headers = { 'Content-Type': 'application/json' };
        if (requestToken) {
          headers['Authorization'] = `Bearer ${requestToken}`;
        }
        const res = await fetch('/v1/organizations/setup-wizard', {
          method: 'POST',
          headers,
          body: JSON.stringify(payload),
          signal: op.signal,
        });
        const afterFetchAccountEpoch = sessionLifecycle.getSnapshot().accountEpoch;
        if (
          !orgTransitionsRef.current.isAccountActive(op, afterFetchAccountEpoch) ||
          (!latestCommittedTokenRef.current && !sessionLifecycle.isCurrent(req, localStorage.getItem('ctl_token')))
        ) {
          return { appliedAsActive: false, superseded: true };
        }
        if (!res.ok) {
          let errDetail = `Setup failed with HTTP ${res.status}`;
          try {
            const errData = await res.json();
            if (errData?.detail) errDetail = errData.detail;
          } catch {
            // Keep HTTP status message when response body is not JSON.
          }
          const errAccountEpoch = sessionLifecycle.getSnapshot().accountEpoch;
          if (
            !orgTransitionsRef.current.isLatest(op, errAccountEpoch) ||
            (!latestCommittedTokenRef.current && !sessionLifecycle.isCurrent(req, localStorage.getItem('ctl_token')))
          ) {
            return { appliedAsActive: false, superseded: true };
          }
          if (res.status === 401) {
            if (typeof errDetail === 'string' && errDetail.includes('SESSION_SUPERSEDED')) {
              setSessionSupersededNotice(
                'Your account was signed into on another device. In compliance with enterprise security policy, this session has been closed.'
              );
              broadcastSyncEvent('SESSION_SUPERSEDED');
            }
            logout(false);
          }
          throw new Error(errDetail);
        }
        const data = await res.json();
        const liveAccountEpoch = sessionLifecycle.getSnapshot().accountEpoch;
        if (
          !orgTransitionsRef.current.isAccountActive(op, liveAccountEpoch) ||
          (!latestCommittedTokenRef.current && !sessionLifecycle.isCurrent(req, localStorage.getItem('ctl_token')))
        ) {
          return { appliedAsActive: false, superseded: true };
        }
        if (data?.access_token) {
          const curUserId = latestCommittedUserIdRef.current || user?.id || null;
          if (curUserId) {
            latestCommittedTokenRef.current = data.access_token;
            latestCommittedUserIdRef.current = curUserId;
          }
        }
        if (!orgTransitionsRef.current.isLatest(op, liveAccountEpoch)) {
          return { ...data, appliedAsActive: false, superseded: true };
        }
        if (data?.access_token) {
          latestCommittedTokenRef.current = null;
          latestCommittedUserIdRef.current = null;
          const updatedUserObj = {
            ...(user || {}),
            ...(data.organization?.id ? { organization_id: data.organization.id } : {}),
            ...(data.organization?.name ? { organization_name: data.organization.name } : {}),
          };
          handleAuthSuccess(
            {
              access_token: data.access_token,
              refresh_token: data.refresh_token || undefined,
              user: updatedUserObj,
            },
            {
              preserveAccountSession: true,
              activeOrgId: data.organization?.id || user?.organization_id || null,
            }
          );
          if (data.organization) {
            const orgObj = {
              id: data.organization.id,
              name: data.organization.name,
              slug: data.organization.slug,
              domain_whitelist: data.organization.domain_whitelist || [],
              member_count: data.organization.member_count || 0,
              setup_completed: Boolean(data.organization.setup_completed),
            };
            setOrganization(orgObj);
            localStorage.setItem('ctl_org', JSON.stringify(orgObj));
            localStorage.setItem('context_layer_active_org_id', data.organization.id);
          }
          await refreshMyOrganizations({
            tokenOverride: data.access_token,
            userIdOverride: updatedUserObj?.id || null,
          });
        }
        return { ...data, appliedAsActive: true, superseded: false };
      } catch (err) {
        if (
          err?.name === 'AbortError' ||
          !orgTransitionsRef.current.isAccountActive(op, sessionLifecycle.getSnapshot().accountEpoch) ||
          (!latestCommittedTokenRef.current && !sessionLifecycle.isCurrent(req, localStorage.getItem('ctl_token')))
        ) {
          return { appliedAsActive: false, superseded: true };
        }
        throw err;
      } finally {
        orgTransitionsRef.current.settle(op);
      }
    });
  };

  const loginWithGoogleCredential = async (credential) => {
    try {
      setIsLoading(true);
      const res = await fetch('/v1/auth/sso/callback', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: 'google',
          credential,
          device_id: deviceId,
        })
      });
      if (!res.ok) {
        const err = await res.json();
        throw new Error(err.detail || 'Google sign-in token verification failed.');
      }
      const data = await res.json();
      handleAuthSuccess(data);
      return data;
    } catch (err) {
      console.error('Google sign-in error:', err);
      throw err;
    } finally {
      setIsLoading(false);
    }
  };

  const acceptInvitation = async (inviteId) => {
    const snap = sessionLifecycle.getSnapshot();
    const op = orgTransitionsRef.current.begin(snap.accountEpoch, user?.email || null, 'accept_invite');
    return enqueueOrgTransition(async () => {
      try {
        if (!orgTransitionsRef.current.isAccountActive(op, sessionLifecycle.getSnapshot().accountEpoch)) {
          return null;
        }
        const requestToken =
          latestCommittedTokenRef.current ||
          localStorage.getItem('ctl_token') ||
          token ||
          null;
        const headers = { 'Content-Type': 'application/json' };
        if (requestToken) {
          headers['Authorization'] = `Bearer ${requestToken}`;
        }
        const res = await fetch(`/v1/organizations/invites/${inviteId}/accept-direct`, {
          method: 'POST',
          headers,
          body: JSON.stringify({}),
          signal: op.signal,
        });
        if (!orgTransitionsRef.current.isAccountActive(op, sessionLifecycle.getSnapshot().accountEpoch)) {
          return null;
        }
        if (!res.ok) {
          let errDetail = 'Failed to accept invitation.';
          try {
            const err = await res.json();
            if (err?.detail) errDetail = err.detail;
          } catch {
            // Keep default error message if body is not JSON.
          }
          if (!orgTransitionsRef.current.isLatest(op, sessionLifecycle.getSnapshot().accountEpoch)) {
            return { appliedAsActive: false, superseded: true, accepted: false };
          }
          if (res.status === 401) {
            if (typeof errDetail === 'string' && errDetail.includes('SESSION_SUPERSEDED')) {
              setSessionSupersededNotice(
                'Your account was signed into on another device. In compliance with enterprise security policy, this session has been closed.'
              );
              broadcastSyncEvent('SESSION_SUPERSEDED');
            }
            logout(false);
          }
          throw new Error(errDetail);
        }
        const data = await res.json();
        const liveAccountEpoch = sessionLifecycle.getSnapshot().accountEpoch;
        if (!orgTransitionsRef.current.isAccountActive(op, liveAccountEpoch)) {
          return null;
        }
        // Server-side invitation mutation already committed: always remove it from pending
        // invitations for the same account session, even if a newer org switch superseded
        // switching the active organization.
        setMyInvitations((prev) => {
          const updated = prev.filter((inv) => inv.id !== inviteId);
          localStorage.setItem('ctl_my_invitations', JSON.stringify(updated));
          return updated;
        });
        const curUserId = latestCommittedUserIdRef.current || user?.id || null;
        if (data?.access_token && data?.user?.id && curUserId && data.user.id === curUserId) {
          latestCommittedTokenRef.current = data.access_token;
          latestCommittedUserIdRef.current = data.user.id;
        }
        const isLatestIntent = orgTransitionsRef.current.isLatest(op, liveAccountEpoch);
        if (!isLatestIntent) {
          const liveTok = localStorage.getItem('ctl_token');
          if (liveTok) {
            await refreshMyOrganizations({ tokenOverride: liveTok });
          }
          return { ...data, accepted: true, appliedAsActive: false, superseded: true };
        }
        latestCommittedTokenRef.current = null;
        latestCommittedUserIdRef.current = null;
        handleAuthSuccess(
          {
            access_token: data.access_token,
            refresh_token: data.refresh_token,
            user: data.user,
          },
          {
            preserveAccountSession: true,
            activeOrgId: data.active_organization?.id || data.user?.organization_id || null,
          }
        );
        if (data.active_organization) {
          const orgObj = {
            id: data.active_organization.id,
            name: data.active_organization.name,
            slug: data.active_organization.slug,
            domain_whitelist: data.active_organization.domain_whitelist || [],
            member_count: data.active_organization.member_count || 0
          };
          setOrganization(orgObj);
          localStorage.setItem('ctl_org', JSON.stringify(orgObj));
          localStorage.setItem('context_layer_active_org_id', data.active_organization.id);
        }
        await refreshMyOrganizations({ tokenOverride: data.access_token, userIdOverride: data.user?.id || null });
        return { ...data, accepted: true, appliedAsActive: true, superseded: false };
      } catch (err) {
        if (err?.name === 'AbortError' || !orgTransitionsRef.current.isAccountActive(op, sessionLifecycle.getSnapshot().accountEpoch)) {
          return null;
        }
        if (!orgTransitionsRef.current.isLatest(op, sessionLifecycle.getSnapshot().accountEpoch)) {
          return { appliedAsActive: false, superseded: true, accepted: false };
        }
        throw err;
      } finally {
        orgTransitionsRef.current.settle(op);
      }
    });
  };

  const refreshMyOrganizations = async (opts = {}) => {
    const activeTok = opts.tokenOverride || token;
    if (!activeTok) return;
    if (orgsAbortRef.current) {
      orgsAbortRef.current.abort();
    }
    const controller = new AbortController();
    orgsAbortRef.current = controller;
    const req = sessionLifecycle.capture(
      activeTok,
      opts.userIdOverride !== undefined ? opts.userIdOverride : (user?.id || null),
      controller.signal
    );
    const isStillCurrent = () => sessionLifecycle.isCurrent(req, localStorage.getItem('ctl_token'));
    try {
      const headers = { Authorization: `Bearer ${activeTok}` };
      const [orgsRes, invitesRes] = await Promise.all([
        fetch('/v1/organizations/my-organizations', { headers, signal: controller.signal }),
        fetch('/v1/organizations/my-invitations', { headers, signal: controller.signal })
      ]);
      if (!isStillCurrent()) return;
      if (orgsRes.ok) {
        const orgs = await orgsRes.json();
        if (!isStillCurrent()) return;
        if (Array.isArray(orgs)) {
          setMyOrganizations(orgs);
          localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
        }
      } else if (orgsRes.status === 401 || orgsRes.status === 403 || orgsRes.status === 404) {
        if (!isStillCurrent()) return;
        setMyOrganizations([]);
        localStorage.removeItem('ctl_my_orgs');
      }
      if (invitesRes.ok) {
        const invites = await invitesRes.json();
        if (!isStillCurrent()) return;
        if (Array.isArray(invites)) {
          setMyInvitations(invites);
          localStorage.setItem('ctl_my_invitations', JSON.stringify(invites));
        }
      } else if (invitesRes.status === 401 || invitesRes.status === 403 || invitesRes.status === 404) {
        if (!isStillCurrent()) return;
        setMyInvitations([]);
        localStorage.removeItem('ctl_my_invitations');
      }
    } catch (err) {
      if (err?.name === 'AbortError' || !isStillCurrent()) return;
      console.warn('Failed to refresh user organizations/invites:', err);
    } finally {
      if (orgsAbortRef.current === controller) {
        orgsAbortRef.current = null;
      }
    }
  };

  const isTabVisible = (tabKey) => {
    if (tabKey === 'home' || tabKey === 'profile' || tabKey === 'settings' || tabKey === 'register_company' || tabKey === 'docs') return true;
    const meta = ROLE_METADATA[effectiveRole] || ROLE_METADATA.admin;
    return meta.allowed_tabs ? meta.allowed_tabs.includes(tabKey) : true;
  };

  const getSodGuard = (actionKey) => {
    const rule = SOD_RULES[actionKey];
    if (!rule) return { allowed: true };
    const reason = rule[effectiveRole];
    if (reason) {
      return { allowed: false, reason };
    }
    return { allowed: true };
  };

  const hasPermission = (permissionKey) => {
    if (!permissions || permissions.length === 0) return false;
    return permissions.includes(permissionKey);
  };

  const logout = (broadcast = true) => {
    const activeToken = token || localStorage.getItem('ctl_token');
    // PB1-F01 / A1: Synchronously abort & invalidate session + workspace guards before state updates.
    abortSessionRequests();
    sessionLifecycle.invalidate(null, null);
    authTransitionGuard.invalidate({ userId: null, orgId: null, workspaceId: null, token: null });
    if (activeToken) {
      void fetch('/v1/auth/logout', {
        method: 'POST',
        headers: { Authorization: `Bearer ${activeToken}` },
      }).catch(() => {});
    }
    setToken(null);
    setUser(null);
    setOrganization(null);
    setSimulatedRole(null);
    setMyOrganizations([]);
    setMyInvitations([]);
    setIsNewUser(false);
    localStorage.removeItem('ctl_token');
    localStorage.removeItem('ctl_refresh_token');
    localStorage.removeItem('ctl_user');
    localStorage.removeItem('ctl_org');
    localStorage.removeItem('ctl_my_orgs');
    localStorage.removeItem('ctl_my_invitations');
    if (broadcast) {
      broadcastSyncEvent('AUTH_LOGOUT');
    }
  };

  const updateUser = (updatedFields) => {
    setUser(prev => {
      const merged = { ...(prev || {}), ...updatedFields };
      try {
        localStorage.setItem('ctl_user', JSON.stringify(merged));
      } catch (e) {
        console.warn('Failed to persist user profile:', e);
      }
      broadcastSyncEvent('USER_UPDATED', merged);
      return merged;
    });
  };

  return (
    <AuthContext.Provider
      value={{
        token,
        sessionEpoch: sessionLifecycle.getSnapshot().sessionEpoch,
        user,
        updateUser,
        organization,
        personas,
        ssoProviders,
        rbacMatrix,
        permissions,
        hasPermission,
        effectiveRole,
        simulatedRole,
        setSimulatedRole,
        isTabVisible,
        getSodGuard,
        roleMetadata: ROLE_METADATA[effectiveRole] || ROLE_METADATA.admin,
        isLoading,
        isAuthenticated: !!token && !!user,
        isAuthModalOpen,
        setIsAuthModalOpen,
        authModalTab,
        setAuthModalTab,
        myOrganizations,
        myInvitations,
        isNewUser,
        setIsNewUser,
        deviceId,
        sessionSupersededNotice,
        setSessionSupersededNotice,
        ssoError,
        setSsoError,
        broadcastSyncEvent,
        login,
        register,
        handleAuthSuccess,
        loginAsPersona,
        loginWithSSO,
        loginWithGoogleCredential,
        loginWithCorporateDomain,
        switchOrganization,
        completeOrganizationSetup,
        acceptInvitation,
        refreshMyOrganizations,
        logout,
        refreshPersonas,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export const ROLE_METADATA = {
  admin: {
    title: 'Administrator',
    role: 'admin',
    description: 'Executive authority: full tenant governance, policy overrides, user promotions, and audit sign-offs.',
    separation_of_duties: 'Executive override authority across all workflows.',
    badge_color: '#047857',
    badge_bg: 'rgba(4, 120, 87, 0.12)',
    allowed_tabs: ['home', 'profile', 'settings', 'register_company', 'live_ingestion', 'visual_lineage', 'context_curator', 'ingestion', 'integrations', 'audit', 'team', 'playground', 'conflicts'],
  },
  data_owner: {
    title: 'Data Steward',
    role: 'data_owner',
    description: 'Authority over data source ingestion, pipeline syncs, document ingestion, and claim definition curation.',
    separation_of_duties: 'Restricted from resolving policy conflicts to prevent unilateral compliance tampering (SoD enforced).',
    badge_color: '#1D4ED8',
    badge_bg: 'rgba(29, 78, 216, 0.12)',
    allowed_tabs: ['home', 'profile', 'live_ingestion', 'visual_lineage', 'ingestion', 'playground', 'audit'],
  },
  reviewer: {
    title: 'Risk Auditor / Reviewer',
    role: 'reviewer',
    description: 'Authority to review, approve, and resolve semantic policy contradictions and evidence exceptions.',
    separation_of_duties: 'Restricted from altering source ingestion connectors or uploading raw data (SoD enforced).',
    badge_color: '#4338CA',
    badge_bg: 'rgba(67, 56, 202, 0.12)',
    allowed_tabs: ['home', 'profile', 'visual_lineage', 'context_curator', 'conflicts', 'audit', 'playground'],
  },
  developer: {
    title: 'Operator / Developer / Agent',
    role: 'developer',
    description: 'Operational access to query verified context layer, run decision simulations, and configure MCP connectors.',
    separation_of_duties: 'Read-only policy access; no authority to resolve conflicts or alter source pipelines (SoD enforced).',
    badge_color: '#B45309',
    badge_bg: 'rgba(180, 83, 9, 0.12)',
    allowed_tabs: ['home', 'profile', 'visual_lineage', 'ingestion', 'integrations', 'playground'],
  },
  viewer: {
    title: 'Compliance Observer',
    role: 'viewer',
    description: 'Read-only access to trust score dashboards and lineage graphs. Zero mutation privileges.',
    separation_of_duties: 'Zero mutation privileges across all systems (Observer Mode).',
    badge_color: '#64748B',
    badge_bg: 'rgba(100, 116, 139, 0.12)',
    allowed_tabs: ['home', 'profile', 'visual_lineage', 'audit', 'playground'],
  },
};

export const SOD_RULES = {
  'conflicts:resolve': {
    data_owner: 'Restricted by Separation of Duties: Data Stewards cannot resolve conflicts on data they ingested. Requires Risk Auditor approval.',
    developer: 'Restricted: Operators/Developers cannot resolve governance contradictions.',
    viewer: 'Observer Mode: Read-only viewers cannot resolve governance conflicts.',
  },
  'sources:manage': {
    reviewer: 'Restricted by Separation of Duties: Risk Auditors cannot alter raw data sources or trigger pipeline syncs.',
    developer: 'Restricted: Developers cannot register or configure source ingestion connectors.',
    viewer: 'Observer Mode: Viewers cannot upload documents or alter data sources.',
  },
  'decisions:simulate': {
    viewer: 'Observer Mode: Decision simulations are restricted for read-only observers.',
  },
  'org:members': {
    data_owner: 'Restricted: Member invitations and role assignments require Admin authority.',
    reviewer: 'Restricted: Member invitations and role assignments require Admin authority.',
    developer: 'Restricted: Member invitations and role assignments require Admin authority.',
    viewer: 'Restricted: Member invitations and role assignments require Admin authority.',
  },
};

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return ctx;
}
