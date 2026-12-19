from datetime import datetime, timezone
import logging
import re
import secrets
import urllib.parse
import uuid
from typing import Any, Dict, List, Optional
import httpx
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

logger = logging.getLogger(__name__)

from app.core.config import settings
from app.core.security import create_access_token, create_refresh_token, get_password_hash
from app.db.enums import OrganizationStatus, RecordStatus, UserRole
from app.db.models.organization import Organization
from app.db.models.organization_invite import OrganizationInvite
from app.db.models.user import User
from app.schemas.auth import TokenResponse, UserResponse
from app.schemas.sso import (
    SSOAuthorizeResponse,
    SSOCallbackRequest,
    SSOProviderInfo,
    SSOSandboxLoginRequest,
)


def _build_user_response(user: User) -> UserResponse:
    org_name = user.organization.name if user.organization else "Enterprise Tenant"
    return UserResponse(
        id=user.id,
        organization_id=user.organization_id,
        organization_name=org_name,
        name=user.name,
        email=user.email,
        role=user.role.value if hasattr(user.role, "value") else str(user.role),
        status=user.status.value if hasattr(user.status, "value") else str(user.status),
        avatar_url=user.avatar_url,
        title=user.title,
        department=user.department,
        phone=getattr(user, "phone", None),
        bio=getattr(user, "bio", None),
        timezone=getattr(user, "timezone", None),
        user_preferences=getattr(user, "user_preferences", None) or {},
        active_device_id=getattr(user, "last_active_device", None),
    )


