"""Unit tests for Task 5: CanonicalDocument Exporters (PDF, DOCX, HTML)."""

import io
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import docx
from pypdf import PdfReader

from app.ingestion.document_engine import (
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    DocumentFormat,
    DocumentMetadata,
)
from app.ingestion.document_engine.exporters import DocxExporter, HtmlExporter, PdfExporter


def _sample_doc() -> CanonicalDocument:
    return CanonicalDocument(
        document_id="doc-exp-1",
        document_type=DocumentFormat.PDF.value,
        metadata=DocumentMetadata(title="Governance Policy", source_filename="gov.pdf", page_count=1),
        structure=[
            CanonicalBlock(id="h1", block_type=CanonicalBlockType.HEADING, text="1. Scope", heading_level=2),
            CanonicalBlock(id="p1", block_type=CanonicalBlockType.PARAGRAPH, text="Applies to all enterprise users."),
            CanonicalBlock(id="l1", block_type=CanonicalBlockType.LIST_ITEM, text="Zero external AI APIs", list_type="bullet"),
            CanonicalBlock(
                id="t1",
                block_type=CanonicalBlockType.TABLE,
                table_data={"headers": ["Control", "Status"], "rows": [["Local OCR", "Active"]]},
            ),
        ],
    )


def test_html_exporter():
    html_bytes = HtmlExporter.export(_sample_doc())
    html_str = html_bytes.decode("utf-8")
    assert "<!DOCTYPE html>" in html_str
    assert "<h1>Governance Policy</h1>" in html_str
    assert "<h2>1. Scope</h2>" in html_str
    assert "<th>Control</th>" in html_str
    assert "<td>Active</td>" in html_str


def test_docx_exporter():
    docx_bytes = DocxExporter.export(_sample_doc())
    loaded = docx.Document(io.BytesIO(docx_bytes))
    texts = [p.text for p in loaded.paragraphs if p.text]
    assert "Governance Policy" in texts
    assert "1. Scope" in texts
    assert "Applies to all enterprise users." in texts
    assert len(loaded.tables) == 1
    assert loaded.tables[0].cell(0, 0).text == "Control"


def test_pdf_exporter():
    pdf_bytes = PdfExporter.export(_sample_doc())
    reader = PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) >= 1
    txt = reader.pages[0].extract_text()
    assert "Governance Policy" in txt
    assert "Page 1 of" in txt
