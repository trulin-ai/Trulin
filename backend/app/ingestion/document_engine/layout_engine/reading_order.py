"""Multi-column aware Reading Order Resolver using bounding-box X/Y geometry."""

from __future__ import annotations

from typing import List

from app.ingestion.document_engine.schema import CanonicalBlock


class ReadingOrderResolver:
    """Orders blocks in natural reading order (handling multi-column layouts when bboxes are present)."""

    @staticmethod
    def sort_page_blocks(blocks: List[CanonicalBlock], page_width: float | None = None) -> List[CanonicalBlock]:
        if len(blocks) <= 1 or any(b.bbox is None for b in blocks):
            return blocks

        width = page_width or max(b.bbox.x1 for b in blocks if b.bbox) or 595.0
        mid_x = width * 0.5

        # Detect if page has distinct left-column and right-column blocks (excluding full-width spans)
        left_col: List[CanonicalBlock] = []
        right_col: List[CanonicalBlock] = []
        full_width: List[CanonicalBlock] = []

        for b in blocks:
            bx = b.bbox
            assert bx is not None
            if bx.x0 < mid_x - 20 and bx.x1 > mid_x + 20:
                full_width.append(b)
            elif bx.x1 <= mid_x + 15:
                left_col.append(b)
            else:
                right_col.append(b)

        # Only apply two-column ordering if both columns have substantial non-overlapping blocks
        if len(left_col) >= 2 and len(right_col) >= 2:
            full_width.sort(key=lambda b: b.bbox.y0)
            left_col.sort(key=lambda b: b.bbox.y0)
            right_col.sort(key=lambda b: b.bbox.y0)
            top_full = [b for b in full_width if b.bbox.y0 < min(left_col[0].bbox.y0, right_col[0].bbox.y0)]
            bot_full = [b for b in full_width if b not in top_full]
            return top_full + left_col + right_col + bot_full

        return sorted(blocks, key=lambda b: (round(b.bbox.y0, 1), round(b.bbox.x0, 1)))
