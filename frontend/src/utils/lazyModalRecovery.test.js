import test from 'node:test';
import assert from 'node:assert/strict';
import {
  createRetryableImportController,
  createScopedModalLifecycle,
} from './lazyModalRecovery.js';

test('lazy modal controller enters loading, handles rejection, and genuinely retries loader', async () => {
  let calls = 0;
  const controller = createRetryableImportController(async () => {
    calls += 1;
    if (calls === 1) throw new Error('chunk fetch failed');
    return { default: function MockModal() { return null; } };
  }, { maxRetries: 2 });

  const first = await controller.load({ scopeKey: 's1' });
  assert.equal(calls, 1);
  assert.equal(first.status, 'error');
  assert.equal(first.canRetry, true);

  // Retry MUST invoke loader again (never reuse a permanently rejected promise)
  const second = await controller.retry('s1');
  assert.equal(calls, 2);
  assert.equal(second.status, 'loaded');
  assert.equal(typeof second.resolved.default, 'function');
});

test('lazy modal controller enforces maxRetries cap to prevent infinite retry loops', async () => {
  let calls = 0;
  const controller = createRetryableImportController(async () => {
    calls += 1;
    throw new Error(`fail ${calls}`);
  }, { maxRetries: 2 });

  await controller.load({ scopeKey: 's1' }); // attempt 1
  const r1 = await controller.retry('s1'); // attempt 2
  assert.equal(r1.canRetry, true);
  const r2 = await controller.retry('s1'); // attempt 3 (maxRetries=2 reached)
  assert.equal(r2.canRetry, false);
  const blocked = await controller.retry('s1'); // must NOT invoke loader again
  assert.equal(calls, 3);
  assert.equal(blocked.canRetry, false);
});

test('lazy modal controller drops stale completion after cancel or auth/workspace scope change', async () => {
  let resolveFirst;
  const firstPromise = new Promise((r) => { resolveFirst = r; });
  let calls = 0;
  const controller = createRetryableImportController(() => {
    calls += 1;
    if (calls === 1) return firstPromise;
    return Promise.resolve({ default: 'FreshModal' });
  });

  const pendingFirst = controller.load({ scopeKey: 'userA:org1:ws1' });
  // Simulate logout or workspace switch before first chunk resolves
  controller.cancel('userB:org2:ws2');
  const freshPromise = controller.load({ scopeKey: 'userB:org2:ws2' });
  resolveFirst({ default: 'StaleModal' });

  const firstRes = await pendingFirst;
  const freshRes = await freshPromise;
  assert.equal(firstRes.stale, true);
  assert.equal(freshRes.status, 'loaded');
  assert.equal(freshRes.resolved.default, 'FreshModal');
});

test('scoped modal lifecycle: scope A -> B while loading blocks stale render AND prevents new load under B', async () => {
  let calls = 0;
  let resolveA;
  const promiseA = new Promise((r) => { resolveA = r; });
  const lifecycle = createScopedModalLifecycle(() => {
    calls += 1;
    return promiseA;
  });

  // Open under scope A
  const openA = lifecycle.sync({ isOpen: true, scopeKey: '1:userA:org1' });
  assert.equal(openA.active, true);
  assert.equal(openA.shouldLoad, true);
  const loadA = lifecycle.startLoad({ scopeKey: '1:userA:org1' });
  assert.equal(calls, 1);

  // Scope changes to B while isOpen stays true
  const shiftB = lifecycle.sync({ isOpen: true, scopeKey: '2:userA:org2' });
  assert.equal(shiftB.active, false);
  assert.equal(shiftB.shouldLoad, false);
  assert.equal(shiftB.invalidated, true);
  assert.equal(shiftB.justInvalidated, true);

  // Even if caller attempts startLoad under scope B, loader MUST NOT run
  const blockedB = await lifecycle.startLoad({ scopeKey: '2:userA:org2' });
  assert.equal(blockedB.blockedByScope, true);
  assert.equal(calls, 1);

  // Resolving old import A is dropped cleanly
  resolveA({ default: 'ModalA' });
  const resA = await loadA;
  assert.equal(resA.stale, true);
  assert.equal(lifecycle.getState().active, false);
  assert.equal(lifecycle.snapshot().resolved, null);
  assert.equal(calls, 1);
});

test('scoped modal lifecycle: scope change while already rendered closes and stays closed', async () => {
  let calls = 0;
  const lifecycle = createScopedModalLifecycle(async () => {
    calls += 1;
    return { default: `Modal_${calls}` };
  });

  lifecycle.sync({ isOpen: true, scopeKey: '1:userA:org1:ws1' });
  const loaded = await lifecycle.startLoad({ scopeKey: '1:userA:org1:ws1' });
  assert.equal(loaded.status, 'loaded');
  assert.equal(calls, 1);

  // Switch workspace / org while modal is rendered
  const shift = lifecycle.sync({ isOpen: true, scopeKey: '1:userA:org1:ws2' });
  assert.equal(shift.active, false);
  assert.equal(shift.shouldLoad, false);
  assert.equal(shift.invalidated, true);
  assert.equal(lifecycle.snapshot().resolved, null);
  assert.equal(lifecycle.snapshot().status, 'idle');

  // Subsequent re-render with stale isOpen=true stays closed with zero new loader calls
  const repeat = lifecycle.sync({ isOpen: true, scopeKey: '1:userA:org1:ws2' });
  assert.equal(repeat.active, false);
  assert.equal(repeat.shouldLoad, false);
  assert.equal(calls, 1);
});

