import test from 'node:test';
import assert from 'node:assert/strict';
import {
  REVIEW_PAGE_SIZE,
  buildReviewQueueUrl,
  sliceReviewPage,
  buildReviewScopeKey,
  createRequestGuard,
} from './reviewPagination.js';

test('buildReviewQueueUrl requests pageSize+1 for exact hasMore detection', () => {
  const url = buildReviewQueueUrl({ orgId: 'org-1', offset: 100, pageSize: 50 });
  assert.equal(url, '/v1/review/queue?organization_id=org-1&limit=51&offset=100');
  const filtered = buildReviewQueueUrl({ orgId: 'org-1', documentId: 'doc-9', offset: 0, pageSize: 50 });
  assert.match(filtered, /document_id=doc-9/);
  assert.match(filtered, /limit=51/);
  assert.match(filtered, /offset=0/);
});

test('sliceReviewPage handles empty, partial, exact-multiple, and overflow boundaries', () => {
  assert.deepEqual(sliceReviewPage([], 50), { items: [], hasMore: false });
  const twenty = Array.from({ length: 20 }, (_, i) => ({ id: `c-${i}` }));
  assert.equal(sliceReviewPage(twenty, 50).items.length, 20);
  assert.equal(sliceReviewPage(twenty, 50).hasMore, false);

  const exactFifty = Array.from({ length: 50 }, (_, i) => ({ id: `c-${i}` }));
  assert.equal(sliceReviewPage(exactFifty, 50).items.length, 50);
  assert.equal(sliceReviewPage(exactFifty, 50).hasMore, false);

  const fiftyOne = Array.from({ length: 51 }, (_, i) => ({ id: `c-${i}` }));
  const sliced = sliceReviewPage(fiftyOne, 50);
  assert.equal(sliced.items.length, 50);
  assert.equal(sliced.hasMore, true);
  assert.equal(sliced.items[49].id, 'c-49');

  const withDup = [{ id: 'a' }, { id: 'a' }, { id: 'b' }];
  assert.deepEqual(sliceReviewPage(withDup, 50).items.map((x) => x.id), ['a', 'b']);
  assert.equal(REVIEW_PAGE_SIZE, 50);
});

test('createRequestGuard rejects delayed old-scope responses and aborts superseded requests', () => {
  const guard = createRequestGuard();
  const r1 = guard.begin();
  assert.equal(guard.isCurrent(r1.token), true);
  assert.equal(r1.signal.aborted, false);
  const r2 = guard.begin();
  assert.equal(r1.signal.aborted, true);
  assert.equal(guard.isCurrent(r1.token), false);
  assert.equal(guard.isCurrent(r2.token), true);
  guard.abort();
  assert.equal(r2.signal.aborted, true);
  assert.equal(guard.isCurrent(r2.token), false);
});

test('buildReviewScopeKey changes on org, workspace, filter, or session token switch', () => {
  const base = buildReviewScopeKey({ orgId: 'o1', workspaceId: 'w1', documentId: 'all', token: 'tok-aaaa-1111' });
  assert.notEqual(base, buildReviewScopeKey({ orgId: 'o2', workspaceId: 'w1', documentId: 'all', token: 'tok-aaaa-1111' }));
  assert.notEqual(base, buildReviewScopeKey({ orgId: 'o1', workspaceId: 'w2', documentId: 'all', token: 'tok-aaaa-1111' }));
  assert.notEqual(base, buildReviewScopeKey({ orgId: 'o1', workspaceId: 'w1', documentId: 'd1', token: 'tok-aaaa-1111' }));
  assert.notEqual(base, buildReviewScopeKey({ orgId: 'o1', workspaceId: 'w1', documentId: 'all', token: 'tok-bbbb-2222' }));
});
