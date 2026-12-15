"""PDF Exporter for CanonicalDocument v2.0."""

from __future__ import annotations

from app.ingestion.document_engine.schema import CanonicalDocument


class PdfExporter:
    """Renders a CanonicalDocument into an A4 PDF matching the Document Preview UI."""

    @staticmethod
    def export(doc: CanonicalDocument) -> bytes:
        from app.api.v1.documents import _build_pdf_bytes_from_document

        md_content = doc.to_markdown()
        return _build_pdf_bytes_from_document(
            title=doc.metadata.title or "Document",
            external_id=None,
            content=md_content,
        )
