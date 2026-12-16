"""DOCX Exporter for CanonicalDocument v2.0 using python-docx."""

from __future__ import annotations

import io

from app.ingestion.document_engine.schema import CanonicalBlockType, CanonicalDocument


class DocxExporter:
    """Renders a CanonicalDocument into a structured .docx binary stream."""

    @staticmethod
    def export(doc: CanonicalDocument) -> bytes:
        import docx

        out_doc = docx.Document()
        if doc.metadata.title:
            out_doc.add_heading(doc.metadata.title, level=0)

        for blk in doc.structure:
            txt = blk.text or ""
            if blk.block_type == CanonicalBlockType.HEADING:
                lvl = min(4, max(1, blk.heading_level or 2))
                out_doc.add_heading(txt, level=lvl)
            elif blk.block_type == CanonicalBlockType.LIST_ITEM:
                style = "List Number" if blk.list_type in ("numbered", "alpha", "roman") else "List Bullet"
                p = out_doc.add_paragraph(txt, style=style)
                if blk.indentation > 0:
                    p.paragraph_format.left_indent = docx.shared.Inches(0.25 * blk.indentation)
            elif blk.block_type == CanonicalBlockType.TABLE and blk.table_data:
                hdrs = blk.table_data.get("headers") or []
                rows = blk.table_data.get("rows") or []
                ncols = max(len(hdrs), max((len(r) for r in rows), default=0))
                if ncols > 0:
                    tbl = out_doc.add_table(rows=1 + len(rows), cols=ncols)
                    for ci, h in enumerate(hdrs[:ncols]):
                        tbl.cell(0, ci).text = str(h)
                    for ri, r in enumerate(rows, start=1):
                        for ci, c in enumerate(r[:ncols]):
                            tbl.cell(ri, ci).text = str(c)
            elif txt:
                p = out_doc.add_paragraph(txt)
                if blk.formatting and p.runs:
                    p.runs[0].bold = bool(blk.formatting.bold)
                    p.runs[0].italic = bool(blk.formatting.italic)

        buf = io.BytesIO()
        out_doc.save(buf)
        return buf.getvalue()
