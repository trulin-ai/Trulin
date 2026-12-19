import uuid
from typing import Optional
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.security import decode_token
from app.db.database import get_db
from app.db.enums import OrganizationStatus, RecordStatus, UserRole
from app.db.models.user import User

security_bearer = HTTPBearer(auto_error=False)


async def get_optional_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security_bearer),
    db: AsyncSession = Depends(get_db),
) -> Optional[User]:
    """Extract and validate the current user from Bearer token if provided, else None."""
    if not credentials or not credentials.credentials:
        return None
    # A supplied but invalid credential must never silently become anonymous or
    # activate a development fallback.
    return await get_current_user(credentials=credentials, db=db)


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security_bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Ensure user is authenticated with a valid Bearer JWT token."""
    if not credentials or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication credentials were not provided. Please sign in.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        payload = decode_token(credentials.credentials)
        if payload.get("type") != "access":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token type. Access token required.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        user_id_str = payload.get("sub")
        if not user_id_str:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token payload missing subject identifier.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        user_id = uuid.UUID(user_id_str)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    stmt = select(User).where(User.id == user_id).options(selectinload(User.organization))
    res = await db.execute(stmt)
    user = res.scalar_one_or_none()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired: user account associated with this token was not found. Please sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if user.status != RecordStatus.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is deactivated or suspended.",
        )

    # Interactive access tokens are bound to the one authoritative active session.
    token_session_id = payload.get("session_id")
    if not token_session_id or not user.active_session_id or user.active_session_id != token_session_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="SESSION_SUPERSEDED: This session is no longer active. Please sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.organization or user.organization.status != OrganizationStatus.ACTIVE:
        raise HTTPException(403, "Active membership required.")
    if payload.get("org_id") and payload["org_id"] != str(user.organization_id):
        raise HTTPException(401, "Session membership changed.")
    return user


from app.core.permissions import Permission, has_permission, normalize_role_str


async def get_current_admin_user(
    current_user: User = Depends(get_current_user),
) -> User:
    """Ensure authenticated user has ADMIN authority."""
    if current_user.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator clearance required for this operation.",
        )
    return current_user


def require_permission(permission: Permission):
    """Legacy dependency name with the same authorization contract."""
    strict = require_authenticated_permission(permission)

    async def authorize(
        credentials: Optional[HTTPAuthorizationCredentials] = Depends(security_bearer),
        db: AsyncSession = Depends(get_db),
        user_role: Optional[str] = None,
    ) -> User:
        # Legacy callers may supply a role hint. Only the persisted role is authoritative.
        return await strict(await get_current_user(credentials, db))

    return authorize


def require_authenticated_permission(permission: Permission):
    """Strict RBAC dependency requiring an authenticated Bearer user with the given permission."""
    async def _strict_perm_checker(
        current_user: User = Depends(get_current_user),
    ) -> User:
        if not has_permission(current_user.role, permission):
            role_label = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access Denied: Role '{role_label.upper()}' lacks required permission '{permission.value}'.",
            )
        return current_user

    return _strict_perm_checker
