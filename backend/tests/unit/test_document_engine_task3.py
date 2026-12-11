"""Unit tests for Task 3: Local PDF Layout Analysis, Header/Footer Separation, Hierarchy & Reading Order."""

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
    TextFormatting,
    default_processor_registry,
)
import app.ingestion.document_engine.processors  # noqa: F401
from app.ingestion.document_engine.layout_engine import (
    HeaderFooterDetector,
    HeadingDetector,
    ListAndIndentationAnalyzer,
    ReadingOrderResolver,
    StructureBuilder,
)


def test_header_footer_separation():
    pages = [
        CanonicalPage(
            page_number=1,
            blocks=[
                CanonicalBlock(id="p1_h", text="ACME CORP CONFIDENTIAL", page_number=1),
                CanonicalBlock(id="p1_b", text="Clause 1 applies. EA20261Agr(WW) Page 1 of 2 Document X20-12301", page_number=1),
                CanonicalBlock(id="p1_f", text="Page 1 of 2", page_number=1),
            ],
        ),
        CanonicalPage(
            page_number=2,
            blocks=[
                CanonicalBlock(id="p2_h", text="ACME CORP CONFIDENTIAL", page_number=2),
                CanonicalBlock(id="p2_b", text="Clause 2 applies.", page_number=2),
                CanonicalBlock(id="p2_f", text="Page 2 of 2", page_number=2),
            ],
        ),
    ]
    headers, footers = HeaderFooterDetector.separate(pages)
    assert "ACME CORP CONFIDENTIAL" in headers
    assert len(pages[0].blocks) == 1
    assert pages[0].blocks[0].text == "Clause 1 applies."
    assert any("Page 1 of 2" in f for f in pages[0].footers)
    assert any("Page 2 of 2" in f for f in footers)


def test_heading_list_indentation_and_hierarchy():
    blocks = [
        CanonicalBlock(
            id="b1",
            text="1. Definitions.",
            formatting=TextFormatting(font_size=13.0, bold=True),
            bbox=BoundingBox(x0=44, y0=100, x1=200, y1=115, page_number=1),
        ),
        CanonicalBlock(
            id="b2",
            text="Customer shall comply with all terms herein.",
            formatting=TextFormatting(font_size=10.0, bold=False),
            bbox=BoundingBox(x0=44, y0=130, x1=400, y1=145, page_number=1),
        ),
        CanonicalBlock(
            id="b3",
            text="(a) Subscription Licenses",
            bbox=BoundingBox(x0=64, y0=160, x1=260, y1=175, page_number=1),
        ),
        CanonicalBlock(
            id="b4",
            text="(i) Monthly billing applies",
            bbox=BoundingBox(x0=84, y0=180, x1=280, y1=195, page_number=1),
        ),
    ]
    HeadingDetector.apply(blocks)
    ListAndIndentationAnalyzer.apply(blocks)
    StructureBuilder.build_hierarchy(blocks)

    assert blocks[0].block_type == CanonicalBlockType.HEADING
    assert blocks[0].section_number == "1"
    assert blocks[1].block_type == CanonicalBlockType.PARAGRAPH
    assert blocks[1].parent_id == "b1"
    assert blocks[2].block_type == CanonicalBlockType.LIST_ITEM
    assert blocks[2].list_type == "alpha" and blocks[2].indentation >= 1
    assert blocks[3].block_type == CanonicalBlockType.LIST_ITEM
    assert blocks[3].list_type == "roman" and blocks[3].indentation >= 2
    assert set(blocks[0].children_ids) == {"b2", "b3", "b4"}


def test_two_column_reading_order():
    blocks = [
        CanonicalBlock(id="r1", text="Right top", bbox=BoundingBox(x0=320, y0=100, x1=550, y1=120, page_number=1)),
        CanonicalBlock(id="l1", text="Left top", bbox=BoundingBox(x0=40, y0=105, x1=270, y1=125, page_number=1)),
        CanonicalBlock(id="r2", text="Right bottom", bbox=BoundingBox(x0=320, y0=150, x1=550, y1=170, page_number=1)),
        CanonicalBlock(id="l2", text="Left bottom", bbox=BoundingBox(x0=40, y0=155, x1=270, y1=175, page_number=1)),
    ]
    ordered = ReadingOrderResolver.sort_page_blocks(blocks, page_width=595.0)
    assert [b.id for b in ordered] == ["l1", "l2", "r1", "r2"]


def test_real_enterprise_agreement_layout_restructuring():
    ea_path = BACKEND_DIR / "storage" / "uploads" / "84b97e4c-5163-4ea7-81f1-78166b4d4fca.pdf"
    if not ea_path.exists():
        return
    ea_doc = default_processor_registry.process(ea_path.read_bytes(), "Enterprise Agreement.pdf")
    headings = [b for b in ea_doc.structure if b.block_type == CanonicalBlockType.HEADING]
    assert len(headings) >= 3
    assert any("Definitions" in h.text or "Terms and Conditions" in h.text for h in headings)
    assert any(p.footers for p in ea_doc.pages)
