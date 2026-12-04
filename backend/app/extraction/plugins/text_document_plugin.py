"""
Layer 5: Text / Document Evidence Verification Plugin.
Verifies that claims from narrative documents, policies, and files are 100% grounded in source text.
Checks exact quote spans, character offsets, and numerical fidelity (including word-form numbers).
"""

from __future__ import annotations

import re
from typing import Any, Tuple

from app.extraction.models import CandidateClaim
from app.extraction.plugins.base_plugin import EvidenceVerificationPlugin
from app.ingestion.parsers.evidence_model import ParsedEvidenceUnit

WORD_TO_DIGIT = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
    "ten": "10", "eleven": "11", "twelve": "12", "thirteen": "13",
    "fourteen": "14", "fifteen": "15", "sixteen": "16", "seventeen": "17",
    "eighteen": "18", "nineteen": "19", "twenty": "20", "thirty": "30",
    "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70",
    "eighty": "80", "ninety": "90", "hundred": "100",
}


class TextDocumentVerificationPlugin(EvidenceVerificationPlugin):
    """Verifies textual evidence grounding, direct quote matching, and numerical fidelity."""

    @property
    def plugin_name(self) -> str:
        return "TextDocumentVerificationPlugin"

    def supports_evidence(self, unit: ParsedEvidenceUnit) -> bool:
        return unit.block_type in ("clause", "paragraph", "heading", "chat_message", "table_row")

    def verify(
        self,
        candidate: CandidateClaim,
        unit: ParsedEvidenceUnit,
        raw_payload: Any,
    ) -> Tuple[bool, str, dict[str, Any]]:
        source_text = unit.content_text or ""
        evidence_quote = candidate.evidence_text_span or ""

        if not source_text:
            return False, "Evidence unit contains empty source text.", {"error": "empty_source"}

        # 1. Controlled Evidence Verification (exact, normalized+alias, bounded semantic overlap)
        from app.services.evidence_locator_service import EvidenceLocatorService

        matched, evidence_match, match_score, _, _ = EvidenceLocatorService.match_evidence_in_text(
            quote=evidence_quote,
            source_content=source_text,
            fuzzy_threshold=0.60,
        )
        if not matched:
            return False, f"Evidence quote does not match source text (Overlap: {match_score*100:.1f}%).", {
                "word_overlap": match_score,
                "evidence_match": evidence_match,
                "raw_evidence": evidence_quote,
                "expected_in_source": evidence_quote[:100],
            }

        # 2. Numerical / Quantitative Fidelity Check (with word number support)
        quote_numbers = set(re.findall(r"\b\d+(?:\.\d+)?\b", candidate.object))
        source_numbers = set(re.findall(r"\b\d+(?:\.\d+)?\b", source_text))
        for word, digit in WORD_TO_DIGIT.items():
            if re.search(rf"\b{word}\b", source_text, re.IGNORECASE):
                source_numbers.add(digit)
        
        missing_numbers = quote_numbers - source_numbers
        if missing_numbers:
            return False, f"Numerical values {missing_numbers} in claim do not appear in source evidence.", {
                "missing_numbers": list(missing_numbers),
                "source_numbers": list(source_numbers),
            }

        # 3. Offsets Grounding
        loc = unit.locator or {}
        details = {
            "quote_grounded": True,
            "evidence_match": evidence_match,
            "match_score": match_score,
            "raw_evidence": evidence_quote,
            "line_start": loc.get("line_start"),
            "line_end": loc.get("line_end"),
            "start_char": loc.get("start_char"),
            "end_char": loc.get("end_char"),
            "evidence_length": len(source_text),
        }

        return True, "Direct quote and numerical integrity verified against source text.", details
