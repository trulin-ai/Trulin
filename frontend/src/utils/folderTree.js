/**
 * Build a nested folder tree from the authoritative flat list returned by
 * GET /v1/folders?tree=false, preserving every field (including created_by,
 * created_at, updated_at), counts, and exact server ordering.
 */
export function buildFolderTreeFromFlat(flatFolders) {
  if (!Array.isArray(flatFolders) || flatFolders.length === 0) {
    return [];
  }
  const byId = new Map();
  const nodes = flatFolders.map((folder) => {
    const node = { ...folder, children: [] };
    byId.set(node.id, node);
    return node;
  });

  const roots = [];
  for (const node of nodes) {
    if (node.parent_id && byId.has(node.parent_id) && node.parent_id !== node.id) {
      byId.get(node.parent_id).children.push(node);
    } else {
      roots.push(node);
    }
  }
  return roots;
}
