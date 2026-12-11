"""PDF Document Processor using SinglePassPdfExtractor + Layout Engine."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

from app.ingestion.document_engine.base_processor import BaseDocumentProcessor
from app.ingestion.document_engine.processors._utils import infer_title, sha256_hex
from app.ingestion.document_engine.schema import (
    CanonicalBlock,
    CanonicalDocument,
    CanonicalImage,
    CanonicalPage,
    CanonicalTable,
    DocumentFormat,
    DocumentMetadata,
    ProcessingInfo,
    TocEntry,
)


class PdfProcessor(BaseDocumentProcessor):
    processor_name = "PdfProcessor"
    processor_version = "2.1.0"
    supported_formats = (DocumentFormat.PDF,)
    supported_extensions = (".pdf",)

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

        for p in pages:
            p.blocks = ReadingOrderResolver.sort_page_blocks(p.blocks, p.width)

        HeaderFooterDetector.separate(pages)
        ParagraphMerger.merge_pages(pages)
        warnings.extend(LanguageAndSpecialBlockAnalyzer.analyze_pages(pages))

        plumber_tables, tbl_warnings = TableDetector.extract_pdfplumber_tables(raw_bytes)
        warnings.extend(tbl_warnings)
        if plumber_tables:
            tables.extend(plumber_tables)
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
