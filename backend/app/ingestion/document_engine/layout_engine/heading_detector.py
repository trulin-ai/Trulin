"""Local Typography & Heading Detection using font size, weight, numbering, and context."""

from __future__ import annotations

import re
from statistics import median
from typing import List, Optional, Tuple

from app.ingestion.document_engine.schema import CanonicalBlock, CanonicalBlockType

_NAMED_SECTION_RE = re.compile(
    r"^(?:Section|Chapter|Article|Part|Appendix|Schedule|Exhibit)\s+([0-9A-Za-z.]+)\b(.*)$",
    re.IGNORECASE,
)
_DECIMAL_HEADING_RE = re.compile(r"^(\d+(?:\.\d+)*)\.\s+([A-Z][^\n]{1,90})$")
_SUB_DECIMAL_HEADING_RE = re.compile(r"^(\d+\.\d+(?:\.\d+)*)\s+([A-Z][^\n]{1,90})$")
_SENTENCE_VERB_RE = re.compile(r"\b(?:shall|must|should|will|may|means|agrees|includes|consists)\b", re.IGNORECASE)
_COMMON_UNNUMBERED_HEADINGS = {
    "terms and conditions",
    "table of contents",
    "introduction",
    "summary of changes",
    "definitions",
    "overview",
    "conclusion",
    "appendix",
    "preamble",
    "recitals",
}


class HeadingDetector:
    """Detects document titles, numbered headings, and unnumbered headings deterministically."""

    @staticmethod
    def _median_body_size(blocks: List[CanonicalBlock]) -> float:
        sizes = [
            b.formatting.font_size
            for b in blocks
            if b.formatting and b.formatting.font_size and len(b.text.split()) >= 8
        ]
        return float(median(sizes)) if sizes else 10.5

    @classmethod
    def classify_block(cls, blk: CanonicalBlock, body_font_size: float) -> Tuple[bool, Optional[int], Optional[str]]:
        if blk.block_type in (CanonicalBlockType.TABLE, CanonicalBlockType.IMAGE, CanonicalBlockType.CODE_BLOCK):
            return False, None, None

        txt = (blk.text or "").strip()
        if not txt or len(txt) > 140:
            return False, None, None

        words = txt.split()
        has_sentence_verb = bool(_SENTENCE_VERB_RE.search(txt))
        font_size = blk.formatting.font_size if blk.formatting and blk.formatting.font_size else None
        is_bold = bool(blk.formatting and blk.formatting.bold)

        # 1. Explicit Section/Chapter/Article headings
        m_named = _NAMED_SECTION_RE.match(txt)
        if m_named and len(words) <= 12 and not has_sentence_verb:
            return True, 2, m_named.group(1)

        # 2. Sub-decimal headings: "1.1 License Grant" or "2.1.3 Exceptions"
        m_sub = _SUB_DECIMAL_HEADING_RE.match(txt)
        if m_sub and len(words) <= 12 and not has_sentence_verb and not txt.endswith((".", ";", ",")):
            sec_num = m_sub.group(1)
            lvl = min(4, 1 + sec_num.count(".") + 1)
            return True, lvl, sec_num

        # 3. Top-level decimal headings: "1. Definitions." or "2. Licenses for Products."
        m_dec = _DECIMAL_HEADING_RE.match(txt)
        if m_dec and len(words) <= 10 and not has_sentence_verb:
            return True, 2, m_dec.group(1)

        # 4. Known structural headings or typography-driven headings (font size > body + bold)
        if txt.lower().rstrip(".:") in _COMMON_UNNUMBERED_HEADINGS:
            return True, 2, None

        if font_size and font_size >= body_font_size + 1.5 and len(words) <= 14 and not has_sentence_verb:
            lvl = 1 if font_size >= body_font_size + 4.0 else 2
            return True, lvl, None

        if is_bold and len(words) <= 8 and not txt.endswith((".", ";", ",")) and not has_sentence_verb:
            return True, 3, None

        return False, None, None

    @classmethod
    def apply(cls, blocks: List[CanonicalBlock]) -> List[CanonicalBlock]:
        body_size = cls._median_body_size(blocks)
        for blk in blocks:
            is_h, lvl, sec_num = cls.classify_block(blk, body_size)
            if is_h:
                blk.block_type = CanonicalBlockType.HEADING
                blk.heading_level = lvl
                if sec_num:
                    blk.section_number = sec_num
        return blocks
