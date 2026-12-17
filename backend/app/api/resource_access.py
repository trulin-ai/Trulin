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


async def folder_scope(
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
    permission = Permission.SOURCES_MANAGE if write else Permission.SOURCES_READ
    if not has_permission(user.role, permission):
        raise HTTPException(403, "Insufficient folder permissions.")
    stmt = select(Organization.governance_config).where(
        Organization.id == tenant, Organization.status == OrganizationStatus.ACTIVE
    )
    config = await db.scalar(stmt.with_for_update() if write else stmt)
    if key not in visible_workspaces(config, user.id):
        raise HTTPException(404, "Workspace not found.")
    return tenant, key
