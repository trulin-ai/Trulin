"""Image (PNG, JPG, JPEG, TIFF, WEBP, BMP) Processor with local OCR."""

from __future__ import annotations

import io
import struct
import time
from typing import List, Optional, Tuple

from app.ingestion.document_engine.base_processor import BaseDocumentProcessor
from app.ingestion.document_engine.processors._utils import infer_title, sha256_hex
from app.ingestion.document_engine.schema import (
    BoundingBox,
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    CanonicalImage,
    CanonicalPage,
    DocumentFormat,
    DocumentMetadata,
    ProcessingInfo,
    SourceProvenance,
)


def _infer_image_meta(raw_bytes: bytes, filename: str) -> Tuple[str, Optional[int], Optional[int]]:
    lower = (filename or "").lower()
    mime = "image/png"
    if lower.endswith((".jpg", ".jpeg")):
        mime = "image/jpeg"
    elif lower.endswith((".tif", ".tiff")):
        mime = "image/tiff"
    elif lower.endswith(".webp"):
        mime = "image/webp"
    elif lower.endswith(".bmp"):
        mime = "image/bmp"

    try:
        from PIL import Image
        with Image.open(io.BytesIO(raw_bytes)) as im:
            return mime, im.width, im.height
    except Exception:
        pass

    # Pure-Python PNG header fallback
    if len(raw_bytes) >= 24 and raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        w, h = struct.unpack(">II", raw_bytes[16:24])
        return "image/png", w, h
    return mime, None, None


class ImageProcessor(BaseDocumentProcessor):
    processor_name = "ImageProcessor"
    processor_version = "1.0.0"
    supported_formats = (DocumentFormat.IMAGE,)
    supported_extensions = (".png", ".jpg", ".jpeg", ".tiff", ".tif", ".webp", ".bmp")

    @staticmethod
    def _run_local_ocr(raw_bytes: bytes) -> Tuple[List[CanonicalBlock], float, List[str]]:
        warnings: List[str] = []
        blocks: List[CanonicalBlock] = []
        confs: List[float] = []

        try:
            from rapidocr_onnxruntime import RapidOCR
            engine = RapidOCR()
            result, _ = engine(raw_bytes)
            if result:
                for idx, item in enumerate(result, start=1):
                    box, txt, conf = item[0], str(item[1]).strip(), float(item[2] or 0.0)
                    if not txt:
                        continue
                    confs.append(conf)
                    xs = [pt[0] for pt in box]
                    ys = [pt[1] for pt in box]
                    bbox = BoundingBox(x0=min(xs), y0=min(ys), x1=max(xs), y1=max(ys), page_number=1, unit="px")
                    blocks.append(
                        CanonicalBlock(
                            id=f"blk_ocr_{idx}",
                            block_type=CanonicalBlockType.PARAGRAPH,
                            text=txt,
                            page_number=1,
                            bbox=bbox,
                            confidence=round(conf, 3),
                            provenance=SourceProvenance(
                                block_id=f"blk_ocr_{idx}",
                                page_number=1,
                                bbox=bbox,
                                extraction_method="rapidocr",
                                is_ocr=True,
                            ),
                        )
                    )
            avg_conf = round(sum(confs) / len(confs), 3) if confs else 0.0
            return blocks, avg_conf, warnings
        except ImportError:
            warnings.append("RapidOCR not installed in current environment; image preserved without OCR text.")
            return [], 0.0, warnings
        except Exception as exc:
            warnings.append(f"Local OCR error: {exc}")
            return [], 0.0, warnings

    def extract_structure(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalBlock]:
        blocks, _, _ = self._run_local_ocr(raw_bytes)
        return blocks

    def extract_content(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> str:
        blocks = self.extract_structure(raw_bytes, filename, title)
        return "\n".join(b.text for b in blocks if b.text)

    def extract_images(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalImage]:
        mime, w, h = _infer_image_meta(raw_bytes, filename)
        return [CanonicalImage(id="img_1", page_number=1, mime_type=mime, width=w, height=h)]

    def generate_canonical_document(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None, document_id: Optional[str] = None
    ) -> CanonicalDocument:
        t0 = time.perf_counter()
        mime, w, h = _infer_image_meta(raw_bytes, filename)
        ocr_blocks, avg_conf, warnings = self._run_local_ocr(raw_bytes)
        ocr_text = "\n".join(b.text for b in ocr_blocks if b.text)
        img = CanonicalImage(
            id="img_1",
            page_number=1,
            mime_type=mime,
            width=w,
            height=h,
            ocr_text=ocr_text or None,
        )
        img_block = CanonicalBlock(
            id="blk_img_1",
            block_type=CanonicalBlockType.IMAGE,
            text=ocr_text,
            page_number=1,
            confidence=avg_conf or 1.0,
            provenance=SourceProvenance(block_id="blk_img_1", page_number=1, extraction_method="image_ocr", is_ocr=bool(ocr_blocks)),
        )
        all_blocks = [img_block, *ocr_blocks]
        meta = DocumentMetadata(
            title=infer_title(filename, title),
            source_filename=filename,
            mime_type=mime,
            page_count=1,
            content_hash=sha256_hex(raw_bytes),
            file_size_bytes=len(raw_bytes),
        )
        return CanonicalDocument(
            document_id=document_id,
            document_type=DocumentFormat.IMAGE.value,
            metadata=meta,
            pages=[
                CanonicalPage(
                    page_number=1,
                    width=float(w) if w else None,
                    height=float(h) if h else None,
                    text=ocr_text,
                    blocks=all_blocks,
                    images=[img],
                    is_scanned=True,
                    ocr_confidence=avg_conf,
                )
            ],
            structure=all_blocks,
            images=[img],
            processing=ProcessingInfo(
                processor_name=self.processor_name,
                processor_version=self.processor_version,
                status="partial" if warnings and not ocr_blocks else "completed",
                warnings=warnings,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            ),
        )
