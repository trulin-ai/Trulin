"""CSV and TSV Tabular Document Processor."""

from __future__ import annotations

import csv
import io
import time
from typing import List, Optional

from app.ingestion.document_engine.base_processor import BaseDocumentProcessor
from app.ingestion.document_engine.processors._utils import decode_text_bytes, infer_title, sha256_hex
from app.ingestion.document_engine.schema import (
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    CanonicalPage,
    CanonicalTable,
    DocumentFormat,
    DocumentMetadata,
    ProcessingInfo,
)


class CsvProcessor(BaseDocumentProcessor):
    processor_name = "CsvProcessor"
    processor_version = "1.0.0"
    supported_formats = (DocumentFormat.CSV, DocumentFormat.TSV)
    supported_extensions = (".csv", ".tsv")

    def detect_format(self, filename: str, raw_bytes: Optional[bytes] = None) -> DocumentFormat:
        return DocumentFormat.TSV if (filename or "").lower().endswith(".tsv") else DocumentFormat.CSV

    def _parse_rows(self, raw_bytes: bytes, filename: str) -> tuple[List[str], List[List[str]], str, str]:
        decoded, enc = decode_text_bytes(raw_bytes)
        delimiter = "\t" if filename.lower().endswith(".tsv") else ","
        if delimiter == "," and decoded:
            try:
                dialect = csv.Sniffer().sniff(decoded[:2048], delimiters=",;\t|")
                delimiter = dialect.delimiter
            except Exception:
                pass
        reader = csv.reader(io.StringIO(decoded), delimiter=delimiter)
        all_rows = [
            [c.strip() for c in row]
            for row in reader
            if any(c.strip() for c in row)
        ]
        if not all_rows:
            return [], [], delimiter, enc
        headers = all_rows[0]
        body_rows: List[List[str]] = []
        for r in all_rows[1:]:
            row_norm = list(r)
            if len(row_norm) < len(headers):
                row_norm.extend([""] * (len(headers) - len(row_norm)))
            body_rows.append(row_norm[: len(headers)])
        return headers, body_rows, delimiter, enc

    def extract_tables(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalTable]:
        headers, rows, _, _ = self._parse_rows(raw_bytes, filename)
        if not headers and not rows:
            return []
        return [CanonicalTable(id="tbl_csv_1", page_number=1, headers=headers, rows=rows)]

    def extract_structure(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalBlock]:
        headers, rows, delimiter, enc = self._parse_rows(raw_bytes, filename)
        if not headers and not rows:
            return []
        return [
            CanonicalBlock(
                id="blk_csv_1",
                block_type=CanonicalBlockType.TABLE,
                text=" | ".join(headers),
                page_number=1,
                table_data={"headers": headers, "rows": rows},
                metadata={"delimiter": delimiter, "encoding": enc, "row_count": len(rows)},
            )
        ]

    def extract_content(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> str:
        headers, rows, _, _ = self._parse_rows(raw_bytes, filename)
        if not headers:
            return ""
        lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
        for r in rows[:500]:
            lines.append("| " + " | ".join(r) + " |")
        return "\n".join(lines)

    def generate_canonical_document(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None, document_id: Optional[str] = None
    ) -> CanonicalDocument:
        t0 = time.perf_counter()
        fmt = self.detect_format(filename, raw_bytes)
        headers, rows, delimiter, enc = self._parse_rows(raw_bytes, filename)
        blocks = self.extract_structure(raw_bytes, filename, title)
        tables = [CanonicalTable(id="tbl_csv_1", page_number=1, headers=headers, rows=rows)] if headers else []
        meta = DocumentMetadata(
            title=infer_title(filename, title),
            source_filename=filename,
            mime_type="text/tab-separated-values" if fmt == DocumentFormat.TSV else "text/csv",
            page_count=1 if blocks else 0,
            content_hash=sha256_hex(raw_bytes),
            file_size_bytes=len(raw_bytes),
            extra={"delimiter": delimiter, "encoding": enc, "row_count": len(rows), "column_count": len(headers)},
        )
        return CanonicalDocument(
            document_id=document_id,
            document_type=fmt.value,
            metadata=meta,
            pages=[CanonicalPage(page_number=1, text=self.extract_content(raw_bytes, filename, title), blocks=blocks)] if blocks else [],
            structure=blocks,
            tables=tables,
            processing=ProcessingInfo(
                processor_name=self.processor_name,
                processor_version=self.processor_version,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            ),
        )