test('scoped modal lifecycle: logout during pending load prevents reopen on logout or subsequent login', async () => {
  let calls = 0;
  let resolvePending;
  const pending = new Promise((r) => { resolvePending = r; });
  const lifecycle = createScopedModalLifecycle(() => {
    calls += 1;
    return calls === 1 ? pending : Promise.resolve({ default: 'NewSessionModal' });
  });

  lifecycle.sync({ isOpen: true, scopeKey: '1:userA:org1' });
  const loadA = lifecycle.startLoad({ scopeKey: '1:userA:org1' });
  assert.equal(calls, 1);

  // Logout transitions scope -> null user/org (epoch bumped)
  const afterLogout = lifecycle.sync({ isOpen: true, scopeKey: '2::' });
  assert.equal(afterLogout.active, false);
  assert.equal(afterLogout.invalidated, true);
  assert.equal(calls, 1);

  // Subsequent login (epoch 3, even same userA:org1!) must NOT reopen or reload
  const afterRelogin = lifecycle.sync({ isOpen: true, scopeKey: '3:userA:org1' });
  assert.equal(afterRelogin.active, false);
  assert.equal(afterRelogin.shouldLoad, false);
  assert.equal(afterRelogin.invalidated, true);
  assert.equal((await lifecycle.startLoad({ scopeKey: '3:userA:org1' })).blockedByScope, true);
  assert.equal(calls, 1);

  resolvePending({ default: 'OldSessionModal' });
  const oldRes = await loadA;
  assert.equal(oldRes.stale, true);
  assert.equal(calls, 1);
});

test('scoped modal lifecycle: explicit close then fresh open under new scope loads normally', async () => {
  let calls = 0;
  const lifecycle = createScopedModalLifecycle(async () => {
    calls += 1;
    return { default: `Modal_${calls}` };
  });

  lifecycle.sync({ isOpen: true, scopeKey: '1:userA:org1' });
  await lifecycle.startLoad({ scopeKey: '1:userA:org1' });
  assert.equal(calls, 1);

  // Scope changes while open -> invalidated
  const shift = lifecycle.sync({ isOpen: true, scopeKey: '2:userB:org2' });
  assert.equal(shift.invalidated, true);
  assert.equal(calls, 1);

  // Parent closes (isOpen=false)
  const closed = lifecycle.sync({ isOpen: false, scopeKey: '2:userB:org2' });
  assert.equal(closed.active, false);
  assert.equal(closed.invalidated, false);

  // Explicit fresh user open under authorized scope B
  const reopen = lifecycle.sync({ isOpen: true, scopeKey: '2:userB:org2' });
  assert.equal(reopen.active, true);
  assert.equal(reopen.shouldLoad, true);
  const res = await lifecycle.startLoad({ scopeKey: '2:userB:org2' });
  assert.equal(res.status, 'loaded');
  assert.equal(res.resolved.default, 'Modal_2');
  assert.equal(calls, 2);
});

test('scoped modal lifecycle: retry and cancellation work normally within unchanged scope', async () => {
  let calls = 0;
  const lifecycle = createScopedModalLifecycle(async () => {
    calls += 1;
    if (calls === 1) throw new Error('temporary failure');
    return { default: 'RecoveredModal' };
  }, { maxRetries: 2 });

  lifecycle.sync({ isOpen: true, scopeKey: '1:userA:org1' });
  const errRes = await lifecycle.startLoad({ scopeKey: '1:userA:org1' });
  assert.equal(errRes.status, 'error');
  assert.equal(errRes.canRetry, true);
  assert.equal(calls, 1);

  const retryRes = await lifecycle.retry({ scopeKey: '1:userA:org1' });
  assert.equal(retryRes.status, 'loaded');
  assert.equal(retryRes.resolved.default, 'RecoveredModal');
  assert.equal(calls, 2);

  // Cancel within same scope resets cleanly
  lifecycle.cancelPending('1:userA:org1');
  assert.equal(lifecycle.snapshot().status, 'idle');
  assert.equal(lifecycle.snapshot().resolved, null);
});

test('scoped modal lifecycle: rapid A -> B -> A transition does NOT revive invalidated open request', async () => {
  let calls = 0;
  let resolveA;
  const pA = new Promise((r) => { resolveA = r; });
  const lifecycle = createScopedModalLifecycle(() => {
    calls += 1;
    return pA;
  });

  lifecycle.sync({ isOpen: true, scopeKey: 'scopeA' });
  const loadA = lifecycle.startLoad({ scopeKey: 'scopeA' });
  assert.equal(calls, 1);

  // Rapid A -> B -> A while parent still reports isOpen=true
  const atB = lifecycle.sync({ isOpen: true, scopeKey: 'scopeB' });
  assert.equal(atB.active, false);
  assert.equal(atB.invalidated, true);

  const backAtA = lifecycle.sync({ isOpen: true, scopeKey: 'scopeA' });
  assert.equal(backAtA.active, false);
  assert.equal(backAtA.shouldLoad, false);
  assert.equal(backAtA.invalidated, true);

  const blockedRetry = await lifecycle.retry({ scopeKey: 'scopeA' });
  const blockedLoad = await lifecycle.startLoad({ scopeKey: 'scopeA' });
  assert.equal(blockedRetry.blockedByScope, true);
  assert.equal(blockedLoad.blockedByScope, true);
  assert.equal(calls, 1);

  resolveA({ default: 'StaleA' });
  assert.equal((await loadA).stale, true);
  assert.equal(lifecycle.getState().active, false);
  assert.equal(calls, 1);
});
