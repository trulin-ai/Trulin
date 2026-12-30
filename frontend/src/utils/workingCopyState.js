/**
 * Scoped working-copy state helpers for DocumentWorkspaceExplorer & DocumentReader.
 *
 * Editable working copies are ALWAYS kept distinct from verified canonical evidence.
 * localStorage hints are scoped by (orgId, workspaceId, docId) and validated against
 * the server-returned `available_working_copies` list so stale hints never leak across
 * documents, workspaces, organizations, or accounts.
 */

const STORAGE_PREFIX = 'trulin_wc_v1';

export function buildWorkingCopyStorageKey({ orgId, workspaceId, docId }) {
  if (!orgId || !docId) return null;
  const ws = workspaceId ? String(workspaceId) : 'default';
  return `${STORAGE_PREFIX}:${String(orgId)}:${ws}:${String(docId)}`;
}

export function normalizeWorkingCopyList(raw) {
  if (!Array.isArray(raw)) return [];
  const nums = raw
    .map((v) => Number(v))
    .filter((n) => Number.isInteger(n) && n >= 1);
  return Array.from(new Set(nums)).sort((a, b) => a - b);
}

export function resolveAvailableWorkingCopy(hintId, availableIds) {
  const available = normalizeWorkingCopyList(availableIds);
  if (available.length === 0) {
    return { validId: null, missingHintId: hintId ? Number(hintId) : null };
  }
  const numHint = hintId != null && hintId !== '' ? Number(hintId) : null;
  if (numHint && available.includes(numHint)) {
    return { validId: numHint, missingHintId: null };
  }
  return {
    validId: available[available.length - 1],
    missingHintId: numHint && !available.includes(numHint) ? numHint : null,
  };
}

export function readStoredWorkingCopyHint(scope) {
  const key = buildWorkingCopyStorageKey(scope);
  if (!key || typeof window === 'undefined' || !window.localStorage) return null;
  try {
    const val = window.localStorage.getItem(key);
    const num = val ? Number(val) : NaN;
    return Number.isInteger(num) && num >= 1 ? num : null;
  } catch {
    return null;
  }
}

export function writeStoredWorkingCopyHint(scope, copyId) {
  const key = buildWorkingCopyStorageKey(scope);
  if (!key || typeof window === 'undefined' || !window.localStorage) return;
  try {
    if (Number.isInteger(Number(copyId)) && Number(copyId) >= 1) {
      window.localStorage.setItem(key, String(Number(copyId)));
    } else {
      window.localStorage.removeItem(key);
    }
  } catch {
    // Ignore storage quota/privacy errors; backend list remains authoritative.
  }
}

export function formatWorkingCopySaveFeedback(res) {
  if (!res) return 'Saved';
  if (res.working_copy_id != null) {
    return `Saved working copy #${res.working_copy_id}`;
  }
  return res.saved_version ? `Saved v${res.saved_version}` : 'Saved';
}
