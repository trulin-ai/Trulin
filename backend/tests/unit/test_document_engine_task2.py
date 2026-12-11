"""Unit tests for Task 2: Multi-Format Extraction Adapters."""

import io
import struct
import sys
import zipfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import docx
from app.ingestion.document_engine import CanonicalBlockType, DocumentFormat, default_processor_registry
import app.ingestion.document_engine.processors  # noqa: F401 - registers default processors


def _make_docx_bytes() -> bytes:
    d = docx.Document()
    d.add_heading("1. Policy Overview", level=1)
    p = d.add_paragraph("All employees must comply.")
    p.runs[0].bold = True
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text = "Role"
    t.cell(0, 1).text = "Access"
    t.cell(1, 0).text = "Admin"
    t.cell(1, 1).text = "Full"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _make_minimal_xlsx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Rates" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>Tier</t></si><si><t>Price</t></si><si><t>Pro</t></si><si><t>20</t></si></sst>',
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
            '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>'
            "</sheetData></worksheet>",
        )
    return buf.getvalue()


def _make_minimal_pptx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "ppt/slides/slide1.xml",
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Q4 Governance Review</a:t></a:r></a:p>"
            "<a:p><a:r><a:t>Zero external LLM parsing cost</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld>"
            "</p:sld>",
        )
    return buf.getvalue()


def _make_minimal_png_bytes() -> bytes:
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", 120, 80, 8, 2, 0, 0, 0)
    return sig + struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"


def test_registry_covers_all_required_formats():
    supported = set(default_processor_registry.list_supported_formats())
    expected = {
        DocumentFormat.PDF,
        DocumentFormat.DOCX,
        DocumentFormat.DOC,
        DocumentFormat.TXT,
        DocumentFormat.MD,
        DocumentFormat.RTF,
        DocumentFormat.HTML,
        DocumentFormat.XLSX,
        DocumentFormat.XLS,
        DocumentFormat.CSV,
        DocumentFormat.PPTX,
        DocumentFormat.PPT,
        DocumentFormat.IMAGE,
    }
    assert expected.issubset(supported)


def test_docx_xlsx_pptx_csv_html_rtf_md_txt_image_processors():
    # DOCX
    docx_doc = default_processor_registry.process(_make_docx_bytes(), "policy.docx")
    assert docx_doc.document_type == "DOCX"
    assert any(b.block_type == CanonicalBlockType.HEADING and "Policy Overview" in b.text for b in docx_doc.structure)
    assert any(b.block_type == CanonicalBlockType.PARAGRAPH and b.formatting and b.formatting.bold for b in docx_doc.structure)
    assert len(docx_doc.tables) == 1 and docx_doc.tables[0].headers == ["Role", "Access"]

    # XLSX
    xlsx_doc = default_processor_registry.process(_make_minimal_xlsx_bytes(), "rates.xlsx")
    assert xlsx_doc.document_type == "XLSX"
    assert xlsx_doc.metadata.sheet_count == 1
    assert xlsx_doc.tables[0].headers == ["Tier", "Price"]

    # PPTX
    pptx_doc = default_processor_registry.process(_make_minimal_pptx_bytes(), "deck.pptx")
    assert pptx_doc.document_type == "PPTX"
    assert pptx_doc.metadata.slide_count == 1
    assert any(b.block_type == CanonicalBlockType.SLIDE and b.text == "Q4 Governance Review" for b in pptx_doc.structure)

    # CSV
    csv_doc = default_processor_registry.process(b"Region,SLA\nUS,99.9%\nEU,99.95%\n", "sla.csv")
    assert csv_doc.tables[0].headers == ["Region", "SLA"]
    assert len(csv_doc.tables[0].rows) == 2

    # HTML (with unsafe script stripped)
    html_bytes = b"<html><body><script>alert(1)</script><h1>Terms</h1><p>Valid 30 days.</p><ul><li>Item A</li></ul></body></html>"
    html_doc = default_processor_registry.process(html_bytes, "terms.html")
    assert all("alert" not in b.text for b in html_doc.structure)
    assert any(b.block_type == CanonicalBlockType.HEADING and b.text == "Terms" for b in html_doc.structure)

    # RTF (fonttbl stripped)
    rtf_bytes = b"{\\rtf1\\ansi{\\fonttbl{\\f0 Arial;}}\\par Clause one applies.\\par Clause two applies.}"
    rtf_doc = default_processor_registry.process(rtf_bytes, "memo.rtf")
    assert all("Arial" not in b.text for b in rtf_doc.structure)
    assert any("Clause one applies" in b.text for b in rtf_doc.structure)

    # Markdown
    md_doc = default_processor_registry.process(b"# Title\n\n## Section\n\n- Bullet 1\n  - Nested\n", "guide.md")
    assert any(b.block_type == CanonicalBlockType.LIST_ITEM and b.indentation == 1 for b in md_doc.structure)

    # Image
    img_doc = default_processor_registry.process(_make_minimal_png_bytes(), "scan.png")
    assert img_doc.document_type == "IMAGE"
    assert img_doc.images[0].width == 120 and img_doc.images[0].height == 80


def test_real_enterprise_agreement_pdf_extraction():
    ea_path = BACKEND_DIR / "storage" / "uploads" / "84b97e4c-5163-4ea7-81f1-78166b4d4fca.pdf"
    if not ea_path.exists():
        return
    raw = ea_path.read_bytes()
    ea_doc = default_processor_registry.process(raw, "Enterprise Agreement.pdf", document_id="84b97e4c-5163-4ea7-81f1-78166b4d4fca")
    assert ea_doc.document_type == "PDF"
    assert ea_doc.metadata.page_count == 5
    assert len(ea_doc.pages) == 5
    assert "Enterprise Agreement" in ea_doc.pages[0].text
