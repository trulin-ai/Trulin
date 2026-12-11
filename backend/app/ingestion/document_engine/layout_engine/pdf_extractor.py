"""
Single-Pass PDF Triage & Span/Asset Extractor (Step 1).

Extracts per-span typography, bounding boxes, vector rects/lines, images,
hyperlinks, annotations, AcroForm widgets, and PDF TOC in a single pass.
"""

from __future__ import annotations

import io
import re
from typing import Any, Dict, List, Optional, Tuple

from app.ingestion.document_engine.schema import (
    BoundingBox,
    CanonicalAnnotation,
    CanonicalBlock,
    CanonicalBlockType,
    CanonicalFormField,
    CanonicalImage,
    CanonicalLink,
    CanonicalPage,
    SourceProvenance,
    TextFormatting,
    TextSpan,
    TocEntry,
)

PDF_PARSER_VERSION = "2.1.0"

_LIGATURES = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\u00ad": "",
}


def normalize_ligatures(text: str) -> str:
    if not text:
        return ""
    out = text
    for k, v in _LIGATURES.items():
        if k in out:
            out = out.replace(k, v)
    return out


def map_to_web_font(pdf_font: Optional[str]) -> Optional[str]:
    if not pdf_font:
        return None
    low = pdf_font.lower()
    if any(k in low for k in ("courier", "mono", "consolas", "menlo", "fira")):
        return "Liberation Mono, Consolas, monospace"
    if any(k in low for k in ("times", "georgia", "garamond", "serif", "palatino", "cambria")):
        return "Liberation Serif, Georgia, serif"
    return "Liberation Sans, Inter, system-ui, sans-serif"


def _int_color_to_hex(color_val: Any) -> Optional[str]:
    if isinstance(color_val, int):
        return f"#{color_val & 0xFFFFFF:06x}"
    return None


def _rects_overlap(a: BoundingBox, b: BoundingBox) -> bool:
    return not (a.x1 < b.x0 or a.x0 > b.x1 or a.y1 < b.y0 or a.y0 > b.y1)


