"""Unit tests for Step 1: Schema v2.1, Single-Pass PDF Extractor, & (hash, parser_version) Cache."""

import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.ingestion.document_engine import (
    BoundingBox,
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    DocumentFormat,
    DocumentMetadata,
    ProcessingInfo,
    default_processor_registry,
)
import app.ingestion.document_engine.processors  # noqa: F401
from app.ingestion.document_engine.layout_engine.pdf_extractor import (
    PDF_PARSER_VERSION,
    map_to_web_font,
    normalize_ligatures,
)
from app.ingestion.document_engine.schema import (
    CanonicalAnnotation,
    CanonicalFormField,
    CanonicalLink,
    CanonicalPage,
    TextSpan,
    TocEntry,
)
from app.ingestion.document_engine.storage import CanonicalDocumentStore


def test_schema_v2_1_element_catalogue_and_spans():
    span = TextSpan(
        text="Section 1",
        font_family="TimesNewRomanPS-BoldMT",
        web_font=map_to_web_font("TimesNewRomanPS-BoldMT"),
        font_size=12.0,
        bold=True,
        underline=True,
        href="https://example.com",
        bbox=BoundingBox(x0=44, y0=100, x1=120, y1=114, page_number=1),
    )
    blk = CanonicalBlock(
        id="blk_1",
        block_type=CanonicalBlockType.HEADING,
        text="Section 1",
        heading_level=1,
        reading_order=1,
        align="left",
        space_before=12.0,
        space_after=6.0,
        source="pdfplumber",
        spans=[span],
        page_number=1,
    )
    page = CanonicalPage(
        page_number=1,
        width=792.0,
        height=612.0,
        orientation="landscape",
        blocks=[blk],
        links=[CanonicalLink(uri="https://example.com")],
        annotations=[CanonicalAnnotation(content="Reviewed")],
        form_fields=[CanonicalFormField(field_name="Signature", field_type="signature")],
    )
    doc = CanonicalDocument(
        document_type=DocumentFormat.PDF.value,
        metadata=DocumentMetadata(title="Test", source_filename="t.pdf", page_count=1, content_hash="abc"),
        toc=[TocEntry(title="Section 1", level=1, page_number=1, block_id="blk_1")],
        pages=[page],
        structure=[blk],
    )
    assert doc.schema_version == "2.1"
    assert doc.pages[0].orientation == "landscape"
    assert doc.structure[0].spans[0].web_font == "Liberation Serif, Georgia, serif"
    assert doc.toc[0].block_id == "blk_1"


def test_ligatures_and_cache_invalidation_by_hash_and_parser_version():
    assert normalize_ligatures("ﬁnancial ﬂow\u00ad") == "financial flow"

    with tempfile.TemporaryDirectory() as tmp:
        store = CanonicalDocumentStore(base_dir=Path(tmp))
        doc = CanonicalDocument(
            document_type=DocumentFormat.PDF.value,
            metadata=DocumentMetadata(title="EA", source_filename="ea.pdf", content_hash="hash_v1"),
            processing=ProcessingInfo(parser_version="2.1.0"),
        )
        store.save(doc, "doc-cache", version=1)

        assert store.load_if_fresh("doc-cache", content_hash="hash_v1", parser_version="2.1.0") is not None
        assert store.load_if_fresh("doc-cache", content_hash="hash_v2", parser_version="2.1.0") is None
        assert store.load_if_fresh("doc-cache", content_hash="hash_v1", parser_version="2.2.0") is None


def test_enterprise_agreement_single_pass_pdf_triage_and_version():
    ea_path = BACKEND_DIR / "storage" / "uploads" / "84b97e4c-5163-4ea7-81f1-78166b4d4fca.pdf"
    if not ea_path.exists():
        return
    ea_doc = default_processor_registry.process(ea_path.read_bytes(), "Enterprise Agreement.pdf")
    assert ea_doc.processing.parser_version == PDF_PARSER_VERSION
    assert ea_doc.pages[0].orientation == "portrait"
    assert all(b.reading_order >= 1 for b in ea_doc.structure)
