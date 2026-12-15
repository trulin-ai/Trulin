"""PowerPoint (.pptx / .ppt) Presentation Processor."""

from __future__ import annotations

import io
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from typing import List, Optional, Tuple

from app.ingestion.document_engine.base_processor import BaseDocumentProcessor
from app.ingestion.document_engine.processors._utils import convert_via_libreoffice, infer_title, sha256_hex
from app.ingestion.document_engine.schema import (
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    CanonicalTable,
    DocumentFormat,
    DocumentMetadata,
    ProcessingInfo,
)


class PowerPointProcessor(BaseDocumentProcessor):
    processor_name = "PowerPointProcessor"
    processor_version = "1.0.0"
    supported_formats = (DocumentFormat.PPTX, DocumentFormat.PPT)
    supported_extensions = (".pptx", ".ppt")

    def detect_format(self, filename: str, raw_bytes: Optional[bytes] = None) -> DocumentFormat:
        return DocumentFormat.PPT if (filename or "").lower().endswith(".ppt") else DocumentFormat.PPTX

    @staticmethod
    def _parse_pptx_python_pptx(raw_bytes: bytes) -> Tuple[List[CanonicalBlock], List[CanonicalTable], int]:
        from pptx import Presentation

        prs = Presentation(io.BytesIO(raw_bytes))
        blocks: List[CanonicalBlock] = []
        tables: List[CanonicalTable] = []
        tbl_idx = 0

        for s_num, slide in enumerate(prs.slides, start=1):
            slide_title = slide.shapes.title.text.strip() if slide.shapes.title and slide.shapes.title.text else f"Slide {s_num}"
            slide_id = f"blk_slide_{s_num}"
            slide_children: List[str] = []
            blocks.append(
                CanonicalBlock(
                    id=slide_id,
                    block_type=CanonicalBlockType.SLIDE,
                    text=slide_title,
                    slide_number=s_num,
                    metadata={"width": prs.slide_width, "height": prs.slide_height},
                )
            )
            for sh_idx, shape in enumerate(slide.shapes, start=1):
                if shape.has_table:
                    all_rows = [[c.text.strip() for c in r.cells] for r in shape.table.rows]
                    if all_rows:
                        tbl_idx += 1
                        hdrs, body = all_rows[0], all_rows[1:]
                        tables.append(CanonicalTable(id=f"tbl_pptx_{tbl_idx}", slide_number=s_num, headers=hdrs, rows=body))
                        bid = f"blk_s{s_num}_t{tbl_idx}"
                        slide_children.append(bid)
                        blocks.append(
                            CanonicalBlock(
                                id=bid,
                                block_type=CanonicalBlockType.TABLE,
                                text=" | ".join(hdrs),
                                parent_id=slide_id,
                                slide_number=s_num,
                                table_data={"headers": hdrs, "rows": body},
                            )
                        )
                elif shape.has_text_frame:
                    for p_idx, p in enumerate(shape.text_frame.paragraphs, start=1):
                        ptxt = p.text.strip()
                        if not ptxt or ptxt == slide_title:
                            continue
                        bid = f"blk_s{s_num}_sh{sh_idx}_p{p_idx}"
                        slide_children.append(bid)
                        blocks.append(
                            CanonicalBlock(
                                id=bid,
                                block_type=CanonicalBlockType.LIST_ITEM if p.level > 0 else CanonicalBlockType.PARAGRAPH,
                                text=ptxt,
                                parent_id=slide_id,
                                indentation=p.level,
                                slide_number=s_num,
                            )
                        )
            blocks[0 if s_num == 1 else next(i for i, b in enumerate(blocks) if b.id == slide_id)].children_ids = slide_children
        return blocks, tables, len(prs.slides)

    @staticmethod
    def _parse_pptx_zip_fallback(raw_bytes: bytes) -> Tuple[List[CanonicalBlock], List[CanonicalTable], int]:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            slide_files = sorted(
                [f for f in zf.namelist() if f.startswith("ppt/slides/slide") and f.endswith(".xml")],
                key=lambda x: int(re.search(r"\d+", x).group()) if re.search(r"\d+", x) else 0,
            )
            ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
            blocks: List[CanonicalBlock] = []
            for idx, sf in enumerate(slide_files, start=1):
                tree = ET.fromstring(zf.read(sf))
                texts = [t.text.strip() for t in tree.findall(".//a:t", ns) if t.text and t.text.strip()]
                slide_title = texts[0] if texts else f"Slide {idx}"
                slide_id = f"blk_slide_{idx}"
                blocks.append(CanonicalBlock(id=slide_id, block_type=CanonicalBlockType.SLIDE, text=slide_title, slide_number=idx))
                for t_idx, txt in enumerate(texts[1:], start=1):
                    blocks.append(
                        CanonicalBlock(
                            id=f"blk_s{idx}_p{t_idx}",
                            block_type=CanonicalBlockType.PARAGRAPH,
                            text=txt,
                            parent_id=slide_id,
                            slide_number=idx,
                        )
                    )
            return blocks, [], len(slide_files)

    def _extract_deck(self, raw_bytes: bytes, filename: str) -> Tuple[List[CanonicalBlock], List[CanonicalTable], int, List[str]]:
        warnings: List[str] = []
        payload = raw_bytes
        if self.detect_format(filename, raw_bytes) == DocumentFormat.PPT:
            converted = convert_via_libreoffice(raw_bytes, "ppt", "pptx")
            if not converted:
                return [], [], 0, ["Legacy .ppt conversion requires LibreOffice (soffice) installed locally."]
            payload = converted
            warnings.append("Converted legacy .ppt via LibreOffice.")
        try:
            blocks, tables, count = self._parse_pptx_python_pptx(payload)
            return blocks, tables, count, warnings
        except ImportError:
            blocks, tables, count = self._parse_pptx_zip_fallback(payload)
            return blocks, tables, count, warnings

    def extract_structure(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalBlock]:
        blocks, _, _, _ = self._extract_deck(raw_bytes, filename)
        return blocks

    def extract_tables(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalTable]:
        _, tables, _, _ = self._extract_deck(raw_bytes, filename)
        return tables

    def extract_content(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> str:
        blocks = self.extract_structure(raw_bytes, filename, title)
        lines: List[str] = []
        for b in blocks:
            if b.block_type == CanonicalBlockType.SLIDE:
                lines.append(f"## Slide {b.slide_number}: {b.text}")
            elif b.text:
                lines.append(b.text)
        return "\n\n".join(lines)

    def generate_canonical_document(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None, document_id: Optional[str] = None
    ) -> CanonicalDocument:
        t0 = time.perf_counter()
        fmt = self.detect_format(filename, raw_bytes)
        blocks, tables, slide_count, warnings = self._extract_deck(raw_bytes, filename)
        meta = DocumentMetadata(
            title=infer_title(filename, title),
            source_filename=filename,
            mime_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            slide_count=slide_count,
            content_hash=sha256_hex(raw_bytes),
            file_size_bytes=len(raw_bytes),
        )
        return CanonicalDocument(
            document_id=document_id,
            document_type=fmt.value,
            metadata=meta,
            structure=blocks,
            tables=tables,
            processing=ProcessingInfo(
                processor_name=self.processor_name,
                processor_version=self.processor_version,
                status="partial" if warnings and not blocks else "completed",
                warnings=warnings,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            ),
        )