class SinglePassPdfExtractor:
    """Single-pass PDF triage + span/asset extractor (PyMuPDF -> pdfplumber -> pypdf)."""

    @staticmethod
    def _split_layout_blocks(txt: str) -> List[str]:
        try:
            from app.normalization.document_restructurer import DocumentSemanticRestructurer

            txt = DocumentSemanticRestructurer.extract_tables_from_layout(txt)
        except Exception:
            pass

        blocks: List[str] = []
        buf: List[str] = []
        table_buf: List[str] = []
        heading_or_list_re = re.compile(
            r"^(?:"
            r"\d+(?:\.\d+)*\.?\s+[A-Z][^\n]{1,90}$|"
            r"(?:Section|Chapter|Article|Part|Appendix)\s+[0-9A-Za-z.]+|"
            r"(?:\([a-z]\)|\([ivx]+\)|[•●❖\-*])\s+"
            r")",
            re.IGNORECASE,
        )
        for raw_line in txt.splitlines():
            line = re.sub(r"[ \t]+", " ", raw_line).strip()
            if not line:
                if table_buf:
                    blocks.append("\n".join(table_buf))
                    table_buf = []
                if buf:
                    blocks.append(" ".join(buf))
                    buf = []
                continue
            if line.startswith("|") and line.count("|") >= 2:
                if buf:
                    blocks.append(" ".join(buf))
                    buf = []
                table_buf.append(line)
                continue
            if table_buf:
                blocks.append("\n".join(table_buf))
                table_buf = []
            if heading_or_list_re.match(line):
                if buf:
                    blocks.append(" ".join(buf))
                    buf = []
                blocks.append(line)
            else:
                buf.append(line)
        if table_buf:
            blocks.append("\n".join(table_buf))
        if buf:
            blocks.append(" ".join(buf))
        return blocks

    @classmethod
    def extract(
        cls, raw_bytes: bytes
    ) -> Tuple[List[CanonicalPage], List[CanonicalImage], List[TocEntry], Dict[str, Any], List[str]]:
        try:
            return cls._extract_pymupdf(raw_bytes)
        except ImportError:
            pass
        try:
            return cls._extract_pdfplumber(raw_bytes)
        except ImportError:
            pass
        return cls._extract_pypdf(raw_bytes)

    @classmethod
    def _extract_pymupdf(
        cls, raw_bytes: bytes
    ) -> Tuple[List[CanonicalPage], List[CanonicalImage], List[TocEntry], Dict[str, Any], List[str]]:
        import fitz

        doc = fitz.open(stream=raw_bytes, filetype="pdf")
        warnings: List[str] = []
        if doc.is_encrypted:
            warnings.append("PDF is encrypted; text extraction may be restricted.")

        toc_entries = [
            TocEntry(title=str(t[1]).strip(), level=int(t[0]), page_number=int(t[2]))
            for t in (doc.get_toc() or [])
            if len(t) >= 3 and str(t[1]).strip()
        ]
        pdf_meta = doc.metadata or {}

        pages: List[CanonicalPage] = []
        all_images: List[CanonicalImage] = []

        for p_idx, page in enumerate(doc, start=1):
            rect = page.rect
            w, h = float(rect.width), float(rect.height)
            orientation = "landscape" if w > h else "portrait"

            # Links, annotations, form fields, drawings, images in same pass
            page_links: List[CanonicalLink] = []
            for lk in page.get_links() or []:
                fr = lk.get("from")
                bbox = BoundingBox(x0=fr.x0, y0=fr.y0, x1=fr.x1, y1=fr.y1, page_number=p_idx) if fr else None
                page_links.append(
                    CanonicalLink(
                        uri=lk.get("uri"),
                        dest_page=(int(lk["page"]) + 1) if "page" in lk and lk["page"] is not None else None,
                        bbox=bbox,
                    )
                )

            page_annots: List[CanonicalAnnotation] = []
            for an in page.annots() or []:
                ar = an.rect
                info = an.info or {}
                page_annots.append(
                    CanonicalAnnotation(
                        annot_type=str(an.type[1] if an.type else "text"),
                        content=str(info.get("content") or "").strip(),
                        author=info.get("title"),
                        bbox=BoundingBox(x0=ar.x0, y0=ar.y0, x1=ar.x1, y1=ar.y1, page_number=p_idx),
                    )
                )

            page_fields: List[CanonicalFormField] = []
            for wg in page.widgets() or []:
                wr = wg.rect
                page_fields.append(
                    CanonicalFormField(
                        field_name=str(wg.field_name or ""),
                        field_value=str(wg.field_value) if wg.field_value is not None else None,
                        field_type=str(wg.field_type_string or "text"),
                        bbox=BoundingBox(x0=wr.x0, y0=wr.y0, x1=wr.x1, y1=wr.y1, page_number=p_idx),
                    )
                )

            page_rects: List[Dict[str, Any]] = []
            page_lines: List[Dict[str, Any]] = []
            for dr in page.get_drawings() or []:
                dr_rect = dr.get("rect")
                if dr_rect:
                    page_rects.append({"x0": dr_rect.x0, "y0": dr_rect.y0, "x1": dr_rect.x1, "y1": dr_rect.y1, "fill": dr.get("fill")})

            page_images: List[CanonicalImage] = []
            for im_idx, im_info in enumerate(page.get_images(full=True), start=1):
                xref = im_info[0]
                im_rects = page.get_image_rects(xref)
                im_bbox = None
                if im_rects:
                    ir = im_rects[0]
                    im_bbox = BoundingBox(x0=ir.x0, y0=ir.y0, x1=ir.x1, y1=ir.y1, page_number=p_idx)
                ci = CanonicalImage(
                    id=f"img_p{p_idx}_{im_idx}",
                    page_number=p_idx,
                    width=im_info[2] if len(im_info) > 2 else None,
                    height=im_info[3] if len(im_info) > 3 else None,
                    bbox=im_bbox,
                )
                page_images.append(ci)
                all_images.append(ci)

            p_dict = page.get_text("dict")
            p_blocks: List[CanonicalBlock] = []
            p_texts: List[str] = []
            order = 0

            for b_idx, blk in enumerate(p_dict.get("blocks", []), start=1):
                if blk.get("type") != 0:
                    continue
                blk_spans: List[TextSpan] = []
                lines_text: List[str] = []
                max_size = 0.0
                is_bold = False
                is_italic = False
                font_name: Optional[str] = None
                first_color: Optional[str] = None

                for ln in blk.get("lines", []):
                    line_parts: List[str] = []
                    for sp in ln.get("spans", []):
                        raw_t = normalize_ligatures(sp.get("text", ""))
                        if not raw_t:
                            continue
                        sz = float(sp.get("size", 0.0))
                        fname = sp.get("font")
                        flags = int(sp.get("flags", 0))
                        sp_bold = bool(flags & 16 or "bold" in str(fname or "").lower())
                        sp_italic = bool(flags & 2 or "italic" in str(fname or "").lower())
                        sp_color = _int_color_to_hex(sp.get("color"))
                        sb = sp.get("bbox", (0, 0, 0, 0))
                        sp_bbox = BoundingBox(x0=sb[0], y0=sb[1], x1=sb[2], y1=sb[3], page_number=p_idx)
                        href = next((lk.uri for lk in page_links if lk.uri and lk.bbox and _rects_overlap(sp_bbox, lk.bbox)), None)

                        blk_spans.append(
                            TextSpan(
                                text=raw_t,
                                font_family=fname,
                                web_font=map_to_web_font(fname),
                                font_size=round(sz, 2) if sz else None,
                                bold=sp_bold,
                                italic=sp_italic,
                                color=sp_color,
                                href=href,
                                bbox=sp_bbox,
                            )
                        )
                        line_parts.append(raw_t.strip())
                        if sz > max_size:
                            max_size = sz
                            font_name = fname
                        if sp_bold:
                            is_bold = True
                        if sp_italic:
                            is_italic = True
                        if first_color is None and sp_color:
                            first_color = sp_color

                    joined = " ".join(p for p in line_parts if p).strip()
                    if joined:
                        lines_text.append(joined)

                full_blk_text = " ".join(lines_text).strip()
                if not full_blk_text:
                    continue
                order += 1
                p_texts.append(full_blk_text)
                bx = blk.get("bbox", (0, 0, 0, 0))
                bbox = BoundingBox(x0=bx[0], y0=bx[1], x1=bx[2], y1=bx[3], page_number=p_idx)
                bid = f"blk_pdf_p{p_idx}_{b_idx}"
                p_blocks.append(
                    CanonicalBlock(
                        id=bid,
                        block_type=CanonicalBlockType.PARAGRAPH,
                        text=full_blk_text,
                        page_number=p_idx,
                        reading_order=order,
                        source="pymupdf",
                        bbox=bbox,
                        spans=blk_spans,
                        formatting=TextFormatting(
                            font_family=font_name,
                            web_font=map_to_web_font(font_name),
                            font_size=round(max_size, 2) if max_size else None,
                            bold=is_bold,
                            italic=is_italic,
                            color=first_color,
                        ),
                        provenance=SourceProvenance(block_id=bid, page_number=p_idx, bbox=bbox, extraction_method="pymupdf"),
                    )
                )

            page_text = "\n\n".join(p_texts)
            pages.append(
                CanonicalPage(
                    page_number=p_idx,
                    width=w,
                    height=h,
                    rotation=int(page.rotation or 0),
                    orientation=orientation,
                    text=page_text,
                    blocks=p_blocks,
                    images=page_images,
                    links=page_links,
                    annotations=page_annots,
                    form_fields=page_fields,
                    rects=page_rects,
                    lines=page_lines,
                    is_scanned=len(page_text) < 40 and len(page_images) > 0,
                )
            )
        return pages, all_images, toc_entries, pdf_meta, warnings

    @classmethod
    def _extract_pdfplumber(
        cls, raw_bytes: bytes
    ) -> Tuple[List[CanonicalPage], List[CanonicalImage], List[TocEntry], Dict[str, Any], List[str]]:
        import pdfplumber

        pages: List[CanonicalPage] = []
        all_images: List[CanonicalImage] = []
        warnings: List[str] = []

        with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
            pdf_meta = dict(pdf.metadata or {})
            for p_idx, page in enumerate(pdf.pages, start=1):
                w, h = float(page.width), float(page.height)
                orientation = "landscape" if w > h else "portrait"
                words = page.extract_words(extra_attrs=["fontname", "size"]) or []

                # Group words into lines by rounded top coordinate
                lines_map: Dict[int, List[Dict[str, Any]]] = {}
                for wd in words:
                    top_key = int(round(float(wd.get("top", 0)) / 3.0) * 3)
                    lines_map.setdefault(top_key, []).append(wd)

                p_blocks: List[CanonicalBlock] = []
                p_texts: List[str] = []
                order = 0
                for l_idx, top_key in enumerate(sorted(lines_map.keys()), start=1):
                    line_words = sorted(lines_map[top_key], key=lambda item: float(item.get("x0", 0)))
                    spans: List[TextSpan] = []
                    texts: List[str] = []
                    max_sz = 0.0
                    is_bold = False
                    font_name: Optional[str] = None
                    for wd in line_words:
                        t = normalize_ligatures(str(wd.get("text", "")))
                        if not t:
                            continue
                        sz = float(wd.get("size", 0.0) or 0.0)
                        fn = wd.get("fontname")
                        bd = "bold" in str(fn or "").lower()
                        bbox = BoundingBox(
                            x0=float(wd.get("x0", 0)),
                            y0=float(wd.get("top", 0)),
                            x1=float(wd.get("x1", 0)),
                            y1=float(wd.get("bottom", 0)),
                            page_number=p_idx,
                        )
                        spans.append(
                            TextSpan(
                                text=t,
                                font_family=fn,
                                web_font=map_to_web_font(fn),
                                font_size=round(sz, 2) if sz else None,
                                bold=bd,
                                italic="italic" in str(fn or "").lower(),
                                bbox=bbox,
                            )
                        )
                        texts.append(t)
                        if sz > max_sz:
                            max_sz = sz
                            font_name = fn
                        if bd:
                            is_bold = True
                    line_txt = " ".join(texts).strip()
                    if not line_txt:
                        continue
                    order += 1
                    p_texts.append(line_txt)
                    bx0 = min(s.bbox.x0 for s in spans if s.bbox)
                    by0 = min(s.bbox.y0 for s in spans if s.bbox)
                    bx1 = max(s.bbox.x1 for s in spans if s.bbox)
                    by1 = max(s.bbox.y1 for s in spans if s.bbox)
                    blk_bbox = BoundingBox(x0=bx0, y0=by0, x1=bx1, y1=by1, page_number=p_idx)
                    bid = f"blk_pdf_p{p_idx}_{l_idx}"
                    p_blocks.append(
                        CanonicalBlock(
                            id=bid,
                            block_type=CanonicalBlockType.PARAGRAPH,
                            text=line_txt,
                            page_number=p_idx,
                            reading_order=order,
                            source="pdfplumber",
                            bbox=blk_bbox,
                            spans=spans,
                            formatting=TextFormatting(
                                font_family=font_name,
                                web_font=map_to_web_font(font_name),
                                font_size=round(max_sz, 2) if max_sz else None,
                                bold=is_bold,
                            ),
                            provenance=SourceProvenance(block_id=bid, page_number=p_idx, bbox=blk_bbox, extraction_method="pdfplumber"),
                        )
                    )

                page_images = [
                    CanonicalImage(
                        id=f"img_p{p_idx}_{im_i}",
                        page_number=p_idx,
                        bbox=BoundingBox(
                            x0=float(im.get("x0", 0)),
                            y0=float(im.get("top", 0)),
                            x1=float(im.get("x1", 0)),
                            y1=float(im.get("bottom", 0)),
                            page_number=p_idx,
                        ),
                    )
                    for im_i, im in enumerate(page.images or [], start=1)
                ]
                all_images.extend(page_images)
                page_text = "\n\n".join(p_texts)
                pages.append(
                    CanonicalPage(
                        page_number=p_idx,
                        width=w,
                        height=h,
                        orientation=orientation,
                        text=page_text,
                        blocks=p_blocks,
                        images=page_images,
                        rects=[{"x0": r.get("x0"), "y0": r.get("top"), "x1": r.get("x1"), "y1": r.get("bottom")} for r in (page.rects or [])],
                        lines=[{"x0": l.get("x0"), "y0": l.get("top"), "x1": l.get("x1"), "y1": l.get("bottom")} for l in (page.lines or [])],
                        is_scanned=len(page_text) < 40 and len(page_images) > 0,
                    )
                )

        return pages, all_images, [], pdf_meta, warnings

    @classmethod
    def _extract_pypdf(
        cls, raw_bytes: bytes
    ) -> Tuple[List[CanonicalPage], List[CanonicalImage], List[TocEntry], Dict[str, Any], List[str]]:
        import pypdf

        reader = pypdf.PdfReader(io.BytesIO(raw_bytes))
        warnings: List[str] = ["PyMuPDF/pdfplumber not installed; using pypdf fallback (span coordinates unavailable)."]
        if reader.is_encrypted:
            warnings.append("PDF is encrypted.")

        toc_entries: List[TocEntry] = []
        try:
            for item in reader.outline or []:
                if isinstance(item, dict) and item.get("/Title"):
                    toc_entries.append(TocEntry(title=str(item["/Title"]).strip(), level=1))
        except Exception:
            pass

        pdf_meta = dict(reader.metadata or {})
        pages: List[CanonicalPage] = []
        all_images: List[CanonicalImage] = []

        for p_idx, page in enumerate(reader.pages, start=1):
            try:
                txt = page.extract_text(extraction_mode="layout") or ""
                if not txt.strip():
                    txt = page.extract_text() or ""
            except Exception:
                txt = page.extract_text() or ""
            txt = normalize_ligatures(txt.strip())

            mbox = getattr(page, "mediabox", None)
            w = float(mbox.width) if mbox else None
            h = float(mbox.height) if mbox else None
            orientation = "landscape" if (w and h and w > h) else "portrait"

            p_blocks: List[CanonicalBlock] = []
            for b_idx, p in enumerate(cls._split_layout_blocks(txt), start=1):
                if not p:
                    continue
                bid = f"blk_pdf_p{p_idx}_{b_idx}"
                p_blocks.append(
                    CanonicalBlock(
                        id=bid,
                        block_type=CanonicalBlockType.PARAGRAPH,
                        text=p,
                        page_number=p_idx,
                        reading_order=b_idx,
                        source="pypdf",
                        provenance=SourceProvenance(block_id=bid, page_number=p_idx, extraction_method="pypdf"),
                    )
                )

            raw_imgs = getattr(page, "images", []) or []
            page_images = [CanonicalImage(id=f"img_p{p_idx}_{i}", page_number=p_idx) for i in range(1, len(raw_imgs) + 1)]
            all_images.extend(page_images)
            pages.append(
                CanonicalPage(
                    page_number=p_idx,
                    width=w,
                    height=h,
                    rotation=int(getattr(page, "rotation", 0) or 0),
                    orientation=orientation,
                    text=txt,
                    blocks=p_blocks,
                    images=page_images,
                    is_scanned=len(txt) < 40 and len(page_images) > 0,
                )
            )

        return pages, all_images, toc_entries, pdf_meta, warnings
