"""Canonical governance decision vocabulary and legacy compatibility helpers (TR-005 / P0-05).

Canonical governance decision values:
    ALLOW, REQUIRE_REVIEW, BLOCK, CLARIFY

Legacy persisted/historical alias accepted for reading, filtering, and safeguards ONLY:
    REVIEW -> REQUIRE_REVIEW

Unknown or missing values return None and must never be normalized to ALLOW.
Unrelated workflow/lifecycle states (e.g., claim extraction/quality/release statuses)
must NOT use this module.
"""

from __future__ import annotations

from typing import Optional

CANONICAL_ALLOW = "ALLOW"
CANONICAL_REQUIRE_REVIEW = "REQUIRE_REVIEW"
CANONICAL_BLOCK = "BLOCK"
CANONICAL_CLARIFY = "CLARIFY"

CANONICAL_DECISIONS = frozenset({
    CANONICAL_ALLOW,
    CANONICAL_REQUIRE_REVIEW,
    CANONICAL_BLOCK,
    CANONICAL_CLARIFY,
})

LEGACY_REVIEW_ALIASES = frozenset({"REVIEW", CANONICAL_REQUIRE_REVIEW})


def normalize_governance_decision(value: Optional[str]) -> Optional[str]:
    """Normalize a governance decision to canonical vocabulary.

    Maps legacy 'REVIEW' to 'REQUIRE_REVIEW'. Preserves ALLOW, REQUIRE_REVIEW,
    BLOCK, and CLARIFY distinctly. Returns None for missing or unknown values.
    """
    if not isinstance(value, str):
        return None
    norm = value.strip().upper()
    if not norm:
        return None
    if norm in LEGACY_REVIEW_ALIASES:
        return CANONICAL_REQUIRE_REVIEW
    if norm in CANONICAL_DECISIONS:
        return norm
    return None


def is_review_required_verdict(value: Optional[str]) -> bool:
    """Return True for canonical REQUIRE_REVIEW and historical REVIEW verdicts."""
    return normalize_governance_decision(value) == CANONICAL_REQUIRE_REVIEW


def is_intercepted_verdict(value: Optional[str]) -> bool:
    """Return True for BLOCK, REQUIRE_REVIEW, and historical REVIEW verdicts."""
    return normalize_governance_decision(value) in {CANONICAL_BLOCK, CANONICAL_REQUIRE_REVIEW}


def expand_verdict_filter(value: Optional[str]) -> tuple[str, ...]:
    """Expand a verdict filter so REQUIRE_REVIEW and legacy REVIEW match both stored values."""
    if not isinstance(value, str):
        return ()
    norm = value.strip().upper()
    if not norm or norm == "ALL":
        return ()
    if norm in LEGACY_REVIEW_ALIASES:
        return (CANONICAL_REQUIRE_REVIEW, "REVIEW")
    return (norm,)
