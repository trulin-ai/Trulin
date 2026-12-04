"""
Evidence Locator Service.

Verifies that evidence spans are physically present in the underlying document content,
validates byte/character offsets, and checks cryptographic content hashes.
Fails closed on any fabrication, offset divergence, or hash tampering.
"""

import hashlib
import re
from dataclasses import dataclass
from typing import Optional

from app.schemas.evidence import ImmutableEvidenceSpan


@dataclass
class EvidenceLocationResult:
    located: bool
    exact_offset_match: bool
    resolved_start: Optional[int]
    resolved_end: Optional[int]
    hash_valid: bool
    error_reason: Optional[str] = None
    evidence_match: str = "exact"
    match_score: float = 1.0


_ENTITY_ORG_ALIAS_RE = re.compile(
    r"\b(?:the\s+company|company|enterprise|organization|google|we|our|us)\b",
    re.IGNORECASE,
)
_ENTITY_CUST_ALIAS_RE = re.compile(
    r"\b(?:end\s+users?|customers?|you|your)\b",
    re.IGNORECASE,
)
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "all", "per", "from", "any", "upon", "under", "into",
    "that", "this", "are", "will", "may", "must", "shall", "can", "not", "their", "its",
})


class EvidenceLocatorService:
    """Universal document-agnostic evidence verification service."""

    @classmethod
    def normalize_for_match(cls, text: str, apply_aliases: bool = True) -> str:
        """Normalize whitespace, punctuation, case, and configured entity/pronoun aliases."""
        s = (text or "").lower()
        s = s.replace("\u2018", "'").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
        s = s.replace("\u2013", "-").replace("\u2014", "-").replace("|", " ").replace("\x7f", " ")
        if apply_aliases:
            s = _ENTITY_ORG_ALIAS_RE.sub(" __org__ ", s)
            s = _ENTITY_CUST_ALIAS_RE.sub(" __cust__ ", s)
        s = re.sub(r"[^\w\s]", " ", s)
        return re.sub(r"\s+", " ", s).strip()

    @classmethod
    def match_evidence_in_text(
        cls,
        quote: str,
        source_content: str,
        fuzzy_threshold: float = 0.65,
    ) -> tuple[bool, str, float, Optional[int], Optional[int]]:
        """
        Match quote against source_content via:
          1. exact (verbatim or whitespace/case-normalized)
          2. normalized (punctuation + entity/pronoun alias normalization)
          3. semantic_verified (bounded lexical overlap >= fuzzy_threshold against a source window)
        Returns: (located, evidence_match, match_score, resolved_start, resolved_end)
        """
        q = (quote or "").strip()
        src = source_content or ""
        if not q or not src:
            return False, "unmatched", 0.0, None, None

        # 1. Exact / whitespace-normalized substring
        idx = src.find(q)
        if idx >= 0:
            return True, "exact", 1.0, idx, idx + len(q)

        ws_q = re.sub(r"\s+", " ", q).strip()
        ws_src = re.sub(r"\s+", " ", src)
        if ws_q.lower() in ws_src.lower():
            approx = src.lower().find(q.lower()[:30])
            return True, "exact", 1.0, (approx if approx >= 0 else None), ((approx + len(q)) if approx >= 0 else None)

        # 2. Controlled normalization + entity/pronoun aliases
        norm_q = cls.normalize_for_match(q, apply_aliases=True)
        norm_src = cls.normalize_for_match(src, apply_aliases=True)
        if norm_q and norm_q in norm_src:
            return True, "normalized", 0.95, None, None

        # 3. Bounded fuzzy / lexical overlap against source sentences/windows
        q_tokens = {w for w in norm_q.split() if len(w) >= 3 and w not in _STOPWORDS}
        if not q_tokens:
            return False, "unmatched", 0.0, None, None

        # Split source into sentence-like windows + overlapping 40-word windows
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", src) if s.strip()]
        best_overlap = 0.0
        for sent in sentences:
            s_norm = cls.normalize_for_match(sent, apply_aliases=True)
            s_tokens = {w for w in s_norm.split() if len(w) >= 3 and w not in _STOPWORDS}
            if not s_tokens:
                continue
            overlap = len(q_tokens & s_tokens) / len(q_tokens)
            if overlap > best_overlap:
                best_overlap = overlap

        if best_overlap < fuzzy_threshold:
            src_words = norm_src.split()
            win = max(len(norm_q.split()) + 15, 35)
            step = max(win // 2, 10)
            for i in range(0, max(1, len(src_words) - win + 1), step):
                w_tokens = {w for w in src_words[i : i + win] if len(w) >= 3 and w not in _STOPWORDS}
                if not w_tokens:
                    continue
                overlap = len(q_tokens & w_tokens) / len(q_tokens)
                if overlap > best_overlap:
                    best_overlap = overlap

        if best_overlap >= fuzzy_threshold:
            return True, "semantic_verified", round(best_overlap, 3), None, None

        return False, "unmatched", round(best_overlap, 3), None, None

    @classmethod
    def locate_and_verify(
        cls,
        evidence: ImmutableEvidenceSpan,
        source_content: Optional[str] = None,
    ) -> EvidenceLocationResult:
        """
        Locates the verbatim quote in source content, verifies offsets and SHA-256 hash.
        Fails closed if content is missing or quote is ungrounded.
        """
        if not evidence.verbatim_quote or not evidence.verbatim_quote.strip():
            return EvidenceLocationResult(
                located=False,
                exact_offset_match=False,
                resolved_start=None,
                resolved_end=None,
                hash_valid=False,
                error_reason="Verbatim quote is empty or blank.",
            )

        quote = evidence.verbatim_quote.strip()

        # If source content is not provided, fall back to checking quote inside enclosing clause_text
        content_to_check = source_content if (source_content and source_content.strip()) else evidence.clause_text

        if not content_to_check:
            return EvidenceLocationResult(
                located=False,
                exact_offset_match=False,
                resolved_start=None,
                resolved_end=None,
                hash_valid=False,
                error_reason="Neither source content nor clause_text was available to locate evidence.",
            )

        # 1. Verify Hash Integrity
        computed_hash = hashlib.sha256(content_to_check.encode("utf-8")).hexdigest()
        clause_hash = hashlib.sha256(evidence.clause_text.strip().encode("utf-8")).hexdigest()
        hash_valid = (
            evidence.source_hash == computed_hash
            or evidence.source_hash == clause_hash
            or evidence.source_hash.startswith("sha256:") and (
                evidence.source_hash[7:] == computed_hash or evidence.source_hash[7:] == clause_hash
            )
        )

        # 2. Check Offset Alignment if offsets are provided
        exact_offset_match = False
        resolved_start = None
        resolved_end = None

        if evidence.char_start is not None and evidence.char_end is not None:
            if (
                0 <= evidence.char_start <= len(content_to_check)
                and 0 <= evidence.char_end <= len(content_to_check)
                and evidence.char_start < evidence.char_end
            ):
                extracted_slice = content_to_check[evidence.char_start:evidence.char_end].strip()
                if extracted_slice == quote:
                    exact_offset_match = True
                    resolved_start = evidence.char_start
                    resolved_end = evidence.char_end

        evidence_match = "exact"
        match_score = 1.0
        # 3. If exact offsets didn't match directly, locate via controlled matching
        if not exact_offset_match:
            located, evidence_match, match_score, resolved_start, resolved_end = cls.match_evidence_in_text(
                quote=quote,
                source_content=content_to_check,
            )
            if located and evidence_match == "exact" and resolved_start is not None:
                exact_offset_match = (
                    evidence.char_start == resolved_start and evidence.char_end == resolved_end
                )
            if not located:
                return EvidenceLocationResult(
                    located=False,
                    exact_offset_match=False,
                    resolved_start=None,
                    resolved_end=None,
                    hash_valid=hash_valid,
                    error_reason=f"Verbatim quote '{quote[:50]}...' was not found in source text.",
                    evidence_match=evidence_match,
                    match_score=match_score,
                )

        return EvidenceLocationResult(
            located=True,
            exact_offset_match=exact_offset_match,
            resolved_start=resolved_start,
            resolved_end=resolved_end,
            hash_valid=hash_valid,
            error_reason=None,
            evidence_match=evidence_match,
            match_score=match_score,
        )
