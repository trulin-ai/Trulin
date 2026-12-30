/**
 * Canonical governance decision display helpers (TR-005 / P0-05).
 *
 * Canonical values: ALLOW, REQUIRE_REVIEW, BLOCK, CLARIFY.
 * Legacy alias accepted on read: REVIEW -> REQUIRE_REVIEW (non-authorizing).
 * Unknown or missing values never normalize to ALLOW.
 */

export const CANONICAL_DECISIONS = Object.freeze([
  'ALLOW',
  'REQUIRE_REVIEW',
  'BLOCK',
  'CLARIFY',
]);

export function normalizeDecisionVerdict(value) {
  if (typeof value !== 'string') return null;
  const norm = value.trim().toUpperCase();
  if (!norm) return null;
  if (norm === 'REVIEW' || norm === 'REQUIRE_REVIEW') return 'REQUIRE_REVIEW';
  if (CANONICAL_DECISIONS.includes(norm)) return norm;
  return null;
}

export function isLegacyReviewVerdict(value) {
  return typeof value === 'string' && value.trim().toUpperCase() === 'REVIEW';
}

export function isReviewRequiredVerdict(value) {
  return normalizeDecisionVerdict(value) === 'REQUIRE_REVIEW';
}

export function getDecisionDisplay(value) {
  const canonical = normalizeDecisionVerdict(value);
  if (!canonical) {
    return {
      canonical: 'UNKNOWN',
      label: 'UNKNOWN',
      isLegacyReview: false,
      isAuthorizing: false,
      bg: '#F1F5F9',
      color: '#475569',
      border: '#CBD5E1',
    };
  }
  const legacy = isLegacyReviewVerdict(value);
  if (canonical === 'ALLOW') {
    return {
      canonical,
      label: 'ALLOW',
      isLegacyReview: false,
      isAuthorizing: true,
      bg: '#DCFCE7',
      color: '#15803D',
      border: '#86EFAC',
    };
  }
  if (canonical === 'BLOCK') {
    return {
      canonical,
      label: 'BLOCK',
      isLegacyReview: false,
      isAuthorizing: false,
      bg: '#FEE2E2',
      color: '#B91C1C',
      border: '#FCA5A5',
    };
  }
  return {
    canonical,
    label: legacy ? 'REQUIRE_REVIEW (legacy REVIEW)' : canonical,
    isLegacyReview: legacy,
    isAuthorizing: false,
    bg: '#FEF3C7',
    color: '#B45309',
    border: '#FDE68A',
  };
}
