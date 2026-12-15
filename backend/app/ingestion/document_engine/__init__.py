"""
Universal Local-First Document Processing Engine package.
"""

from app.ingestion.document_engine.base_processor import (
    BaseDocumentProcessor,
    FileValidationResult,
    UnsupportedOperationError,
)
from app.ingestion.document_engine.processor_registry import (
    EXTENSION_TO_FORMAT,
    ProcessorRegistry,
    default_processor_registry,
    detect_document_format,
)
from app.ingestion.document_engine.schema import (
    BoundingBox,
    CanonicalAnnotation,
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    CanonicalFormField,
    CanonicalImage,
    CanonicalLink,
    CanonicalPage,
    CanonicalTable,
    DocumentFormat,
    DocumentMetadata,
    ProcessingInfo,
    SourceProvenance,
    TextFormatting,
    TextSpan,
    TocEntry,
)

__all__ = [
    "BaseDocumentProcessor",
    "BoundingBox",
    "CanonicalAnnotation",
    "CanonicalBlock",
    "CanonicalBlockType",
    "CanonicalDocument",
    "CanonicalFormField",
    "CanonicalImage",
    "CanonicalLink",
    "CanonicalPage",
    "CanonicalTable",
    "DocumentFormat",
    "DocumentMetadata",
    "EXTENSION_TO_FORMAT",
    "FileValidationResult",
    "ProcessingInfo",
    "ProcessorRegistry",
    "SourceProvenance",
    "TextFormatting",
    "TextSpan",
    "TocEntry",
    "UnsupportedOperationError",
    "default_processor_registry",
    "detect_document_format",
]
