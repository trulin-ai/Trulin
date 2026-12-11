"""RTF (.rtf) Document Processor using striprtf when available or clean RTF group stripping."""

from __future__ import annotations

import re
import time
from typing import List, Optional

from app.ingestion.document_engine.base_processor import BaseDocumentProcessor
from app.ingestion.document_engine.processors._utils import infer_title, sha256_hex
from app.ingestion.document_engine.schema import (
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    CanonicalPage,
    DocumentFormat,
    DocumentMetadata,
    ProcessingInfo,
)

_RTF_SKIP_DESTS = {
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object",
    "header", "footer", "headerl", "headerr", "headerf", "footerl", "footerr", "footerf",
}


def _strip_rtf_pure(rtf_text: str) -> str:
    """Cleanly strip RTF control words and metadata groups without leaking font/color tables."""
    out: List[str] = []
    stack: List[tuple[int, bool]] = []
    skip = False
    i = 0
    n = len(rtf_text)

    while i < n:
        ch = rtf_text[i]
        if ch == "{":
            stack.append((len(out), skip))
            i += 1
        elif ch == "}":
            _, prev_skip = stack.pop() if stack else (0, False)
            skip = prev_skip
            i += 1
        elif ch == "\\":
            i += 1
            if i >= n:
                break
            nxt = rtf_text[i]
            if nxt in ("\\", "{", "}"):
                if not skip:
                    out.append(nxt)
                i += 1
            elif nxt == "'":
                hex_code = rtf_text[i + 1 : i + 3]
                if len(hex_code) == 2 and not skip:
                    try:
                        out.append(bytes.fromhex(hex_code).decode("cp1252", errors="replace"))
                    except Exception:
                        pass
                i += 3
            elif nxt == "*":
                skip = True
                i += 1
            else:
                m = re.match(r"([a-zA-Z]+)(-?\d+)? ?", rtf_text[i:])
                if m:
                    word = m.group(1)
                    i += len(m.group(0))
                    if word in _RTF_SKIP_DESTS:
                        skip = True
                    elif not skip:
                        if word in ("par", "line"):
                            out.append("\n")
                        elif word == "tab":
                            out.append("\t")
                else:
                    i += 1
        elif ch in ("\r", "\n"):
            i += 1
        else:
            if not skip:
                out.append(ch)
            i += 1

    return re.sub(r"\n{3,}", "\n\n", "".join(out)).strip()


class RtfProcessor(BaseDocumentProcessor):
    processor_name = "RtfProcessor"
    processor_version = "1.0.0"
    supported_formats = (DocumentFormat.RTF,)
    supported_extensions = (".rtf",)

    def extract_content(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> str:
        raw_str = raw_bytes.decode("latin-1", errors="ignore")
        try:
            from striprtf.striprtf import rtf_to_text
            return rtf_to_text(raw_str).strip()
        except ImportError:
            return _strip_rtf_pure(raw_str)

    def extract_structure(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalBlock]:
        text = self.extract_content(raw_bytes, filename, title)
        blocks: List[CanonicalBlock] = []
        for idx, para in enumerate(re.split(r"\n+", text), start=1):
            p = para.strip()
            if not p:
                continue
            blocks.append(
                CanonicalBlock(
                    id=f"blk_rtf_{idx}",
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
        blocks = self.extract_structure(raw_bytes, filename, title)
        full_text = "\n\n".join(b.text for b in blocks if b.text)
        meta = DocumentMetadata(
            title=infer_title(filename, title),
            source_filename=filename,
            mime_type="application/rtf",
            page_count=1 if blocks else 0,
            content_hash=sha256_hex(raw_bytes),
            file_size_bytes=len(raw_bytes),
        )
        return CanonicalDocument(
            document_id=document_id,
            document_type=DocumentFormat.RTF.value,
            metadata=meta,
            pages=[CanonicalPage(page_number=1, text=full_text, blocks=blocks)] if blocks else [],
            structure=blocks,
            processing=ProcessingInfo(
                processor_name=self.processor_name,
                processor_version=self.processor_version,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            ),
        )
