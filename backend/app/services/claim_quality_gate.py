"""
Deterministic Claim Quality Gate.

Validates extracted or retrieved claims before certification or answer synthesis
to reject/quarantine malformed, interleaved multi-column PDF fragments, broken
syntax, adjacent duplicate words, and incoherent text.
"""

from dataclasses import dataclass
import re
from typing import Optional


@dataclass(frozen=True)
class ClaimQualityResult:
    is_coherent: bool
    reason: Optional[str] = None
    cleaned_text: str = ""


class ClaimQualityGate:
    """Deterministic validator for extracted and synthesized policy claims."""

    _FINITE_OR_MODAL_VERB_RE = re.compile(
        r"\b(?:is|are|was|were|be|been|being|must|shall|may|might|can|cannot|could|will|would|"
        r"should|do|does|did|have|has|had|require|requires|required|prohibit|prohibits|prohibited|"
        r"allow|allows|allowed|permit|permits|permitted|restrict|restricts|restricted|"
        r"approve|approves|approved|apply|applies|applied|govern|governs|governed|"
        r"provide|provides|provided|need|needs|needed|submit|submits|submitted|"
        r"expire|expires|expired|terminate|terminates|terminated|notify|notifies|notified|"
        r"comply|complies|complied|report|reports|reported|use|uses|used|ensure|ensures|ensured|"
        r"maintain|maintains|maintained|operate|operates|operated|support|supports|supported|"
        r"manage|manages|managed|describe|describes|described|include|includes|included|"
        r"remain|remains|remained|assign|assigns|assigned|transfer|transfers|transferred|"
        r"grant|grants|granted|retain|retains|retained|disclose|discloses|disclosed|"
        r"collect|collects|collected|waive|waives|waived|indemnify|indemnifies|indemnified|"
        r"reimburse|reimburses|reimbursed|refund|refunds|refunded|deliver|delivers|delivered|"
        r"receive|receives|received|accrue|accrues|accrued|renew|renews|renewed|"
        r"pay|pays|paid|own|owns|owned|bear|bears|hold|holds|held|bind|binds|bound)\b",
        re.IGNORECASE,
    )

    _MID_SENTENCE_START_RE = re.compile(
        r"^(?:and|or|but|unless|provided|whereas|however|therefore|moreover|furthermore)\b",
        re.IGNORECASE,
    )

    _DANGLING_END_RE = re.compile(
        r"\b(?:and|or|but|the|a|an|to|for|of|in|on|with|by|from|if|unless|that|which)\s*[.,;:]?$",
        re.IGNORECASE,
    )

    _DUPLICATE_WORD_RE = re.compile(r"\b([a-zA-Z]{2,})\s+\1\b", re.IGNORECASE)
    _PLACEHOLDER_RE = re.compile(r"\{\{[^}]*\}\}|\[(?:TBD|TODO|INSERT[^\]]*)\]|<TODO>", re.IGNORECASE)
    _BROKEN_INTERLEAVED_RE = re.compile(
        # Detects multi-column PDF interleaving where mid-sentence capitalized multi-word headings
        # collide with lowercase fragments (e.g. "report through managers, HR Business comprehensible language workers")
        # or heading+body stitch artifacts like "Status of a Items that may be eligible..."
        r"(?:\b[a-z]{3,}[,;:]?\s+[A-Z][a-zA-Z]+\s+[A-Z][a-zA-Z]+\s+[a-z]{3,}\s+[a-z]{3,}|"
        r"\b(?:a|an)\s+[A-Z][a-z]{2,}s\s+(?:that|which|who|may|must|can|are)\b|"
        r"\bStatus\s+of\s+a\s+[A-Z])",
    )

    @classmethod
    def validate(cls, text: str) -> ClaimQualityResult:
        """Validates whether a claim is coherent enough to be certified or synthesized."""
        if not text or not isinstance(text, str):
            return ClaimQualityResult(is_coherent=False, reason="empty_claim", cleaned_text="")

        cleaned = re.sub(r"[\x00-\x1f\x7f]", " ", text)
        cleaned = re.sub(r"^[•\-\*\s]+", "", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()

        if len(cleaned) < 15:
            return ClaimQualityResult(is_coherent=False, reason="too_short_fragment", cleaned_text=cleaned)

        if cls._PLACEHOLDER_RE.search(cleaned):
            return ClaimQualityResult(is_coherent=False, reason="unresolved_placeholder", cleaned_text=cleaned)

        if cls._DUPLICATE_WORD_RE.search(cleaned):
            return ClaimQualityResult(is_coherent=False, reason="adjacent_duplicate_words", cleaned_text=cleaned)

        if cls._MID_SENTENCE_START_RE.match(cleaned):
            return ClaimQualityResult(is_coherent=False, reason="mid_sentence_start", cleaned_text=cleaned)

        if cls._DANGLING_END_RE.search(cleaned):
            return ClaimQualityResult(is_coherent=False, reason="truncated_dangling_ending", cleaned_text=cleaned)

        if cleaned.count('"') % 2 == 1 or cleaned.count("(") != cleaned.count(")"):
            return ClaimQualityResult(is_coherent=False, reason="unbalanced_punctuation", cleaned_text=cleaned)

        if cls._BROKEN_INTERLEAVED_RE.search(cleaned):
            return ClaimQualityResult(is_coherent=False, reason="interleaved_column_artifact", cleaned_text=cleaned)

        if not cls._FINITE_OR_MODAL_VERB_RE.search(cleaned):
            return ClaimQualityResult(is_coherent=False, reason="missing_finite_or_modal_verb", cleaned_text=cleaned)

        return ClaimQualityResult(is_coherent=True, reason=None, cleaned_text=cleaned)

    @classmethod
    def validate_evidence_span(cls, evidence_text: str, source_document_text: str) -> ClaimQualityResult:
        """Phase 3.3: Requires evidence_text to be an exact substring (modulo whitespace) of source_document_text."""
        ev_norm = re.sub(r"\s+", " ", (evidence_text or "")).strip()
        src_norm = re.sub(r"\s+", " ", (source_document_text or "")).strip()
        if not ev_norm or not src_norm:
            return ClaimQualityResult(is_coherent=False, reason="EXTRACTION_FAILED_REVIEW", cleaned_text=ev_norm)
        if ev_norm not in src_norm:
            return ClaimQualityResult(is_coherent=False, reason="EXTRACTION_FAILED_REVIEW", cleaned_text=ev_norm)
        return ClaimQualityResult(is_coherent=True, reason=None, cleaned_text=ev_norm)

    @classmethod
    def validate_for_synthesis(
        cls,
        claim_text: str,
        modality: Optional[str] = None,
        modality_status: Optional[str] = None,
    ) -> ClaimQualityResult:
        """Validates both text coherence and modality verification status before synthesis."""
        base = cls.validate(claim_text)
        if not base.is_coherent:
            return base
        if modality and modality.upper() == "UNSPECIFIED":
            return ClaimQualityResult(is_coherent=False, reason="missing_modality", cleaned_text=base.cleaned_text)
        if modality_status and modality_status.upper() == "UNVERIFIED":
            return ClaimQualityResult(is_coherent=False, reason="unverified_legacy_modality", cleaned_text=base.cleaned_text)
        return base
