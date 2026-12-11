"""
Language, Encoding & Special Block Analyzer (Step 5/6):
- Code block recognition (monospace fonts)
- Formula recognition (math fonts & symbol density)
- RTL Bidi detection (Arabic, Hebrew)
- Indic-script (Telugu, Devanagari/Hindi, etc.) ToUnicode garble detection -> OCR reroute flag
"""

from __future__ import annotations

import re
from typing import List

from app.ingestion.document_engine.schema import CanonicalBlock, CanonicalBlockType, CanonicalPage

_MONO_FONT_RE = re.compile(r"(?:courier|consolas|menlo|monaco|fira\s*code|mono)", re.IGNORECASE)
_MATH_FONT_RE = re.compile(r"(?:cambria\s*math|cmmi|cmsy|cmex|msam|msbm|stix|symbol)", re.IGNORECASE)
_MATH_SYMBOLS_RE = re.compile(r"[∑∫√≤≥≠±÷×∂∇∞≈≡∈∉∪∩]")
_RTL_CHAR_RE = re.compile(r"[\u0590-\u05FF\u0600-\u06FF\u0750-\u077F]")
_INDIC_CHAR_RE = re.compile(r"[\u0900-\u097F\u0C00-\u0C7F\u0B80-\u0BFF\u0C80-\u0CFF\u0D00-\u0D7F]")
_GARBLE_CHAR_RE = re.compile(r"[\ufffd\x00-\x08\x0b\x0c\x0e-\x1f]")


class LanguageAndSpecialBlockAnalyzer:
    """Detects formulas, code blocks, RTL text, and garbled Indic/Unicode text requiring OCR."""

    @classmethod
    def analyze_pages(cls, pages: List[CanonicalPage]) -> List[str]:
        warnings: List[str] = []

        for page in pages:
            page_text = page.text or ""
            # Check for broken ToUnicode / garbled Indic or replacement chars
            garble_hits = len(_GARBLE_CHAR_RE.findall(page_text))
            has_indic = bool(_INDIC_CHAR_RE.search(page_text))
            if garble_hits >= 3 or (has_indic and garble_hits >= 1):
                page.metadata["needs_ocr_reroute"] = True
                warnings.append(
                    f"Page {page.page_number}: detected {garble_hits} garbled/replacement character(s); flagged for local OCR."
                )

            for blk in page.blocks:
                txt = blk.text or ""
                font_name = (blk.formatting.font_family if blk.formatting else None) or ""

                # RTL detection
                if _RTL_CHAR_RE.search(txt):
                    blk.metadata["rtl"] = True
                    try:
                        from bidi.algorithm import get_display
                        blk.text = get_display(txt)
                    except ImportError:
                        pass

                if blk.block_type in (CanonicalBlockType.HEADING, CanonicalBlockType.TABLE, CanonicalBlockType.IMAGE):
                    continue

                # Monospace code block detection
                if font_name and _MONO_FONT_RE.search(font_name):
                    blk.block_type = CanonicalBlockType.CODE_BLOCK
                    continue

                # Math / formula detection
                math_hits = len(_MATH_SYMBOLS_RE.findall(txt))
                if (font_name and _MATH_FONT_RE.search(font_name)) or math_hits >= 2:
                    blk.block_type = CanonicalBlockType.FORMULA

        return warnings
