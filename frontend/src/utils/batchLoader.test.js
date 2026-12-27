import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildAuthorizationScope,
  captureAuthContext,
  createAuthTransitionGuard,
  createInFlightDeduper,
  createOrgTransitionCoordinator,
  createRequestOwner,
  createScopedValue,
  createSessionLifecycleTracker,
  EMPTY_SCOPED_VALUE,
  isAuthDeniedStatus,
  isProtectedResponseFresh,
  isResponseFresh,
  isSameAuthScope,
  matchesAuthorizationScope,
  normalizeWorkspaceId,
  readScopedValue,
  runParallelNamed,
} from './batchLoader.js';

test('PB1-F01: synchronous authTransitionGuard invalidates BEFORE passive effects flush', () => {
  const guard = createAuthTransitionGuard();
  const initial = guard.resetForTest({ epoch: 1, userId: 'u1', orgId: 'o1', workspaceId: 'w1', token: 't1' });
  const captured = { ...initial };
  let notified = 0;
  const unsub = guard.subscribe(() => { notified += 1; });

  // Positive control: current context is fresh.
  assert.equal(isResponseFresh(captured, guard.getSnapshot()), true);

  // Transition happens synchronously (no React passive effect has flushed!).
  guard.invalidate({ workspaceId: 'w2' });
  assert.equal(notified, 1);
  assert.equal(isResponseFresh(captured, guard.getSnapshot()), false);

  // Org switch invalidates previous org/workspace immediately.
  const ws2Captured = { ...guard.getSnapshot() };
  guard.invalidate({ orgId: 'o2', workspaceId: null });
  assert.equal(notified, 2);
  assert.equal(isResponseFresh(ws2Captured, guard.getSnapshot()), false);

  // Logout invalidates everything synchronously.
  const org2Captured = { ...guard.getSnapshot() };
  guard.invalidate({ userId: null, orgId: null, workspaceId: null, token: null });
  assert.equal(notified, 3);
  assert.equal(isResponseFresh(org2Captured, guard.getSnapshot()), false);

  // Token replacement for same user & scope invalidates prior token immediately.
  const tok1 = guard.invalidate({ userId: 'u1', orgId: 'o1', workspaceId: 'w1', token: 't1' });
  const tok1Captured = { ...tok1 };
  const tok2 = guard.invalidate({ token: 't2' });
  assert.equal(isResponseFresh(tok1Captured, guard.getSnapshot()), false);
  assert.equal(isResponseFresh({ ...tok2 }, guard.getSnapshot()), true);
  unsub();
});

test('PB1-01: in-flight deduper shares concurrent identical scope and never caches after settle', async () => {
  const deduper = createInFlightDeduper();
  let calls = 0;
  let resolveFirst;
  const scope = { epoch: 1, userId: 'u1', orgId: 'o1', workspaceId: 'w1', token: 'tok-1' };

  const task = () => {
    calls += 1;
    return new Promise((resolve) => {
      resolveFirst = resolve;
    });
  };

  const p1 = deduper.run(scope, task);
  const p2 = deduper.run({ ...scope }, task);
  assert.equal(calls, 1);
  assert.equal(deduper.hasInFlight(), true);

  resolveFirst({ ok: true, seq: 1 });
  const [r1, r2] = await Promise.all([p1, p2]);
  assert.deepEqual(r1, r2);
  assert.equal(deduper.hasInFlight(), false);

  // Subsequent request after settle MUST revalidate with the backend (zero cross-request cache).
  const r3 = await deduper.run(scope, async () => {
    calls += 1;
    return { ok: true, seq: 2 };
  });
  assert.equal(calls, 2);
  assert.equal(r3.seq, 2);
});

test('PB1-01: same-user token replacement, org/ws switch, and clear bypass prior in-flight entry', async () => {
  const deduper = createInFlightDeduper();
  const scopeA = { epoch: 1, userId: 'u1', orgId: 'o1', workspaceId: 'w1', token: 'tok-1' };
  const scopeRotated = { ...scopeA, token: 'tok-2' };
  const scopeWs = { ...scopeA, workspaceId: 'w2' };
  const scopeOrg = { ...scopeA, orgId: 'o2' };
  assert.equal(isSameAuthScope(scopeA, scopeRotated), false);
  assert.equal(isSameAuthScope(scopeA, scopeWs), false);
  assert.equal(isSameAuthScope(scopeA, scopeOrg), false);

  let calls = 0;
  let releaseOld;
  const pOld = deduper.run(scopeA, () => {
    calls += 1;
    return new Promise((resolve) => {
      releaseOld = resolve;
    });
  });
  // Token replacement for same user & scope MUST issue a fresh request.
  const pNew = deduper.run(scopeRotated, async () => {
    calls += 1;
    return { token: 'new' };
  });
  assert.equal(calls, 2);
  const resNew = await pNew;
  assert.deepEqual(resNew, { token: 'new' });

  // Settling old request must NOT clear newer request tracking or throw.
  releaseOld({ token: 'old' });
  await pOld;
  deduper.clear();
  assert.equal(deduper.hasInFlight(), false);
});

