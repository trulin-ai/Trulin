"""Unit tests for Step 2: Span-to-Paragraph Merger, Inline Style Flags, & Weighted Heading Scorer."""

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
    TextSpan,
    TocEntry,
)
from app.ingestion.document_engine.layout_engine import HeadingDetector, ParagraphMerger


def test_paragraph_merger_hyphenation_inline_styles_and_alignment():
    page = CanonicalPage(
        page_number=1,
        width=595.0,
        height=842.0,
        rects=[
            {"x0": 44, "y0": 113, "x1": 140, "y1": 114},  # underline under "Underlined"
            {"x0": 150, "y0": 100, "x1": 240, "y1": 114, "fill": "#FEF08A"},  # highlight behind "Highlighted"
        ],
        blocks=[
            CanonicalBlock(
                id="l1",
                text="Underlined Highlighted x2 subscrip-",
                formatting=TextFormatting(font_size=10.0),
                bbox=BoundingBox(x0=44, y0=100, x1=540, y1=112, page_number=1),
                spans=[
                    TextSpan(text="Underlined", font_size=10.0, bbox=BoundingBox(x0=44, y0=100, x1=140, y1=112, page_number=1)),
                    TextSpan(text="Highlighted", font_size=10.0, bbox=BoundingBox(x0=150, y0=100, x1=240, y1=112, page_number=1)),
                    TextSpan(text="2", font_size=7.0, bbox=BoundingBox(x0=245, y0=98, x1=252, y1=106, page_number=1)),  # superscript
                    TextSpan(text="subscrip-", font_size=10.0, bbox=BoundingBox(x0=300, y0=100, x1=360, y1=112, page_number=1)),  # tab gap from 252->300
                ],
            ),
            CanonicalBlock(
                id="l2",
                text="tion continues here.",
                formatting=TextFormatting(font_size=10.0),
                bbox=BoundingBox(x0=44, y0=116, x1=220, y1=128, page_number=1),
                spans=[
                    TextSpan(text="tion continues here.", font_size=10.0, bbox=BoundingBox(x0=44, y0=116, x1=220, y1=128, page_number=1)),
                ],
            ),
            CanonicalBlock(
                id="l3",
                text="Centered Footer Note",
                formatting=TextFormatting(font_size=10.0, bold=True),
                bbox=BoundingBox(x0=200, y0=160, x1=395, y1=172, page_number=1),
            ),
        ],
    )

    ParagraphMerger.merge_pages([page])
    assert len(page.blocks) == 2
    merged_para = page.blocks[0]
    assert "subscription continues here." in merged_para.text
    assert merged_para.spans[0].underline is True
    assert merged_para.spans[1].highlight_color == "#FEF08A"
    assert merged_para.spans[2].superscript is True
    assert merged_para.spans[3].tab_stop == 300.0
    assert merged_para.align in ("left", "justify")
    assert page.blocks[1].align == "center"
    assert page.blocks[1].space_before == 32.0


def test_weighted_heading_scorer_and_guards():
    blocks = [
        CanonicalBlock(
            id="b_body",
            text="This agreement governs all enterprise subscriptions and renewals for Customer across regions.",
            formatting=TextFormatting(font_size=10.0),
        ),
        CanonicalBlock(
            id="b_frag",
            text="section are void.",
            formatting=TextFormatting(font_size=10.0, bold=True),
        ),
        CanonicalBlock(
            id="b_prose_dot",
            text="Customer agrees to these terms.",
            formatting=TextFormatting(font_size=10.0, bold=True),
        ),
        CanonicalBlock(
            id="b_hdg",
            text="Data Processing Addendum",
            formatting=TextFormatting(font_size=13.0, bold=True),
            space_before=14.0,
        ),
        CanonicalBlock(
            id="b_toc_hdg",
            text="Governing Law",
            formatting=TextFormatting(font_size=10.5, bold=False),
        ),
    ]

    HeadingDetector.apply(blocks, toc=[TocEntry(title="Governing Law", level=2, page_number=3)])
    assert blocks[1].block_type == CanonicalBlockType.PARAGRAPH  # lowercase fragment rejected
    assert blocks[2].block_type == CanonicalBlockType.PARAGRAPH  # sentence verb + period rejected
    assert blocks[3].block_type == CanonicalBlockType.HEADING
    assert blocks[4].block_type == CanonicalBlockType.HEADING  # TOC match + short length
