"""
Base Document Processor Interface for the Universal Document Processing Engine.

Every format-specific processor implements this consistent contract and explicitly
declares unsupported operations instead of silently returning misleading results.
"""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from app.ingestion.document_engine.schema import (
    CanonicalBlock,
    CanonicalDocument,
    CanonicalImage,
    CanonicalTable,
    DocumentFormat,
    DocumentMetadata,
    TextFormatting,
)


class FileValidationResult(BaseModel):
    valid: bool
    detected_format: DocumentFormat = DocumentFormat.UNKNOWN
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class UnsupportedOperationError(NotImplementedError):
    """Raised when a processor explicitly does not support a requested operation."""

    def __init__(self, processor_name: str, operation: str, reason: str = ""):
        msg = f"{processor_name} does not support '{operation}'"
        if reason:
            msg += f": {reason}"
        super().__init__(msg)
        self.processor_name = processor_name
        self.operation = operation
        self.reason = reason


class BaseDocumentProcessor(ABC):
    """Common interface for all format-specific document processors."""

    processor_name: str = "BaseDocumentProcessor"
    processor_version: str = "1.0.0"
    supported_formats: Tuple[DocumentFormat, ...] = ()
    supported_extensions: Tuple[str, ...] = ()

    @classmethod
    def supports_format(cls, fmt: DocumentFormat) -> bool:
        return fmt in cls.supported_formats

    @classmethod
    def supports_extension(cls, filename: str) -> bool:
        lower = (filename or "").lower()
        return any(lower.endswith(ext) for ext in cls.supported_extensions)

    def detect_format(self, filename: str, raw_bytes: Optional[bytes] = None) -> DocumentFormat:
        """Identify the document format for the given filename and optional bytes."""
        lower = (filename or "").lower()
        for fmt in self.supported_formats:
            if any(lower.endswith(ext) for ext in self.supported_extensions):
                return fmt
        return DocumentFormat.UNKNOWN

    def validate_file(self, filename: str, raw_bytes: bytes) -> FileValidationResult:
        """Validate non-empty payload and format compatibility."""
        fmt = self.detect_format(filename, raw_bytes)
        if not raw_bytes:
            return FileValidationResult(
                valid=False,
                detected_format=fmt,
                errors=["Uploaded file is empty (0 bytes)."],
            )
        if fmt == DocumentFormat.UNKNOWN:
            return FileValidationResult(
                valid=False,
                detected_format=fmt,
                errors=[f"Unsupported format for processor {self.processor_name}: {filename}"],
            )
        return FileValidationResult(valid=True, detected_format=fmt)

    @abstractmethod
    def extract_content(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> str:
        """Extract normalized text/markdown content."""

    @abstractmethod
    def extract_structure(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None
    ) -> List[CanonicalBlock]:
        """Extract hierarchical/ordered canonical blocks."""

    def extract_metadata(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None
    ) -> DocumentMetadata:
        """Extract base document metadata (size, SHA-256 hash, inferred title)."""
        clean_title = (
            title
            or (filename or "Document").rsplit(".", 1)[0].replace("-", " ").replace("_", " ").strip()
        )
        return DocumentMetadata(
            title=clean_title,
            source_filename=filename or "document",
            content_hash=hashlib.sha256(raw_bytes or b"").hexdigest(),
            file_size_bytes=len(raw_bytes or b""),
        )

    def extract_tables(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None
    ) -> List[CanonicalTable]:
        raise UnsupportedOperationError(self.processor_name, "extract_tables", "Format has no table model")

    def extract_images(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None
    ) -> List[CanonicalImage]:
        raise UnsupportedOperationError(self.processor_name, "extract_images", "Format has no embedded images")

    def extract_formatting(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None
    ) -> List[TextFormatting]:
        raise UnsupportedOperationError(self.processor_name, "extract_formatting", "Format has no rich typography")

    @abstractmethod
    def generate_canonical_document(
        self,
        raw_bytes: bytes,
        filename: str,
        title: Optional[str] = None,
        document_id: Optional[str] = None,
    ) -> CanonicalDocument:
        """Produce a complete CanonicalDocument (schema_version='2.0')."""
