import pytest
import httpx
from app.main import app


def get_client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test", timeout=15.0)


@pytest.mark.asyncio
async def test_sso_providers_list():
    async with get_client() as client:
        response = await client.get("/v1/auth/sso/providers")
        assert response.status_code == 200
        assert response.json() == []


@pytest.mark.asyncio
async def test_sso_authorize_urls():
    async with get_client() as client:
        for provider in ("google", "microsoft", "okta"):
            response = await client.get(f"/v1/auth/sso/authorize/{provider}")
            assert response.status_code == 503
            assert "authorization_url" not in response.json()


@pytest.mark.asyncio
async def test_sso_callback_and_provisioning():
    """Unsigned callback data cannot create a session."""
    async with get_client() as client:
        payload = {
            "provider": "google",
            "mock_email": "google_test_sso@google.com",
            "mock_name": "Google Workspace Test User"
        }
        resp = await client.post("/v1/auth/sso/callback", json=payload)
        assert resp.status_code == 503
        assert "access_token" not in resp.json()
        assert "user" not in resp.json()


@pytest.mark.asyncio
async def test_corporate_domain_auto_routing(monkeypatch):
    """Development-only provisioning requires explicit opt-in."""
    from app.core.config import settings
    assert settings.app_env == "test"
    monkeypatch.setattr(settings, "enable_dev_identities", True)
    domains_to_test = [
        ("auditor@audit.internal", "Audit & Compliance Gateway"),
        ("governance@enterprise.org", "Enterprise AI Governance"),
    ]
    async with get_client() as client:
        for email, expected_org in domains_to_test:
            payload = {
                "provider": "sso",
                "corporate_email": email,
                "role": "reviewer"
            }
            resp = await client.post("/v1/auth/sso/sandbox-login", json=payload)
            assert resp.status_code == 200, f"Domain login failed for {email}: {resp.text}"
            data = resp.json()
            user = data["user"]
            assert user["email"] == email
            assert user["organization_name"] == expected_org
            print(f"✓ Corporate domain {email} mapped correctly to tenant workspace: '{user['organization_name']}'")
