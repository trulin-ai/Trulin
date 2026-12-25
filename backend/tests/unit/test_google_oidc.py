import base64
import hashlib
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import urllib.parse

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException, Response
import jwt
import pytest

from app.core.config import settings
from app.db.enums import RecordStatus
from app.schemas.sso import SSOCallbackRequest
from app.services.sso_service import SSOService


def _generate_rsa_key_and_jwk(kid: str = "test-kid-1"):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return private_key, jwk


def _make_fake_request(cookies=None, headers=None, scheme="http"):
    return SimpleNamespace(
        cookies=dict(cookies or {}),
        headers=dict(headers or {}),
        url=SimpleNamespace(scheme=scheme),
    )


def _mock_google_id_token(private_key, *, kid="test-kid-1", iss="https://accounts.google.com", aud="google-client-id.apps.googleusercontent.com", nonce="nonce-value", email="alice@example.com", email_verified=True, sub="google-sub-123", name="Alice Example", picture="https://example.com/alice.png", alg="RS256"):
    now = int(time.time())
    payload = {
        "iss": iss,
        "aud": aud,
        "sub": sub,
        "email": email,
        "email_verified": email_verified,
        "name": name,
        "picture": picture,
        "nonce": nonce,
        "iat": now,
        "exp": now + 300,
    }
    return jwt.encode(payload, private_key, algorithm=alg, headers={"kid": kid})


def _configure_google(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "google-client-id.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "google_client_secret", "test-google-secret")
    monkeypatch.setattr(settings, "sso_redirect_uri", "http://localhost:4000/auth/callback")
    monkeypatch.setattr(settings, "app_env", "development")
    SSOService._jwks_cache = {"keys": {}, "fetched_at": 0.0}


def _extract_cookie_value(response: Response, name: str) -> str:
    header = next(h for h in response.headers.getlist("set-cookie") if h.startswith(f"{name}="))
    return header.split(";", 1)[0].split("=", 1)[1]


def _start_google_tx(redirect_uri: str = "http://localhost:4000/auth/callback"):
    req = _make_fake_request()
    resp = Response()
    auth = SSOService.get_authorization_url("google", redirect_uri=redirect_uri, request=req, response=resp)
    cookie_val = _extract_cookie_value(resp, SSOService.OIDC_TX_COOKIE_NAME)
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(auth.authorization_url).query)
    return auth, cookie_val, query, resp