test('PB1-01: rejected in-flight request clears deduper and allows revalidation', async () => {
  const deduper = createInFlightDeduper();
  const scope = { epoch: 1, userId: 'u1', orgId: 'o1', workspaceId: 'w1', token: 'tok-1' };
  let calls = 0;
  await assert.rejects(
    deduper.run(scope, async () => {
      calls += 1;
      throw new Error('403 denied');
    }),
    /403 denied/
  );
  assert.equal(deduper.hasInFlight(), false);
  const ok = await deduper.run(scope, async () => {
    calls += 1;
    return 'recovered';
  });
  assert.equal(calls, 2);
  assert.equal(ok, 'recovered');
});

test('PB1-01: isAuthDeniedStatus and isResponseFresh guard 401/403 and stale workspace/logout/token', () => {
  assert.equal(isAuthDeniedStatus(401), true);
  assert.equal(isAuthDeniedStatus(403), true);
  assert.equal(isAuthDeniedStatus(200), false);
  assert.equal(isAuthDeniedStatus(404), false);
  assert.equal(isAuthDeniedStatus(500), false);

  const ac = new AbortController();
  const base = { epoch: 3, userId: 'u1', orgId: 'o1', workspaceId: 'w1', token: 't1', signal: ac.signal };
  assert.equal(isResponseFresh(base, { epoch: 3, userId: 'u1', orgId: 'o1', workspaceId: 'w1', token: 't1' }), true);
  assert.equal(isResponseFresh(base, { epoch: 3, userId: 'u2', orgId: 'o1', workspaceId: 'w1', token: 't1' }), false);
  assert.equal(isResponseFresh(base, { epoch: 3, userId: 'u1', orgId: 'o1', workspaceId: 'w2', token: 't1' }), false);
  assert.equal(isResponseFresh(base, { epoch: 3, userId: 'u1', orgId: 'o1', workspaceId: 'w1', token: 't2' }), false);
  assert.equal(isResponseFresh(base, { epoch: 4, userId: 'u1', orgId: 'o1', workspaceId: 'w1', token: 't1' }), false);
  ac.abort();
  assert.equal(isResponseFresh(base, { epoch: 3, userId: 'u1', orgId: 'o1', workspaceId: 'w1', token: 't1' }), false);
});

test('runParallelNamed isolates partial failures while preserving healthy results', async () => {
  const settled = await runParallelNamed({
    ok: async () => 42,
    fail: async () => { throw new Error('boom'); },
  });
  assert.equal(settled.ok.status, 'fulfilled');
  assert.equal(settled.ok.value, 42);
  assert.equal(settled.fail.status, 'rejected');
});

test('PB1-F01: rapid A -> B -> A transition rejects stale A responses via generation epoch', () => {
  const guard = createAuthTransitionGuard();
  guard.resetForTest({ epoch: 10, userId: 'u1', orgId: 'o1', workspaceId: 'ws-a', token: 't1' });
  const reqA1 = captureAuthContext(guard);

  // Transition A -> B -> A synchronously.
  guard.invalidate({ workspaceId: 'ws-b' });
  const reqB = captureAuthContext(guard);
  guard.invalidate({ workspaceId: 'ws-a' });
  const reqA2 = captureAuthContext(guard);

  // Stale A1 and intermediate B MUST be rejected even though A1 shares identical user/org/ws/token with A2.
  assert.equal(isProtectedResponseFresh(reqA1, guard, 'ws-a'), false);
  assert.equal(isProtectedResponseFresh(reqB, guard, 'ws-a'), false);
  // Positive control: current A2 MUST be accepted.
  assert.equal(isProtectedResponseFresh(reqA2, guard, 'ws-a'), true);
});

