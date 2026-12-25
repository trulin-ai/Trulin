import asyncio
import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
import urllib.parse
import uuid
from typing import Any, Dict, List, Optional
import httpx
import jwt
from fastapi import HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

logger = logging.getLogger(__name__)

from app.core.config import settings
from app.core.security import JWT_SECRET_KEY, create_access_token, create_refresh_token, get_password_hash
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

    GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
    GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
    GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
    GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
    OIDC_TX_COOKIE_NAME = "trulin_oidc_tx"
    OIDC_TX_TTL_SECONDS = 600
    _JWKS_CACHE_TTL_SECONDS = 3600
    _jwks_cache: Dict[str, Any] = {"keys": {}, "fetched_at": 0.0}

    @classmethod
    def _is_google_configured(cls) -> bool:
        return bool((settings.google_client_id or "").strip() and (settings.google_client_secret or "").strip())

    @classmethod
    def _tx_signing_key(cls) -> bytes:
        return hmac.new(JWT_SECRET_KEY.encode("utf-8"), b"trulin:oidc-tx:v1", hashlib.sha256).digest()

    @classmethod
    def _sign_oidc_tx(cls, payload: Dict[str, Any]) -> str:
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
        sig = hmac.new(cls._tx_signing_key(), encoded.encode("ascii"), hashlib.sha256).digest()
        sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
        return f"{encoded}.{sig_b64}"

    @classmethod
    def _verify_oidc_tx(cls, token: Optional[str]) -> Dict[str, Any]:
        if not token or "." not in token:
            raise HTTPException(status_code=400, detail="Missing or invalid OIDC transaction cookie.")
        encoded, sig_b64 = token.split(".", 1)
        expected_sig = base64.urlsafe_b64encode(
            hmac.new(cls._tx_signing_key(), encoded.encode("ascii"), hashlib.sha256).digest()
        ).decode("ascii").rstrip("=")
        if not hmac.compare_digest(sig_b64, expected_sig):
            raise HTTPException(status_code=400, detail="Invalid OIDC transaction signature.")
        padding = "=" * (-len(encoded) % 4)
        try:
            payload = json.loads(base64.urlsafe_b64decode((encoded + padding).encode("ascii")).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="Malformed OIDC transaction payload.")
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Malformed OIDC transaction payload.")
        exp = payload.get("exp")
        if not isinstance(exp, (int, float)) or time.time() > float(exp):
            raise HTTPException(status_code=400, detail="OIDC sign-in session expired. Please try again.")
        return payload

    @classmethod
    def _resolve_google_redirect_uri(cls, requested_redirect_uri: Optional[str]) -> str:
        allowed = settings.get_allowed_sso_redirect_uris()
        if not allowed:
            raise HTTPException(status_code=503, detail="Google SSO redirect URI is not configured.")
        if not requested_redirect_uri:
            return allowed[0]
        req_parsed = urllib.parse.urlsplit(requested_redirect_uri.strip())
        if req_parsed.query or req_parsed.fragment:
            raise HTTPException(status_code=400, detail="Disallowed SSO redirect URI.")
        for candidate in allowed:
            cfg_parsed = urllib.parse.urlsplit(candidate)
            if (
                req_parsed.scheme == cfg_parsed.scheme
                and req_parsed.netloc == cfg_parsed.netloc
                and req_parsed.path == cfg_parsed.path
            ):
                return candidate
        raise HTTPException(status_code=400, detail="Disallowed SSO redirect URI.")

    @classmethod
    def _is_jwks_cache_warm(cls) -> bool:
        cached_keys = cls._jwks_cache.get("keys") or {}
        return bool(cached_keys) and (
            time.monotonic() - float(cls._jwks_cache.get("fetched_at") or 0.0)
        ) < cls._JWKS_CACHE_TTL_SECONDS

    @classmethod
    def _build_google_http_client(cls) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=10.0,
            follow_redirects=False,
            verify=True,
            trust_env=False,
        )

    @classmethod
    def _is_secure_cookie_request(cls, request: Optional[Request]) -> bool:
        if not settings.is_dev_env():
            return True
        if request is None:
            return False
        proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").lower()
        return proto.startswith("https")

    @classmethod
    async def _fetch_google_jwks(cls, force_refresh: bool = False) -> Dict[str, Any]:
        now = time.monotonic()
        cached_keys = cls._jwks_cache.get("keys") or {}
        if not force_refresh and cached_keys and (now - float(cls._jwks_cache.get("fetched_at") or 0.0)) < cls._JWKS_CACHE_TTL_SECONDS:
            return cached_keys
        try:
            async with cls._build_google_http_client() as client:
                resp = await client.get(cls.GOOGLE_JWKS_URL)
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            logger.error("Failed to fetch Google JWKS: %s", type(exc).__name__)
            raise HTTPException(status_code=502, detail="Unable to verify Google signing keys.") from None
        keys = {
            k["kid"]: k
            for k in (data.get("keys") or [])
            if isinstance(k, dict) and k.get("kid") and k.get("kty") == "RSA"
        }
        if not keys:
            raise HTTPException(status_code=502, detail="Google JWKS returned no usable RSA keys.")
        cls._jwks_cache = {"keys": keys, "fetched_at": now}
        return keys

    @classmethod
    async def _verify_google_id_token(cls, id_token: str, expected_nonce: str) -> Dict[str, Any]:
        client_id = (settings.google_client_id or "").strip()
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError:
            raise HTTPException(status_code=401, detail="Invalid Google ID token header.") from None
        if header.get("alg") != "RS256" or not header.get("kid"):
            raise HTTPException(status_code=401, detail="Unsupported Google ID token algorithm.")
        kid = str(header["kid"])
        keys = await cls._fetch_google_jwks(force_refresh=False)
        jwk_data = keys.get(kid)
        if not jwk_data:
            keys = await cls._fetch_google_jwks(force_refresh=True)
            jwk_data = keys.get(kid)
        if not jwk_data:
            raise HTTPException(status_code=401, detail="Google ID token signing key not recognized.")
        try:
            public_key = jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwk_data))
            claims = jwt.decode(
                id_token,
                key=public_key,
                algorithms=["RS256"],
                audience=client_id,
                issuer=list(cls.GOOGLE_ISSUERS),
                leeway=10,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            logger.warning("Google ID token validation failed: %s", type(exc).__name__)
            raise HTTPException(status_code=401, detail="Google ID token verification failed.") from None
        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not hmac.compare_digest(token_nonce, expected_nonce):
            raise HTTPException(status_code=401, detail="Google ID token nonce mismatch.")
        if claims.get("email_verified") is not True:
            raise HTTPException(status_code=403, detail="Google account email must be verified.")
        email = str(claims.get("email") or "").strip().lower()
        sub = str(claims.get("sub") or "").strip()
        if not email or not sub:
            raise HTTPException(status_code=401, detail="Google ID token missing required identity claims.")
        return claims

    @classmethod
    def get_providers(cls) -> List[SSOProviderInfo]:
        if not cls._is_google_configured():
            return []
        return [
            SSOProviderInfo(
                id="google",
                name="Google Workspace",
                protocol="OIDC",
                configured=True,
                auth_url=None,
                icon="google",
                domains_supported=[],
            )
        ]

    @classmethod
    def get_authorization_url(
        cls,
        provider: str,
        redirect_uri: Optional[str] = None,
        request: Optional[Request] = None,
        response: Optional[Response] = None,
    ) -> SSOAuthorizeResponse:
        provider_key = (provider or "").strip().lower()
        if provider_key != "google" or not cls._is_google_configured():
            raise HTTPException(503, "Verified SSO is unavailable.")
        bound_redirect_uri = cls._resolve_google_redirect_uri(redirect_uri)
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(64)
        code_challenge = base64.urlsafe_b64encode(
            hashlib.sha256(code_verifier.encode("ascii")).digest()
        ).decode("ascii").rstrip("=")
        tx_payload = {
            "provider": "google",
            "state": state,
            "nonce": nonce,
            "code_verifier": code_verifier,
            "redirect_uri": bound_redirect_uri,
            "exp": int(time.time()) + cls.OIDC_TX_TTL_SECONDS,
        }
        tx_cookie = cls._sign_oidc_tx(tx_payload)
        if response is not None:
            response.set_cookie(
                key=cls.OIDC_TX_COOKIE_NAME,
                value=tx_cookie,
                max_age=cls.OIDC_TX_TTL_SECONDS,
                httponly=True,
                samesite="lax",
                secure=cls._is_secure_cookie_request(request),
                path="/",
            )
        params = {
            "client_id": (settings.google_client_id or "").strip(),
            "redirect_uri": bound_redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
        auth_url = f"{cls.GOOGLE_AUTH_URL}?{urllib.parse.urlencode(params)}"
        return SSOAuthorizeResponse(
            provider="google",
            authorization_url=auth_url,
            state=state,
            is_sandbox=False,
        )

    @classmethod
    async def exchange_and_login(
        cls,
        db: AsyncSession,
        req: SSOCallbackRequest,
        request: Optional[Request] = None,
        response: Optional[Response] = None,
    ) -> TokenResponse:
        provider_key = (req.provider or "").strip().lower()
        if provider_key != "google" or not cls._is_google_configured():
            raise HTTPException(503, "Verified SSO is unavailable.")

        raw_tx = request.cookies.get(cls.OIDC_TX_COOKIE_NAME) if request is not None else None
        # Always clear the single-use transaction cookie on callback attempt.
        if response is not None:
            response.delete_cookie(
                key=cls.OIDC_TX_COOKIE_NAME,
                path="/",
                httponly=True,
                samesite="lax",
                secure=cls._is_secure_cookie_request(request),
            )

        if not req.code or not req.state:
            raise HTTPException(status_code=400, detail="Missing OIDC authorization code or state.")
        tx = cls._verify_oidc_tx(raw_tx)
        if tx.get("provider") != "google":
            raise HTTPException(status_code=400, detail="OIDC transaction provider mismatch.")
        expected_state = tx.get("state")
        if not isinstance(expected_state, str) or not hmac.compare_digest(req.state, expected_state):
            raise HTTPException(status_code=400, detail="Invalid OIDC state parameter.")
        bound_redirect_uri = str(tx.get("redirect_uri") or "")
        code_verifier = str(tx.get("code_verifier") or "")
        expected_nonce = str(tx.get("nonce") or "")
        if not bound_redirect_uri or not code_verifier or not expected_nonce:
            raise HTTPException(status_code=400, detail="Incomplete OIDC transaction state.")

        token_data = {
            "client_id": (settings.google_client_id or "").strip(),
            "client_secret": (settings.google_client_secret or "").strip(),
            "code": req.code,
            "code_verifier": code_verifier,
            "grant_type": "authorization_code",
            "redirect_uri": bound_redirect_uri,
        }
        async def _exchange_token():
            async with cls._build_google_http_client() as client:
                return await client.post(cls.GOOGLE_TOKEN_URL, data=token_data)

        try:
            if cls._is_jwks_cache_warm():
                token_resp = await _exchange_token()
            else:
                # Warm Google's JWKS cache in parallel with code exchange on cold start.
                token_result, _jwks_result = await asyncio.gather(
                    _exchange_token(),
                    cls._fetch_google_jwks(force_refresh=False),
                    return_exceptions=True,
                )
                if isinstance(token_result, Exception):
                    raise token_result
                token_resp = token_result
        except Exception as exc:
            logger.error("Google token exchange network error: %s", type(exc).__name__)
            raise HTTPException(status_code=502, detail="Unable to complete Google sign-in.") from None

        if token_resp.status_code != 200:
            logger.warning("Google token exchange rejected with HTTP %s", token_resp.status_code)
            raise HTTPException(status_code=401, detail="Google authorization code exchange failed.")
        token_json = token_resp.json()
        id_token = token_json.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise HTTPException(status_code=401, detail="Google token response missing ID token.")

        claims = await cls._verify_google_id_token(id_token=id_token, expected_nonce=expected_nonce)
        email = str(claims["email"]).strip().lower()
        name = str(claims.get("name") or email.split("@")[0]).strip()
        picture = claims.get("picture") if isinstance(claims.get("picture"), str) else None

        # Reject suspended/inactive existing accounts before issuing tokens.
        existing = (
            await db.execute(select(User).where(User.email.ilike(email)).order_by(User.created_at.desc()).limit(1))
        ).scalar_one_or_none()
        if existing is not None and existing.status != RecordStatus.ACTIVE:
            raise HTTPException(status_code=403, detail="Account is not active.")

        return await cls._resolve_or_create_tenant_and_user(
            db=db,
            email=email,
            name=name,
            provider="google",
            avatar_url=picture,
            device_id=req.device_id,
        )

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
        await db.flush()

        # Snapshot ORM relationships before commit so expiration cannot trigger async lazy loads.
        active_user_id = str(active_user.id)
        active_user_email = active_user.email
        active_user_role = active_user.role.value if hasattr(active_user.role, "value") else str(active_user.role)
        active_user_org_id = str(active_user.organization_id)
        active_user_name = active_user.name
        user_response = _build_user_response(active_user)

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

        await db.commit()

        # 3. Generate JWT Tokens
        access_token = create_access_token(
            subject=active_user_id,
            claims={
                "email": active_user_email,
                "role": active_user_role,
                "org_id": active_user_org_id,
                "name": active_user_name,
                "auth_provider": provider,
                "session_id": session_id,
            },
        )
        refresh_token = create_refresh_token(subject=active_user_id, session_id=session_id)

        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            user=user_response,
            is_new_user=is_new_user,
            pending_invitations=pending_list,
            organizations=org_list,
        )
