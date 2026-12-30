/**
 * Bounded server-side pagination helpers for the Candidate Review Queue (TR-008).
 *
 * Uses limit = pageSize + 1 against the existing GET /v1/review/queue limit/offset
 * contract so hasMore is exact without fabricated total counts or an extra empty
 * round-trip on exact-multiple final pages.
 */

export const REVIEW_PAGE_SIZE = 50;

export function buildReviewQueueUrl({ orgId, documentId = 'all', offset = 0, pageSize = REVIEW_PAGE_SIZE }) {
  const safeSize = Math.max(1, Math.min(999, Math.trunc(Number(pageSize) || REVIEW_PAGE_SIZE)));
  const safeOffset = Math.max(0, Math.trunc(Number(offset) || 0));
  const params = new URLSearchParams({
    organization_id: String(orgId || ''),
    limit: String(safeSize + 1),
    offset: String(safeOffset),
  });
  if (documentId && documentId !== 'all') {
    params.set('document_id', String(documentId));
  }
  return `/v1/review/queue?${params.toString()}`;
}

export function sliceReviewPage(rawRows, pageSize = REVIEW_PAGE_SIZE) {
  if (!Array.isArray(rawRows)) {
    throw new Error('Invalid review queue response');
  }
  const safeSize = Math.max(1, Math.min(999, Math.trunc(Number(pageSize) || REVIEW_PAGE_SIZE)));
  const hasMore = rawRows.length > safeSize;
  const pageRows = hasMore ? rawRows.slice(0, safeSize) : rawRows;
  const seen = new Set();
  const items = [];
  for (const row of pageRows) {
    if (!row || !row.id) continue;
    if (seen.has(row.id)) continue;
    seen.add(row.id);
    items.push(row);
  }
  return { items, hasMore };
}

export function buildReviewScopeKey({ orgId, workspaceId, documentId, token }) {
  return `${orgId || ''}|${workspaceId || ''}|${documentId || 'all'}|${token ? token.slice(-12) : ''}`;
}

export function createRequestGuard() {
  let gen = 0;
  let controller = null;
  return {
    begin() {
      gen += 1;
      if (controller) {
        try { controller.abort(); } catch {}
      }
      controller = new AbortController();
      return { token: gen, signal: controller.signal };
    },
    isCurrent(token) {
      return token === gen;
    },
    abort() {
      gen += 1;
      if (controller) {
        try { controller.abort(); } catch {}
      }
      controller = null;
    },
  };
}
