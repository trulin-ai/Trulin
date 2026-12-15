"""Deterministic Structural Quality, Overlap, & Dual-Extractor Verifier (Step 5/6)."""

from __future__ import annotations

import io
from typing import List, Optional

from app.ingestion.document_engine.schema import BoundingBox, CanonicalBlockType, CanonicalDocument


def _bbox_iou(a: BoundingBox, b: BoundingBox) -> float:
    ix0 = max(a.x0, b.x0)
    iy0 = max(a.y0, b.y0)
    ix1 = min(a.x1, b.x1)
    iy1 = min(a.y1, b.y1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max(1e-6, (a.x1 - a.x0) * (a.y1 - a.y0))
    area_b = max(1e-6, (b.x1 - b.x0) * (b.y1 - b.y0))
    return inter / (area_a + area_b - inter)


class DocumentQualityValidator:
    """Validates CanonicalDocument completeness, tables, overlapping bboxes, and dual-extractor parity."""

    @staticmethod
    def try_docling_fallback(raw_bytes: bytes, filename: str = "document.pdf") -> Optional[dict]:
        """Optional zero-API local Docling fallback when installed for complex/scanned pages."""
        try:
            from docling.document_converter import DocumentConverter  # type: ignore
            import tempfile
            from pathlib import Path

            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / filename
                p.write_bytes(raw_bytes)
                conv = DocumentConverter()
                res = conv.convert(str(p))
                return res.document.export_to_dict()
        except Exception:
            return None

    @classmethod
    def verify_against_pypdf(cls, doc: CanonicalDocument, raw_bytes: bytes) -> None:
        """Compare primary extractor character length per page against pypdf reference."""
        try:
            import pypdf
            reader = pypdf.PdfReader(io.BytesIO(raw_bytes))
        except Exception:
            return

        for page in doc.pages:
            idx = page.page_number - 1
            if idx < 0 or idx >= len(reader.pages):
                continue
            ref_len = len((reader.pages[idx].extract_text() or "").strip())
            ext_len = len((page.text or "").strip())
            if ref_len >= 100 and ext_len < ref_len * 0.65:
                page.metadata["length_mismatch"] = True
                doc.processing.warnings.append(
                    f"Page {page.page_number}: extracted text ({ext_len} chars) is <65% of pypdf reference ({ref_len} chars)."
                )

    @classmethod
    def validate(cls, doc: CanonicalDocument, raw_bytes: Optional[bytes] = None) -> CanonicalDocument:
        warnings: List[str] = list(doc.processing.warnings or [])

        if not doc.structure:
            warnings.append("VALIDATION_EMPTY_STRUCTURE: No structured blocks extracted.")
            doc.processing.status = "partial"
        else:
            for tbl in doc.tables:
                if not tbl.headers and not tbl.rows:
                    warnings.append(f"Table {tbl.id} has no headers or rows.")
                    tbl.confidence = min(tbl.confidence, 0.5)
                elif tbl.headers:
                    expected_cols = len(tbl.headers)
                    mismatched = sum(1 for r in tbl.rows if len(r) != expected_cols)
                    if mismatched > 0:
                        warnings.append(f"Table {tbl.id} has {mismatched} row(s) with column count mismatch.")
                        tbl.confidence = min(tbl.confidence, 0.8)

            if doc.metadata.page_count >= 2:
                has_headings = any(b.block_type == CanonicalBlockType.HEADING for b in doc.structure)
                if not has_headings:
                    warnings.append("Multi-page document has no detected headings; outline falls back to pages.")

            # Overlapping bbox check per page
            for page in doc.pages:
                bbox_blks = [b for b in page.blocks if b.bbox is not None]
                for i in range(len(bbox_blks) - 1):
                    iou = _bbox_iou(bbox_blks[i].bbox, bbox_blks[i + 1].bbox)  # type: ignore[arg-type]
                    if iou > 0.35:
                        warnings.append(
                            f"Page {page.page_number}: overlapping block bboxes ({bbox_blks[i].id}, {bbox_blks[i+1].id}, IoU={iou:.2f})."
                        )
                        bbox_blks[i + 1].confidence = min(bbox_blks[i + 1].confidence, 0.75)

        doc.processing.warnings = warnings
        if raw_bytes and doc.document_type == "PDF":
            cls.verify_against_pypdf(doc, raw_bytes)

        # Deduplicate warnings preserving order
        seen = set()
        doc.processing.warnings = [w for w in doc.processing.warnings if not (w in seen or seen.add(w))]
        return doc
