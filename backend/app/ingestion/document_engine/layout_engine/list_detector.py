"""List & Indentation Detection using numbering patterns and X-coordinate offsets."""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

from app.ingestion.document_engine.schema import CanonicalBlock, CanonicalBlockType

_BULLET_RE = re.compile(r"^([•●❖\-*])\s+(.+)$")
_ALPHA_LIST_RE = re.compile(r"^(?:\(([a-z])\)|([a-z])\.)\s+(.+)$")
_ROMAN_LIST_RE = re.compile(r"^\((i{1,3}|iv|vi{0,3}|ix|x)\)\s+(.+)$", re.IGNORECASE)
_NUM_LIST_RE = re.compile(r"^(\d+\.)\s+(.+)$")


class ListAndIndentationAnalyzer:
    """Detects bullet, numbered, alphabetical, and roman numeral lists and computes indentation depth."""

    @staticmethod
    def _baseline_x0(blocks: List[CanonicalBlock]) -> Optional[float]:
        xs = [b.bbox.x0 for b in blocks if b.bbox is not None]
        return min(xs) if xs else None

    @classmethod
    def apply(cls, blocks: List[CanonicalBlock]) -> List[CanonicalBlock]:
        base_x = cls._baseline_x0(blocks)
        for blk in blocks:
            if blk.block_type in (CanonicalBlockType.HEADING, CanonicalBlockType.TABLE, CanonicalBlockType.IMAGE):
                continue
            txt = (blk.text or "").strip()
            if not txt:
                continue

            indent_from_bbox = 0
            if base_x is not None and blk.bbox is not None:
                delta = max(0.0, blk.bbox.x0 - base_x)
                indent_from_bbox = int(delta // 18)

            m_roman = _ROMAN_LIST_RE.match(txt)
            m_alpha = _ALPHA_LIST_RE.match(txt)
            m_bullet = _BULLET_RE.match(txt)
            m_num = _NUM_LIST_RE.match(txt)

            if m_roman:
                blk.block_type = CanonicalBlockType.LIST_ITEM
                blk.list_type = "roman"
                blk.section_number = f"({m_roman.group(1)})"
                blk.indentation = max(2, indent_from_bbox)
            elif m_alpha:
                marker = m_alpha.group(1) or m_alpha.group(2)
                blk.block_type = CanonicalBlockType.LIST_ITEM
                blk.list_type = "alpha"
                blk.section_number = f"({marker})" if blk.text.startswith("(") else f"{marker}."
                blk.indentation = max(1, indent_from_bbox)
            elif m_bullet:
                blk.block_type = CanonicalBlockType.LIST_ITEM
                blk.list_type = "bullet"
                blk.indentation = max(0, indent_from_bbox)
            elif m_num:
                blk.block_type = CanonicalBlockType.LIST_ITEM
                blk.list_type = "numbered"
                blk.section_number = m_num.group(1)
                blk.indentation = max(0, indent_from_bbox)
            elif indent_from_bbox > 0:
                blk.indentation = indent_from_bbox

        return blocks
