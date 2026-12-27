import test from 'node:test';
import assert from 'node:assert/strict';
import { buildFolderTreeFromFlat } from './folderTree.js';

test('buildFolderTreeFromFlat preserves fields, counts, hierarchy, and server order', () => {
  const flat = [
    {
      id: 'root-1',
      organization_id: 'org-1',
      parent_id: null,
      name: 'Inbox',
      depth: 0,
      is_system: true,
      folder_type: 'inbox',
      created_by: 'u-1',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-02T00:00:00Z',
      direct_documents_count: 3,
      direct_subfolders_count: 1,
    },
    {
      id: 'root-2',
      organization_id: 'org-1',
      parent_id: null,
      name: 'Legal',
      depth: 0,
      is_system: false,
      folder_type: 'custom',
      created_by: 'u-1',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-02T00:00:00Z',
      direct_documents_count: 0,
      direct_subfolders_count: 1,
    },
    {
      id: 'child-1',
      organization_id: 'org-1',
      parent_id: 'root-1',
      name: 'Archive',
      depth: 1,
      is_system: false,
      folder_type: 'custom',
      created_by: 'u-2',
      created_at: '2026-01-03T00:00:00Z',
      updated_at: '2026-01-04T00:00:00Z',
      direct_documents_count: 5,
      direct_subfolders_count: 0,
    },
  ];

  const tree = buildFolderTreeFromFlat(flat);
  assert.equal(tree.length, 2);
  assert.equal(tree[0].id, 'root-1');
  assert.equal(tree[1].id, 'root-2');
  assert.equal(tree[0].children.length, 1);
  assert.equal(tree[0].children[0].id, 'child-1');
  assert.equal(tree[0].children[0].created_by, 'u-2');
  assert.equal(tree[0].children[0].created_at, '2026-01-03T00:00:00Z');
  assert.equal(tree[0].children[0].direct_documents_count, 5);
  assert.equal(tree[1].children.length, 0);
  // Input array must not be mutated
  assert.equal('children' in flat[0], false);
});

test('buildFolderTreeFromFlat handles empty list and orphan nodes safely', () => {
  assert.deepEqual(buildFolderTreeFromFlat([]), []);
  assert.deepEqual(buildFolderTreeFromFlat(null), []);
  const orphan = [{ id: 'o-1', parent_id: 'missing-parent', name: 'Orphan', depth: 1 }];
  const tree = buildFolderTreeFromFlat(orphan);
  assert.equal(tree.length, 1);
  assert.equal(tree[0].id, 'o-1');
  assert.deepEqual(tree[0].children, []);
});
