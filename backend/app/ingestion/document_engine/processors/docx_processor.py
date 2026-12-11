"""DOCX (.docx) Document Processor using python-docx."""

from __future__ import annotations

import io
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from app.ingestion.document_engine.base_processor import BaseDocumentProcessor
from app.ingestion.document_engine.processors._utils import infer_title, sha256_hex
from app.ingestion.document_engine.schema import (
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    CanonicalImage,
    CanonicalPage,
    CanonicalTable,
    DocumentFormat,
    DocumentMetadata,
    ProcessingInfo,
    TextFormatting,
)


class DocxProcessor(BaseDocumentProcessor):
    processor_name = "DocxProcessor"
    processor_version = "1.0.0"
    supported_formats = (DocumentFormat.DOCX,)
    supported_extensions = (".docx",)

    @staticmethod
    def _parse_docx(raw_bytes: bytes):
        import docx
        from docx.oxml.ns import qn
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        doc = docx.Document(io.BytesIO(raw_bytes))
        blocks: List[CanonicalBlock] = []
        tables: List[CanonicalTable] = []
        images: List[CanonicalImage] = []
        headers_text: List[str] = []
        footers_text: List[str] = []
        heading_stack: List[Tuple[int, str]] = []
        blk_idx = 0
        tbl_idx = 0
        page_num = 1

        # Headers & footers
        for sec in doc.sections:
            for p in sec.header.paragraphs:
                t = p.text.strip()
                if t and t not in headers_text:
                    headers_text.append(t)
            for p in sec.footer.paragraphs:
                t = p.text.strip()
                if t and t not in footers_text:
                    footers_text.append(t)

        # Embedded images
        for idx_rel, rel in enumerate(doc.part.rels.values(), start=1):
            if "image" in (rel.reltype or ""):
                part = rel.target_part
                images.append(
                    CanonicalImage(
                        id=f"img_docx_{idx_rel}",
                        mime_type=getattr(part, "content_type", None),
                    )
                )

        # Iterate body elements in document order
        for child in doc.element.body.iterchildren():
            tag = child.tag.split("}")[-1]
            if tag == "p":
                para = Paragraph(child, doc)
                # Detect explicit page breaks
                if child.findall(f".//{qn('w:br')}[@{qn('w:type')}='page']"):
                    page_num += 1
                    blk_idx += 1
                    blocks.append(
                        CanonicalBlock(
                            id=f"blk_docx_{blk_idx}",
                            block_type=CanonicalBlockType.PAGE_BREAK,
                            page_number=page_num,
                        )
                    )
                text = para.text.strip()
                if not text:
                    continue

                style_name = (para.style.name if para.style else "") or ""
                runs = para.runs
                bold = any(bool(r.bold) for r in runs) if runs else False
                italic = any(bool(r.italic) for r in runs) if runs else False
                underline = any(bool(r.underline) for r in runs) if runs else False
                font_size = next((r.font.size.pt for r in runs if r.font and r.font.size), None)
                font_family = next((r.font.name for r in runs if r.font and r.font.name), None)
                align = str(para.alignment).split(".")[-1].lower() if para.alignment else None
                fmt = TextFormatting(
                    font_family=font_family,
                    font_size=font_size,
                    bold=bold,
                    italic=italic,
                    underline=underline,
                    alignment=align,
                )

                h_match = re.match(r"Heading\s*(\d+)", style_name, re.IGNORECASE)
                is_list = bool(child.find(f".//{qn('w:numPr')}") or "list" in style_name.lower())
                if h_match or style_name.lower() == "title":
                    lvl = 1 if style_name.lower() == "title" else min(6, int(h_match.group(1)))
                    while heading_stack and heading_stack[-1][0] >= lvl:
                        heading_stack.pop()
                    parent_id = heading_stack[-1][1] if heading_stack else None
                    blk_idx += 1
                    bid = f"blk_docx_{blk_idx}"
                    blocks.append(
                        CanonicalBlock(
                            id=bid,
                            block_type=CanonicalBlockType.HEADING,
                            text=text,
                            heading_level=lvl,
                            parent_id=parent_id,
                            formatting=fmt,
                            page_number=page_num,
                        )
                    )
                    heading_stack.append((lvl, bid))
                elif is_list:
                    blk_idx += 1
                    parent_id = heading_stack[-1][1] if heading_stack else None
                    ilvl_el = child.find(f".//{qn('w:ilvl')}")
                    indent = int(ilvl_el.get(qn("w:val"), "0")) if ilvl_el is not None else 0
                    blocks.append(
                        CanonicalBlock(
                            id=f"blk_docx_{blk_idx}",
                            block_type=CanonicalBlockType.LIST_ITEM,
                            text=text,
                            list_type="numbered" if "number" in style_name.lower() else "bullet",
                            indentation=indent,
                            parent_id=parent_id,
                            formatting=fmt,
                            page_number=page_num,
                        )
                    )
                else:
                    blk_idx += 1
                    parent_id = heading_stack[-1][1] if heading_stack else None
                    blocks.append(
                        CanonicalBlock(
                            id=f"blk_docx_{blk_idx}",
                            block_type=CanonicalBlockType.PARAGRAPH,
                            text=text,
                            parent_id=parent_id,
                            formatting=fmt,
                            page_number=page_num,
                        )
                    )
            elif tag == "tbl":
                tbl = Table(child, doc)
                all_rows = [[re.sub(r"\s+", " ", c.text).strip() for c in row.cells] for row in tbl.rows]
                if not all_rows:
                    continue
                hdrs = all_rows[0]
                body = all_rows[1:]
                tbl_idx += 1
                blk_idx += 1
                parent_id = heading_stack[-1][1] if heading_stack else None
                tables.append(CanonicalTable(id=f"tbl_docx_{tbl_idx}", page_number=page_num, headers=hdrs, rows=body))
                blocks.append(
                    CanonicalBlock(
                        id=f"blk_docx_{blk_idx}",
                        block_type=CanonicalBlockType.TABLE,
                        text=" | ".join(hdrs),
                        parent_id=parent_id,
                        page_number=page_num,
                        table_data={"headers": hdrs, "rows": body},
                    )
                )

        core = doc.core_properties
        return blocks, tables, images, headers_text, footers_text, page_num, getattr(core, "author", None), getattr(core, "title", None)

    def extract_structure(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalBlock]:
        blocks, *_ = self._parse_docx(raw_bytes)
        return blocks

    def extract_content(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> str:
        blocks = self.extract_structure(raw_bytes, filename, title)
        return "\n\n".join(b.text for b in blocks if b.text)

    def extract_tables(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalTable]:
        _, tables, *_ = self._parse_docx(raw_bytes)
        return tables

    def extract_images(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalImage]:
        _, _, images, *_ = self._parse_docx(raw_bytes)
        return images

    def generate_canonical_document(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None, document_id: Optional[str] = None
    ) -> CanonicalDocument:
        t0 = time.perf_counter()
        blocks, tables, images, headers, footers, page_count, author, core_title = self._parse_docx(raw_bytes)
        pages = [
            CanonicalPage(
                page_number=p,
                blocks=[b for b in blocks if b.page_number == p],
                text="\n\n".join(b.text for b in blocks if b.page_number == p and b.text),
                headers=headers,
                footers=footers,
            )
            for p in range(1, page_count + 1)
        ]
        meta = DocumentMetadata(
            title=infer_title(filename, title or core_title),
            source_filename=filename,
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            page_count=page_count,
            author=author,
            content_hash=sha256_hex(raw_bytes),
            file_size_bytes=len(raw_bytes),
        )
        return CanonicalDocument(
            document_id=document_id,
            document_type=DocumentFormat.DOCX.value,
            metadata=meta,
            pages=pages,
            structure=blocks,
            tables=tables,
            images=images,
            processing=ProcessingInfo(
                processor_name=self.processor_name,
                processor_version=self.processor_version,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            ),
        )
