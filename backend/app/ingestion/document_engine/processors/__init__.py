"""Format-specific Document Processors registration."""

from app.ingestion.document_engine.processor_registry import default_processor_registry
from app.ingestion.document_engine.processors.csv_processor import CsvProcessor
from app.ingestion.document_engine.processors.doc_processor import DocProcessor
from app.ingestion.document_engine.processors.docx_processor import DocxProcessor
from app.ingestion.document_engine.processors.excel_processor import ExcelProcessor
from app.ingestion.document_engine.processors.html_processor import HtmlProcessor
from app.ingestion.document_engine.processors.image_processor import ImageProcessor
from app.ingestion.document_engine.processors.markdown_processor import MarkdownProcessor
from app.ingestion.document_engine.processors.pdf_processor import PdfProcessor
from app.ingestion.document_engine.processors.powerpoint_processor import PowerPointProcessor
from app.ingestion.document_engine.processors.rtf_processor import RtfProcessor
from app.ingestion.document_engine.processors.text_processor import TextProcessor

ALL_PROCESSORS = (
    PdfProcessor(),
    DocxProcessor(),
    DocProcessor(),
    ExcelProcessor(),
    CsvProcessor(),
    PowerPointProcessor(),
    TextProcessor(),
    MarkdownProcessor(),
    HtmlProcessor(),
    RtfProcessor(),
    ImageProcessor(),
)


def register_default_processors(registry=default_processor_registry):
    for proc in ALL_PROCESSORS:
        registry.register(proc)
    return registry


register_default_processors()

__all__ = [
    "ALL_PROCESSORS",
    "CsvProcessor",
    "DocProcessor",
    "DocxProcessor",
    "ExcelProcessor",
    "HtmlProcessor",
    "ImageProcessor",
    "MarkdownProcessor",
    "PdfProcessor",
    "PowerPointProcessor",
    "RtfProcessor",
    "TextProcessor",
    "register_default_processors",
]