def test_unconfigured_google_remains_fail_closed(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", None)
    monkeypatch.setattr(settings, "google_client_secret", None)
    assert SSOService.get_providers() == []
    with pytest.raises(HTTPException) as exc:
        SSOService.get_authorization_url("google")
    assert exc.value.status_code == 503


def test_configured_google_provider_and_pkce_cookie(monkeypatch):
    _configure_google(monkeypatch)
    providers = SSOService.get_providers()
    assert len(providers) == 1
    assert providers[0].id == "google"
    assert providers[0].configured is True

    auth, cookie_val, query, resp = _start_google_tx()
    assert auth.provider == "google"
    assert auth.is_sandbox is False
    assert query["response_type"] == ["code"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["state"] == [auth.state]
    assert query["nonce"][0]
    assert query["redirect_uri"] == ["http://localhost:4000/auth/callback"]

    set_cookie = resp.headers.getlist("set-cookie")[0].lower()
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie

    tx = SSOService._verify_oidc_tx(cookie_val)
    expected_challenge = base64.urlsafe_b64encode(
        hashlib.sha256(tx["code_verifier"].encode("ascii")).digest()
    ).decode("ascii").rstrip("=")
    assert query["code_challenge"] == [expected_challenge]
    assert query["nonce"] == [tx["nonce"]]


def test_authorize_rejects_disallowed_redirect_and_unconfigured_providers(monkeypatch):
    _configure_google(monkeypatch)
    with pytest.raises(HTTPException) as exc:
        SSOService.get_authorization_url("google", redirect_uri="https://evil.example/auth/callback")
    assert exc.value.status_code == 400

    for other in ("microsoft", "okta"):
        with pytest.raises(HTTPException) as other_exc:
            SSOService.get_authorization_url(other)
        assert other_exc.value.status_code == 503


@pytest.mark.asyncio
async def test_callback_rejects_unsigned_mock_missing_tampered_expired_and_bad_state(monkeypatch):
    _configure_google(monkeypatch)
    auth, cookie_val, _query, _resp = _start_google_tx()

    # Unsigned mock_email payload
    with pytest.raises(HTTPException) as exc:
        await SSOService.exchange_and_login(
            db=AsyncMock(),
            req=SSOCallbackRequest(provider="google", mock_email="spoof@example.com", mock_name="Spoof"),
            request=_make_fake_request(),
            response=Response(),
        )
    assert exc.value.status_code == 400

    # Missing transaction cookie
    with pytest.raises(HTTPException) as exc:
        await SSOService.exchange_and_login(
            db=AsyncMock(),
            req=SSOCallbackRequest(provider="google", code="abc", state=auth.state),
            request=_make_fake_request(),
            response=Response(),
        )
    assert exc.value.status_code == 400

    # Tampered signature
    tampered = cookie_val[:-2] + ("AA" if cookie_val[-2:] != "AA" else "BB")
    with pytest.raises(HTTPException) as exc:
        await SSOService.exchange_and_login(
            db=AsyncMock(),
            req=SSOCallbackRequest(provider="google", code="abc", state=auth.state),
            request=_make_fake_request(cookies={SSOService.OIDC_TX_COOKIE_NAME: tampered}),
            response=Response(),
        )
    assert exc.value.status_code == 400

    # Expired cookie
    expired_cookie = SSOService._sign_oidc_tx({
        "provider": "google",
        "state": auth.state,
        "nonce": "n",
        "code_verifier": "v",
        "redirect_uri": "http://localhost:4000/auth/callback",
        "exp": int(time.time()) - 10,
    })
    with pytest.raises(HTTPException) as exc:
        await SSOService.exchange_and_login(
            db=AsyncMock(),
            req=SSOCallbackRequest(provider="google", code="abc", state=auth.state),
            request=_make_fake_request(cookies={SSOService.OIDC_TX_COOKIE_NAME: expired_cookie}),
            response=Response(),
        )
    assert exc.value.status_code == 400

    # State mismatch
    with pytest.raises(HTTPException) as exc:
        await SSOService.exchange_and_login(
            db=AsyncMock(),
            req=SSOCallbackRequest(provider="google", code="abc", state="wrong-state"),
            request=_make_fake_request(cookies={SSOService.OIDC_TX_COOKIE_NAME: cookie_val}),
            response=Response(),
        )
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_verify_google_id_token_negative_cases(monkeypatch):
    _configure_google(monkeypatch)
    good_key, good_jwk = _generate_rsa_key_and_jwk("kid-good")
    wrong_key, _ = _generate_rsa_key_and_jwk("kid-good")
    monkeypatch.setattr(SSOService, "_fetch_google_jwks", AsyncMock(return_value={"kid-good": good_jwk}))

    cases = [
        ({"aud": "wrong-client-id"}, 401),
        ({"iss": "https://evil.example"}, 401),
        ({"nonce": "wrong-nonce"}, 401),
        ({"email_verified": False}, 403),
        ({"email": ""}, 401),
    ]
    for overrides, expected_status in cases:
        token = _mock_google_id_token(good_key, kid="kid-good", **overrides)
        with pytest.raises(HTTPException) as exc:
            await SSOService._verify_google_id_token(token, expected_nonce="nonce-value")
        assert exc.value.status_code == expected_status

    # Wrong signing key
    bad_sig_token = _mock_google_id_token(wrong_key, kid="kid-good")
    with pytest.raises(HTTPException) as exc:
        await SSOService._verify_google_id_token(bad_sig_token, expected_nonce="nonce-value")
    assert exc.value.status_code == 401

    # Algorithm confusion (HS256)
    hs_token = jwt.encode(
        {"iss": "https://accounts.google.com", "aud": "google-client-id.apps.googleusercontent.com", "sub": "s", "email": "a@b.com", "email_verified": True, "nonce": "nonce-value", "iat": int(time.time()), "exp": int(time.time()) + 300},
        "secret",
        algorithm="HS256",
        headers={"kid": "kid-good"},
    )
    with pytest.raises(HTTPException) as exc:
        await SSOService._verify_google_id_token(hs_token, expected_nonce="nonce-value")
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_valid_google_oidc_callback_uses_bound_pkce_and_clears_cookie(monkeypatch):
    _configure_google(monkeypatch)
    private_key, jwk = _generate_rsa_key_and_jwk("kid-live")
    auth, cookie_val, _query, _resp = _start_google_tx()
    tx = SSOService._verify_oidc_tx(cookie_val)
    id_token = _mock_google_id_token(private_key, kid="kid-live", nonce=tx["nonce"], email="verified@company.com", name="Verified User")

    captured_token_post = {}

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, url, data):
            captured_token_post["url"] = url
            captured_token_post["data"] = data
            return SimpleNamespace(status_code=200, json=lambda: {"id_token": id_token})

    fake_db = AsyncMock()
    empty_result = MagicMock()
    empty_result.scalar_one_or_none.return_value = None
    fake_db.execute.return_value = empty_result
    sentinel_response = {"ok": True}

    cb_resp = Response()
    with patch("app.services.sso_service.httpx.AsyncClient", _FakeClient), \
         patch.object(SSOService, "_fetch_google_jwks", AsyncMock(return_value={"kid-live": jwk})), \
         patch.object(SSOService, "_resolve_or_create_tenant_and_user", AsyncMock(return_value=sentinel_response)) as resolve_mock:
        result = await SSOService.exchange_and_login(
            db=fake_db,
            req=SSOCallbackRequest(
                provider="google",
                code="google-auth-code-123",
                state=auth.state,
                redirect_uri="https://attacker.example/should-be-ignored",
                mock_email="attacker@evil.example",
                device_id="dev-1",
            ),
            request=_make_fake_request(cookies={SSOService.OIDC_TX_COOKIE_NAME: cookie_val}),
            response=cb_resp,
        )

    assert result == sentinel_response
    assert captured_token_post["url"] == SSOService.GOOGLE_TOKEN_URL
    assert captured_token_post["data"]["code"] == "google-auth-code-123"
    assert captured_token_post["data"]["code_verifier"] == tx["code_verifier"]
    assert captured_token_post["data"]["redirect_uri"] == "http://localhost:4000/auth/callback"
    resolve_mock.assert_awaited_once_with(
        db=fake_db,
        email="verified@company.com",
        name="Verified User",
        provider="google",
        avatar_url="https://example.com/alice.png",
        device_id="dev-1",
    )
    set_cookie_headers = [h.lower() for h in cb_resp.headers.getlist("set-cookie")]
    assert any(h.startswith("trulin_oidc_tx=") and "max-age=0" in h for h in set_cookie_headers)


@pytest.mark.asyncio
async def test_valid_google_token_rejected_for_inactive_user(monkeypatch):
    _configure_google(monkeypatch)
    private_key, jwk = _generate_rsa_key_and_jwk("kid-inactive")
    auth, cookie_val, _query, _resp = _start_google_tx()
    tx = SSOService._verify_oidc_tx(cookie_val)
    id_token = _mock_google_id_token(private_key, kid="kid-inactive", nonce=tx["nonce"], email="disabled@company.com")

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, url, data):
            return SimpleNamespace(status_code=200, json=lambda: {"id_token": id_token})

    fake_db = AsyncMock()
    inactive_result = MagicMock()
    inactive_result.scalar_one_or_none.return_value = SimpleNamespace(status=RecordStatus.INACTIVE)
    fake_db.execute.return_value = inactive_result

    with patch("app.services.sso_service.httpx.AsyncClient", _FakeClient), \
         patch.object(SSOService, "_fetch_google_jwks", AsyncMock(return_value={"kid-inactive": jwk})):
        with pytest.raises(HTTPException) as exc:
            await SSOService.exchange_and_login(
                db=fake_db,
                req=SSOCallbackRequest(provider="google", code="abc", state=auth.state),
                request=_make_fake_request(cookies={SSOService.OIDC_TX_COOKIE_NAME: cookie_val}),
                response=Response(),
            )
    assert exc.value.status_code == 403


