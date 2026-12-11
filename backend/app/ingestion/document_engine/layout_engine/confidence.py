"""Deterministic Structural Quality & Confidence Validator."""

from __future__ import annotations

from typing import List

from app.ingestion.document_engine.schema import CanonicalBlockType, CanonicalDocument


class DocumentQualityValidator:
    """Validates CanonicalDocument completeness, hierarchy, tables, and page references."""

    @classmethod
    def validate(cls, doc: CanonicalDocument) -> CanonicalDocument:
        warnings: List[str] = list(doc.processing.warnings or [])

        if not doc.structure:
            warnings.append("VALIDATION_EMPTY_STRUCTURE: No structured blocks extracted.")
            doc.processing.status = "partial"
        else:
            # Check table integrity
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

            # Check heading hierarchy presence for multi-page documents
            if doc.metadata.page_count >= 2:
                has_headings = any(b.block_type == CanonicalBlockType.HEADING for b in doc.structure)
                if not has_headings:
                    warnings.append("Multi-page document has no detected headings; outline falls back to pages.")

        # Deduplicate warnings preserving order
        seen = set()
        doc.processing.warnings = [w for w in warnings if not (w in seen or seen.add(w))]
        return doc
