import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.resource_access import active_member, folder_scope, workspace_claim_ids
from app.db.database import get_db
from app.db.models.folder import Folder
from app.db.models.user import User
from app.db.repositories.document_repository import DocumentRepository
from app.schemas.document import DocumentResponse
from app.schemas.folder import (
    DocumentMoveRequest,
    FolderCreate,
    FolderMetricsResponse,
    FolderMove,
    FolderResponse,
    FolderTreeNode,
    FolderUpdate,
)
from app.services.folder_service import FolderService

router = APIRouter(prefix="/folders", tags=["folders"])


@router.get("", response_model=List[FolderResponse] | List[FolderTreeNode])
async def list_folders(
    parent_id: Optional[uuid.UUID] = Query(None, description="Filter by immediate parent ID"),
    tree: bool = Query(False, description="Return nested hierarchy tree if true"),
    scope: tuple[uuid.UUID, str] = Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    """Lists workspace folders for the authenticated organization."""
    org_id, workspace_id = scope
    service = FolderService(db, workspace_id)
    return await service.list_folders(organization_id=org_id, parent_id=parent_id, as_tree=tree)


@router.post("", response_model=FolderResponse, status_code=status.HTTP_201_CREATED)
async def create_folder(
    folder_in: FolderCreate,
    current_user: User = Depends(active_member),
    scope: tuple[uuid.UUID, str] = Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    """Creates a new folder with normalized sibling uniqueness and depth limits."""
    org_id, workspace_id = scope
    service = FolderService(db, workspace_id)
    user_id = current_user.id
    result = await service.create_folder(organization_id=org_id, user_id=user_id, folder_in=folder_in)
    await db.commit()
    return result


@router.patch("/{folder_id}", response_model=FolderResponse)
async def update_folder(
    folder_id: uuid.UUID,
    folder_in: FolderUpdate,
    scope: tuple[uuid.UUID, str] = Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    """Renames or updates styling of a folder. System Inbox cannot be renamed."""
    org_id, workspace_id = scope
    service = FolderService(db, workspace_id)
    result = await service.update_folder(organization_id=org_id, folder_id=folder_id, folder_in=folder_in)
    await db.commit()
    return result


@router.post("/{folder_id}/move", response_model=FolderResponse)
async def move_folder(
    folder_id: uuid.UUID,
    move_in: FolderMove,
    scope: tuple[uuid.UUID, str] = Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    """
    Concurrency-safe transactional folder move.
    Guarantees cycle prevention, max depth <= 6, sibling uniqueness, and same-tenant isolation.
    """
    org_id, workspace_id = scope
    service = FolderService(db, workspace_id)
    result = await service.move_folder(
        organization_id=org_id,
        folder_id=folder_id,
        new_parent_id=move_in.new_parent_id,
    )
    await db.commit()
    return result


@router.delete("/{folder_id}")
async def delete_folder(
    folder_id: uuid.UUID,
    scope: tuple[uuid.UUID, str] = Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    """
    Deletes an empty folder.
    Strictly blocks deleting the system Inbox or non-empty folders (containing documents or subfolders).
    """
    org_id, workspace_id = scope
    service = FolderService(db, workspace_id)
    await service.delete_folder(organization_id=org_id, folder_id=folder_id)
    await db.commit()
    return {"success": True, "message": "Folder deleted successfully."}


@router.get("/{folder_id}/documents")
async def list_folder_documents(
    folder_id: uuid.UUID,
    recursive: bool = Query(False, description="Include documents from all descendant subfolders"),
    status: Optional[str] = Query(None, description="Filter by status (e.g. active, processing, failed)"),
    include_archived: bool = Query(False, description="Include inactive/archived/deleted documents"),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    scope: tuple[uuid.UUID, str] = Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    """Returns paginated documents within a folder or its entire subtree."""
    org_id, workspace_id = scope
    service = FolderService(db, workspace_id)
    doc_repo = DocumentRepository(db)

    await service.require_folder(org_id, folder_id)
    folder_ids = [folder_id]
    if recursive:
        descendants = await service._get_subtree_folders(org_id, folder_id)
        folder_ids.extend([d.id for d in descendants])

    docs = await doc_repo.list_by_folder_ids(
        organization_id=org_id,
        folder_ids=folder_ids,
        status_filter=status,
        include_archived=include_archived,
        limit=limit,
        offset=offset,
        load_version_content=False,
    )
    total = await doc_repo.count_by_folder_ids(
        organization_id=org_id,
        folder_ids=folder_ids,
        status_filter=status,
        include_archived=include_archived,
    )

    from app.api.v1.documents import (
        _get_claims_counts_for_documents,
        serialize_documents_with_slim_versions,
    )
    doc_ids = [d.id for d in docs]
    claims_counts = await _get_claims_counts_for_documents(db, doc_ids, await workspace_claim_ids(scope, db))
    items = await serialize_documents_with_slim_versions(db, docs, claims_counts)

    return {
        "folder_id": str(folder_id),
        "is_recursive": recursive,
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": items,
    }


@router.get("/{folder_id}/metrics", response_model=FolderMetricsResponse)
async def get_folder_metrics(
    folder_id: uuid.UUID,
    recursive: bool = Query(True, description="Evaluate subtree if true, or direct folder contents only"),
    scope: tuple[uuid.UUID, str] = Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns transparent factual status counts for documents and claims in scope.
    Evaluated strictly over current document versions.
    """
    org_id, workspace_id = scope
    service = FolderService(db, workspace_id)
    return await service.get_folder_metrics(organization_id=org_id, folder_id=folder_id, recursive=recursive)


@router.post("/move-document")
async def move_document_to_folder(
    req: DocumentMoveRequest,
    document_id: uuid.UUID = Query(..., description="Document ID to move"),
    scope: tuple[uuid.UUID, str] = Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    """Moves a document to another folder within the same organization."""
    org_id, workspace_id = scope
    service = FolderService(db, workspace_id)
    doc = await service.move_document(
        organization_id=org_id,
        document_id=document_id,
        destination_folder_id=req.destination_folder_id,
    )
    await db.commit()
    return {
        "success": True,
        "document_id": str(doc.id),
        "folder_id": str(doc.folder_id),
        "message": "Document moved successfully.",
    }


@router.post("/auto-organize")
async def auto_organize_workspace_folders(
    scope: tuple[uuid.UUID, str] = Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    """
    Intelligently provisions standard enterprise folders and auto-files
    unorganized / unclassified documents into appropriate domain and connector folders.
    """
    org_id, workspace_id = scope
    service = FolderService(db, workspace_id)
    result = await service.auto_organize_documents(organization_id=org_id)
    await db.commit()
    return result


@router.post("/migrate-slack")
async def migrate_slack_workspace_folders(
    scope: tuple[uuid.UUID, str] = Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    """
    Reroutes all Slack conversational threads into Slack Messages subfolders
    and all extracted attachments into Slack Documents subfolders.
    """
    org_id, workspace_id = scope
    service = FolderService(db, workspace_id)
    result = await service.migrate_existing_slack_documents(organization_id=org_id)
    await db.commit()
    return result



@router.get("/{folder_id}", response_model=FolderResponse)
async def get_folder(
    folder_id: uuid.UUID,
    scope: tuple[uuid.UUID, str] = Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    from sqlalchemy import select

    folder = await db.scalar(select(Folder).where(
        Folder.id == folder_id, Folder.organization_id == scope[0], Folder.workspace_id == scope[1]
    ))
    if folder is None:
        raise HTTPException(404, "Folder not found.")
    return FolderResponse.model_validate(folder)


@router.post("/{folder_id}/reconcile")
async def reconcile_legacy_tree(
    folder_id: uuid.UUID,
    scope: tuple[uuid.UUID, str] = Depends(folder_scope),
    user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    """Apply one operator-approved inventory. Never infer ownership from caller input."""
    import os
    from pydantic import BaseModel, ValidationError, Field
    from sqlalchemy import select, text
    from sqlalchemy.exc import IntegrityError
    from app.core.permissions import Permission, has_permission
    from app.db.models.document import Document
    from app.db.models.user_activity import UserActivityLog

    class Approval(BaseModel, extra="forbid"):
        organization_id: uuid.UUID
        workspace_id: str
        operator_id: uuid.UUID
        root_id: uuid.UUID
        folder_ids: set[uuid.UUID]
        document_ids: set[uuid.UUID]
        evidence_ref: str = Field(pattern=r"^[A-Za-z0-9._-]{1,128}$")

    if not has_permission(user.role, Permission.ORG_SETTINGS_MANAGE):
        raise HTTPException(403, "Organization settings permission required.")
    try:
        approved = Approval.model_validate_json(os.getenv("TRULIN_FOLDER_RECONCILIATION", ""))
    except ValidationError:
        raise HTTPException(403, "No approved reconciliation.") from None
    if (approved.organization_id, approved.workspace_id, approved.operator_id, approved.root_id) != (*scope, user.id, folder_id):
        raise HTTPException(403, "No matching reconciliation.")

    # folder_scope already locks the organization. Lock parents before reading descendants.
    tree = []
    frontier = {folder_id}
    while frontier:
        rows = list(await db.scalars(select(Folder).where(
            Folder.organization_id == scope[0],
            Folder.parent_id.in_(frontier) if tree else Folder.id == folder_id,
        ).with_for_update()))
        if any(row.workspace_id is not None or row.id not in approved.folder_ids
               or (not tree and row.parent_id is not None) for row in rows):
            raise HTTPException(409, "Tree does not match approval.")
        frontier = {row.id for row in rows}
        tree.extend(rows)
    if not tree or {row.id for row in tree} != approved.folder_ids:
        raise HTTPException(409, "Tree does not match approval.")
    docs = (await db.execute(select(Document.id, Document.organization_id).where(
        Document.folder_id.in_(approved.folder_ids)
    ).with_for_update())).all()
    if {doc.id for doc in docs} != approved.document_ids or any(doc.organization_id != scope[0] for doc in docs):
        raise HTTPException(409, "Documents do not match approval.")
    try:
        await db.execute(text("SET CONSTRAINTS enforce_folder_scope DEFERRED"))
        for row in tree:
            row.workspace_id = scope[1]
        db.add(UserActivityLog(organization_id=scope[0], user_id=user.id, user_name=user.name,
                               user_role=user.role.value, action_type="folder_reconciled",
                               target_type="folder", target_id=str(folder_id),
                               details=approved.model_dump(mode="json")))
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Conflicting folder ownership or name.") from None
    return {"assigned": len(tree), "documents": len(docs)}
