"""
Canonical Document Schema (v2.1) for the Universal Local-First Document Engine.

Represents multi-format documents (PDF, DOCX/DOC, XLSX/XLS/CSV, PPTX/PPT,
HTML, RTF, Markdown, TXT, Images) with full element catalogue, inline TextSpan
formatting, bounding boxes, and source provenance. Backward-compatible with v2.0.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class DocumentFormat(str, Enum):
    PDF = "PDF"
    DOCX = "DOCX"
    DOC = "DOC"
    TXT = "TXT"
    MD = "MD"
    RTF = "RTF"
    HTML = "HTML"
    XLSX = "XLSX"
    XLS = "XLS"
    CSV = "CSV"
    TSV = "TSV"
    PPTX = "PPTX"
    PPT = "PPT"
    IMAGE = "IMAGE"
    JSON = "JSON"
    XML = "XML"
    UNKNOWN = "UNKNOWN"


class CanonicalBlockType(str, Enum):
    DOCUMENT_TITLE = "document_title"
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    NUMBERED_LIST = "numbered_list"
    BULLET_LIST = "bullet_list"
    LIST_ITEM = "list_item"
    TABLE = "table"
    TABLE_ROW = "table_row"
    TABLE_CELL = "table_cell"
    IMAGE = "image"
    FIGURE = "figure"
    CAPTION = "caption"
    QUOTE = "quote"
    CODE_BLOCK = "code_block"
    FORMULA = "formula"
    HEADER = "header"
    FOOTER = "footer"
    FOOTNOTE = "footnote"
    ANNOTATION = "annotation"
    FORM_FIELD = "form_field"
    TOC_ENTRY = "toc_entry"
    PAGE_BREAK = "page_break"
    SECTION_BREAK = "section_break"
    SPREADSHEET = "spreadsheet"
    WORKSHEET = "worksheet"
    SLIDE = "slide"
    UNSUPPORTED_ELEMENT = "unsupported_element"


class BoundingBox(BaseModel):
    x0: float
    y0: float
    x1: float
    y1: float
    page_number: Optional[int] = None
    unit: str = "pt"


class TextFormatting(BaseModel):
    font_family: Optional[str] = None
    web_font: Optional[str] = None
    font_size: Optional[float] = None
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strikethrough: bool = False
    alignment: Optional[str] = None  # left | center | right | justify
    color: Optional[str] = None


class TextSpan(BaseModel):
    """Inline span with exact PDF typography, style flags, link target, and bbox."""

    text: str
    font_family: Optional[str] = None
    web_font: Optional[str] = None
    font_size: Optional[float] = None
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strikethrough: bool = False
    superscript: bool = False
    subscript: bool = False
    small_caps: bool = False
    color: Optional[str] = None
    highlight_color: Optional[str] = None
    letter_spacing: Optional[float] = None
    tab_stop: Optional[float] = None
    href: Optional[str] = None
    bbox: Optional[BoundingBox] = None


class CanonicalLink(BaseModel):
    uri: Optional[str] = None
    dest_page: Optional[int] = None
    bbox: Optional[BoundingBox] = None


class CanonicalAnnotation(BaseModel):
    annot_type: str = "text"
    content: str = ""
    author: Optional[str] = None
    bbox: Optional[BoundingBox] = None


class CanonicalFormField(BaseModel):
    field_name: str
    field_value: Optional[str] = None
    field_type: str = "text"
    bbox: Optional[BoundingBox] = None


class TocEntry(BaseModel):
    title: str
    level: int = 1
    page_number: Optional[int] = None
    block_id: Optional[str] = None


class SourceProvenance(BaseModel):
    document_id: Optional[str] = None
    block_id: Optional[str] = None
    page_number: Optional[int] = None
    slide_number: Optional[int] = None
    sheet_name: Optional[str] = None
    char_start: Optional[int] = None
    char_end: Optional[int] = None
    bbox: Optional[BoundingBox] = None
    extraction_method: str = "native"
    is_ocr: bool = False


class CanonicalBlock(BaseModel):
    id: str
    block_type: CanonicalBlockType = CanonicalBlockType.PARAGRAPH
    text: str = ""
    parent_id: Optional[str] = None
    children_ids: List[str] = Field(default_factory=list)
    children: List["CanonicalBlock"] = Field(default_factory=list)
    heading_level: Optional[int] = None
    section_number: Optional[str] = None
    list_type: Optional[str] = None  # numbered | bullet | alpha | roman
    indentation: int = 0
    align: Optional[str] = None  # left | center | right | justify
    line_spacing: Optional[float] = None
    space_before: Optional[float] = None
    space_after: Optional[float] = None
    furniture: bool = False
    decoration: bool = False
    attached_to: Optional[str] = None
    footnote_id: Optional[str] = None
    call_site_block_id: Optional[str] = None
    reading_order: int = 0
    source: str = "native"  # pdfplumber | pymupdf | pypdf | ocr | docling | native
    formatting: Optional[TextFormatting] = None
    spans: List[TextSpan] = Field(default_factory=list)
    page_number: Optional[int] = None
    slide_number: Optional[int] = None
    sheet_name: Optional[str] = None
    bbox: Optional[BoundingBox] = None
    provenance: Optional[SourceProvenance] = None
    confidence: float = 1.0
    validation_status: str = "valid"  # valid | warning | unverified
    table_data: Optional[Dict[str, Any]] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


CanonicalBlock.model_rebuild()


class CanonicalImage(BaseModel):
    id: str
    page_number: Optional[int] = None
    slide_number: Optional[int] = None
    mime_type: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    caption: Optional[str] = None
    ocr_text: Optional[str] = None
    bbox: Optional[BoundingBox] = None
    storage_ref: Optional[str] = None


class CanonicalTable(BaseModel):
    id: str
    page_number: Optional[int] = None
    sheet_name: Optional[str] = None
    slide_number: Optional[int] = None
    headers: List[str] = Field(default_factory=list)
    rows: List[List[str]] = Field(default_factory=list)
    merged_cells: List[Dict[str, Any]] = Field(default_factory=list)
    bbox: Optional[BoundingBox] = None
    confidence: float = 1.0


class CanonicalPage(BaseModel):
    page_number: int
    width: Optional[float] = None
    height: Optional[float] = None
    rotation: int = 0
    orientation: str = "portrait"  # portrait | landscape
    text: str = ""
    blocks: List[CanonicalBlock] = Field(default_factory=list)
    headers: List[str] = Field(default_factory=list)
    footers: List[str] = Field(default_factory=list)
    images: List[CanonicalImage] = Field(default_factory=list)
    links: List[CanonicalLink] = Field(default_factory=list)
    annotations: List[CanonicalAnnotation] = Field(default_factory=list)
    form_fields: List[CanonicalFormField] = Field(default_factory=list)
    rects: List[Dict[str, Any]] = Field(default_factory=list)
    lines: List[Dict[str, Any]] = Field(default_factory=list)
    is_scanned: bool = False
    ocr_confidence: float = 0.0
    metadata: Dict[str, Any] = Field(default_factory=dict)


class DocumentMetadata(BaseModel):
    title: str
    source_filename: str
    mime_type: Optional[str] = None
    page_count: int = 0
    sheet_count: int = 0
    slide_count: int = 0
    author: Optional[str] = None
    created_at: Optional[str] = None
    content_hash: str = ""
    file_size_bytes: int = 0
    extra: Dict[str, Any] = Field(default_factory=dict)


class ProcessingInfo(BaseModel):
    engine: str = "local"
    processor_name: str = ""
    processor_version: str = "1.0.0"
    parser_version: str = "2.1.0"
    status: str = "completed"  # completed | partial | failed
    warnings: List[str] = Field(default_factory=list)
    unsupported_features: List[str] = Field(default_factory=list)
    duration_ms: float = 0.0


class CanonicalDocument(BaseModel):
    document_id: Optional[str] = None
    schema_version: str = "2.1"
    document_type: str = DocumentFormat.UNKNOWN.value
    metadata: DocumentMetadata
    toc: List[TocEntry] = Field(default_factory=list)
    pages: List[CanonicalPage] = Field(default_factory=list)
    structure: List[CanonicalBlock] = Field(default_factory=list)
    tables: List[CanonicalTable] = Field(default_factory=list)
    images: List[CanonicalImage] = Field(default_factory=list)
    claims: List[Dict[str, Any]] = Field(default_factory=list)
    processing: ProcessingInfo = Field(default_factory=ProcessingInfo)

    def to_markdown(self) -> str:
        """Render a clean Markdown representation from canonical blocks for backward compatibility."""
        lines: List[str] = []
        if self.metadata.title:
            lines.append(f"# {self.metadata.title}")

        last_page: Optional[int] = None
        for blk in self.structure:
            if blk.furniture or blk.decoration:
                continue
            if blk.page_number and blk.page_number != last_page and self.document_type == DocumentFormat.PDF.value:
                lines.append(f"## Page {blk.page_number}")
                last_page = blk.page_number
            if blk.block_type == CanonicalBlockType.HEADING:
                lvl = min(6, max(1, blk.heading_level or 2))
                lines.append(f"{'#' * lvl} {blk.text}")
            elif blk.block_type == CanonicalBlockType.LIST_ITEM:
                indent = "  " * max(0, blk.indentation)
                prefix = f"{blk.section_number} " if blk.section_number else "- "
                lines.append(f"{indent}{prefix}{blk.text}")
            elif blk.block_type == CanonicalBlockType.TABLE and blk.table_data:
                hdrs = blk.table_data.get("headers") or []
                rows = blk.table_data.get("rows") or []
                if hdrs:
                    lines.append("| " + " | ".join(str(h) for h in hdrs) + " |")
                    lines.append("| " + " | ".join("---" for _ in hdrs) + " |")
                for row in rows:
                    lines.append("| " + " | ".join(str(c) for c in row) + " |")
            elif blk.text:
                lines.append(blk.text)

        return "\n\n".join(part for part in lines if part is not None).strip()
