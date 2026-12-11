"""HTML Exporter for CanonicalDocument v2.0."""

from __future__ import annotations

import html
from typing import List

from app.ingestion.document_engine.schema import CanonicalBlockType, CanonicalDocument


class HtmlExporter:
    """Renders a CanonicalDocument into a clean, self-contained, escaped HTML5 document."""

    @staticmethod
    def export(doc: CanonicalDocument) -> bytes:
        title = html.escape(doc.metadata.title or "Document")
        parts: List[str] = [
            "<!DOCTYPE html>",
            '<html lang="en">',
            "<head>",
            '<meta charset="utf-8" />',
            f"<title>{title}</title>",
            "<style>",
            "body { font-family: system-ui, -apple-system, sans-serif; max-width: 820px; margin: 40px auto; padding: 0 24px; color: #1E293B; line-height: 1.6; }",
            "h1, h2, h3, h4 { color: #0F172A; margin-top: 1.4em; }",
            "table { width: 100%; border-collapse: collapse; margin: 16px 0; font-size: 0.92rem; }",
            "th, td { border: 1px solid #CBD5E1; padding: 8px 10px; text-align: left; }",
            "th { background: #F8FAFC; font-weight: 700; }",
            "blockquote { border-left: 3px solid #D4B996; margin: 12px 0; padding: 6px 14px; color: #475569; background: #FAF8F5; }",
            "pre { background: #0F172A; color: #F8FAFC; padding: 12px; border-radius: 6px; overflow-x: auto; }",
            "</style>",
            "</head>",
            "<body>",
            f"<h1>{title}</h1>",
        ]

        for blk in doc.structure:
            txt = html.escape(blk.text or "")
            if blk.block_type == CanonicalBlockType.HEADING:
                lvl = min(6, max(1, blk.heading_level or 2))
                parts.append(f"<h{lvl}>{txt}</h{lvl}>")
            elif blk.block_type == CanonicalBlockType.LIST_ITEM:
                margin = max(0, blk.indentation) * 20
                prefix = f"{html.escape(blk.section_number)} " if blk.section_number else "• "
                parts.append(f'<div style="margin-left:{margin}px">{prefix}{txt}</div>')
            elif blk.block_type == CanonicalBlockType.TABLE and blk.table_data:
                hdrs = blk.table_data.get("headers") or []
                rows = blk.table_data.get("rows") or []
                tbl = ["<table>"]
                if hdrs:
                    tbl.append("<thead><tr>" + "".join(f"<th>{html.escape(str(h))}</th>" for h in hdrs) + "</tr></thead>")
                if rows:
                    tbl.append("<tbody>")
                    for r in rows:
                        tbl.append("<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in r) + "</tr>")
                    tbl.append("</tbody>")
                tbl.append("</table>")
                parts.append("".join(tbl))
            elif blk.block_type == CanonicalBlockType.QUOTE:
                parts.append(f"<blockquote>{txt}</blockquote>")
            elif blk.block_type == CanonicalBlockType.CODE_BLOCK:
                parts.append(f"<pre><code>{txt}</code></pre>")
            elif txt:
                parts.append(f"<p>{txt}</p>")

        parts.append("</body></html>")
        return "\n".join(parts).encode("utf-8")
