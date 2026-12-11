"""
Format Detection & Processor Registry for the Universal Document Processing Engine.

Uses magic-byte inspection with extension fallback so format routing is deterministic,
zero-cost, and extensible for future document adapters.
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional, Type

from app.ingestion.document_engine.base_processor import BaseDocumentProcessor
from app.ingestion.document_engine.schema import CanonicalDocument, DocumentFormat

logger = logging.getLogger(__name__)

EXTENSION_TO_FORMAT: Dict[str, DocumentFormat] = {
    ".pdf": DocumentFormat.PDF,
    ".docx": DocumentFormat.DOCX,
    ".doc": DocumentFormat.DOC,
    ".txt": DocumentFormat.TXT,
    ".md": DocumentFormat.MD,
    ".markdown": DocumentFormat.MD,
    ".rtf": DocumentFormat.RTF,
    ".html": DocumentFormat.HTML,
    ".htm": DocumentFormat.HTML,
    ".xhtml": DocumentFormat.HTML,
    ".xlsx": DocumentFormat.XLSX,
    ".xls": DocumentFormat.XLS,
    ".csv": DocumentFormat.CSV,
    ".tsv": DocumentFormat.TSV,
    ".pptx": DocumentFormat.PPTX,
    ".ppt": DocumentFormat.PPT,
    ".png": DocumentFormat.IMAGE,
    ".jpg": DocumentFormat.IMAGE,
    ".jpeg": DocumentFormat.IMAGE,
    ".tiff": DocumentFormat.IMAGE,
    ".tif": DocumentFormat.IMAGE,
    ".webp": DocumentFormat.IMAGE,
    ".bmp": DocumentFormat.IMAGE,
    ".json": DocumentFormat.JSON,
    ".jsonl": DocumentFormat.JSON,
    ".xml": DocumentFormat.XML,
}


def detect_document_format(filename: str = "", raw_bytes: Optional[bytes] = None) -> DocumentFormat:
    """Detect DocumentFormat using magic bytes first, then filename extension."""
    head = (raw_bytes or b"")[:32]
    lower_name = (filename or "").lower().strip()

    if head.startswith(b"%PDF-"):
        return DocumentFormat.PDF
    if head.startswith(b"{\\rtf"):
        return DocumentFormat.RTF
    if head.startswith(b"\x89PNG\r\n\x1a\n") or head.startswith(b"\xff\xd8\xff"):
        return DocumentFormat.IMAGE
    if head.startswith(b"II*\x00") or head.startswith(b"MM\x00*") or head.startswith(b"BM"):
        return DocumentFormat.IMAGE

    # OLE2 compound binary (.doc / .xls / .ppt) — disambiguate via extension
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        for ext in (".doc", ".xls", ".ppt"):
            if lower_name.endswith(ext):
                return EXTENSION_TO_FORMAT[ext]

    # ZIP / OOXML (.docx / .xlsx / .pptx) — disambiguate via extension
    if head.startswith(b"PK\x03\x04"):
        for ext in (".docx", ".xlsx", ".pptx"):
            if lower_name.endswith(ext):
                return EXTENSION_TO_FORMAT[ext]

    # Extension-based lookup
    for ext, fmt in EXTENSION_TO_FORMAT.items():
        if lower_name.endswith(ext):
            return fmt

    # Content heuristic for HTML / JSON / XML without extension
    stripped = head.lstrip().lower()
    if stripped.startswith((b"<!doctype html", b"<html")):
        return DocumentFormat.HTML
    if stripped.startswith(b"<?xml"):
        return DocumentFormat.XML

    return DocumentFormat.UNKNOWN


class ProcessorRegistry:
    """Central registry mapping DocumentFormat -> BaseDocumentProcessor implementation."""

    def __init__(self) -> None:
        self._processors: Dict[DocumentFormat, BaseDocumentProcessor] = {}

    def register(self, processor: BaseDocumentProcessor) -> None:
        for fmt in processor.supported_formats:
            self._processors[fmt] = processor

    def unregister(self, fmt: DocumentFormat) -> None:
        self._processors.pop(fmt, None)

    def get_processor(
        self, filename: str = "", raw_bytes: Optional[bytes] = None
    ) -> Optional[BaseDocumentProcessor]:
        fmt = detect_document_format(filename=filename, raw_bytes=raw_bytes)
        return self._processors.get(fmt)

    def get_processor_for_format(self, fmt: DocumentFormat) -> Optional[BaseDocumentProcessor]:
        return self._processors.get(fmt)

    def list_supported_formats(self) -> List[DocumentFormat]:
        return list(self._processors.keys())

    def process(
        self,
        raw_bytes: bytes,
        filename: str,
        title: Optional[str] = None,
        document_id: Optional[str] = None,
    ) -> CanonicalDocument:
        fmt = detect_document_format(filename=filename, raw_bytes=raw_bytes)
        processor = self._processors.get(fmt)
        if processor is None:
            raise ValueError(f"No processor registered for format {fmt.value} ({filename})")
        validation = processor.validate_file(filename, raw_bytes)
        if not validation.valid:
            raise ValueError("; ".join(validation.errors) or f"Invalid file: {filename}")
        return processor.generate_canonical_document(
            raw_bytes=raw_bytes,
            filename=filename,
            title=title,
            document_id=document_id,
        )


default_processor_registry = ProcessorRegistry()
