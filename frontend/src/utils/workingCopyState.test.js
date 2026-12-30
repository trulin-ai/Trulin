import assert from 'node:assert/strict';
import test from 'node:test';
import {
  buildWorkingCopyStorageKey,
  formatWorkingCopySaveFeedback,
  normalizeWorkingCopyList,
  resolveAvailableWorkingCopy,
} from './workingCopyState.js';

test('working copy storage keys isolate org, workspace, and document scopes', () => {
  const k1 = buildWorkingCopyStorageKey({ orgId: 'org-a', workspaceId: 'ws-1', docId: 'doc-1' });
  const k2 = buildWorkingCopyStorageKey({ orgId: 'org-a', workspaceId: 'ws-2', docId: 'doc-1' });
  const k3 = buildWorkingCopyStorageKey({ orgId: 'org-b', workspaceId: 'ws-1', docId: 'doc-1' });
  const k4 = buildWorkingCopyStorageKey({ orgId: 'org-a', workspaceId: 'ws-1', docId: 'doc-2' });
  assert.equal(new Set([k1, k2, k3, k4]).size, 4);
  assert.equal(buildWorkingCopyStorageKey({ orgId: null, workspaceId: 'ws-1', docId: 'doc-1' }), null);
});

test('resolveAvailableWorkingCopy validates stored hints against server list', () => {
  assert.deepEqual(resolveAvailableWorkingCopy(2, [1, 2, 3]), { validId: 2, missingHintId: null });
  assert.deepEqual(resolveAvailableWorkingCopy(9, [1, 2]), { validId: 2, missingHintId: 9 });
  assert.deepEqual(resolveAvailableWorkingCopy(3, []), { validId: null, missingHintId: 3 });
  assert.deepEqual(resolveAvailableWorkingCopy(null, [1, 4]), { validId: 4, missingHintId: null });
});

test('normalizeWorkingCopyList deduplicates, sorts, and drops invalid values', () => {
  assert.deepEqual(normalizeWorkingCopyList([3, '1', 3, 0, -2, 'bad', 2]), [1, 2, 3]);
  assert.deepEqual(normalizeWorkingCopyList(null), []);
});

test('formatWorkingCopySaveFeedback distinguishes working copies from verified versions', () => {
  assert.equal(
    formatWorkingCopySaveFeedback({ working_copy_id: 2, saved_version: 2, artifact_kind: 'working_copy' }),
    'Saved working copy #2',
  );
  assert.equal(formatWorkingCopySaveFeedback({ saved_version: 1 }), 'Saved v1');
  assert.equal(formatWorkingCopySaveFeedback(null), 'Saved');
});
