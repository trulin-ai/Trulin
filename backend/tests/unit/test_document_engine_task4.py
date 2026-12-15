"""Unit tests for Task 4: Table Detection, Quality Validation, & Versioned Canonical Storage."""

import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.ingestion.document_engine import (
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    CanonicalPage,
    CanonicalTable,
    DocumentFormat,
    DocumentMetadata,
)
from app.ingestion.document_engine.layout_engine import DocumentQualityValidator, TableDetector
from app.ingestion.document_engine.storage import CanonicalDocumentStore


def test_pipe_table_detection_and_quality_validator():
    pages = [
        CanonicalPage(
            page_number=1,
            blocks=[
                CanonicalBlock(
                    id="blk_t1",
                    text="| Plan | SLA |\n| --- | --- |\n| Enterprise | 99.9% |\n| Standard | 99.5% |",
                    page_number=1,
                )
            ],
        )
    ]
    tables = TableDetector.detect_pipe_tables_in_pages(pages)
    assert len(tables) == 1
    assert tables[0].headers == ["Plan", "SLA"]
    assert tables[0].rows == [["Enterprise", "99.9%"], ["Standard", "99.5%"]]
    assert pages[0].blocks[0].block_type == CanonicalBlockType.TABLE

    doc = CanonicalDocument(
        document_id="d-val",
        document_type=DocumentFormat.PDF.value,
        metadata=DocumentMetadata(title="SLA Doc", source_filename="sla.pdf", page_count=2),
        pages=pages,
        structure=pages[0].blocks,
        tables=[CanonicalTable(id="t_bad", headers=["A", "B"], rows=[["OnlyOneCol"]])],
    )
    validated = DocumentQualityValidator.validate(doc)
    assert any("column count mismatch" in w for w in validated.processing.warnings)
    assert any("no detected headings" in w for w in validated.processing.warnings)
    assert validated.tables[0].confidence <= 0.8


def test_canonical_document_store_versioning():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = CanonicalDocumentStore(base_dir=Path(tmpdir))
        doc_v1 = CanonicalDocument(
            document_type=DocumentFormat.TXT.value,
            metadata=DocumentMetadata(title="Policy", source_filename="p.txt", page_count=1),
            structure=[CanonicalBlock(id="b1", text="Version 1 text", page_number=1)],
        )
        store.save(doc_v1, "doc-1", version=1)

        doc_v2 = CanonicalDocument(
            document_type=DocumentFormat.TXT.value,
            metadata=DocumentMetadata(title="Policy", source_filename="p.txt", page_count=1),
            structure=[CanonicalBlock(id="b1", text="Version 2 edited text", page_number=1)],
        )
        store.save(doc_v2, "doc-1", version=2)

        assert store.list_versions("doc-1") == [1, 2]
        assert store.load("doc-1", version=1).structure[0].text == "Version 1 text"
        assert store.load("doc-1", version=2).structure[0].text == "Version 2 edited text"
        assert store.load("doc-1").structure[0].text == "Version 2 edited text"


def test_spatial_layout_table_preservation_in_pdf_extractor():
    from app.ingestion.document_engine.layout_engine.header_footer import HeaderFooterDetector
    from app.ingestion.document_engine.layout_engine.pdf_extractor import SinglePassPdfExtractor

    layout_text = (
        "1. Policy Overview\n\n"
        "Topic                       Summary                          Window\n"
        "Standard items              Original packaging required      30 days\n"
        "Digital downloads           Non-refundable after download    0 days\n\n"
        "Acme Corp Handbook v1.0 Page 2\n"
    )
    blocks = SinglePassPdfExtractor._split_layout_blocks(layout_text)
    page_blocks = [
        CanonicalBlock(id=f"b_{i}", text=b, page_number=1, reading_order=i)
        for i, b in enumerate(blocks, start=1)
    ]
    pages = [CanonicalPage(page_number=1, text=layout_text, blocks=page_blocks)]
    _, footers = HeaderFooterDetector.separate(pages)
    tables = TableDetector.detect_pipe_tables_in_pages(pages)

    assert len(tables) == 1
    assert tables[0].headers == ["Topic", "Summary", "Window"]
    assert len(tables[0].rows) == 2
    assert any(b.block_type == CanonicalBlockType.TABLE for b in pages[0].blocks)
    assert any("Page 2" in f for f in footers)


def test_pdf_export_renders_structured_table_grid():
    import io
    import pypdf
    from app.api.v1.documents import _build_pdf_bytes_from_document

    md_content = (
        "# Service Policy\n\n"
        "| Category | Condition | Timeline |\n"
        "| --- | --- | --- |\n"
        "| Hardware | Unopened box with receipt | 30 days |\n"
        "| Software | License key unused | 14 days |\n"
    )
    pdf_bytes = _build_pdf_bytes_from_document("Service Policy", "DOC-1", md_content)
    assert pdf_bytes.startswith(b"%PDF-1.4")
    # Verify table cell borders and header shading are emitted in stream
    assert b"re f" in pdf_bytes
    assert b"re S" in pdf_bytes

    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) >= 1
    extracted = reader.pages[0].extract_text() or ""
    assert "Category" in extracted
    assert "Hardware" in extracted
    assert "30 days" in extracted
