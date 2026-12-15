"""Plain Text, JSON, XML, and Config/Code Document Processor."""

from __future__ import annotations

import json
import re
import time
import xml.etree.ElementTree as ET
from typing import List, Optional

from app.ingestion.document_engine.base_processor import BaseDocumentProcessor
from app.ingestion.document_engine.processors._utils import decode_text_bytes, infer_title, sha256_hex
from app.ingestion.document_engine.schema import (
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    CanonicalPage,
    DocumentFormat,
    DocumentMetadata,
    ProcessingInfo,
)


class TextProcessor(BaseDocumentProcessor):
    processor_name = "TextProcessor"
    processor_version = "1.0.0"
    supported_formats = (DocumentFormat.TXT, DocumentFormat.JSON, DocumentFormat.XML)
    supported_extensions = (".txt", ".json", ".jsonl", ".xml", ".yaml", ".yml", ".log", ".ini", ".conf", ".sql")

    def detect_format(self, filename: str, raw_bytes: Optional[bytes] = None) -> DocumentFormat:
        lower = (filename or "").lower()
        if lower.endswith((".json", ".jsonl")):
            return DocumentFormat.JSON
        if lower.endswith(".xml"):
            return DocumentFormat.XML
        return DocumentFormat.TXT

    def extract_content(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> str:
        fmt = self.detect_format(filename, raw_bytes)
        text, _ = decode_text_bytes(raw_bytes)
        text = text.replace("\x00", "").strip()
        if fmt == DocumentFormat.JSON:
            try:
                if filename.lower().endswith(".jsonl"):
                    objs = [json.loads(line) for line in text.splitlines() if line.strip()]
                    return json.dumps(objs, indent=2)
                return json.dumps(json.loads(text), indent=2)
            except Exception:
                return text
        if fmt == DocumentFormat.XML:
            try:
                root = ET.fromstring(text)
                parts = [el.text.strip() for el in root.iter() if el.text and el.text.strip()]
                if parts:
                    return "\n\n".join(parts)
            except Exception:
                pass
        return text

    def extract_structure(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalBlock]:
        fmt = self.detect_format(filename, raw_bytes)
        content = self.extract_content(raw_bytes, filename, title)
        if not content:
            return []
        if fmt in (DocumentFormat.JSON, DocumentFormat.XML):
            return [
                CanonicalBlock(
                    id="blk_code_1",
                    block_type=CanonicalBlockType.CODE_BLOCK,
                    text=content,
                    page_number=1,
                )
            ]
        blocks: List[CanonicalBlock] = []
        for idx, para in enumerate(re.split(r"\n\s*\n", content), start=1):
            p = para.strip()
            if not p:
                continue
            blocks.append(
                CanonicalBlock(
                    id=f"blk_txt_{idx}",
                    block_type=CanonicalBlockType.PARAGRAPH,
                    text=p,
                    page_number=1,
                )
            )
        return blocks

    def generate_canonical_document(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None, document_id: Optional[str] = None
    ) -> CanonicalDocument:
        t0 = time.perf_counter()
        fmt = self.detect_format(filename, raw_bytes)
        _, enc = decode_text_bytes(raw_bytes)
        blocks = self.extract_structure(raw_bytes, filename, title)
        full_text = "\n\n".join(b.text for b in blocks if b.text)
        meta = DocumentMetadata(
            title=infer_title(filename, title),
            source_filename=filename,
            mime_type="text/plain" if fmt == DocumentFormat.TXT else f"application/{fmt.value.lower()}",
            page_count=1 if blocks else 0,
            content_hash=sha256_hex(raw_bytes),
            file_size_bytes=len(raw_bytes),
            extra={"encoding": enc},
        )
        return CanonicalDocument(
            document_id=document_id,
            document_type=fmt.value,
            metadata=meta,
            pages=[CanonicalPage(page_number=1, text=full_text, blocks=blocks)] if blocks else [],
            structure=blocks,
            processing=ProcessingInfo(
                processor_name=self.processor_name,
                processor_version=self.processor_version,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            ),
        )
