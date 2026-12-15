"""Legacy Binary Word (.doc) Processor using controlled headless LibreOffice conversion."""

from __future__ import annotations

import time
from typing import List, Optional

from app.ingestion.document_engine.base_processor import BaseDocumentProcessor
from app.ingestion.document_engine.processors._utils import convert_via_libreoffice, infer_title, sha256_hex
from app.ingestion.document_engine.processors.docx_processor import DocxProcessor
from app.ingestion.document_engine.schema import (
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    DocumentFormat,
    DocumentMetadata,
    ProcessingInfo,
)


class DocProcessor(BaseDocumentProcessor):
    processor_name = "DocProcessor"
    processor_version = "1.0.0"
    supported_formats = (DocumentFormat.DOC,)
    supported_extensions = (".doc",)

    def __init__(self) -> None:
        self._docx = DocxProcessor()

    def extract_content(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> str:
        converted = convert_via_libreoffice(raw_bytes, "doc", "docx")
        if converted:
            return self._docx.extract_content(converted, f"{filename}x", title)
        return ""

    def extract_structure(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalBlock]:
        converted = convert_via_libreoffice(raw_bytes, "doc", "docx")
        if converted:
            return self._docx.extract_structure(converted, f"{filename}x", title)
        return []

    def generate_canonical_document(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None, document_id: Optional[str] = None
    ) -> CanonicalDocument:
        t0 = time.perf_counter()
        converted = convert_via_libreoffice(raw_bytes, "doc", "docx")
        if converted:
            doc = self._docx.generate_canonical_document(converted, f"{filename}x", title, document_id)
            doc.document_type = DocumentFormat.DOC.value
            doc.metadata.source_filename = filename
            doc.metadata.content_hash = sha256_hex(raw_bytes)
            doc.metadata.file_size_bytes = len(raw_bytes)
            doc.processing.processor_name = self.processor_name
            doc.processing.warnings.append("Converted legacy .doc via headless LibreOffice; original .doc preserved.")
            return doc

        meta = DocumentMetadata(
            title=infer_title(filename, title),
            source_filename=filename,
            mime_type="application/msword",
            content_hash=sha256_hex(raw_bytes),
            file_size_bytes=len(raw_bytes),
        )
        return CanonicalDocument(
            document_id=document_id,
            document_type=DocumentFormat.DOC.value,
            metadata=meta,
            structure=[
                CanonicalBlock(
                    id="blk_doc_unsupported",
                    block_type=CanonicalBlockType.UNSUPPORTED_ELEMENT,
                    text="Legacy .doc conversion requires LibreOffice (soffice) installed locally.",
                    validation_status="warning",
                )
            ],
            processing=ProcessingInfo(
                processor_name=self.processor_name,
                processor_version=self.processor_version,
                status="partial",
                warnings=["LibreOffice (soffice) not available for legacy .doc conversion."],
                unsupported_features=["legacy_doc_binary_conversion"],
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            ),
        )
