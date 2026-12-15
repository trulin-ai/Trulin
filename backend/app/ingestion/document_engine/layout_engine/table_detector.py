"""PDF & Layout Table Detection using pdfplumber when available, with spatial gutter/pipe fallback."""

from __future__ import annotations

import io
import re
from typing import List, Tuple

from app.ingestion.document_engine.schema import (
    BoundingBox,
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalPage,
    CanonicalTable,
)


class TableDetector:
    """Extracts and validates structured tables from PDF bytes or spatial text blocks."""

    @staticmethod
    def extract_pdfplumber_tables(raw_bytes: bytes) -> Tuple[List[CanonicalTable], List[str]]:
        tables: List[CanonicalTable] = []
        warnings: List[str] = []
        try:
            import pdfplumber
        except ImportError:
            return tables, warnings

        try:
            with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
                t_idx = 0
                for p_num, page in enumerate(pdf.pages, start=1):
                    for found in page.find_tables() or []:
                        raw_rows = found.extract() or []
                        clean_rows = [
                            [re.sub(r"\s+", " ", str(c or "")).strip() for c in row]
                            for row in raw_rows
                            if any(str(c or "").strip() for c in row)
                        ]
                        if len(clean_rows) < 2:
                            continue
                        t_idx += 1
                        bx = getattr(found, "bbox", None)
                        bbox = (
                            BoundingBox(x0=bx[0], y0=bx[1], x1=bx[2], y1=bx[3], page_number=p_num)
                            if bx and len(bx) == 4
                            else None
                        )
                        tables.append(
                            CanonicalTable(
                                id=f"tbl_pdf_{t_idx}",
                                page_number=p_num,
                                headers=clean_rows[0],
                                rows=clean_rows[1:],
                                bbox=bbox,
                                confidence=0.95,
                            )
                        )
        except Exception as exc:
            warnings.append(f"pdfplumber table extraction warning: {exc}")
        return tables, warnings

    @staticmethod
    def detect_pipe_tables_in_pages(pages: List[CanonicalPage]) -> List[CanonicalTable]:
        """Promote Markdown pipe-table blocks inside CanonicalPages to TABLE blocks + CanonicalTable."""
        detected: List[CanonicalTable] = []
        t_idx = 0
        for page in pages:
            for blk in page.blocks:
                if blk.block_type == CanonicalBlockType.TABLE and blk.table_data:
                    t_idx += 1
                    detected.append(
                        CanonicalTable(
                            id=f"tbl_p{page.page_number}_{t_idx}",
                            page_number=page.page_number,
                            headers=blk.table_data.get("headers") or [],
                            rows=blk.table_data.get("rows") or [],
                        )
                    )
                    continue
                lines = [l.strip() for l in (blk.text or "").splitlines() if l.strip()]
                pipe_lines = [l for l in lines if l.count("|") >= 2]
                if len(pipe_lines) >= 2:
                    parse_row = lambda r: [c.strip() for c in r.strip().strip("|").split("|")]
                    hdrs = parse_row(pipe_lines[0])
                    start = 2 if len(pipe_lines) > 1 and re.match(r"^\|?[\s:\-]+\|", pipe_lines[1]) else 1
                    rows = [parse_row(r) for r in pipe_lines[start:]]
                    t_idx += 1
                    blk.block_type = CanonicalBlockType.TABLE
                    blk.table_data = {"headers": hdrs, "rows": rows}
                    detected.append(
                        CanonicalTable(
                            id=f"tbl_p{page.page_number}_{t_idx}",
                            page_number=page.page_number,
                            headers=hdrs,
                            rows=rows,
                        )
                    )
        return detected
