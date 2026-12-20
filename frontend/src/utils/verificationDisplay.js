/**
 * Strict, fail-closed verification badge and grounding-score derivation for chat messages.
 * Missing historical metadata MUST NEVER render a green verified badge or a 1.0 score.
 */
export function resolveVerificationDisplay({ structured, meta } = {}) {
  const rawScore =
    structured?.grounding_score ??
    meta?.verification?.grounding_score ??
    null;
  const groundingScore =
    typeof rawScore === 'number' && Number.isFinite(rawScore) ? rawScore : null;

  const contractStatus = structured?.status || meta?.contract_status || null;
  const verStatus = structured?.verification_status || meta?.answer_status || null;
  const relMeta = structured?.relevance || meta?.relevance || {};
  const explicitVerified = meta?.answer_verified;
  const isAbstentionFlag = meta?.is_abstention === true;

  const isAbstainedState =
    isAbstentionFlag ||
    contractStatus === 'ABSTAINED' ||
    verStatus === 'NO_VERIFIED_RULE' ||
    verStatus === 'ABSTAINED' ||
    relMeta?.topical_match === false;

  if (isAbstainedState) {
    let badgeText = 'UNABLE TO VERIFY — NO POLICY DETERMINATION';
    if (relMeta?.abstention_reason === 'approval_authority_not_established') {
      badgeText = 'PARTIAL ANSWER — MISSING APPROVAL AUTHORITY';
    } else if (
      relMeta?.topical_match === false ||
      relMeta?.abstention_reason === 'no_relevant_authorized_policy'
    ) {
      badgeText = 'NO APPLICABLE POLICY FOUND';
    }
    return {
      statusKey: 'ABSTAINED',
      badgeText,
      badgeBg: 'rgba(245, 158, 11, 0.10)',
      badgeColor: '#B45309',
      badgeBorder: 'rgba(245, 158, 11, 0.30)',
      groundingScore,
      isVerified: false,
      mcpEligible: false,
    };
  }

  if (contractStatus === 'CLARIFICATION_NEEDED' || verStatus === 'CLARIFICATION_NEEDED') {
    return {
      statusKey: 'CLARIFICATION_NEEDED',
      badgeText: 'CLARIFICATION REQUIRED',
      badgeBg: 'rgba(59, 130, 246, 0.10)',
      badgeColor: '#1D4ED8',
      badgeBorder: 'rgba(59, 130, 246, 0.30)',
      groundingScore,
      isVerified: false,
      mcpEligible: false,
    };
  }

  if (contractStatus === 'DISPUTED' || verStatus === 'DISPUTED') {
    return {
      statusKey: 'DISPUTED',
      badgeText: 'CONFLICTING POLICY PATHWAYS',
      badgeBg: 'rgba(234, 88, 12, 0.10)',
      badgeColor: '#C2410C',
      badgeBorder: 'rgba(234, 88, 12, 0.30)',
      groundingScore,
      isVerified: false,
      mcpEligible: false,
    };
  }

  if (
    contractStatus === 'PARTIAL' ||
    verStatus === 'PARTIALLY_GROUNDED' ||
    relMeta?.retrieval_degraded
  ) {
    return {
      statusKey: 'PARTIALLY_GROUNDED',
      badgeText: 'PARTIALLY GROUNDED — VERIFY BEFORE RELYING',
      badgeBg: 'rgba(245, 158, 11, 0.10)',
      badgeColor: '#B45309',
      badgeBorder: 'rgba(245, 158, 11, 0.30)',
      groundingScore,
      isVerified: false,
      mcpEligible: false,
    };
  }

  if (verStatus === 'CITATION_MISMATCH' || verStatus === 'UNVERIFIED' || explicitVerified === false) {
    return {
      statusKey: 'UNVERIFIED',
      badgeText: 'UNVERIFIED — NOT SUPPORTED BY CITATIONS',
      badgeBg: 'rgba(220, 38, 38, 0.08)',
      badgeColor: '#B91C1C',
      badgeBorder: 'rgba(220, 38, 38, 0.25)',
      groundingScore,
      isVerified: false,
      mcpEligible: false,
    };
  }

  const serverVerified =
    explicitVerified === true &&
    meta?.mcp_eligible === true &&
    (verStatus === 'VERIFIED' || contractStatus === 'SUPPORTED');

  if (serverVerified) {
    return {
      statusKey: 'VERIFIED',
      badgeText: '✓ SUPPORTED BY VERIFIED RULES',
      badgeBg: 'rgba(16, 185, 129, 0.08)',
      badgeColor: '#047857',
      badgeBorder: 'rgba(16, 185, 129, 0.25)',
      groundingScore,
      isVerified: true,
      mcpEligible: true,
    };
  }

  // Historical or incomplete metadata MUST fail closed (neutral, never green).
  return {
    statusKey: 'HISTORICAL_UNAVAILABLE',
    badgeText: 'VERIFICATION UNAVAILABLE (HISTORICAL)',
    badgeBg: 'rgba(100, 116, 139, 0.10)',
    badgeColor: '#475569',
    badgeBorder: 'rgba(100, 116, 139, 0.25)',
    groundingScore,
    isVerified: false,
    mcpEligible: false,
  };
}