class SSOService:
    """Enterprise SSO & Identity Federation Service for Context Trust Layer.
    
    Supports Google Workspace, Microsoft Entra ID (Azure AD), and Okta OIDC,
    with automatic corporate email domain tenant resolution and developer sandbox mode.
    """

    KNOWN_DOMAIN_MAPPINGS = {
        "trulin.ai": "Trulin Trust Workspace",
        "demo.com": "Trulin Trust Workspace",
        "ssfa.com": "Trulin Trust Workspace",
        "enterprise.org": "Enterprise AI Governance",
        "audit.internal": "Audit & Compliance Gateway",
    }

    @classmethod
    def get_providers(cls):
        return []

    @classmethod
    def get_authorization_url(cls, provider, redirect_uri=None):
        raise HTTPException(503, "Verified SSO is unavailable.")

    @classmethod
    async def exchange_and_login(cls, db, req):
        # No provider assertion may be consumed without a bound OIDC transaction.
        raise HTTPException(503, "Verified SSO is unavailable.")

    @classmethod
    async def sandbox_login(
        cls,
        db: AsyncSession,
        req: SSOSandboxLoginRequest,
    ) -> TokenResponse:
        """Instant corporate domain SSO login for developer testing and multi-tenant domain verification."""
        if not settings.is_dev_env() or not settings.enable_dev_identities:
            raise HTTPException(403, "Sandbox identities disabled.")
        email = str(req.corporate_email).strip().lower()
        name = req.full_name or email.split("@")[0].replace(".", " ").title()
        
        target_role = None
        if req.role:
            try:
                target_role = UserRole(req.role.lower())
            except ValueError:
                target_role = UserRole.DEVELOPER

        return await cls._resolve_or_create_tenant_and_user(
            db=db,
            email=email,
            name=name,
            provider=req.provider,
            explicit_org_name=req.organization_name,
            explicit_role=target_role,
            device_id=req.device_id,
        )

    @classmethod
    async def _resolve_or_create_tenant_and_user(
        cls,
        db: AsyncSession,
        email: str,
        name: str,
        provider: str,
        avatar_url: Optional[str] = None,
        explicit_org_name: Optional[str] = None,
        explicit_role: Optional[UserRole] = None,
        device_id: Optional[str] = None,
    ) -> TokenResponse:
        """Resolve enterprise tenant based on email domain, auto-provision organization and user."""
        email = email.strip().lower()
        domain = email.split("@")[-1] if "@" in email else "enterprise.local"

        if not avatar_url:
            if provider == "google":
                avatar_url = f"https://ui-avatars.com/api/?name={urllib.parse.quote(name)}&background=4285F4&color=fff&size=256&bold=true"
            else:
                avatar_url = f"https://api.dicebear.com/7.x/bottts/svg?seed={name.replace(' ', '')}"

        # 1. Query existing User records across all organizations
        user_stmt = (
            select(User)
            .where(User.email.ilike(email))
            .options(selectinload(User.organization))
            .order_by(User.created_at.desc())
        )
        res_users = await db.execute(user_stmt)
        existing_memberships = list(res_users.scalars().all())

        # 2. Query pending invitations for this email
        invite_stmt = (
            select(OrganizationInvite)
            .where(
                (OrganizationInvite.email.ilike(email)) & (OrganizationInvite.status == "pending")
            )
            .options(selectinload(OrganizationInvite.organization), selectinload(OrganizationInvite.invited_by))
            .order_by(OrganizationInvite.created_at.desc())
        )
        res_invites = await db.execute(invite_stmt)
        pending_invites = list(res_invites.scalars().all())

        is_new_user = False
        active_user: Optional[User] = None

        if not existing_memberships:
            # BRAND NEW USER: Auto-provision initial organization and make user the Admin
            is_new_user = True
            if explicit_org_name:
                org_name = explicit_org_name.strip()
                org_slug = re.sub(r"[^a-zA-Z0-9-]", "-", org_name.lower())[:50]
            elif domain in cls.KNOWN_DOMAIN_MAPPINGS:
                org_name = cls.KNOWN_DOMAIN_MAPPINGS[domain]
                org_slug = re.sub(r"[^a-zA-Z0-9-]", "-", domain.lower())[:50]
            elif domain in ["gmail.com", "googlemail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com"]:
                org_name = f"{name}'s Organization (Pending Setup)"
                org_slug = re.sub(r"[^a-zA-Z0-9-]", "-", f"org-{email.split('@')[0]}-{secrets.token_hex(2)}")[:50]
            else:
                base_name = domain.split(".")[0].replace("-", " ").title()
                org_name = f"{base_name} Enterprise"
                org_slug = re.sub(r"[^a-zA-Z0-9-]", "-", domain.lower())[:50]

            # Ensure unique slug
            existing_org_stmt = select(Organization).where(Organization.slug == org_slug).limit(1)
            if (await db.execute(existing_org_stmt)).scalar_one_or_none():
                org_slug = f"{org_slug[:45]}-{secrets.token_hex(2)}"

            new_org = Organization(
                id=uuid.uuid4(),
                name=org_name,
                slug=org_slug,
                status=OrganizationStatus.ACTIVE,
                setup_completed=False,
                governance_config={
                    "workspaces": [{
                        "id": f"ws_{secrets.token_hex(5)}",
                        "name": "General Workspace",
                        "domain": "governance",
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    }]
                },
            )
            db.add(new_org)
            await db.flush()

            # The user is the Admin of their new workspace
            user_role = explicit_role or UserRole.ADMIN
            user_prefs = {}
            if provider == "google" and avatar_url:
                user_prefs["google_avatar_url"] = avatar_url

            active_user = User(
                id=uuid.uuid4(),
                organization_id=new_org.id,
                name=name,
                email=email,
                role=user_role,
                status=RecordStatus.ACTIVE,
                is_verified=True,
                avatar_url=avatar_url,
                title="Workspace Lead" if provider == "google" else f"Corporate SSO ({provider.capitalize()})",
                department="AI Governance & Operations",
                user_preferences=user_prefs,
                hashed_password=get_password_hash(uuid.uuid4().hex),
            )
            db.add(active_user)
            await db.flush()
            active_user.organization = new_org
            existing_memberships.append(active_user)
        else:
            # EXISTING USER: Select primary active membership
            active_user = existing_memberships[0]
            active_user.is_verified = True
            if provider == "google" and avatar_url:
                # Update with Google mail profile photo on sign in
                active_user.avatar_url = avatar_url
                prefs = dict(active_user.user_preferences or {})
                prefs["google_avatar_url"] = avatar_url
                active_user.user_preferences = prefs
            elif avatar_url and not active_user.avatar_url:
                active_user.avatar_url = avatar_url
            await db.flush()

        session_id = str(uuid.uuid4())
        active_user.active_session_id = session_id
        if device_id:
            active_user.last_active_device = device_id
        await db.commit()
        await db.refresh(active_user)

        # 3. Generate JWT Tokens
        access_token = create_access_token(
            subject=str(active_user.id),
            claims={
                "email": active_user.email,
                "role": active_user.role.value if hasattr(active_user.role, "value") else str(active_user.role),
                "org_id": str(active_user.organization_id),
                "name": active_user.name,
                "auth_provider": provider,
                "session_id": session_id,
            },
        )
        refresh_token = create_refresh_token(subject=str(active_user.id), session_id=session_id)

        # 4. Build multi-organization memberships list
        org_list = []
        for mem in existing_memberships:
            if mem.organization:
                org_list.append({
                    "id": str(mem.organization.id),
                    "name": mem.organization.name,
                    "slug": mem.organization.slug,
                    "role": mem.role.value if hasattr(mem.role, "value") else str(mem.role),
                    "setup_completed": bool(getattr(mem.organization, "setup_completed", False)),
                    "governance_config": {k: v for k, v in (mem.organization.governance_config or {}).items() if k != "workspaces"},
                    "domain_whitelist": mem.organization.domain_whitelist or [],
                })

        # 5. Build pending invitations list
        pending_list = []
        for inv in pending_invites:
            pending_list.append({
                "id": str(inv.id),
                "organization_id": str(inv.organization_id),
                "organization_name": inv.organization.name if inv.organization else "Enterprise Tenant",
                "organization_slug": inv.organization.slug if inv.organization else "tenant",
                "role": inv.role.value if hasattr(inv.role, "value") else str(inv.role),
                "token": inv.token,
                "invited_by": inv.invited_by.name if inv.invited_by else "Admin",
                "created_at": inv.created_at.isoformat(),
            })

        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            user=_build_user_response(active_user),
            is_new_user=is_new_user,
            pending_invitations=pending_list,
            organizations=org_list,
        )
