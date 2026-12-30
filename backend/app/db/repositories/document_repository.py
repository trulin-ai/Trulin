import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, selectinload

from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.enums import RecordStatus
from app.db.repositories.base import BaseRepository


class DocumentRepository(BaseRepository[Document]):
    def __init__(self, session: AsyncSession):
        super().__init__(Document, session)

    async def get_by_id_with_versions(
        self,
        document_id: uuid.UUID,
    ) -> Document | None:
        stmt = (
            select(Document)
            .where(Document.id == document_id)
            .options(selectinload(Document.versions))
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_external_id(
        self,
        organization_id: uuid.UUID,
        source_id: uuid.UUID,
        external_id: str,
    ) -> Document | None:
        stmt = select(Document).where(
            Document.organization_id == organization_id,
            Document.source_id == source_id,
            Document.external_id == external_id,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_by_organization(
        self,
        organization_id: uuid.UUID,
        source_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
        include_archived: bool = False,
        workspace_id: str | None = None,
        cursor: tuple[datetime, uuid.UUID] | None = None,
        load_version_content: bool = True,
    ) -> Sequence[Document]:
        stmt = select(Document).where(Document.organization_id == organization_id)
        if workspace_id is not None:
            from app.db.models.folder import Folder
            stmt = stmt.where(Document.folder_id.in_(select(Folder.id).where(
                Folder.organization_id == organization_id, Folder.workspace_id == workspace_id
            )))
        if not include_archived:
            stmt = stmt.where(
                Document.status.notin_([RecordStatus.INACTIVE, RecordStatus.DELETED])
            )
        if source_id and isinstance(source_id, uuid.UUID):
            stmt = stmt.where(Document.source_id == source_id)
        if cursor is not None:
            cursor_ts, cursor_id = cursor
            # Matches ORDER BY created_at DESC, id ASC exactly.
            stmt = stmt.where(
                or_(
                    Document.created_at < cursor_ts,
                    and_(Document.created_at == cursor_ts, Document.id > cursor_id),
                )
            )
        stmt = stmt.order_by(Document.created_at.desc(), Document.id.asc())
        if cursor is None and offset:
            stmt = stmt.offset(offset)
        stmt = stmt.limit(limit)
        if load_version_content:
            stmt = stmt.options(selectinload(Document.versions))
        else:
            # Exclude potentially large document bodies on list queries (detail endpoint loads full content).
            stmt = stmt.options(
                load_only(
                    Document.id,
                    Document.organization_id,
                    Document.source_id,
                    Document.folder_id,
                    Document.owner_id,
                    Document.external_id,
                    Document.title,
                    Document.document_type,
                    Document.content_hash,
                    Document.status,
                    Document.created_at,
                    Document.updated_at,
                )
            )
        result = await self.session.execute(stmt)
        return result.scalars().all()

    async def list_slim_versions_for_documents(
        self,
        document_ids: Sequence[uuid.UUID],
    ) -> dict[uuid.UUID, list[dict]]:
        """Fetch DocumentVersion metadata for list views without reading content_uri TEXT bodies."""
        if not document_ids:
            return {}
        stmt = (
            select(
                DocumentVersion.id,
                DocumentVersion.document_id,
                DocumentVersion.version_number,
                DocumentVersion.content_hash,
                DocumentVersion.modified_at,
                DocumentVersion.is_current,
                DocumentVersion.created_at,
            )
            .where(DocumentVersion.document_id.in_(list(document_ids)))
            .order_by(DocumentVersion.document_id, DocumentVersion.version_number.desc(), DocumentVersion.id.asc())
        )
        rows = (await self.session.execute(stmt)).all()
        grouped: dict[uuid.UUID, list[dict]] = {}
        for row in rows:
            grouped.setdefault(row.document_id, []).append({
                "id": row.id,
                "document_id": row.document_id,
                "version_number": row.version_number,
                "content_uri": None,
                "content_hash": row.content_hash,
                "modified_at": row.modified_at,
                "is_current": row.is_current,
                "created_at": row.created_at,
            })
        return grouped

    async def get_or_create_version_with_dedup(
        self,
        organization_id: uuid.UUID,
        source_id: uuid.UUID,
        title: str,
        content_uri: str | None,
        content_hash: str | None,
        document_type: str | None = "policy",
        external_id: str | None = None,
        owner_id: uuid.UUID | None = None,
        folder_id: uuid.UUID | None = None,
    ) -> tuple[Document, DocumentVersion, bool]:
        """
        Idempotent document ingestion with SHA-256 deduplication and shared doc:<id> coordination.
        Returns:
            (document, version, is_changed: bool)
            - is_changed is True if this is a newly created document or a modified version.
            - is_changed is False if the document already exists with identical content_hash.
        """
        from app.services.document_lifecycle import (
            current_document_version,
            lock_document,
            lock_document_identity,
            lock_source,
            locked_get,
        )
        from app.db.models.data_source import DataSource
        from fastapi import HTTPException

        # Global lock order step 1: serialize against source deletion/archive BEFORE doc-id / doc locks.
        await lock_source(self.session, source_id)
        source_row = await locked_get(self.session, DataSource, source_id)
        if source_row is None or source_row.organization_id != organization_id:
            raise HTTPException(status_code=404, detail="Data source not found.")
        if source_row.status != RecordStatus.ACTIVE:
            raise HTTPException(status_code=409, detail="Data source is inactive or undergoing deletion.")

        # Global lock order step 2: serialize concurrent creation/lookup for the same logical identity key.
        if external_id:
            await lock_document_identity(self.session, organization_id, source_id, f"ext:{external_id}")
        elif folder_id and title:
            await lock_document_identity(
                self.session,
                organization_id,
                source_id,
                f"folder:{folder_id}:title:{title.strip().lower()}",
            )

        async def _find_candidate() -> Document | None:
            found = None
            # 1. Exact match by (organization_id, source_id, external_id)
            if external_id:
                found = await self.get_by_external_id(
                    organization_id=organization_id,
                    source_id=source_id,
                    external_id=external_id,
                )

            # 2. Match within same source and target folder by normalized title or content_hash
            # ONLY when external_id is absent. Provider-supplied external_id is authoritative identity
            # so distinct upstream assets with identical text/title never collapse into one document.
            if not external_id and not found and folder_id:
                if title:
                    stmt = (
                        select(Document)
                        .where(
                            Document.organization_id == organization_id,
                            Document.source_id == source_id,
                            Document.folder_id == folder_id,
                            func.lower(func.trim(Document.title)) == title.strip().lower(),
                        )
                        .order_by(Document.created_at.asc())
                        .limit(1)
                    )
                    res = await self.session.execute(stmt)
                    found = res.scalar_one_or_none()

                if not found and content_hash:
                    stmt = (
                        select(Document)
                        .where(
                            Document.organization_id == organization_id,
                            Document.source_id == source_id,
                            Document.folder_id == folder_id,
                            Document.content_hash == content_hash,
                        )
                        .order_by(Document.created_at.asc())
                        .limit(1)
                    )
                    res = await self.session.execute(stmt)
                    found = res.scalar_one_or_none()

            # 3. Same-source match by title and content_hash (only when no external_id)
            if not external_id and not found and title and content_hash:
                stmt = (
                    select(Document)
                    .where(
                        Document.organization_id == organization_id,
                        Document.source_id == source_id,
                        func.lower(func.trim(Document.title)) == title.strip().lower(),
                        Document.content_hash == content_hash,
                    )
                    .order_by(Document.created_at.asc())
                    .limit(1)
                )
                res = await self.session.execute(stmt)
                found = res.scalar_one_or_none()

            # 4. Same-source match by content_hash alone (only when no external_id)
            if not external_id and not found and content_hash:
                stmt = (
                    select(Document)
                    .where(
                        Document.organization_id == organization_id,
                        Document.source_id == source_id,
                        Document.content_hash == content_hash,
                    )
                    .order_by(Document.created_at.asc())
                    .limit(1)
                )
                res = await self.session.execute(stmt)
                found = res.scalar_one_or_none()
            return found

        document = await _find_candidate()
        if document is not None:
            # Acquire shared doc:<id> advisory lock and reload fresh state (never trust pre-lock ORM snapshot).
            candidate_id = document.id
            await lock_document(self.session, candidate_id)
            document = await locked_get(self.session, Document, candidate_id)

        if document and document.folder_id != folder_id:
            from app.db.models.folder import Folder
            from fastapi import HTTPException

            # A matching hash or external ID does not authorize a workspace transfer.
            scopes = dict((await self.session.execute(select(Folder.id, Folder.workspace_id).where(
                Folder.organization_id == organization_id, Folder.id.in_([document.folder_id, folder_id])
            ).with_for_update())).all())
            if ((folder_id and folder_id not in scopes)
                    or (document.folder_id and document.folder_id not in scopes)
                    or scopes.get(folder_id) != scopes.get(document.folder_id)):
                raise HTTPException(409, "Document association conflicts with the selected scope.")

        if not document:
            # Brand new document — lock its UUID as well before creating v1 so subsequent mutations serialize.
            new_doc_id = uuid.uuid4()
            await lock_document(self.session, new_doc_id)
            document = Document(
                id=new_doc_id,
                organization_id=organization_id,
                source_id=source_id,
                folder_id=folder_id,
                owner_id=owner_id,
                title=title,
                document_type=document_type,
                external_id=external_id,
                content_uri=content_uri,
                content_hash=content_hash,
            )
            self.session.add(document)
            await self.session.flush()
            await self.session.refresh(document)

            version = DocumentVersion(
                document_id=document.id,
                version_number=1,
                content_uri=content_uri,
                content_hash=content_hash,
                is_current=True,
            )
            self.session.add(version)
            await self.session.flush()
            await self.session.refresh(version)
            return document, version, True

        # Existing document: Update owner_id if not present or passed
        if owner_id and not document.owner_id:
            document.owner_id = owner_id
            await self.session.flush()

        # Existing document: Assign or update folder_id if passed
        if folder_id and document.folder_id != folder_id:
            document.folder_id = folder_id
            await self.session.flush()

        # Existing document: Clean up title if previously contaminated by path
        if title and document.title != title:
            if "/" in document.title or "\\" in document.title:
                document.title = title
                await self.session.flush()

        # Lock existing version rows under doc:<id> before checking dedup or superseding.
        current_version = await current_document_version(self.session, document.id, for_update=True)
        if current_version and current_version.content_hash and content_hash:
            if current_version.content_hash.strip().lower() == content_hash.strip().lower():
                # Document is identical -> Deduplication match (UNCHANGED)
                return document, current_version, False

        # Content is new or modified -> Create new incremented version under lock
        stmt = (
            select(DocumentVersion.version_number)
            .where(DocumentVersion.document_id == document.id)
            .order_by(DocumentVersion.version_number.desc())
            .limit(1)
            .with_for_update()
        )
        res = await self.session.execute(stmt)
        latest_version = res.scalar_one_or_none() or 0
        next_version_num = latest_version + 1

        # Update document header
        document.title = title
        document.content_uri = content_uri
        document.content_hash = content_hash
        await self.session.flush()

        # Deactivate existing current versions
        await self.session.execute(
            update(DocumentVersion)
            .where(DocumentVersion.document_id == document.id)
            .values(is_current=False)
        )
        await self.session.flush()

        # Create new current version
        new_version = DocumentVersion(
            document_id=document.id,
            version_number=next_version_num,
            content_uri=content_uri,
            content_hash=content_hash,
            is_current=True,
        )
        self.session.add(new_version)
        await self.session.flush()
        await self.session.refresh(new_version)

        # Supersede claims from prior versions of this document
        from app.db.repositories.claim_repository import ClaimRepository
        claim_repo = ClaimRepository(self.session)
        await claim_repo.supersede_claims_for_document(document.id, new_version.id)

        return document, new_version, True

    async def create_document_with_version(
        self,
        organization_id: uuid.UUID,
        source_id: uuid.UUID,
        title: str,
        content_uri: str | None,
        content_hash: str | None,
        document_type: str | None = "policy",
        external_id: str | None = None,
    ) -> tuple[Document, DocumentVersion]:
        doc, ver, _ = await self.get_or_create_version_with_dedup(
            organization_id=organization_id,
            source_id=source_id,
            title=title,
            content_uri=content_uri,
            content_hash=content_hash,
            document_type=document_type,
            external_id=external_id,
        )
        return doc, ver

    async def get_current_version(
        self,
        document_id: uuid.UUID,
    ) -> DocumentVersion | None:
        stmt = select(DocumentVersion).where(
            DocumentVersion.document_id == document_id,
            DocumentVersion.is_current.is_(True),
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_by_folder_ids(
        self,
        organization_id: uuid.UUID,
        folder_ids: list[uuid.UUID],
        status_filter: str | None = None,
        include_archived: bool = False,
        limit: int = 50,
        offset: int = 0,
        load_version_content: bool = True,
    ) -> Sequence[Document]:
        stmt = select(Document).where(
            Document.organization_id == organization_id,
            Document.folder_id.in_(folder_ids),
        )
        if status_filter:
            stmt = stmt.where(Document.status == status_filter)
        elif not include_archived:
            stmt = stmt.where(
                Document.status.notin_([RecordStatus.INACTIVE, RecordStatus.DELETED])
            )
        stmt = (
            stmt.order_by(Document.updated_at.desc(), Document.id)
            .offset(offset)
            .limit(limit)
        )
        if load_version_content:
            stmt = stmt.options(selectinload(Document.versions))
        else:
            stmt = stmt.options(
                load_only(
                    Document.id,
                    Document.organization_id,
                    Document.source_id,
                    Document.folder_id,
                    Document.owner_id,
                    Document.external_id,
                    Document.title,
                    Document.document_type,
                    Document.content_hash,
                    Document.status,
                    Document.created_at,
                    Document.updated_at,
                )
            )
        result = await self.session.execute(stmt)
        return result.scalars().all()

    async def count_by_folder_ids(
        self,
        organization_id: uuid.UUID,
        folder_ids: list[uuid.UUID],
        status_filter: str | None = None,
        include_archived: bool = False,
    ) -> int:
        from sqlalchemy import func
        stmt = select(func.count(Document.id)).where(
            Document.organization_id == organization_id,
            Document.folder_id.in_(folder_ids),
        )
        if status_filter:
            stmt = stmt.where(Document.status == status_filter)
        elif not include_archived:
            stmt = stmt.where(
                Document.status.notin_([RecordStatus.INACTIVE, RecordStatus.DELETED])
            )
        result = await self.session.execute(stmt)
        return result.scalar() or 0