test('PB1-F01: post-JSON liveWorkspaceId mismatch fails closed even before guard updates', () => {
  const guard = createAuthTransitionGuard();
  guard.resetForTest({ epoch: 1, userId: 'u1', orgId: 'o1', workspaceId: 'ws-a', token: 't1' });
  const captured = captureAuthContext(guard);

  // Simulate live window.trulinWorkspaceId having already moved to ws-b while guard snapshot lagged.
  assert.equal(isResponseFresh(captured, guard.getSnapshot()), true);
  assert.equal(isProtectedResponseFresh(captured, guard, 'ws-b'), false);
  assert.equal(isProtectedResponseFresh(captured, guard, 'ws-a'), true);

  // 'all' normalizes identically to null.
  assert.equal(normalizeWorkspaceId('all'), null);
  assert.equal(normalizeWorkspaceId(null), null);
  guard.invalidate({ workspaceId: null });
  const capturedNull = captureAuthContext(guard);
  assert.equal(isProtectedResponseFresh(capturedNull, guard, 'all'), true);
  assert.equal(isProtectedResponseFresh(capturedNull, guard, 'ws-a'), false);
});

test('PB1-F01: stale 200/401/403/404 cannot mutate state after transition while failed create keeps valid context', async () => {
  const guard = createAuthTransitionGuard();
  guard.resetForTest({ epoch: 5, userId: 'u1', orgId: 'o1', workspaceId: 'ws-a', token: 't1' });
  const staleSnap = captureAuthContext(guard);
  const state = { docs: ['A_DOC'], cleared: false };

  // Transition to ws-b before response.json() resolves.
  guard.invalidate({ workspaceId: 'ws-b' });
  const currentSnap = captureAuthContext(guard);
  state.docs = ['B_DOC'];

  // Simulate stale 200 finishing JSON parse and stale 401/403/404 arriving.
  const applyIfFresh = (snap, status, payload) => {
    if (!isProtectedResponseFresh(snap, guard, 'ws-b')) return false;
    if (status === 401 || status === 403 || status === 404) {
      state.cleared = true;
      state.docs = [];
      return true;
    }
    state.docs = payload;
    return true;
  };
  assert.equal(applyIfFresh(staleSnap, 200, ['STALE_A']), false);
  assert.equal(applyIfFresh(staleSnap, 401, null), false);
  assert.equal(applyIfFresh(staleSnap, 403, null), false);
  assert.equal(applyIfFresh(staleSnap, 404, null), false);
  assert.deepEqual(state, { docs: ['B_DOC'], cleared: false });

  // Positive control: current context still applies valid response.
  assert.equal(applyIfFresh(currentSnap, 200, ['B_DOC_FRESH']), true);
  assert.deepEqual(state, { docs: ['B_DOC_FRESH'], cleared: false });
});

test('A1: sessionLifecycle isolates token replacement, relogin, and logout while surviving workspace switches', () => {
  const tracker = createSessionLifecycleTracker();
  tracker.resetForTest({ sessionEpoch: 1, token: 'tok-1', userId: 'u1' });
  const meReq1 = tracker.capture('tok-1', 'u1');
  const orgsReq1 = tracker.capture('tok-1', 'u1');

  // Unrelated workspace switch does NOT call tracker.invalidate -> session-scoped requests stay current.
  assert.equal(tracker.isCurrent(meReq1, 'tok-1'), true);
  assert.equal(tracker.isCurrent(orgsReq1, 'tok-1'), true);

  // Same-user relogin with new token invalidates prior /auth/me and my-organizations requests.
  tracker.invalidate('tok-2', 'u1');
  assert.equal(tracker.isCurrent(meReq1, 'tok-2'), false);
  assert.equal(tracker.isCurrent(orgsReq1, 'tok-2'), false);
  assert.equal(tracker.isCurrent(meReq1, 'tok-1'), false);

  // Positive control: current token-2 request is accepted.
  const meReq2 = tracker.capture('tok-2', 'u1');
  assert.equal(tracker.isCurrent(meReq2, 'tok-2'), true);

  // Logout invalidates token-2 so late 200/401/403/404 cannot write or resurrect session.
  tracker.invalidate(null, null);
  assert.equal(tracker.isCurrent(meReq2, null), false);
  assert.equal(tracker.isCurrent(meReq2, 'tok-2'), false);

  // Aborted request is rejected even if token matches.
  tracker.invalidate('tok-3', 'u1');
  const ac = new AbortController();
  const meReq3 = tracker.capture('tok-3', 'u1', ac.signal);
  ac.abort();
  assert.equal(tracker.isCurrent(meReq3, 'tok-3'), false);
});

