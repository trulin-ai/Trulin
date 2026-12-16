import uuid
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app


@pytest.mark.asyncio
async def test_request_id_generated_and_sanitized():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Missing X-Request-ID -> server generates valid UUID4
        r1 = await client.get("/health")
        assert r1.status_code == 200
        rid1 = r1.headers.get("x-request-id")
        assert rid1 and uuid.UUID(rid1)

        # 2. Valid inbound X-Request-ID -> echoed back
        r2 = await client.get("/health", headers={"X-Request-ID": "trace-abc-123.4"})
        assert r2.headers.get("x-request-id") == "trace-abc-123.4"

        # 3. Malformed / log-injection inbound X-Request-ID -> replaced with fresh UUID4
        r3 = await client.get("/health", headers={"X-Request-ID": "evil\nfake-log-entry"})
        rid3 = r3.headers.get("x-request-id")
        assert rid3 and "evil" not in rid3 and uuid.UUID(rid3)
