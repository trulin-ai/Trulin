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
