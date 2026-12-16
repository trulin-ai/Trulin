"""Markdown (.md, .markdown) Document Processor."""

from __future__ import annotations

import re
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


class MarkdownProcessor(BaseDocumentProcessor):
    processor_name = "MarkdownProcessor"
    processor_version = "1.0.0"
    supported_formats = (DocumentFormat.MD,)
    supported_extensions = (".md", ".markdown")

    def extract_content(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> str:
        text, _ = decode_text_bytes(raw_bytes)
        return text.replace("\x00", "").strip()

    def extract_structure(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalBlock]:
        text = self.extract_content(raw_bytes, filename, title)
        if not text:
            return []
        lines = text.splitlines()
        blocks: List[CanonicalBlock] = []
        i = 0
        blk_idx = 0
        heading_stack: List[tuple[int, str]] = []

        while i < len(lines):
            trimmed = lines[i].strip()
            if not trimmed:
                i += 1
                continue

            if trimmed.startswith("```"):
                code_lines = []
                i += 1
                while i < len(lines) and not lines[i].strip().startswith("```"):
                    code_lines.append(lines[i])
                    i += 1
                if i < len(lines):
                    i += 1
                blk_idx += 1
                parent_id = heading_stack[-1][1] if heading_stack else None
                blocks.append(
                    CanonicalBlock(
                        id=f"blk_md_{blk_idx}",
                        block_type=CanonicalBlockType.CODE_BLOCK,
                        text="\n".join(code_lines),
                        parent_id=parent_id,
                        page_number=1,
                    )
                )
                continue

            h_match = re.match(r"^(#{1,6})\s+(.+)$", trimmed)
            if h_match:
                lvl = len(h_match.group(1))
                htext = h_match.group(2).strip()
                while heading_stack and heading_stack[-1][0] >= lvl:
                    heading_stack.pop()
                parent_id = heading_stack[-1][1] if heading_stack else None
                blk_idx += 1
                bid = f"blk_md_{blk_idx}"
                blocks.append(
                    CanonicalBlock(
                        id=bid,
                        block_type=CanonicalBlockType.HEADING,
                        text=htext,
                        heading_level=lvl,
                        parent_id=parent_id,
                        page_number=1,
                    )
                )
                heading_stack.append((lvl, bid))
                i += 1
                continue

            if trimmed.startswith("|") and i + 1 < len(lines) and re.match(r"^\|?[\s:\-]+\|", lines[i + 1].strip()):
                parse_row = lambda r: [c.strip() for c in r.strip().strip("|").split("|")]
                headers = parse_row(trimmed)
                i += 2
                rows = []
                while i < len(lines) and lines[i].strip().startswith("|"):
                    rows.append(parse_row(lines[i]))
                    i += 1
                blk_idx += 1
                parent_id = heading_stack[-1][1] if heading_stack else None
                blocks.append(
                    CanonicalBlock(
                        id=f"blk_md_{blk_idx}",
                        block_type=CanonicalBlockType.TABLE,
                        text=" | ".join(headers),
                        parent_id=parent_id,
                        page_number=1,
                        table_data={"headers": headers, "rows": rows},
                    )
                )
                continue

            list_match = re.match(r"^(\s*)([-*+]|\d+\.)\s+(.+)$", lines[i])
            if list_match:
                indent_spaces = len(list_match.group(1))
                marker = list_match.group(2)
                is_ordered = marker.endswith(".")
                blk_idx += 1
                parent_id = heading_stack[-1][1] if heading_stack else None
                blocks.append(
                    CanonicalBlock(
                        id=f"blk_md_{blk_idx}",
                        block_type=CanonicalBlockType.LIST_ITEM,
                        text=list_match.group(3).strip(),
                        list_type="numbered" if is_ordered else "bullet",
                        section_number=marker if is_ordered else None,
                        indentation=indent_spaces // 2,
                        parent_id=parent_id,
                        page_number=1,
                    )
                )
                i += 1
                continue

            p_lines = []
            while i < len(lines) and lines[i].strip() and not re.match(r"^(#{1,6}\s|```|\s*[-*+]\s|\s*\d+\.\s|\|)", lines[i]):
                p_lines.append(lines[i].strip())
                i += 1
            blk_idx += 1
            parent_id = heading_stack[-1][1] if heading_stack else None
            blocks.append(
                CanonicalBlock(
                    id=f"blk_md_{blk_idx}",
                    block_type=CanonicalBlockType.PARAGRAPH,
                    text=" ".join(p_lines),
                    parent_id=parent_id,
                    page_number=1,
                )
            )

        return blocks

    def extract_tables(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalTable]:
        blocks = self.extract_structure(raw_bytes, filename, title)
        tables: List[CanonicalTable] = []
        for idx, b in enumerate(blocks, start=1):
            if b.block_type == CanonicalBlockType.TABLE and b.table_data:
                tables.append(
                    CanonicalTable(
                        id=f"tbl_md_{idx}",
                        page_number=1,
                        headers=b.table_data.get("headers") or [],
                        rows=b.table_data.get("rows") or [],
                    )
                )
        return tables

    def generate_canonical_document(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None, document_id: Optional[str] = None
    ) -> CanonicalDocument:
        t0 = time.perf_counter()
        blocks = self.extract_structure(raw_bytes, filename, title)
        tables = [
            CanonicalTable(
                id=f"tbl_md_{i}",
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
            mime_type="text/markdown",
            page_count=1 if blocks else 0,
            content_hash=sha256_hex(raw_bytes),
            file_size_bytes=len(raw_bytes),
        )
        return CanonicalDocument(
            document_id=document_id,
            document_type=DocumentFormat.MD.value,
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