test('A3: createRequestOwner prevents superseded loads from stranding or releasing newer ownership', () => {
  const owner = createRequestOwner();
  assert.equal(owner.hasActive(), false);

  // Initial load begins (id1).
  const id1 = owner.begin();
  assert.equal(owner.hasActive(), true);
  assert.equal(owner.isActive(id1), true);

  // Cross-tab WORKSPACE_CHANGED supersedes id1 with id2.
  const id2 = owner.begin();
  assert.equal(owner.isActive(id1), false);
  assert.equal(owner.isActive(id2), true);

  // Superseded id1 finishes later — MUST NOT clear id2's active ownership.
  assert.equal(owner.release(id1), false);
  assert.equal(owner.hasActive(), true);
  assert.equal(owner.isActive(id2), true);

  // Overlapping id3 starts; id2 settles late — MUST NOT clear id3.
  const id3 = owner.begin();
  assert.equal(owner.release(id2), false);
  assert.equal(owner.isActive(id3), true);

  // Current owner id3 releases cleanly -> ready for future loads/recovery.
  assert.equal(owner.release(id3), true);
  assert.equal(owner.hasActive(), false);

  // Recovery load works deterministically after clear/failure.
  const id4 = owner.begin();
  assert.equal(owner.isActive(id4), true);
  owner.clear();
  assert.equal(owner.hasActive(), false);
});

test('C1: token-free authorization scope blocks same-org token and user leaks on first render', () => {
  const scopeA1 = buildAuthorizationScope({ sessionEpoch: 1, userId: 'u1', orgId: 'org-a' });
  assert.equal('token' in scopeA1, false);
  const summaryA = createScopedValue({ total_decisions: 77777 }, scopeA1);
  const personasA = createScopedValue([{ id: 'p1', name: 'SESSION_A_PERSONA' }], scopeA1);
  const activePersonaA = createScopedValue({ id: 'p1', name: 'SESSION_A_PERSONA' }, scopeA1);

  // Positive control: matching full scope renders authorized values.
  assert.equal(readScopedValue(summaryA, scopeA1, { total_decisions: 0 }).total_decisions, 77777);
  assert.equal(readScopedValue(personasA, scopeA1, []).length, 1);
  assert.equal(readScopedValue(activePersonaA, scopeA1, null).name, 'SESSION_A_PERSONA');

  // Same-org token replacement (sessionEpoch 1 -> 2, same userId, same orgId).
  const scopeSameOrgNewTok = buildAuthorizationScope({ sessionEpoch: 2, userId: 'u1', orgId: 'org-a' });
  assert.equal(readScopedValue(summaryA, scopeSameOrgNewTok, { total_decisions: 0 }).total_decisions, 0);
  assert.deepEqual(readScopedValue(personasA, scopeSameOrgNewTok, []), []);
  assert.equal(readScopedValue(activePersonaA, scopeSameOrgNewTok, null), null);

  // Same-org user replacement (userId u1 -> u2, same orgId, even if epoch were unchanged).
  const scopeSameOrgNewUser = buildAuthorizationScope({ sessionEpoch: 1, userId: 'u2', orgId: 'org-a' });
  assert.equal(readScopedValue(summaryA, scopeSameOrgNewUser, { total_decisions: 0 }).total_decisions, 0);
  assert.deepEqual(readScopedValue(personasA, scopeSameOrgNewUser, []), []);
  assert.equal(readScopedValue(activePersonaA, scopeSameOrgNewUser, null), null);

  // Workspace-scoped vs org-scoped matching.
  const wsScope1 = buildAuthorizationScope({ sessionEpoch: 1, userId: 'u1', orgId: 'org-a', workspaceId: 'ws-1' });
  const wsScope2 = buildAuthorizationScope({ sessionEpoch: 1, userId: 'u1', orgId: 'org-a', workspaceId: 'ws-2' });
  assert.equal(matchesAuthorizationScope(wsScope1, wsScope2, { includeWorkspace: false }), true);
  assert.equal(matchesAuthorizationScope(wsScope1, wsScope2, { includeWorkspace: true }), false);
  assert.equal(readScopedValue(EMPTY_SCOPED_VALUE, scopeA1, 'fallback'), 'fallback');

  // Negative control: intentionally broken org-only comparator DOES leak 77777.
  const brokenOrgOnlyRead = (scoped, live, fallback) =>
    scoped?.scope?.orgId === live?.orgId ? scoped.data : fallback;
  assert.equal(brokenOrgOnlyRead(summaryA, scopeSameOrgNewTok, { total_decisions: 0 }).total_decisions, 77777);
  assert.equal(brokenOrgOnlyRead(summaryA, scopeSameOrgNewUser, { total_decisions: 0 }).total_decisions, 77777);
});