def test_sso_allowed_redirect_uris_exact_allowlist(monkeypatch):
    _configure_google(monkeypatch)
    monkeypatch.setattr(
        settings,
        "sso_allowed_redirect_uris",
        "https://app.trulin.ai/auth/callback, https://trulin.vercel.app/auth/callback , http://localhost:4000/auth/callback",
    )
    allowed = settings.get_allowed_sso_redirect_uris()
    assert allowed == [
        "http://localhost:4000/auth/callback",
        "https://app.trulin.ai/auth/callback",
        "https://trulin.vercel.app/auth/callback",
    ]
    assert SSOService._resolve_google_redirect_uri("https://app.trulin.ai/auth/callback") == "https://app.trulin.ai/auth/callback"
    assert SSOService._resolve_google_redirect_uri("https://trulin.vercel.app/auth/callback") == "https://trulin.vercel.app/auth/callback"
    assert SSOService._resolve_google_redirect_uri("http://localhost:4000/auth/callback") == "http://localhost:4000/auth/callback"
    for bad in (
        "https://app.trulin.ai/auth/callback/",
        "https://app.trulin.ai/auth/callback?next=/admin",
        "https://app.trulin.ai/auth/callback#frag",
        "https://evil.trulin.ai/auth/callback",
        "http://app.trulin.ai/auth/callback",
    ):
        with pytest.raises(HTTPException) as exc:
            SSOService._resolve_google_redirect_uri(bad)
        assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_google_http_client_hardened_and_cold_jwks_prefetched(monkeypatch):
    _configure_google(monkeypatch)
    private_key, jwk = _generate_rsa_key_and_jwk("kid-prefetch")
    auth, cookie_val, _query, _resp = _start_google_tx()
    tx = SSOService._verify_oidc_tx(cookie_val)
    id_token = _mock_google_id_token(private_key, kid="kid-prefetch", nonce=tx["nonce"], email="fast@company.com")

    client_kwargs: list[dict] = []
    jwks_get_calls = 0

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            client_kwargs.append(kwargs)
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, url, data):
            return SimpleNamespace(status_code=200, json=lambda: {"id_token": id_token})
        async def get(self, url):
            nonlocal jwks_get_calls
            jwks_get_calls += 1
            return SimpleNamespace(
                status_code=200,
                raise_for_status=lambda: None,
                json=lambda: {"keys": [jwk]},
            )

    fake_db = AsyncMock()
    empty_result = MagicMock()
    empty_result.scalar_one_or_none.return_value = None
    fake_db.execute.return_value = empty_result

    with patch("app.services.sso_service.httpx.AsyncClient", _FakeClient), \
         patch.object(SSOService, "_resolve_or_create_tenant_and_user", AsyncMock(return_value={"ok": True})):
        res = await SSOService.exchange_and_login(
            db=fake_db,
            req=SSOCallbackRequest(provider="google", code="code-fast", state=auth.state),
            request=_make_fake_request(cookies={SSOService.OIDC_TX_COOKIE_NAME: cookie_val}),
            response=Response(),
        )
    assert res == {"ok": True}
    assert jwks_get_calls == 1  # warmed once in parallel, then served from cache
    assert len(client_kwargs) == 2 and all(
        kw.get("follow_redirects") is False and kw.get("verify") is True and kw.get("trust_env") is False
        for kw in client_kwargs
    )
