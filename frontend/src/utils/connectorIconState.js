/**
 * Deterministic fallback selection and failure caching for ConnectorIcon.
 *
 * Design guarantees:
 * - Candidates are kept in their stable, deduplicated order; selection always
 *   picks the first candidate that has neither been attempted for the current
 *   connector mount nor suppressed by an unexpired failure cache entry.
 *   Failed URLs never shift indices out from under a cursor counter.
 * - Unclassified <img> onError events (browsers do not expose HTTP status codes
 *   to img error handlers) are treated as transient with a bounded TTL so valid
 *   icons can recover after temporary network outages instead of being suppressed
 *   for the entire session.
 * - Only explicitly confirmed permanent failures (HTTP 404/410) are cached
 *   permanently for the session.
 */

export const TRANSIENT_ICON_FAILURE_TTL_MS = 60_000;
export const PERMANENT_HTTP_STATUSES = new Set([404, 410]);

export function createIconFailureCache({
  transientTtlMs = TRANSIENT_ICON_FAILURE_TTL_MS,
  now = () => Date.now(),
} = {}) {
  /** @type {Map<string, { kind: 'transient' | 'permanent', expiresAt: number | null }>} */
  const entries = new Map();

  function pruneExpired(ts) {
    for (const [url, entry] of entries.entries()) {
      if (entry.kind === 'transient' && entry.expiresAt !== null && ts >= entry.expiresAt) {
        entries.delete(url);
      }
    }
  }

  return {
    isSuppressed(url) {
      if (!url) return true;
      const entry = entries.get(url);
      if (!entry) return false;
      if (entry.kind === 'permanent') return true;
      if (entry.expiresAt !== null && now() >= entry.expiresAt) {
        entries.delete(url);
        return false;
      }
      return true;
    },

    recordFailure(url, { statusCode = null } = {}) {
      if (!url) return;
      const isPermanent = statusCode !== null && PERMANENT_HTTP_STATUSES.has(statusCode);
      if (isPermanent) {
        entries.set(url, { kind: 'permanent', expiresAt: null });
        return;
      }
      const existing = entries.get(url);
      if (existing?.kind === 'permanent') return;
      entries.set(url, { kind: 'transient', expiresAt: now() + transientTtlMs });
    },

    recordSuccess(url) {
      if (!url) return;
      const existing = entries.get(url);
      if (existing && existing.kind === 'transient') {
        entries.delete(url);
      }
    },

    getEntry(url) {
      const ts = now();
      pruneExpired(ts);
      return entries.get(url) || null;
    },

    clear() {
      entries.clear();
    },

    size() {
      pruneExpired(now());
      return entries.size;
    },
  };
}

export function buildCandidateUrls(iconNames, urlBuilder) {
  if (!Array.isArray(iconNames) || typeof urlBuilder !== 'function') return [];
  const seen = new Set();
  const urls = [];
  for (const name of iconNames) {
    if (!name) continue;
    const url = urlBuilder(name);
    if (url && !seen.has(url)) {
      seen.add(url);
      urls.push(url);
    }
  }
  return urls;
}

export function selectNextCandidateUrl(candidates, attemptedUrls, failureCache) {
  if (!Array.isArray(candidates) || candidates.length === 0) return null;
  const attempted = attemptedUrls instanceof Set ? attemptedUrls : new Set(attemptedUrls || []);
  for (const url of candidates) {
    if (attempted.has(url)) continue;
    if (failureCache && failureCache.isSuppressed(url)) continue;
    return url;
  }
  return null;
}

export const sharedIconFailureCache = createIconFailureCache();