test('C2: org transition coordinator enforces latest-intent ordering across both completion orders and preserves invite mutations', () => {
  const tracker = createSessionLifecycleTracker();
  tracker.resetForTest({ sessionEpoch: 1, accountEpoch: 1, token: 'tokA', userId: 'uA' });
  const coord = createOrgTransitionCoordinator();

  // Order 1: start B then C; earlier B finishes FIRST -> B MUST lose, C MUST win!
  const opB1 = coord.begin(tracker.getSnapshot().accountEpoch, 'a@ex.com', 'switch_org');
  const opC1 = coord.begin(tracker.getSnapshot().accountEpoch, 'a@ex.com', 'switch_org');
  assert.equal(coord.isLatest(opB1, tracker.getSnapshot().accountEpoch), false);
  assert.equal(coord.isLatest(opC1, tracker.getSnapshot().accountEpoch), true);
  // Obsolete B settling MUST NOT release C's ownership.
  assert.equal(coord.settle(opB1), false);
  assert.equal(coord.isLatest(opC1, tracker.getSnapshot().accountEpoch), true);
  // C commits with preserveAccountSession -> sessionEpoch bumps (C1), accountEpoch stays 1 (C2).
  tracker.invalidate('tokC', 'uC', { preserveAccountSession: true });
  assert.equal(tracker.getSnapshot().sessionEpoch, 2);
  assert.equal(tracker.getSnapshot().accountEpoch, 1);
  assert.equal(coord.settle(opC1), true);
  assert.equal(coord.hasActive(), false);

  // Order 2: start B then C; later C finishes FIRST and settles -> late B is STILL rejected!
  const opB2 = coord.begin(tracker.getSnapshot().accountEpoch, 'a@ex.com', 'switch_org');
  const opC2 = coord.begin(tracker.getSnapshot().accountEpoch, 'a@ex.com', 'switch_org');
  assert.equal(coord.isLatest(opC2, tracker.getSnapshot().accountEpoch), true);
  coord.settle(opC2);
  assert.equal(coord.isLatest(opB2, tracker.getSnapshot().accountEpoch), false);
  assert.equal(coord.settle(opB2), false);

  // Invitation acceptance superseded by a newer org switch preserves server mutation awareness.
  const opInv = coord.begin(tracker.getSnapshot().accountEpoch, 'a@ex.com', 'accept_invite');
  const opNewSwitch = coord.begin(tracker.getSnapshot().accountEpoch, 'a@ex.com', 'switch_org');
  assert.equal(coord.isLatest(opInv, tracker.getSnapshot().accountEpoch), false);
  assert.equal(coord.isAccountActive(opInv, tracker.getSnapshot().accountEpoch), true);
  assert.equal(coord.isLatest(opNewSwitch, tracker.getSnapshot().accountEpoch), true);

  // Real auth-session boundary (logout / relogin / cross-tab login) aborts ALL and bumps accountEpoch.
  coord.abortAll();
  tracker.invalidate(null, null);
  assert.equal(tracker.getSnapshot().accountEpoch, 2);
  assert.equal(coord.isAccountActive(opInv, tracker.getSnapshot().accountEpoch), false);
  assert.equal(coord.isLatest(opNewSwitch, tracker.getSnapshot().accountEpoch), false);

  // Negative control: pre-fix session-only check lets earlier B win and rejects newer C!
  const broken = createSessionLifecycleTracker();
  broken.resetForTest({ sessionEpoch: 1, accountEpoch: 1, token: 'tokA', userId: 'uA' });
  const staleB = broken.capture('tokA', 'uA');
  const newerC = broken.capture('tokA', 'uA');
  assert.equal(broken.isCurrent(staleB, 'tokA'), true);
  broken.invalidate('tokB', 'uB');
  assert.equal(broken.isCurrent(newerC, 'tokB'), false);
});
