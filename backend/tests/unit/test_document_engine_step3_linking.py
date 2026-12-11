"""Unit tests for Step 3: Indentation, Alpha-Dot Lists, Captions, Footnotes, TOC Linking & Cross-Page Joins."""

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.ingestion.document_engine import (
    BoundingBox,
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalPage,
    CanonicalTable,
    TextFormatting,
    TextSpan,
    TocEntry,
)
from app.ingestion.document_engine.layout_engine import ElementLinker, ListAndIndentationAnalyzer


def test_alpha_dot_list_detection():
    blk = CanonicalBlock(id="b_g", text="g. Acquisitions, divestitures, and mergers.", page_number=5)
    ListAndIndentationAnalyzer.apply([blk])
    assert blk.block_type == CanonicalBlockType.LIST_ITEM
    assert blk.list_type == "alpha"
    assert blk.section_number == "g."
    assert blk.indentation >= 1


def test_captions_footnotes_toc_and_cross_page_continuations():
    p1 = CanonicalPage(
        page_number=1,
        height=842.0,
        blocks=[
            CanonicalBlock(id="h_1", block_type=CanonicalBlockType.HEADING, text="1. Definitions", heading_level=2, page_number=1),
            CanonicalBlock(id="toc_1", text="1. Definitions ............... 1", page_number=1),
            CanonicalBlock(id="tbl_1", block_type=CanonicalBlockType.TABLE, text="Tier | Price", page_number=1, table_data={"headers": ["Tier", "Price"], "rows": [["Pro", "$20"]]}),
            CanonicalBlock(id="cap_1", text="Table 1: Subscription Tiers", page_number=1),
            CanonicalBlock(
                id="body_1",
                text="Customer must pay fees within 30 days1",
                formatting=TextFormatting(font_size=10.0),
                spans=[
                    TextSpan(text="Customer must pay fees within 30 days", font_size=10.0),
                    TextSpan(text="1", font_size=7.0, superscript=True),
                ],
                page_number=1,
            ),
            CanonicalBlock(
                id="fn_1",
                text="1 Unless disputed in writing.",
                formatting=TextFormatting(font_size=8.0),
                bbox=BoundingBox(x0=44, y0=760, x1=240, y1=772, page_number=1),
                page_number=1,
            ),
            CanonicalBlock(id="cont_1", text="All renewals are governed by the", page_number=1),
        ],
    )
    p2 = CanonicalPage(
        page_number=2,
        height=842.0,
        blocks=[
            CanonicalBlock(id="cont_2", text="applicable enrollment terms.", page_number=2),
        ],
    )
    tables = [
        CanonicalTable(id="t1", page_number=1, headers=["Tier", "Price"], rows=[["Pro", "$20"]]),
        CanonicalTable(id="t2", page_number=2, headers=["Tier", "Price"], rows=[["Enterprise", "$50"]]),
    ]
    toc = [TocEntry(title="1. Definitions", level=2, page_number=1)]
    all_blocks = p1.blocks + p2.blocks

    ElementLinker.apply([p1, p2], all_blocks, tables, toc=toc)

    assert p1.blocks[3].block_type == CanonicalBlockType.CAPTION
    assert p1.blocks[3].attached_to == "tbl_1"
    assert p1.blocks[5].block_type == CanonicalBlockType.FOOTNOTE
    assert p1.blocks[5].footnote_id == "1"
    assert p1.blocks[5].call_site_block_id == "body_1"
    assert p1.blocks[1].block_type == CanonicalBlockType.TOC_ENTRY
    assert toc[0].block_id == "h_1"
    assert p1.blocks[-1].text == "All renewals are governed by the applicable enrollment terms."
    assert len(p2.blocks) == 0
    assert len(tables) == 1 and len(tables[0].rows) == 2
