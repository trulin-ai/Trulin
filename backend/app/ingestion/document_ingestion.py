import uuid
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.repositories.document_repository import DocumentRepository
from app.ingestion.base import RawDocument
from app.normalization.normalizer import DocumentNormalizer, NormalizedDocument
from app.schemas.document import DocumentCreate


class DocumentIngestionService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.doc_repo = DocumentRepository(session)
        self.normalizer = DocumentNormalizer()

    @staticmethod
    def calculate_hash(content: str) -> str:
        return DocumentNormalizer.compute_content_hash(content)

    def normalize_payload(
        self,
        raw_doc: RawDocument | DocumentCreate,
    ) -> NormalizedDocument:
        """Normalizes and validates incoming document payload."""
        doc_type = getattr(raw_doc, "document_type", "document") or "document"
        metadata = getattr(raw_doc, "metadata", None) or {}
        author = getattr(raw_doc, "author", None)
        created_at = getattr(raw_doc, "created_at", None)
        updated_at = getattr(raw_doc, "updated_at", None)

        return self.normalizer.normalize(
            title=raw_doc.title,
            content=raw_doc.content,
            organization_id=raw_doc.organization_id,
            source_id=raw_doc.source_id,
            document_type=doc_type,
            external_id=raw_doc.external_id,
            author=author,
            created_at=created_at,
            updated_at=updated_at,
            metadata=metadata,
        )

    async def ingest_document_with_dedup(
        self,
        doc_in: DocumentCreate | RawDocument,
    ) -> tuple[Document, DocumentVersion, NormalizedDocument, bool]:
        """Ingests document returning is_changed=False if content_hash matches current version."""
        # 1. Execute canonical normalization and domain validation
        normalized = self.normalize_payload(doc_in)

        # 2. Compute SHA-256 content hash
        content_hash = self.normalizer.compute_content_hash(normalized.content)
        content_uri = normalized.content

        # 3. Resolve deterministic workspace folder for workspace-bound connectors when omitted
        owner_id = getattr(doc_in, "owner_id", None)
        folder_id = getattr(doc_in, "folder_id", None)
        if folder_id is None and normalized.source_id is not None:
            from sqlalchemy import select
            from app.db.models.data_source import DataSource
            from app.db.models.folder import Folder

            source = await self.session.get(DataSource, normalized.source_id)
            if source is not None and source.organization_id == normalized.organization_id and source.workspace_id:
                existing_folder_id = await self.session.scalar(
                    select(Folder.id).where(
                        Folder.organization_id == source.organization_id,
                        Folder.workspace_id == source.workspace_id,
                        Folder.name == source.name,
                        Folder.parent_id.is_(None),
                    ).limit(1)
                )
                if existing_folder_id is not None:
                    folder_id = existing_folder_id
                else:
                    folder = Folder(
                        organization_id=source.organization_id,
                        workspace_id=source.workspace_id,
                        name=source.name or "Connector Source",
                        depth=0,
                    )
                    self.session.add(folder)
                    await self.session.flush()
                    folder_id = folder.id

        # 4. Create or match existing version via deduplication
        document, version, is_changed = await self.doc_repo.get_or_create_version_with_dedup(
            organization_id=normalized.organization_id,
            source_id=normalized.source_id,
            title=normalized.title,
            content_uri=content_uri,
            content_hash=content_hash,
            document_type=normalized.document_type,
            external_id=normalized.external_id,
            owner_id=owner_id,
            folder_id=folder_id,
        )

        return document, version, normalized, is_changed

    async def ingest_document(
        self,
        doc_in: DocumentCreate | RawDocument,
    ) -> tuple[Document, DocumentVersion, NormalizedDocument]:
        document, version, normalized, _ = await self.ingest_document_with_dedup(doc_in)
        return document, version, normalized

