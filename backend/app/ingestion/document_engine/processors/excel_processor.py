"""Excel (.xlsx / .xls) Workbook Processor preserving sheets, formulas, merged cells, and tables."""

from __future__ import annotations

import io
import time
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Optional, Tuple

from app.ingestion.document_engine.base_processor import BaseDocumentProcessor
from app.ingestion.document_engine.processors._utils import convert_via_libreoffice, infer_title, sha256_hex
from app.ingestion.document_engine.schema import (
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalDocument,
    CanonicalTable,
    DocumentFormat,
    DocumentMetadata,
    ProcessingInfo,
)


class ExcelProcessor(BaseDocumentProcessor):
    processor_name = "ExcelProcessor"
    processor_version = "1.0.0"
    supported_formats = (DocumentFormat.XLSX, DocumentFormat.XLS)
    supported_extensions = (".xlsx", ".xls")

    def detect_format(self, filename: str, raw_bytes: Optional[bytes] = None) -> DocumentFormat:
        return DocumentFormat.XLS if (filename or "").lower().endswith(".xls") else DocumentFormat.XLSX

    @staticmethod
    def _parse_xlsx_openpyxl(raw_bytes: bytes) -> Tuple[List[CanonicalBlock], List[CanonicalTable], int]:
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=False)
        blocks: List[CanonicalBlock] = []
        tables: List[CanonicalTable] = []

        for s_idx, sheet_name in enumerate(wb.sheetnames, start=1):
            ws = wb[sheet_name]
            merged_ranges = [str(r) for r in ws.merged_cells.ranges]
            merged_map: Dict[Tuple[int, int], Any] = {}
            for rng in ws.merged_cells.ranges:
                master_val = ws.cell(row=rng.min_row, column=rng.min_col).value
                for r in range(rng.min_row, rng.max_row + 1):
                    for c in range(rng.min_col, rng.max_col + 1):
                        merged_map[(r, c)] = master_val

            grid: List[List[str]] = []
            for r_idx, row in enumerate(ws.iter_rows(values_only=False), start=1):
                vals: List[str] = []
                for c_idx, cell in enumerate(row, start=1):
                    v = merged_map.get((r_idx, c_idx), cell.value)
                    vals.append("" if v is None else str(v).strip())
                if any(vals):
                    grid.append(vals)

            headers = grid[0] if grid else []
            rows = grid[1:] if len(grid) > 1 else []
            tables.append(
                CanonicalTable(
                    id=f"tbl_xlsx_{s_idx}",
                    sheet_name=sheet_name,
                    headers=headers,
                    rows=rows,
                    merged_cells=[{"range": r} for r in merged_ranges],
                )
            )
            blocks.append(
                CanonicalBlock(
                    id=f"blk_ws_{s_idx}",
                    block_type=CanonicalBlockType.WORKSHEET,
                    text=sheet_name,
                    sheet_name=sheet_name,
                    table_data={"headers": headers, "rows": rows, "merged_ranges": merged_ranges},
                    metadata={"max_row": ws.max_row, "max_column": ws.max_column, "sheet_state": ws.sheet_state},
                )
            )
        return blocks, tables, len(wb.sheetnames)

    @staticmethod
    def _parse_xlsx_zip_fallback(raw_bytes: bytes) -> Tuple[List[CanonicalBlock], List[CanonicalTable], int]:
        """Pure-Python OOXML fallback when openpyxl is absent."""
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            shared: List[str] = []
            if "xl/sharedStrings.xml" in zf.namelist():
                root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in root:
                    shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")))

            sheet_names: List[str] = []
            if "xl/workbook.xml" in zf.namelist():
                wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
                sheet_names = [el.attrib.get("name", f"Sheet{i}") for i, el in enumerate(wb_root.iter(), start=1) if el.tag.endswith("}sheet")]

            sheet_files = sorted(f for f in zf.namelist() if f.startswith("xl/worksheets/sheet") and f.endswith(".xml"))
            blocks: List[CanonicalBlock] = []
            tables: List[CanonicalTable] = []
            for idx, sf in enumerate(sheet_files, start=1):
                sname = sheet_names[idx - 1] if idx - 1 < len(sheet_names) else f"Sheet{idx}"
                s_root = ET.fromstring(zf.read(sf))
                grid: List[List[str]] = []
                for row_el in s_root.iter():
                    if not row_el.tag.endswith("}row"):
                        continue
                    row_vals: List[str] = []
                    for c_el in row_el:
                        if not c_el.tag.endswith("}c"):
                            continue
                        c_type = c_el.attrib.get("t", "")
                        v_el = next((ch for ch in c_el if ch.tag.endswith("}v")), None)
                        val = v_el.text if v_el is not None and v_el.text is not None else ""
                        if c_type == "s" and val.isdigit() and int(val) < len(shared):
                            val = shared[int(val)]
                        row_vals.append(val.strip())
                    if any(row_vals):
                        grid.append(row_vals)
                headers = grid[0] if grid else []
                rows = grid[1:] if len(grid) > 1 else []
                tables.append(CanonicalTable(id=f"tbl_xlsx_{idx}", sheet_name=sname, headers=headers, rows=rows))
                blocks.append(
                    CanonicalBlock(
                        id=f"blk_ws_{idx}",
                        block_type=CanonicalBlockType.WORKSHEET,
                        text=sname,
                        sheet_name=sname,
                        table_data={"headers": headers, "rows": rows},
                    )
                )
            return blocks, tables, len(sheet_files)

    def _extract_workbook(self, raw_bytes: bytes, filename: str) -> Tuple[List[CanonicalBlock], List[CanonicalTable], int, List[str]]:
        warnings: List[str] = []
        fmt = self.detect_format(filename, raw_bytes)
        payload = raw_bytes
        if fmt == DocumentFormat.XLS:
            try:
                import xlrd
                wb = xlrd.open_workbook(file_contents=raw_bytes)
                blocks: List[CanonicalBlock] = []
                tables: List[CanonicalTable] = []
                for idx, sname in enumerate(wb.sheet_names(), start=1):
                    sh = wb.sheet_by_name(sname)
                    grid = [[str(sh.cell_value(r, c)).strip() for c in range(sh.ncols)] for r in range(sh.nrows)]
                    grid = [r for r in grid if any(r)]
                    headers = grid[0] if grid else []
                    rows = grid[1:] if len(grid) > 1 else []
                    tables.append(CanonicalTable(id=f"tbl_xls_{idx}", sheet_name=sname, headers=headers, rows=rows))
                    blocks.append(
                        CanonicalBlock(
                            id=f"blk_ws_{idx}",
                            block_type=CanonicalBlockType.WORKSHEET,
                            text=sname,
                            sheet_name=sname,
                            table_data={"headers": headers, "rows": rows},
                        )
                    )
                return blocks, tables, wb.nsheets, warnings
            except ImportError:
                converted = convert_via_libreoffice(raw_bytes, "xls", "xlsx")
                if not converted:
                    return [], [], 0, ["Legacy .xls requires xlrd or LibreOffice (soffice) installed locally."]
                payload = converted
                warnings.append("Converted legacy .xls via LibreOffice.")

        try:
            blocks, tables, count = self._parse_xlsx_openpyxl(payload)
            return blocks, tables, count, warnings
        except ImportError:
            blocks, tables, count = self._parse_xlsx_zip_fallback(payload)
            return blocks, tables, count, warnings

    def extract_structure(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalBlock]:
        blocks, _, _, _ = self._extract_workbook(raw_bytes, filename)
        return blocks

    def extract_tables(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> List[CanonicalTable]:
        _, tables, _, _ = self._extract_workbook(raw_bytes, filename)
        return tables

    def extract_content(self, raw_bytes: bytes, filename: str, title: Optional[str] = None) -> str:
        blocks, tables, _, _ = self._extract_workbook(raw_bytes, filename)
        parts: List[str] = []
        for blk, tbl in zip(blocks, tables):
            parts.append(f"## {blk.sheet_name or blk.text}")
            if tbl.headers:
                parts.append("| " + " | ".join(tbl.headers) + " |")
                parts.append("| " + " | ".join("---" for _ in tbl.headers) + " |")
                for r in tbl.rows[:300]:
                    parts.append("| " + " | ".join(r) + " |")
        return "\n\n".join(parts)

    def generate_canonical_document(
        self, raw_bytes: bytes, filename: str, title: Optional[str] = None, document_id: Optional[str] = None
    ) -> CanonicalDocument:
        t0 = time.perf_counter()
        fmt = self.detect_format(filename, raw_bytes)
        blocks, tables, sheet_count, warnings = self._extract_workbook(raw_bytes, filename)
        meta = DocumentMetadata(
            title=infer_title(filename, title),
            source_filename=filename,
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            sheet_count=sheet_count,
            content_hash=sha256_hex(raw_bytes),
            file_size_bytes=len(raw_bytes),
        )
        return CanonicalDocument(
            document_id=document_id,
            document_type=fmt.value,
            metadata=meta,
            structure=blocks,
            tables=tables,
            processing=ProcessingInfo(
                processor_name=self.processor_name,
                processor_version=self.processor_version,
                status="partial" if warnings and not blocks else "completed",
                warnings=warnings,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            ),
        )
