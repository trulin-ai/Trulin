from uuid import UUID

from fastapi import Depends, Header, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.permissions import Permission, has_permission
from app.core.workspace_scope import visible_workspaces
from app.db.database import get_db
from app.db.enums import OrganizationStatus, RecordStatus
from app.db.models.organization import Organization
from app.db.models.user import User


async def active_member(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> User:
    if user.status != RecordStatus.ACTIVE or not user.organization_id:
        raise HTTPException(403, "Active membership required.")
    active = await db.scalar(select(Organization.id).where(
        Organization.id == user.organization_id,
        Organization.status == OrganizationStatus.ACTIVE,
    ))
    if active is None:
        raise HTTPException(403, "Active membership required.")
    return user


def organization_access(permission: Permission | None = None):
    async def authorize(org_id: UUID, user: User = Depends(active_member)) -> User:
        if user.organization_id != org_id:
            raise HTTPException(404, "Organization not found.")
        if permission and not has_permission(user.role, permission):
            raise HTTPException(403, "Insufficient organization permissions.")
        return user

    return authorize


async def workspace_membership(
    request: Request,
    user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
    workspace_id: str | None = Query(None),
    workspace_header: str | None = Header(None, alias="X-Workspace-Id"),
    org_header: UUID | None = Header(None, alias="X-Organization-Id"),
    org_query: UUID | None = Query(None, alias="organization_id"),
) -> tuple[UUID, str]:
    tenant = user.organization_id
    if any(value is not None and value != tenant for value in (org_header, org_query)):
        raise HTTPException(403, "Organization scope mismatch.")
    if workspace_header is not None and workspace_id is not None and workspace_header != workspace_id:
        raise HTTPException(403, "Workspace scope mismatch.")
    key = workspace_id or workspace_header
    if not key or key == "all":
        raise HTTPException(422, "Select a workspace.")
    write = request.method != "GET"
    stmt = select(Organization.governance_config).where(
        Organization.id == tenant, Organization.status == OrganizationStatus.ACTIVE
    )
    config = await db.scalar(stmt.with_for_update() if write else stmt)
    if key not in visible_workspaces(config, user.id):
        raise HTTPException(404, "Workspace not found.")
    return tenant, key


async def folder_scope(
    request: Request,
    scope=Depends(workspace_membership),
    user: User = Depends(active_member),
) -> tuple[UUID, str]:
    permission = Permission.SOURCES_READ if request.method == "GET" else Permission.SOURCES_MANAGE
    if not has_permission(user.role, permission):
        raise HTTPException(403, "Insufficient folder permissions.")
    return scope


def governance_claim_ids(permission: Permission):
    """Scope governance writes without granting permission to manage sources."""
    async def authorize(
        scope=Depends(workspace_membership),
        user: User = Depends(active_member),
        db: AsyncSession = Depends(get_db),
    ):
        if not has_permission(user.role, permission):
            raise HTTPException(403, "Insufficient governance permissions.")
        return await workspace_claim_ids(scope, db)

    return authorize


async def workspace_claim_ids(scope=Depends(folder_scope), db: AsyncSession = Depends(get_db)):
    from app.db.repositories.claim_repository import scoped_claim_ids
    from app.services.folder_service import FolderService

    return scoped_claim_ids(scope[0], FolderService(db, scope[1]).folder_ids(scope[0]))


async def require_isolated_document(db, document_id, visible_ids):
    """Reject writes that could cascade to claims or conflicts outside the workspace."""
    from sqlalchemy import or_
    from app.db.models.claim import Claim
    from app.db.models.claim_conflict import ClaimConflict
    from app.db.models.claim_evidence import ClaimEvidence
    from app.db.models.document_version import DocumentVersion
    from app.db.repositories.claim_repository import conflict_scope

    versions = select(DocumentVersion.id).where(DocumentVersion.document_id == document_id)
    affected = select(Claim.id).where(or_(
        Claim.document_version_id.in_(versions),
        Claim.evidence.any(ClaimEvidence.document_id == document_id),
    )).correlate(None)
    unsafe = select(ClaimConflict.id).where(
        or_(ClaimConflict.claim_a_id.in_(affected), ClaimConflict.claim_b_id.in_(affected),
            ClaimConflict.resolved_claim_id.in_(affected)),
        ~conflict_scope(visible_ids),
    )
    if await db.scalar(affected.where(~Claim.id.in_(visible_ids))) or await db.scalar(unsafe):
        raise HTTPException(409, "Document requires a provenance review before modification.")


def workspace_access(permission: Permission):
    async def authorize(scope=Depends(workspace_membership), user=Depends(active_member)):
        if not has_permission(user.role, permission):
            raise HTTPException(403, "Insufficient operation permissions. Separation of Duties enforced.")
        return scope

    return authorize


def workspace_sources(db, scope):
    """Connectors belong to a tenant. Never expose a connector spanning other folders."""
    from sqlalchemy import or_
    from app.db.models.data_source import DataSource
    from app.db.models.document import Document
    from app.services.folder_service import FolderService

    folders = FolderService(db, scope[1]).folder_ids(scope[0])
    outside = select(Document.id).where(
        Document.source_id == DataSource.id,
        or_(Document.organization_id != scope[0], Document.folder_id.is_(None),
            ~Document.folder_id.in_(folders)),
    ).correlate(DataSource)
    return select(DataSource.id).where(
        DataSource.organization_id == scope[0],
        DataSource.workspace_id == scope[1],
        DataSource.status == RecordStatus.ACTIVE,
        ~outside.exists()
    ).correlate(None)


def decision_scope(scope, claim_ids):
    """Every context item must identify visible evidence. Exclude unbound legacy rows.

    Uses regex-guarded UUID casts so PostgreSQL can look up claims via claims_pkey
    instead of casting the indexed PK column to text and sequentially scanning claims.
    """
    from sqlalchemy import case, cast, func, literal, or_
    from sqlalchemy.dialects.postgresql import UUID as PG_UUID
    from app.db.models.claim import Claim
    from app.db.models.decision_evaluation import DecisionEvaluation as Decision

    uuid_re = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
    items = Decision.context_items
    array = case((func.json_typeof(items) == 'array', items), else_=literal([], type_=items.type))
    item = func.json_array_elements(array).table_valued('value').alias('evidence')
    raw_cid = item.c.value.op('->>')('claim_id')
    parsed_cid = case(
        (raw_cid.op('~')(uuid_re), cast(raw_cid, PG_UUID(as_uuid=True))),
        else_=None,
    )
    version = item.c.value.op('->>')('claim_version')
    parsed_vid = case(
        (version.op('~')(uuid_re), cast(version, PG_UUID(as_uuid=True))),
        else_=None,
    )
    matched = select(Claim.id).where(
        Claim.id == parsed_cid,
        Claim.id.in_(claim_ids),
        or_(version.is_(None), Claim.document_version_id == parsed_vid),
    ).correlate(item)
    unsafe = select(1).select_from(item).where(~matched.exists()).correlate(Decision)
    return (Decision.organization_id == scope[0]) & (func.json_array_length(array) > 0) & ~unsafe.exists()
