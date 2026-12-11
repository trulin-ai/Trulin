"""
Structural Element Linker (Step 3):
- Captions attached to Figures/Images/Tables (`attached_to`)
- Footnotes detected and linked to inline call sites (`footnote_id`, `call_site_block_id`)
- TOC dot-leader entries & outline `TocEntry.block_id` linking
- Cross-page paragraph and table continuation joining
"""

from __future__ import annotations

import re
from typing import List, Optional

from app.ingestion.document_engine.layout_engine.heading_detector import HeadingDetector
from app.ingestion.document_engine.schema import (
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalPage,
    CanonicalTable,
    TocEntry,
)

_CAPTION_RE = re.compile(r"^(?:Figure|Fig\.|Table|Chart|Exhibit)\s+[0-9A-Za-z.]+\b", re.IGNORECASE)
_TOC_DOT_LEADER_RE = re.compile(r"^(.{3,90}?)\s*\.{3,}\s*(\d+)\s*$")
_FOOTNOTE_START_RE = re.compile(r"^(\d{1,2}|[*†‡])\s+(.+)$")


class ElementLinker:
    """Links captions, footnotes, TOC entries, and joins cross-page continuations."""

    @staticmethod
    def link_captions(pages: List[CanonicalPage]) -> None:
        for page in pages:
            blks = page.blocks
            for idx, blk in enumerate(blks):
                if blk.block_type in (CanonicalBlockType.HEADING, CanonicalBlockType.TABLE, CanonicalBlockType.IMAGE):
                    continue
                txt = (blk.text or "").strip()
                if not txt or len(txt) > 180 or not _CAPTION_RE.match(txt):
                    continue
                prev_blk = blks[idx - 1] if idx > 0 else None
                next_blk = blks[idx + 1] if idx + 1 < len(blks) else None
                target = None
                if prev_blk and prev_blk.block_type in (CanonicalBlockType.IMAGE, CanonicalBlockType.FIGURE, CanonicalBlockType.TABLE):
                    target = prev_blk.id
                elif next_blk and next_blk.block_type in (CanonicalBlockType.IMAGE, CanonicalBlockType.FIGURE, CanonicalBlockType.TABLE):
                    target = next_blk.id
                elif page.images:
                    target = page.images[0].id
                if target:
                    blk.block_type = CanonicalBlockType.CAPTION
                    blk.attached_to = target

    @staticmethod
    def link_footnotes(pages: List[CanonicalPage], body_font_size: float) -> None:
        for page in pages:
            page_h = page.height or 842.0
            for blk in page.blocks:
                if blk.block_type in (CanonicalBlockType.HEADING, CanonicalBlockType.TABLE, CanonicalBlockType.CAPTION):
                    continue
                txt = (blk.text or "").strip()
                m = _FOOTNOTE_START_RE.match(txt)
                if not m:
                    continue
                fsize = blk.formatting.font_size if blk.formatting and blk.formatting.font_size else body_font_size
                in_bottom_region = bool(blk.bbox and blk.bbox.y0 >= page_h * 0.72)
                is_small_font = fsize <= body_font_size * 0.88
                if not (in_bottom_region or is_small_font):
                    continue

                fn_id = m.group(1)
                blk.block_type = CanonicalBlockType.FOOTNOTE
                blk.footnote_id = fn_id

                # Find matching call-site block on the same page
                for cand in page.blocks:
                    if cand.id == blk.id or cand.block_type == CanonicalBlockType.FOOTNOTE:
                        continue
                    has_super = any(sp.superscript and sp.text.strip() == fn_id for sp in cand.spans)
                    if has_super or re.search(rf"\b\w+{re.escape(fn_id)}\b", cand.text or ""):
                        blk.call_site_block_id = cand.id
                        break

    @staticmethod
    def link_toc(blocks: List[CanonicalBlock], toc: List[TocEntry]) -> None:
        # 1. Tag dot-leader TOC blocks
        for blk in blocks:
            if blk.block_type != CanonicalBlockType.PARAGRAPH:
                continue
            m = _TOC_DOT_LEADER_RE.match((blk.text or "").strip())
            if m:
                blk.block_type = CanonicalBlockType.TOC_ENTRY
                blk.metadata["toc_target_page"] = int(m.group(2))

        # 2. Match TocEntry items to extracted HEADING blocks
        headings = [b for b in blocks if b.block_type == CanonicalBlockType.HEADING]
        for entry in toc:
            et = entry.title.strip().lower().rstrip(".:")
            for h in headings:
                ht = (h.text or "").strip().lower().rstrip(".:")
                if ht == et or et in ht or ht in et:
                    if entry.page_number is None or h.page_number is None or entry.page_number == h.page_number:
                        entry.block_id = h.id
                        break

    @staticmethod
    def join_cross_page_continuations(pages: List[CanonicalPage], tables: List[CanonicalTable]) -> None:
        # 1. Cross-page paragraph continuation
        for i in range(len(pages) - 1):
            cur_blks = pages[i].blocks
            nxt_blks = pages[i + 1].blocks
            if not cur_blks or not nxt_blks:
                continue
            last_b = cur_blks[-1]
            first_b = nxt_blks[0]
            if (
                last_b.block_type == CanonicalBlockType.PARAGRAPH
                and first_b.block_type == CanonicalBlockType.PARAGRAPH
                and last_b.text
                and first_b.text
                and not last_b.text.rstrip().endswith((".", "?", "!", ":"))
                and first_b.text.lstrip()[0].islower()
            ):
                last_b.text = f"{last_b.text.rstrip()} {first_b.text.lstrip()}"
                last_b.spans.extend(first_b.spans)
                nxt_blks.pop(0)
                pages[i].text = "\n\n".join(b.text for b in cur_blks if b.text)
                pages[i + 1].text = "\n\n".join(b.text for b in nxt_blks if b.text)

        # 2. Cross-page table continuation (consecutive pages with identical headers)
        if len(tables) >= 2:
            merged_tables: List[CanonicalTable] = [tables[0]]
            for tbl in tables[1:]:
                prev = merged_tables[-1]
                if (
                    prev.page_number is not None
                    and tbl.page_number == prev.page_number + 1
                    and prev.headers
                    and tbl.headers == prev.headers
                ):
                    prev.rows.extend(tbl.rows)
                else:
                    merged_tables.append(tbl)
            tables[:] = merged_tables

    @classmethod
    def apply(
        cls,
        pages: List[CanonicalPage],
        all_blocks: List[CanonicalBlock],
        tables: List[CanonicalTable],
        toc: Optional[List[TocEntry]] = None,
    ) -> None:
        body_size = HeadingDetector.modal_body_font_size(all_blocks)
        cls.link_captions(pages)
        cls.link_footnotes(pages, body_size)
        cls.join_cross_page_continuations(pages, tables)
        # Re-flatten blocks in case cross-page join popped a continuation block
        all_blocks[:] = [b for p in pages for b in p.blocks]
        cls.link_toc(all_blocks, toc or [])
