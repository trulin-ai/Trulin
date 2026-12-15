"""Golden & Final Verification Tests (Step 5/6): Formulas, Code, Bidi, Indic Garble, Overlap, & Real PDFs."""

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.ingestion.document_engine import (
    BoundingBox,
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    CanonicalPage,
    DocumentFormat,
    DocumentMetadata,
    TextFormatting,
    default_processor_registry,
)
import app.ingestion.document_engine.processors  # noqa: F401
from app.ingestion.document_engine.layout_engine import (
    DocumentQualityValidator,
    LanguageAndSpecialBlockAnalyzer,
    PDF_PARSER_VERSION,
)


def test_formula_code_rtl_and_indic_garble_detection():
    pages = [
        CanonicalPage(
            page_number=1,
            text="తెలుగు \ufffd\ufffd broken glyph",
            blocks=[
                CanonicalBlock(
                    id="b_code",
                    text="def verify_policy(x): return True",
                    formatting=TextFormatting(font_family="CourierNewPSMT", font_size=9.5),
                    page_number=1,
                ),
                CanonicalBlock(
                    id="b_math",
                    text="∑ (x_i) ≤ √n",
                    formatting=TextFormatting(font_family="CambriaMath", font_size=10.5),
                    page_number=1,
                ),
                CanonicalBlock(
                    id="b_rtl",
                    text="اتفاقية الترخيص للمؤسسات",
                    page_number=1,
                ),
            ],
        )
    ]
    warnings = LanguageAndSpecialBlockAnalyzer.analyze_pages(pages)
    assert pages[0].metadata.get("needs_ocr_reroute") is True
    assert any("OCR" in w for w in warnings)
    assert pages[0].blocks[0].block_type == CanonicalBlockType.CODE_BLOCK
    assert pages[0].blocks[1].block_type == CanonicalBlockType.FORMULA
    assert pages[0].blocks[2].metadata.get("rtl") is True


def test_overlapping_bbox_detection():
    p1 = CanonicalPage(
        page_number=1,
        blocks=[
            CanonicalBlock(id="b1", text="First", bbox=BoundingBox(x0=40, y0=100, x1=200, y1=140, page_number=1)),
            CanonicalBlock(id="b2", text="Overlap", bbox=BoundingBox(x0=45, y0=105, x1=195, y1=135, page_number=1)),
        ],
    )
    doc = CanonicalDocument(
        document_type=DocumentFormat.PDF.value,
        metadata=DocumentMetadata(title="Overlap", source_filename="o.pdf", page_count=1),
        pages=[p1],
        structure=p1.blocks,
    )
    DocumentQualityValidator.validate(doc)
    assert any("overlapping block bboxes" in w for w in doc.processing.warnings)
    assert p1.blocks[1].confidence <= 0.75


def test_golden_enterprise_agreement_invariants():
    ea_path = BACKEND_DIR / "storage" / "uploads" / "84b97e4c-5163-4ea7-81f1-78166b4d4fca.pdf"
    if not ea_path.exists():
        return
    ea_doc = default_processor_registry.process(ea_path.read_bytes(), "Enterprise Agreement.pdf")
    assert ea_doc.schema_version == "2.1"
    assert ea_doc.processing.parser_version == PDF_PARSER_VERSION
    assert ea_doc.metadata.page_count == 5
    assert all(len(p.text.strip()) > 0 for p in ea_doc.pages)
    assert any(b.block_type == CanonicalBlockType.HEADING for b in ea_doc.structure)
    assert any(b.block_type == CanonicalBlockType.LIST_ITEM for b in ea_doc.structure)
    assert any(p.footers for p in ea_doc.pages)
