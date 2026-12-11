"""PDF Document Processor using PyMuPDF/pdfplumber when available, with pypdf fallback."""

from __future__ import annotations

import io
import re
import time
from typing import List, Optional, Tuple

from app.ingestion.document_engine.base_processor import BaseDocumentProcessor
from app.ingestion.document_engine.processors._utils import infer_title, sha256_hex
from app.ingestion.document_engine.schema import (
    BoundingBox,
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    CanonicalImage,
    CanonicalPage,
    CanonicalTable,
    DocumentFormat,
    DocumentMetadata,
    ProcessingInfo,
    SourceProvenance,
    TextFormatting,
)


class PdfProcessor(BaseDocumentProcessor):
    processor_name = "PdfProcessor"
    processor_version = "1.0.0"
    supported_formats = (DocumentFormat.PDF,)
    supported_extensions = (".pdf",)

    @staticmethod
    def _extract_with_pymupdf(raw_bytes: bytes) -> Tuple[List[CanonicalPage], List[CanonicalBlock], List[CanonicalTable], List[CanonicalImage], List[str]]:
        import fitz  # PyMuPDF

        doc = fitz.open(stream=raw_bytes, filetype="pdf")
        pages: List[CanonicalPage] = []
        all_blocks: List[CanonicalBlock] = []
        tables: List[CanonicalTable] = []
        images: List[CanonicalImage] = []
        warnings: List[str] = []

        for p_idx, page in enumerate(doc, start=1):
            rect = page.rect
            p_dict = page.get_text("dict")
            p_blocks: List[CanonicalBlock] = []
            p_texts: List[str] = []

            for b_idx, blk in enumerate(p_dict.get("blocks", []), start=1):
                if blk.get("type") != 0:
                    continue
                lines_text: List[str] = []
                max_size = 0.0
                is_bold = False
                is_italic = False
                font_name: Optional[str] = None
                for ln in blk.get("lines", []):
                    spans_text = []
                    for sp in ln.get("spans", []):
                        t = sp.get("text", "")
                        if t:
                            spans_text.append(t)
                        sz = float(sp.get("size", 0.0))
                        if sz > max_size:
                            max_size = sz
                            font_name = sp.get("font")
                        flags = int(sp.get("flags", 0))
                        if flags & 16 or "bold" in str(sp.get("font", "")).lower():
                            is_bold = True
                        if flags & 2 or "italic" in str(sp.get("font", "")).lower():
                            is_italic = True
                    joined = " ".join(s.strip() for s in spans_text if s.strip()).strip()
                    if joined:
                        lines_text.append(joined)

                full_blk_text = " ".join(lines_text).strip()
                if not full_blk_text:
                    continue
                p_texts.append(full_blk_text)
                bx = blk.get("bbox", (0, 0, 0, 0))
                bbox = BoundingBox(x0=bx[0], y0=bx[1], x1=bx[2], y1=bx[3], page_number=p_idx)
                bid = f"blk_pdf_p{p_idx}_{b_idx}"
                cb = CanonicalBlock(
                    id=bid,
                    block_type=CanonicalBlockType.PARAGRAPH,
                    text=full_blk_text,
                    page_number=p_idx,
                    bbox=bbox,
                    formatting=TextFormatting(
                        font_family=font_name,
                        font_size=round(max_size, 2) if max_size else None,
                        bold=is_bold,
                        italic=is_italic,
                    ),
                    provenance=SourceProvenance(block_id=bid, page_number=p_idx, bbox=bbox, extraction_method="pymupdf"),
                )
                p_blocks.append(cb)
                all_blocks.append(cb)

            for im_idx, im_info in enumerate(page.get_images(full=True), start=1):
                images.append(CanonicalImage(id=f"img_p{p_idx}_{im_idx}", page_number=p_idx))

            pages.append(
                CanonicalPage(
                    page_number=p_idx,
                    width=float(rect.width),
                    height=float(rect.height),
                    rotation=int(page.rotation or 0),
                    text="\n\n".join(p_texts),
                    blocks=p_blocks,
                )
            )
        return pages, all_blocks, tables, images, warnings

    @staticmethod
    def _split_layout_blocks(txt: str) -> List[str]:
        """Split extracted page text into logical blocks, separating headings and list items from prose."""
        blocks: List[str] = []
        buf: List[str] = []
        heading_or_list_re = re.compile(
            r"^(?:"
            r"\d+(?:\.\d+)*\.?\s+[A-Z][^\n]{1,90}$|"
            r"(?:Section|Chapter|Article|Part|Appendix)\s+[0-9A-Za-z.]+|"
            r"(?:\([a-z]\)|\([ivx]+\)|[•●❖\-*])\s+"
            r")",
            re.IGNORECASE,
        )
        for raw_line in txt.splitlines():
            line = re.sub(r"[ \t]+", " ", raw_line).strip()
            if not line:
                if buf:
                    blocks.append(" ".join(buf))
                    buf = []
                continue
            if heading_or_list_re.match(line):
                if buf:
                    blocks.append(" ".join(buf))
                    buf = []
                blocks.append(line)
            else:
                buf.append(line)
        if buf:
            blocks.append(" ".join(buf))
        return blocks

    @classmethod
    def _extract_with_pypdf(cls, raw_bytes: bytes) -> Tuple[List[CanonicalPage], List[CanonicalBlock], List[CanonicalTable], List[CanonicalImage], List[str]]:
        import pypdf

        reader = pypdf.PdfReader(io.BytesIO(raw_bytes))
        pages: List[CanonicalPage] = []
        all_blocks: List[CanonicalBlock] = []
        images: List[CanonicalImage] = []
        warnings: List[str] = ["PyMuPDF not installed; using pypdf fallback (coordinates/fonts unavailable)."]

        for p_idx, page in enumerate(reader.pages, start=1):
            try:
                txt = page.extract_text(extraction_mode="layout") or ""
                if not txt.strip():
                    txt = page.extract_text() or ""
            except Exception:
                txt = page.extract_text() or ""
            txt = txt.strip()
            p_blocks: List[CanonicalBlock] = []
            for b_idx, p in enumerate(cls._split_layout_blocks(txt), start=1):
                if not p:
                    continue
                bid = f"blk_pdf_p{p_idx}_{b_idx}"
                cb = CanonicalBlock(
                    id=bid,
                    block_type=CanonicalBlockType.PARAGRAPH,
                    text=p,
                    page_number=p_idx,
                    provenance=SourceProvenance(block_id=bid, page_number=p_idx, extraction_method="pypdf"),
                )
                p_blocks.append(cb)
                all_blocks.append(cb)

            mbox = getattr(page, "mediabox", None)
            w = float(mbox.width) if mbox else None
            h = float(mbox.height) if mbox else None
            pages.append(CanonicalPage(page_number=p_idx, width=w, height=h, text=txt, blocks=p_blocks))

        return pages, all_blocks, [], images, warnings

    def _extract_pdf(self, raw_bytes: bytes):
        try:
            pages, _, tables, images, warnings = self._extract_with_pymupdf(raw_bytes)
        except ImportError:
            pages, _, tables, images, warnings = self._extract_with_pypdf(raw_bytes)

        from app.ingestion.document_engine.layout_engine import (
            DocumentQualityValidator,
            HeaderFooterDetector,
            HeadingDetector,
            ListAndIndentationAnalyzer,
            ReadingOrderResolver,
            StructureBuilder,
            TableDetector,
        )

        for p in pages:
            p.blocks = ReadingOrderResolver.sort_page_blocks(p.blocks, p.width)

        HeaderFooterDetector.separate(pages)

        plumber_tables, tbl_warnings = TableDetector.extract_pdfplumber_tables(raw_bytes)
        warnings.extend(tbl_warnings)
        if plumber_tables:
            tables.extend(plumber_tables)
        else:
            tables.extend(TableDetector.detect_pipe_tables_in_pages(pages))

        all_blocks: List[CanonicalBlock] = []
        for p in pages:
            all_blocks.extend(p.blocks)

        HeadingDetector.apply(all_blocks)
        ListAndIndentationAnalyzer.apply(all_blocks)
        StructureBuilder.build_hierarchy(all_blocks)

        return pages, all_blocks, tables, images, warnings

    def extract_structure(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalBlock]:
        _, blocks, _, _, _ = self._extract_pdf(raw_bytes)
        return blocks

    def extract_content(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> str:
        pages, _, _, _, _ = self._extract_pdf(raw_bytes)
        return "\n\n".join(f"## Page {p.page_number}\n\n{p.text}" for p in pages if p.text)

    def extract_tables(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalTable]:
        _, _, tables, _, _ = self._extract_pdf(raw_bytes)
        return tables

    def extract_images(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalImage]:
        _, _, _, images, _ = self._extract_pdf(raw_bytes)
        return images

    def generate_canonical_document(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None, document_id: Optional[str] = None
    ) -> CanonicalDocument:
        t0 = time.perf_counter()
        pages, blocks, tables, images, warnings = self._extract_pdf(raw_bytes)
        meta = DocumentMetadata(
            title=infer_title(filename, title),
            source_filename=filename,
            mime_type="application/pdf",
            page_count=len(pages),
            content_hash=sha256_hex(raw_bytes),
            file_size_bytes=len(raw_bytes),
        )
        doc = CanonicalDocument(
            document_id=document_id,
            document_type=DocumentFormat.PDF.value,
            metadata=meta,
            pages=pages,
            structure=blocks,
            tables=tables,
            images=images,
            processing=ProcessingInfo(
                processor_name=self.processor_name,
                processor_version=self.processor_version,
                warnings=warnings,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            ),
        )
        from app.ingestion.document_engine.layout_engine import DocumentQualityValidator
        return DocumentQualityValidator.validate(doc)
