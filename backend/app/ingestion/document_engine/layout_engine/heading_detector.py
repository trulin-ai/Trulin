"""Weighted Typography & Context Heading Detector (Step 2)."""

from __future__ import annotations

import re
from collections import Counter
from typing import Iterable, List, Optional, Set, Tuple

from app.ingestion.document_engine.schema import CanonicalBlock, CanonicalBlockType, TocEntry

_NAMED_SECTION_RE = re.compile(
    r"^(?:Section|Chapter|Article|Part|Appendix|Schedule|Exhibit)\s+([0-9A-Za-z.]+)\b(.*)$",
    re.IGNORECASE,
)
_DECIMAL_HEADING_RE = re.compile(r"^(\d+(?:\.\d+)*)\.\s+([A-Z][^\n]{1,90})$")
_SUB_DECIMAL_HEADING_RE = re.compile(r"^(\d+\.\d+(?:\.\d+)*)\s+([A-Z][^\n]{1,90})$")
_SENTENCE_VERB_RE = re.compile(r"\b(?:shall|must|should|will|may|means|agrees|includes|consists|provides)\b", re.IGNORECASE)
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
    """Weighted heading scorer combining font-size ratio, bold, gap, numbering, TOC, and strict guards."""

    @staticmethod
    def modal_body_font_size(blocks: List[CanonicalBlock]) -> float:
        """Estimate body font size as the most common size weighted by character length."""
        weights: Counter[float] = Counter()
        for b in blocks:
            if b.formatting and b.formatting.font_size and len((b.text or "").split()) >= 6:
                sz = round(float(b.formatting.font_size), 1)
                weights[sz] += len(b.text or "")
        return float(weights.most_common(1)[0][0]) if weights else 10.5

    @classmethod
    def score_block(
        cls,
        blk: CanonicalBlock,
        body_font_size: float,
        toc_titles: Optional[Set[str]] = None,
    ) -> Tuple[float, Optional[int], Optional[str]]:
        if blk.block_type in (CanonicalBlockType.TABLE, CanonicalBlockType.IMAGE, CanonicalBlockType.CODE_BLOCK):
            return 0.0, None, None

        txt = (blk.text or "").strip()
        if not txt or len(txt) > 140:
            return 0.0, None, None

        # Hard Guard 1: Reject fragments starting with lowercase letter
        if txt[0].islower():
            return 0.0, None, None

        words = txt.split()
        # Hard Guard 2: Reject sentence prose containing finite legal/narrative verbs
        if _SENTENCE_VERB_RE.search(txt):
            return 0.0, None, None

        m_named = _NAMED_SECTION_RE.match(txt)
        m_sub = _SUB_DECIMAL_HEADING_RE.match(txt)
        m_dec = _DECIMAL_HEADING_RE.match(txt)
        is_known = txt.lower().rstrip(".:") in _COMMON_UNNUMBERED_HEADINGS

        # Hard Guard 3: Reject trailing period unless numbered section or known heading
        if txt.endswith((".", ";", ",")) and not (m_dec or m_named or is_known):
            return 0.0, None, None

        score = 0.0
        sec_num: Optional[str] = None
        lvl = 2

        font_size = blk.formatting.font_size if blk.formatting and blk.formatting.font_size else None
        is_bold = bool(blk.formatting and blk.formatting.bold)

        if font_size and body_font_size > 0:
            ratio = font_size / body_font_size
            if ratio >= 1.35:
                score += 0.50
                lvl = 1
            elif ratio >= 1.14:
                score += 0.35
                lvl = 2

        if is_bold:
            score += 0.25
        if len(words) <= 10:
            score += 0.15
        if blk.space_before is not None and blk.space_before >= 10.0:
            score += 0.15

        if m_sub:
            score += 0.40
            sec_num = m_sub.group(1)
            lvl = min(4, 1 + sec_num.count(".") + 1)
        elif m_dec:
            score += 0.40
            sec_num = m_dec.group(1)
            lvl = 2
        elif m_named:
            score += 0.40
            sec_num = m_named.group(1)
            lvl = 2
        elif is_known:
            score += 0.45

        if toc_titles and txt.lower().rstrip(".:") in toc_titles:
            score += 0.40

        return round(score, 3), lvl, sec_num

    @classmethod
    def classify_block(
        cls,
        blk: CanonicalBlock,
        body_font_size: float,
        toc_titles: Optional[Set[str]] = None,
    ) -> Tuple[bool, Optional[int], Optional[str]]:
        score, lvl, sec_num = cls.score_block(blk, body_font_size, toc_titles=toc_titles)
        if score >= 0.50:
            return True, lvl, sec_num
        return False, None, None

    @classmethod
    def apply(
        cls,
        blocks: List[CanonicalBlock],
        toc: Optional[Iterable[TocEntry]] = None,
    ) -> List[CanonicalBlock]:
        body_size = cls.modal_body_font_size(blocks)
        toc_titles = {t.title.strip().lower().rstrip(".:") for t in (toc or []) if t.title}
        for blk in blocks:
            is_h, lvl, sec_num = cls.classify_block(blk, body_size, toc_titles=toc_titles)
            if is_h:
                blk.block_type = CanonicalBlockType.HEADING
                blk.heading_level = lvl
                if sec_num:
                    blk.section_number = sec_num
        return blocks
