from pathlib import Path
import zipfile

out_dir = Path(r"B:\Trulin\verify-artifacts\pq2-two-defects-20261229\fixtures")
out_dir.mkdir(parents=True, exist_ok=True)


def make_docx(path: Path, text: str) -> None:
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '</Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        '</Relationships>'
    )
    escaped = (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body>'
        f'<w:p><w:r><w:t>{escaped}</w:t></w:r></w:p>'
        '<w:sectPr/>'
        '</w:body>'
        '</w:document>'
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document_xml)


v1_text = (
    "VERIFIED_ORIGINAL_TEXT: Standard employee travel reimbursement up to $500 USD "
    "is approved by the department manager. Expenses exceeding $500 USD require "
    "Vice President approval within 48 hours."
)
v2_text = (
    "VERIFIED_V2_TEXT: Standard employee travel reimbursement up to $880 USD "
    "is approved by the department manager. Expenses exceeding $880 USD require "
    "Vice President approval within 24 hours."
)

v1_path = out_dir / "v1.docx"
v2_path = out_dir / "v2.docx"
make_docx(v1_path, v1_text)
make_docx(v2_path, v2_text)
print(f"Wrote {v1_path} ({v1_path.stat().st_size} bytes)")
print(f"Wrote {v2_path} ({v2_path.stat().st_size} bytes)")
