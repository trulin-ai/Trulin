"""
Span-to-Paragraph Merger, Inline Style Flags, Alignment, & Tab-Stop Analyzer (Step 2).

Merges consecutive lines into coherent paragraphs using font consistency and
vertical gap <= 1.4 * font_size, detects underline/strikethrough/highlight rects,
super/subscript baseline offsets, tab stops, and computes alignment & spacing.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from app.ingestion.document_engine.schema import (
    BoundingBox,
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalPage,
    TextSpan,
)

_LIST_OR_HEADING_START_RE = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s+[A-Z]|(?:Section|Chapter|Article|Part|Appendix)\s+\w+|(?:\([a-z]\)|\([ivx]+\)|[•●❖\-*])\s+)",
    re.IGNORECASE,
)


def rejoin_hyphenated_lines(prev_text: str, next_text: str) -> str:
    """Rejoin words hyphenated across a line break (e.g. 'subscrip-' + 'tion' -> 'subscription')."""
    p = (prev_text or "").rstrip()
    n = (next_text or "").lstrip()
    if p.endswith("-") and len(p) >= 2 and p[-2].isalpha() and n and n[0].islower():
        return p[:-1] + n
    return f"{p} {n}".strip()


class ParagraphMerger:
    """Enriches inline spans and merges consecutive lines into paragraphs."""

    @staticmethod
    def _enrich_inline_styles(page: CanonicalPage) -> None:
        rects = page.rects or []
        lines = page.lines or []
        thin_rules: List[Dict[str, Any]] = []
        bg_fills: List[Dict[str, Any]] = []

        for r in rects:
            x0, y0, x1, y1 = float(r.get("x0", 0)), float(r.get("y0", 0)), float(r.get("x1", 0)), float(r.get("y1", 0))
            h = abs(y1 - y0)
            if h <= 2.5:
                thin_rules.append({"x0": x0, "y0": min(y0, y1), "x1": x1, "y1": max(y0, y1)})
            elif r.get("fill"):
                bg_fills.append({"x0": x0, "y0": min(y0, y1), "x1": x1, "y1": max(y0, y1), "fill": str(r["fill"])})

        for l in lines:
            x0, y0, x1, y1 = float(l.get("x0", 0)), float(l.get("y0", 0)), float(l.get("x1", 0)), float(l.get("y1", 0))
            if abs(y1 - y0) <= 2.5:
                thin_rules.append({"x0": min(x0, x1), "y0": min(y0, y1), "x1": max(x0, x1), "y1": max(y0, y1)})

        for blk in page.blocks:
            # Block-level shaded callout box detection from background fill rects
            if blk.bbox:
                for fill in bg_fills:
                    if (
                        fill["x0"] <= blk.bbox.x0 + 4
                        and fill["x1"] >= blk.bbox.x1 - 4
                        and fill["y0"] <= blk.bbox.y0 + 4
                        and fill["y1"] >= blk.bbox.y1 - 4
                    ):
                        blk.metadata["box_fill"] = fill["fill"]
                        break

            spans = blk.spans
            if not spans:
                continue
            sizes = [s.font_size for s in spans if s.font_size]
            line_size = max(sizes) if sizes else None
            base_y1 = max((s.bbox.y1 for s in spans if s.bbox and s.font_size == line_size), default=None)

            prev_span: Optional[TextSpan] = None
            for sp in spans:
                if sp.bbox:
                    # Tab stop detection from large same-line x-gap
                    if prev_span and prev_span.bbox and abs(sp.bbox.y0 - prev_span.bbox.y0) <= 4.0:
                        gap = sp.bbox.x0 - prev_span.bbox.x1
                        threshold = max(14.0, (sp.font_size or 10.0) * 1.5)
                        if gap >= threshold:
                            sp.tab_stop = round(sp.bbox.x0, 2)

                    # Underline / strikethrough from thin rules
                    for rule in thin_rules:
                        if rule["x1"] < sp.bbox.x0 or rule["x0"] > sp.bbox.x1:
                            continue
                        ry = (rule["y0"] + rule["y1"]) / 2.0
                        if sp.bbox.y1 - 3.0 <= ry <= sp.bbox.y1 + 3.0:
                            sp.underline = True
                        elif sp.bbox.y0 + 2.0 <= ry <= sp.bbox.y1 - 3.0:
                            sp.strikethrough = True

                    # Highlight from filled background rect
                    for fill in bg_fills:
                        if not (fill["x1"] < sp.bbox.x0 or fill["x0"] > sp.bbox.x1 or fill["y1"] < sp.bbox.y0 or fill["y0"] > sp.bbox.y1):
                            sp.highlight_color = fill["fill"]

                    # Super/subscript from smaller font + baseline offset
                    if line_size and sp.font_size and sp.font_size <= line_size * 0.78 and base_y1 is not None:
                        if sp.bbox.y1 < base_y1 - 2.0:
                            sp.superscript = True
                        elif sp.bbox.y1 > base_y1 + 1.5:
                            sp.subscript = True

                prev_span = sp

    @staticmethod
    def _infer_alignment(blk: CanonicalBlock, page_width: Optional[float]) -> Optional[str]:
        if not blk.bbox or not page_width or page_width <= 0:
            return None
        left_margin = blk.bbox.x0
        right_margin = page_width - blk.bbox.x1
        width_ratio = (blk.bbox.x1 - blk.bbox.x0) / page_width
        if width_ratio >= 0.72 and abs(left_margin - right_margin) <= 24:
            return "justify"
        if abs(left_margin - right_margin) <= 18 and left_margin > 72:
            return "center"
        if left_margin > page_width * 0.45 and right_margin <= 72:
            return "right"
        return "left"

    @classmethod
    def _can_merge(cls, prev: CanonicalBlock, nxt: CanonicalBlock) -> bool:
        if prev.block_type != CanonicalBlockType.PARAGRAPH or nxt.block_type != CanonicalBlockType.PARAGRAPH:
            return False
        if _LIST_OR_HEADING_START_RE.match((nxt.text or "").strip()):
            return False

        p_sz = prev.formatting.font_size if prev.formatting and prev.formatting.font_size else 10.5
        n_sz = nxt.formatting.font_size if nxt.formatting and nxt.formatting.font_size else 10.5
        if abs(p_sz - n_sz) > 0.8:
            return False

        p_bold = bool(prev.formatting and prev.formatting.bold)
        n_bold = bool(nxt.formatting and nxt.formatting.bold)
        if p_bold != n_bold:
            return False

        if prev.bbox and nxt.bbox:
            dy = nxt.bbox.y0 - prev.bbox.y1
            if dy < -4.0 or dy > max(16.0, p_sz * 1.4):
                return False
            if abs(nxt.bbox.x0 - prev.bbox.x0) > 20.0:
                return False
            return True

        return False

    @classmethod
    def merge_pages(cls, pages: List[CanonicalPage]) -> List[CanonicalPage]:
        for page in pages:
            cls._enrich_inline_styles(page)
            if not page.blocks:
                continue

            merged: List[CanonicalBlock] = [page.blocks[0]]
            for blk in page.blocks[1:]:
                prev = merged[-1]
                if cls._can_merge(prev, blk):
                    prev.text = rejoin_hyphenated_lines(prev.text, blk.text)
                    prev.spans.extend(blk.spans)
                    if prev.bbox and blk.bbox:
                        if prev.line_spacing is None:
                            prev.line_spacing = round(max(0.0, blk.bbox.y0 - prev.bbox.y0), 2)
                        prev.bbox = BoundingBox(
                            x0=min(prev.bbox.x0, blk.bbox.x0),
                            y0=min(prev.bbox.y0, blk.bbox.y0),
                            x1=max(prev.bbox.x1, blk.bbox.x1),
                            y1=max(prev.bbox.y1, blk.bbox.y1),
                            page_number=page.page_number,
                        )
                else:
                    merged.append(blk)

            # Compute space_before, space_after, alignment, and sequential reading_order
            for idx, blk in enumerate(merged):
                blk.reading_order = idx + 1
                if not blk.align:
                    blk.align = cls._infer_alignment(blk, page.width)
                if blk.bbox and idx > 0 and merged[idx - 1].bbox:
                    gap = max(0.0, round(blk.bbox.y0 - merged[idx - 1].bbox.y1, 2))
                    blk.space_before = gap
                    merged[idx - 1].space_after = gap

            page.blocks = merged
            page.text = "\n\n".join(b.text for b in merged if b.text)

        return pages
