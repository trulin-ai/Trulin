"""PDF Document Processor using SinglePassPdfExtractor + Layout Engine."""

from __future__ import annotations

import io
import time
from typing import Any, Dict, List, Optional, Set, Tuple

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
    TocEntry,
)


class PdfProcessor(BaseDocumentProcessor):
    processor_name = "PdfProcessor"
    processor_version = "2.1.0"
    supported_formats = (DocumentFormat.PDF,)
    supported_extensions = (".pdf",)

    @staticmethod
    def _ocr_scanned_pdf_pages(
        raw_bytes: bytes,
        pages: List[CanonicalPage],
        scanned_nums: Set[int],
        warnings: List[str],
    ) -> None:
        """Runs unlimited local RapidOCR on scanned/image-only PDF pages and preserves spatial column gutters for table detection."""
        try:
            import pypdf
            from rapidocr_onnxruntime import RapidOCR
        except ImportError:
            warnings.append("RapidOCR unavailable; scanned PDF pages were not OCR-processed.")
            return

        from app.ingestion.document_engine.layout_engine.pdf_extractor import SinglePassPdfExtractor

        try:
            engine = RapidOCR()
            reader = pypdf.PdfReader(io.BytesIO(raw_bytes))
            page_map = {p.page_number: p for p in pages}
            for p_num in sorted(scanned_nums):
                if p_num - 1 >= len(reader.pages):
                    continue
                pdf_page = reader.pages[p_num - 1]
                raw_imgs = getattr(pdf_page, "images", []) or []
                if not raw_imgs:
                    continue

                ocr_lines: List[str] = []
                for img_obj in raw_imgs:
                    img_data = getattr(img_obj, "data", None)
                    if not img_data:
                        continue
                    result, _ = engine(img_data)
                    if not result:
                        continue
                    # Group OCR boxes by row (y-center) and preserve x-gaps for spatial table detection
                    items = []
                    for box, txt, _conf in result:
                        t = str(txt or "").strip()
                        if not t:
                            continue
                        xs = [pt[0] for pt in box]
                        ys = [pt[1] for pt in box]
                        items.append((min(xs), max(xs), sum(ys) / len(ys), t))
                    items.sort(key=lambda it: (round(it[2] / 12.0), it[0]))

                    rows: List[List[Tuple[float, float, float, str]]] = []
                    for it in items:
                        if not rows or abs(it[2] - rows[-1][0][2]) > 14.0:
                            rows.append([it])
                        else:
                            rows[-1].append(it)
                    for row in rows:
                        row.sort(key=lambda it: it[0])
                        parts = [row[0][3]]
                        for prev, cur in zip(row, row[1:]):
                            gap = cur[0] - prev[1]
                            parts.append(("    " if gap > 22.0 else " ") + cur[3])
                        ocr_lines.append("".join(parts))

                if ocr_lines:
                    joined = "\n".join(ocr_lines)
                    cpage = page_map.get(p_num)
                    if cpage:
                        cpage.text = joined
                        cpage.blocks = [
                            CanonicalBlock(
                                id=f"blk_ocr_p{p_num}_{bi}",
                                block_type=CanonicalBlockType.PARAGRAPH,
                                text=blk_txt,
                                page_number=p_num,
                                reading_order=bi,
                                source="rapidocr",
                                provenance=SourceProvenance(
                                    block_id=f"blk_ocr_p{p_num}_{bi}",
                                    page_number=p_num,
                                    extraction_method="rapidocr",
                                    is_ocr=True,
                                ),
                            )
                            for bi, blk_txt in enumerate(SinglePassPdfExtractor._split_layout_blocks(joined), start=1)
                            if blk_txt
                        ]
        except Exception as exc:
            warnings.append(f"Scanned PDF OCR warning: {exc}")

    @staticmethod
    def _inject_tables_into_pages(pages: List[CanonicalPage], tables: List[CanonicalTable]) -> None:
        """Replaces overlapping body blocks with structured TABLE blocks so exported/markdown output renders clean tables."""
        page_map = {p.page_number: p for p in pages}
        for tbl in tables:
            cpage = page_map.get(tbl.page_number)
            if not cpage or not (tbl.headers or tbl.rows):
                continue
            hdrs = tbl.headers or ([f"Col_{i+1}" for i in range(len(tbl.rows[0]))] if tbl.rows else [])
            md_lines = [
                "| " + " | ".join(hdrs) + " |",
                "| " + " | ".join(["---"] * len(hdrs)) + " |",
                *("| " + " | ".join((r + [""] * (len(hdrs) - len(r)))[:len(hdrs)]) + " |" for r in tbl.rows),
            ]
            tbl_md = "\n".join(md_lines)
            tbl_blk = CanonicalBlock(
                id=f"blk_{tbl.id}",
                block_type=CanonicalBlockType.TABLE,
                text=tbl_md,
                page_number=tbl.page_number,
                bbox=tbl.bbox,
                table_data={"headers": hdrs, "rows": tbl.rows},
                confidence=tbl.confidence,
                source="pdfplumber",
                provenance=SourceProvenance(
                    block_id=f"blk_{tbl.id}",
                    page_number=tbl.page_number,
                    bbox=tbl.bbox,
                    extraction_method="pdfplumber",
                ),
            )
            if tbl.bbox:
                tb = tbl.bbox
                kept: List[CanonicalBlock] = []
                inserted = False
                for blk in cpage.blocks:
                    bb = blk.bbox
                    if bb and not (bb.x1 < tb.x0 - 4 or bb.x0 > tb.x1 + 4 or bb.y1 < tb.y0 - 4 or bb.y0 > tb.y1 + 4):
                        if not inserted:
                            kept.append(tbl_blk)
                            inserted = True
                        continue
                    kept.append(blk)
                if not inserted:
                    kept.append(tbl_blk)
                cpage.blocks = kept
            else:
                cpage.blocks.append(tbl_blk)

    def _extract_pdf(
        self, raw_bytes: bytes
    ) -> Tuple[List[CanonicalPage], List[CanonicalBlock], List[CanonicalTable], List[CanonicalImage], List[TocEntry], Dict[str, Any], List[str]]:
        from app.ingestion.document_engine.layout_engine import (
            ElementLinker,
            HeaderFooterDetector,
            HeadingDetector,
            LanguageAndSpecialBlockAnalyzer,
            ListAndIndentationAnalyzer,
            ParagraphMerger,
            ReadingOrderResolver,
            SinglePassPdfExtractor,
            StructureBuilder,
            TableDetector,
        )

        pages, images, toc_entries, pdf_meta, warnings = SinglePassPdfExtractor.extract(raw_bytes)
        tables: List[CanonicalTable] = []

        # Local unlimited OCR fallback for scanned / image-only PDF pages
        scanned_nums = {p.page_number for p in pages if p.is_scanned or not p.blocks}
        if scanned_nums:
            self._ocr_scanned_pdf_pages(raw_bytes, pages, scanned_nums, warnings)

        for p in pages:
            p.blocks = ReadingOrderResolver.sort_page_blocks(p.blocks, p.width)

        HeaderFooterDetector.separate(pages)
        ParagraphMerger.merge_pages(pages)
        warnings.extend(LanguageAndSpecialBlockAnalyzer.analyze_pages(pages))

        plumber_tables, tbl_warnings = TableDetector.extract_pdfplumber_tables(raw_bytes)
        warnings.extend(tbl_warnings)
        if plumber_tables:
            tables.extend(plumber_tables)
            self._inject_tables_into_pages(pages, plumber_tables)
        else:
            tables.extend(TableDetector.detect_pipe_tables_in_pages(pages))

        all_blocks: List[CanonicalBlock] = []
        for p in pages:
            all_blocks.extend(p.blocks)

        HeadingDetector.apply(all_blocks, toc=toc_entries)
        ListAndIndentationAnalyzer.apply(all_blocks)
        ElementLinker.apply(pages, all_blocks, tables, toc=toc_entries)
        StructureBuilder.build_hierarchy(all_blocks)

        return pages, all_blocks, tables, images, toc_entries, pdf_meta, warnings

    def extract_structure(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalBlock]:
        _, blocks, _, _, _, _, _ = self._extract_pdf(raw_bytes)
        return blocks

    def extract_content(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> str:
        pages, _, _, _, _, _, _ = self._extract_pdf(raw_bytes)
        return "\n\n".join(f"## Page {p.page_number}\n\n{p.text}" for p in pages if p.text)

    def extract_tables(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalTable]:
        _, _, tables, _, _, _, _ = self._extract_pdf(raw_bytes)
        return tables

    def extract_images(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalImage]:
        _, _, _, images, _, _, _ = self._extract_pdf(raw_bytes)
        return images

    def generate_canonical_document(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None, document_id: Optional[str] = None
    ) -> CanonicalDocument:
        from app.ingestion.document_engine.layout_engine import DocumentQualityValidator, PDF_PARSER_VERSION

        t0 = time.perf_counter()
        pages, blocks, tables, images, toc_entries, pdf_meta, warnings = self._extract_pdf(raw_bytes)
        meta = DocumentMetadata(
            title=infer_title(filename, title or pdf_meta.get("title")),
            source_filename=filename,
            mime_type="application/pdf",
            page_count=len(pages),
            author=pdf_meta.get("author"),
            created_at=str(pdf_meta.get("creationDate")) if pdf_meta.get("creationDate") else None,
            content_hash=sha256_hex(raw_bytes),
            file_size_bytes=len(raw_bytes),
        )
        doc = CanonicalDocument(
            document_id=document_id,
            document_type=DocumentFormat.PDF.value,
            metadata=meta,
            toc=toc_entries,
            pages=pages,
            structure=blocks,
            tables=tables,
            images=images,
            processing=ProcessingInfo(
                processor_name=self.processor_name,
                processor_version=self.processor_version,
                parser_version=PDF_PARSER_VERSION,
                warnings=warnings,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            ),
        )
        return DocumentQualityValidator.validate(doc, raw_bytes=raw_bytes)
