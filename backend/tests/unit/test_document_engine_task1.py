"""Unit tests for Task 1: Universal Document Engine Architecture & Canonical Schema."""

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.ingestion.document_engine import (
    BaseDocumentProcessor,
    BoundingBox,
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    DocumentFormat,
    DocumentMetadata,
    ProcessorRegistry,
    TextFormatting,
    UnsupportedOperationError,
    detect_document_format,
)


class _DummyTextProcessor(BaseDocumentProcessor):
    processor_name = "DummyTextProcessor"
    processor_version = "1.0.0"
    supported_formats = (DocumentFormat.TXT,)
    supported_extensions = (".txt",)

    def extract_content(self, raw_bytes: bytes, filename: str, title=None) -> str:
        return raw_bytes.decode("utf-8", errors="replace").strip()

    def extract_structure(self, raw_bytes: bytes, filename: str, title=None):
        text = self.extract_content(raw_bytes, filename, title)
        return [
            CanonicalBlock(
                id="blk_1",
                block_type=CanonicalBlockType.PARAGRAPH,
                text=text,
                page_number=1,
            )
        ]

    def generate_canonical_document(self, raw_bytes: bytes, filename: str, title=None, document_id=None) -> CanonicalDocument:
        meta = self.extract_metadata(raw_bytes, filename, title)
        blocks = self.extract_structure(raw_bytes, filename, title)
        return CanonicalDocument(
            document_id=document_id,
            document_type=DocumentFormat.TXT.value,
            metadata=meta,
            structure=blocks,
        )


def test_detect_document_format_magic_bytes_and_extensions():
    assert detect_document_format("contract.bin", b"%PDF-1.7\n...") == DocumentFormat.PDF
    assert detect_document_format("notes.bin", b"{\\rtf1\\ansi...") == DocumentFormat.RTF
    assert detect_document_format("scan.bin", b"\x89PNG\r\n\x1a\n...") == DocumentFormat.IMAGE
    assert detect_document_format("scan.bin", b"\xff\xd8\xff\xe0...") == DocumentFormat.IMAGE
    assert detect_document_format("scan.tif", b"II*\x00...") == DocumentFormat.IMAGE
    assert detect_document_format("legacy.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1...") == DocumentFormat.DOC
    assert detect_document_format("legacy.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1...") == DocumentFormat.XLS
    assert detect_document_format("legacy.ppt", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1...") == DocumentFormat.PPT
    assert detect_document_format("modern.docx", b"PK\x03\x04...") == DocumentFormat.DOCX
    assert detect_document_format("modern.xlsx", b"PK\x03\x04...") == DocumentFormat.XLSX
    assert detect_document_format("modern.pptx", b"PK\x03\x04...") == DocumentFormat.PPTX
    assert detect_document_format("sheet.csv", b"a,b,c\n1,2,3") == DocumentFormat.CSV
    assert detect_document_format("readme.md", b"# Hello") == DocumentFormat.MD
    assert detect_document_format("page.html", b"<!DOCTYPE html><html></html>") == DocumentFormat.HTML
    assert detect_document_format("plain.txt", b"hello") == DocumentFormat.TXT
    assert detect_document_format("unknown.xyz", b"12345") == DocumentFormat.UNKNOWN


def test_canonical_document_schema_and_markdown_rendering():
    doc = CanonicalDocument(
        document_id="doc-123",
        document_type=DocumentFormat.PDF.value,
        metadata=DocumentMetadata(title="Enterprise Agreement", source_filename="ea.pdf", page_count=1),
        structure=[
            CanonicalBlock(
                id="blk_h1",
                block_type=CanonicalBlockType.HEADING,
                text="1. Definitions",
                heading_level=2,
                section_number="1",
                page_number=1,
                formatting=TextFormatting(font_size=12.0, bold=True),
                bbox=BoundingBox(x0=44, y0=700, x1=300, y1=720, page_number=1),
            ),
            CanonicalBlock(
                id="blk_p1",
                block_type=CanonicalBlockType.PARAGRAPH,
                text="Customer means the entity.",
                parent_id="blk_h1",
                page_number=1,
            ),
            CanonicalBlock(
                id="blk_t1",
                block_type=CanonicalBlockType.TABLE,
                page_number=1,
                table_data={"headers": ["Term", "Meaning"], "rows": [["Day", "Calendar day"]]},
            ),
        ],
    )
    payload = doc.model_dump()
    assert payload["schema_version"] in ("2.0", "2.1")
    assert len(payload["structure"]) == 3
    md = doc.to_markdown()
    assert "# Enterprise Agreement" in md
    assert "## 1. Definitions" in md
    assert "| Term | Meaning |" in md


def test_processor_registry_and_explicit_unsupported_operations():
    registry = ProcessorRegistry()
    proc = _DummyTextProcessor()
    registry.register(proc)

    assert DocumentFormat.TXT in registry.list_supported_formats()
    assert registry.get_processor("sample.txt", b"hello") is proc
    assert registry.get_processor("sample.pdf", b"%PDF-1.4") is None

    res = registry.process(b"Policy rule 1", "policy.txt", document_id="d1")
    assert res.document_id == "d1"
    assert res.metadata.title == "policy"
    assert res.structure[0].text == "Policy rule 1"

    with pytest.raises(UnsupportedOperationError):
        proc.extract_tables(b"Policy rule 1", "policy.txt")
    with pytest.raises(UnsupportedOperationError):
        proc.extract_images(b"Policy rule 1", "policy.txt")
    with pytest.raises(UnsupportedOperationError):
        proc.extract_formatting(b"Policy rule 1", "policy.txt")

    empty_check = proc.validate_file("empty.txt", b"")
    assert not empty_check.valid
    assert empty_check.errors
