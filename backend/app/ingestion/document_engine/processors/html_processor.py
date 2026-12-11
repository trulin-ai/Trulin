"""HTML Document Processor with unsafe-tag sanitization and semantic DOM extraction."""

from __future__ import annotations

import time
from html.parser import HTMLParser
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


class _SemanticHtmlParser(HTMLParser):
    UNSAFE_TAGS = {"script", "style", "iframe", "object", "embed", "noscript", "head", "meta", "link"}

    def __init__(self) -> None:
        super().__init__()
        self.blocks: List[CanonicalBlock] = []
        self._skip_depth = 0
        self._buf: List[str] = []
        self._active_heading_level: Optional[int] = None
        self._in_list_item = False
        self._in_quote = False
        self._in_table = False
        self._table_rows: List[List[str]] = []
        self._current_row: List[str] = []
        self._in_cell = False
        self._idx = 0

    def _flush_text(self, btype: CanonicalBlockType, heading_level: Optional[int] = None) -> None:
        txt = " ".join("".join(self._buf).split()).strip()
        self._buf = []
        if not txt:
            return
        self._idx += 1
        self.blocks.append(
            CanonicalBlock(
                id=f"blk_html_{self._idx}",
                block_type=btype,
                text=txt,
                heading_level=heading_level,
                page_number=1,
            )
        )

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t in self.UNSAFE_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._flush_text(CanonicalBlockType.PARAGRAPH)
            self._active_heading_level = int(t[1])
        elif t == "p":
            self._flush_text(CanonicalBlockType.PARAGRAPH)
        elif t == "li":
            self._flush_text(CanonicalBlockType.PARAGRAPH)
            self._in_list_item = True
        elif t == "blockquote":
            self._flush_text(CanonicalBlockType.PARAGRAPH)
            self._in_quote = True
        elif t == "table":
            self._flush_text(CanonicalBlockType.PARAGRAPH)
            self._in_table = True
            self._table_rows = []
        elif t == "tr" and self._in_table:
            self._current_row = []
        elif t in {"td", "th"} and self._in_table:
            self._in_cell = True
            self._buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.UNSAFE_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._flush_text(CanonicalBlockType.HEADING, heading_level=self._active_heading_level or 2)
            self._active_heading_level = None
        elif t == "p":
            self._flush_text(CanonicalBlockType.PARAGRAPH)
        elif t == "li":
            self._flush_text(CanonicalBlockType.LIST_ITEM)
            self._in_list_item = False
        elif t == "blockquote":
            self._flush_text(CanonicalBlockType.QUOTE)
            self._in_quote = False
        elif t in {"td", "th"} and self._in_cell:
            cell_txt = " ".join("".join(self._buf).split()).strip()
            self._buf = []
            self._current_row.append(cell_txt)
            self._in_cell = False
        elif t == "tr" and self._in_table and self._current_row:
            self._table_rows.append(self._current_row)
            self._current_row = []
        elif t == "table" and self._in_table:
            self._in_table = False
            if self._table_rows:
                hdrs = self._table_rows[0]
                rows = self._table_rows[1:]
                self._idx += 1
                self.blocks.append(
                    CanonicalBlock(
                        id=f"blk_html_{self._idx}",
                        block_type=CanonicalBlockType.TABLE,
                        text=" | ".join(hdrs),
                        page_number=1,
                        table_data={"headers": hdrs, "rows": rows},
                    )
                )
            self._table_rows = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        self._buf.append(data)

    def finalize(self) -> List[CanonicalBlock]:
        self._flush_text(CanonicalBlockType.PARAGRAPH)
        return self.blocks


class HtmlProcessor(BaseDocumentProcessor):
    processor_name = "HtmlProcessor"
    processor_version = "1.0.0"
    supported_formats = (DocumentFormat.HTML,)
    supported_extensions = (".html", ".htm", ".xhtml")

    def extract_structure(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalBlock]:
        html_str, _ = decode_text_bytes(raw_bytes)
        parser = _SemanticHtmlParser()
        parser.feed(html_str)
        parser.close()
        return parser.finalize()

    def extract_content(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> str:
        blocks = self.extract_structure(raw_bytes, filename, title)
        return "\n\n".join(b.text for b in blocks if b.text)

    def extract_tables(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalTable]:
        blocks = self.extract_structure(raw_bytes, filename, title)
        return [
            CanonicalTable(
                id=f"tbl_html_{i}",
                page_number=1,
                headers=b.table_data.get("headers") or [],
                rows=b.table_data.get("rows") or [],
            )
            for i, b in enumerate(blocks, start=1)
            if b.block_type == CanonicalBlockType.TABLE and b.table_data
        ]

    def generate_canonical_document(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None, document_id: Optional[str] = None
    ) -> CanonicalDocument:
        t0 = time.perf_counter()
        blocks = self.extract_structure(raw_bytes, filename, title)
        tables = [
            CanonicalTable(
                id=f"tbl_html_{i}",
                page_number=1,
                headers=b.table_data.get("headers") or [],
                rows=b.table_data.get("rows") or [],
            )
            for i, b in enumerate(blocks, start=1)
            if b.block_type == CanonicalBlockType.TABLE and b.table_data
        ]
        meta = DocumentMetadata(
            title=infer_title(filename, title),
            source_filename=filename,
            mime_type="text/html",
            page_count=1 if blocks else 0,
            content_hash=sha256_hex(raw_bytes),
            file_size_bytes=len(raw_bytes),
        )
        return CanonicalDocument(
            document_id=document_id,
            document_type=DocumentFormat.HTML.value,
            metadata=meta,
            pages=[CanonicalPage(page_number=1, text="\n\n".join(b.text for b in blocks if b.text), blocks=blocks)] if blocks else [],
            structure=blocks,
            tables=tables,
            processing=ProcessingInfo(
                processor_name=self.processor_name,
                processor_version=self.processor_version,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            ),
        )
