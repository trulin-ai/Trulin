"""Production hardening tests for Trulin Live Connectors (Workstreams A, B, C)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.v1.sources import _secure_and_validate_config
from app.core.config import settings
from app.core.encryption import (
    CredentialDecryptionError,
    CredentialEncryptionError,
    EncryptionService,
    is_masked_secret,
)
from app.core.outbound_security import (
    OutboundNetworkError,
    safe_http_request,
    validate_db_target,
    validate_outbound_url,
)
from app.db.database import AsyncSessionLocal
from app.db.enums import RecordStatus, UserRole
from app.db.models.connector_sync_run import ConnectorAsset, ConnectorSyncEvent, ConnectorSyncRun
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.ingestion.connectors.github_connector import GitHubConnector
from app.ingestion.connectors.mongodb_connector import MongoDbConnector
from app.ingestion.connectors.postgres_connector import PostgresConnector
from app.ingestion.connectors.universal_driver import UniversalConnectorDriver
from app.ingestion.scheduler import DurableConnectorJobQueue
from app.ingestion.sync_engine import SyncEngine, resolve_connector_llm_policy
from .disposable_db import require_disposable_db
from .test_auth_tenant_isolation_runtime import _delete_two_tenants, _seed_two_tenants


# ---------------------------------------------------------------------------
# 1. Credential Security & MultiFernet Key Rotation
# ---------------------------------------------------------------------------

def test_multifernet_encrypt_decrypt_and_rotate(monkeypatch):
    k1 = Fernet.generate_key().decode("ascii")
    k2 = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "credential_encryption_keys", f"k1:{k1}")
    monkeypatch.setattr(settings, "credential_encryption_active_kid", "k1")

    token_v1 = EncryptionService.encrypt_payload({"token": "ghp_super_secret_123"})
    assert token_v1.startswith("trulin:v2:k1:")
    assert EncryptionService.extract_key_id(token_v1) == "k1"
    assert EncryptionService.decrypt_payload(token_v1) == {"token": "ghp_super_secret_123"}

    # Rotate keyring: k2 active, k1 still decryptable.
    monkeypatch.setattr(settings, "credential_encryption_keys", f"k2:{k2},k1:{k1}")
    monkeypatch.setattr(settings, "credential_encryption_active_kid", "k2")
    assert EncryptionService.decrypt_payload(token_v1) == {"token": "ghp_super_secret_123"}

    rotated, active_kid, changed = EncryptionService.rotate_payload(token_v1)
    assert changed is True
    assert active_kid == "k2"
    assert rotated.startswith("trulin:v2:k2:")
    assert EncryptionService.decrypt_payload(rotated) == {"token": "ghp_super_secret_123"}

    # Second rotation is a no-op.
    rotated2, _, changed2 = EncryptionService.rotate_payload(rotated)
    assert changed2 is False
    assert rotated2 == rotated


def test_legacy_unprefixed_token_decryption_compatibility(monkeypatch):
    secret_val = "test-legacy-secret-key"
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "credential_encryption_keys", "")
    monkeypatch.setattr(settings, "secret_key", secret_val)

    legacy_key = base64.urlsafe_b64encode(hashlib.sha256(secret_val.encode("utf-8")).digest())
    legacy_token = Fernet(legacy_key).encrypt(b'{"api_token": "legacy-tok"}').decode("utf-8")
    assert EncryptionService.decrypt_payload(legacy_token) == {"api_token": "legacy-tok"}


def test_decrypt_fails_closed_on_corrupt_ciphertext():
    with pytest.raises(CredentialDecryptionError):
        EncryptionService.decrypt_payload("trulin:v2:k1:not-valid-fernet-token")
    with pytest.raises(CredentialDecryptionError):
        EncryptionService.decrypt_payload("completely-corrupt-blob")


def test_production_requires_explicit_encryption_keys(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "credential_encryption_keys", "")
    with pytest.raises((CredentialDecryptionError, CredentialEncryptionError)):
        EncryptionService.encrypt_payload({"token": "secret"})


def test_masked_secret_never_overwrites_existing_credentials(monkeypatch):
    k1 = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "credential_encryption_keys", f"k1:{k1}")
    monkeypatch.setattr(settings, "credential_encryption_active_kid", "k1")

    assert is_masked_secret("••••••••") is True
    assert is_masked_secret("***") is True
    assert is_masked_secret("ghp_real_token_value") is False

    created_cfg, _ = _secure_and_validate_config(
        "github",
        {"repo": "acme/docs", "token": "ghp_original_secret"},
        test_passed=True,
    )
    existing_enc = created_cfg["_encrypted_credentials"]

    # Preserve when UI sends masked placeholder.
    preserved_cfg, _ = _secure_and_validate_config(
        "github",
        {"repo": "acme/docs", "token": "••••••••"},
        test_passed=True,
        existing_encrypted=existing_enc,
        credential_action="preserve",
    )
    decrypted_preserved = EncryptionService.decrypt_payload(preserved_cfg["_encrypted_credentials"])
    assert decrypted_preserved["token"] == "ghp_original_secret"
    assert all(v == "ghp_original_secret" for v in decrypted_preserved.values())

    # Replace when new non-masked token is provided.
    replaced_cfg, _ = _secure_and_validate_config(
        "github",
        {"repo": "acme/docs", "token": "ghp_rotated_secret"},
        test_passed=True,
        existing_encrypted=existing_enc,
        credential_action="replace",
    )
    decrypted_replaced = EncryptionService.decrypt_payload(replaced_cfg["_encrypted_credentials"])
    assert decrypted_replaced["token"] == "ghp_rotated_secret"

    # Clear removes encrypted payload cleanly.
    cleared_cfg, _ = _secure_and_validate_config(
        "github",
        {"repo": "acme/docs"},
        test_passed=False,
        existing_encrypted=existing_enc,
        credential_action="clear",
    )
    assert "_encrypted_credentials" not in cleared_cfg


# ---------------------------------------------------------------------------
# 2. Centralized Outbound SSRF / Redirect / Size Policy
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad_url", [
    "http://169.254.169.254/latest/meta-data/",
    "http://127.0.0.1:8080/health",
    "http://localhost/admin",
    "http://10.0.0.5/api",
    "http://172.16.0.1/api",
    "http://192.168.1.10/api",
    "http://[::1]/secret",
    "http://[::ffff:127.0.0.1]/secret",
    "http://[fd00:ec2::254]/latest/",
    "https://user:pass@example.com/api",
    "https://example.com:5432/",
    "ftp://example.com/file",
    "file:///etc/passwd",
])
def test_validate_outbound_url_blocks_ssrf_vectors(bad_url):
    with pytest.raises(OutboundNetworkError):
        validate_outbound_url(bad_url, resolve_dns=False)


def test_validate_outbound_url_allows_public_and_explicit_allowlist(monkeypatch):
    assert validate_outbound_url("https://api.github.com/repos/org/repo", resolve_dns=False)
    monkeypatch.setattr(settings, "connector_allow_private_hosts", "internal.example,10.20.0.0/16")
    assert validate_outbound_url("https://internal.example/api", resolve_dns=False)
    assert validate_outbound_url("http://10.20.30.40:8080/api", resolve_dns=False)
    with pytest.raises(OutboundNetworkError):
        validate_outbound_url("http://169.254.169.254/latest/meta-data/", resolve_dns=False)


def test_nat64_allows_public_and_blocks_restricted_or_metadata(monkeypatch):
    # Public IPv4 wrapped in NAT64 well-known prefix 64:ff9b::/96 (Docker Desktop DNS)
    assert validate_outbound_url("https://[64:ff9b::14cf:4955]/zen", resolve_dns=False)
    # Restricted IPv4 addresses wrapped in NAT64 must remain blocked
    for bad_nat64 in (
        "http://[64:ff9b::7f00:1]/secret",       # 127.0.0.1 loopback
        "http://[64:ff9b::0a00:1]/internal",     # 10.0.0.1 private
        "http://[64:ff9b::c0a8:101]/admin",      # 192.168.1.1 private
        "http://[64:ff9b::a9fe:a9fe]/meta-data", # 169.254.169.254 metadata
        "http://[64:ff9b::a9fe:aa02]/creds",     # 169.254.170.2 ECS metadata
    ):
        with pytest.raises(OutboundNetworkError):
            validate_outbound_url(bad_nat64, resolve_dns=False)

    # Even if explicitly allowlisted by IP/CIDR, NAT64 and IPv4-mapped metadata stay blocked
    monkeypatch.setattr(settings, "connector_allow_private_hosts", "64:ff9b::/96,::ffff:169.254.169.254")
    with pytest.raises(OutboundNetworkError):
        validate_outbound_url("http://[64:ff9b::a9fe:a9fe]/latest/meta-data/", resolve_dns=False)
    with pytest.raises(OutboundNetworkError):
        validate_outbound_url("http://[::ffff:169.254.169.254]/latest/meta-data/", resolve_dns=False)


def test_validate_db_target_blocks_private_and_metadata():
    with pytest.raises(OutboundNetworkError):
        validate_db_target("127.0.0.1", 5432, resolve_dns=False)
    with pytest.raises(OutboundNetworkError):
        validate_db_target("169.254.169.254", 5432, resolve_dns=False)
    with pytest.raises(OutboundNetworkError):
        validate_db_target("localhost", 27017, resolve_dns=False)


async def test_safe_http_request_blocks_redirect_to_metadata_and_size_cap():
    class _RedirectTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})

    real_client = httpx.AsyncClient

    def _make_redirect_client(*args, **kwargs):
        kwargs["transport"] = _RedirectTransport()
        return real_client(*args, **kwargs)

    with patch("app.core.outbound_security.httpx.AsyncClient", side_effect=_make_redirect_client):
        with pytest.raises(OutboundNetworkError):
            await safe_http_request("GET", "https://example.com/start", resolve_dns=False)

    class _OversizedTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"x" * 2048)

    def _make_big_client(*args, **kwargs):
        kwargs["transport"] = _OversizedTransport()
        return real_client(*args, **kwargs)

    with patch("app.core.outbound_security.httpx.AsyncClient", side_effect=_make_big_client):
        with pytest.raises(OutboundNetworkError, match="maximum allowed size"):
            await safe_http_request("GET", "https://example.com/big", resolve_dns=False, max_bytes=256)


# ---------------------------------------------------------------------------
# 3. Driver Hardening & Truthful Capability Semantics
# ---------------------------------------------------------------------------

def test_github_connector_single_discover_assets_and_probe_return():
    src = inspect.getsource(GitHubConnector)
    assert src.count("async def discover_assets(") == 1
    probe_src = inspect.getsource(GitHubConnector._probe_raw_candidates)
    assert "return synced" in probe_src


async def test_universal_driver_test_connection_never_fabricates_success():
    # SSRF target blocked.
    d_ssrf = UniversalConnectorDriver(
        session=None,
        organization_id=uuid4(),
        source_id=uuid4(),
        source_type="custom_rest",
        connection_config={"endpoint": "http://169.254.169.254/latest/meta-data/"},
    )
    res_ssrf = await d_ssrf.test_connection()
    assert res_ssrf["success"] is False
    assert res_ssrf["status"] == "blocked"

    # Non-HTTP target is honestly unverified (not fake success).
    d_tcp = UniversalConnectorDriver(
        session=None,
        organization_id=uuid4(),
        source_id=uuid4(),
        source_type="snowflake_warehouse",
        connection_config={"host": "acme.snowflakecomputing.com", "port": 443, "database": "analytics"},
    )
    res_tcp = await d_tcp.test_connection()
    assert res_tcp["success"] is False
    assert res_tcp["status"] == "unverified"

    # HTTP 500 is failure, not success.
    d_http = UniversalConnectorDriver(
        session=None,
        organization_id=uuid4(),
        source_id=uuid4(),
        source_type="custom_rest",
        connection_config={"endpoint": "https://example.com/api"},
    )
    with patch("app.ingestion.connectors.universal_driver.safe_http_request", AsyncMock(return_value=(500, {}, b"err"))):
        res_http = await d_http.test_connection()
        assert res_http["success"] is False
        assert res_http["status"] == "error"


async def test_universal_driver_sync_http_does_not_leak_secrets_or_swallow_errors():
    d_http = UniversalConnectorDriver(
        session=None,
        organization_id=uuid4(),
        source_id=uuid4(),
        source_type="custom_rest",
        connection_config={"endpoint": "https://example.com/openapi.json", "api_key": "top-secret-key"},
    )
    with patch("app.ingestion.connectors.universal_driver.safe_http_request", AsyncMock(return_value=(403, {}, b"forbidden"))):
        with pytest.raises(RuntimeError, match="HTTP 403"):
            await d_http._sync_live_http_endpoint("https://example.com/openapi.json")

    captured = {}

    async def _fake_ingest(self_svc, doc_in):
        captured["metadata"] = doc_in.metadata
        return (object(), object(), False, False)

    d_http.ingestion_service = type("Svc", (), {"ingest_document_with_dedup": _fake_ingest})()
    d_http._resolve_source_folder_id = AsyncMock(return_value=None)
    with patch("app.ingestion.connectors.universal_driver.safe_http_request", AsyncMock(return_value=(200, {}, b'{"ok": true}'))):
        await d_http._sync_live_http_endpoint("https://example.com/openapi.json")
    assert "api_key" not in captured["metadata"]
    assert "token" not in captured["metadata"]


async def test_postgres_and_mongo_block_ssrf_in_test_and_discovery():
    pg = PostgresConnector(
        session=None,
        organization_id=uuid4(),
        source_id=uuid4(),
        connection_config={"host": "127.0.0.1", "port": 5432, "database": "postgres"},
    )
    res_pg = await pg.test_connection()
    assert res_pg["success"] is False
    assert res_pg["status"] == "blocked"
    with pytest.raises(OutboundNetworkError):
        await PostgresConnector.discover_schemas(host="169.254.169.254", port=5432)

    mg = MongoDbConnector(
        session=None,
        organization_id=uuid4(),
        source_id=uuid4(),
        connection_config={"connection_string": "mongodb://127.0.0.1:27017/test", "database": "test"},
    )
    res_mg = await mg.test_connection()
    assert res_mg["success"] is False
    assert res_mg["status"] == "blocked"
    with pytest.raises(OutboundNetworkError):
        await MongoDbConnector.discover_databases("mongodb://169.254.169.254:27017/admin")


# ---------------------------------------------------------------------------
# 4. Production LLM Policy & Fail-Closed Controls
# ---------------------------------------------------------------------------

def test_resolve_connector_llm_policy_blocks_mock_in_production(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "connector_llm_provider", "mock")
    with pytest.raises(PermissionError):
        resolve_connector_llm_policy(True)
    with pytest.raises(PermissionError):
        resolve_connector_llm_policy(None)

    monkeypatch.setattr(settings, "connector_llm_provider", "gemini")
    provider, use_mock = resolve_connector_llm_policy(None)
    assert provider == "gemini"
    assert use_mock is False


# ---------------------------------------------------------------------------
# 5. Disposable PostgreSQL: Durable Queue, Leases, Idempotency, Isolation
# ---------------------------------------------------------------------------

@pytest.fixture
async def conn_env():
    await require_disposable_db()
    ids = await _seed_two_tenants()
    org, other, uid, _, _, sid = ids[:6]
    try:
        async with AsyncSessionLocal() as db:
            org_row = await db.get(Organization, org)
            org_row.governance_config = {
                "workspaces": [
                    {"id": "ws_conn", "name": "Connectors", "member_ids": [str(uid)]},
                ]
            }
            src = DataSource(
                organization_id=org,
                workspace_id="ws_conn",
                owner_id=uid,
                source_type="github",
                name="DurableTestRepo",
                connection_config={"repo": "acme/durable", "connection_status": "connected"},
            )
            src_other = DataSource(
                organization_id=other,
                workspace_id=ids[8],
                source_type="github",
                name="OtherTenantRepo",
                connection_config={"repo": "other/secret", "connection_status": "connected"},
            )
            db.add_all([src, src_other])
            await db.commit()
            yield org, other, uid, sid, src.id, src_other.id
    finally:
        await _delete_two_tenants(ids)


async def test_durable_queue_active_uniqueness_idempotency_and_claim(conn_env):
    org, _, uid, _, src_id, _ = conn_env
    q = DurableConnectorJobQueue(session_factory=AsyncSessionLocal)

    async with AsyncSessionLocal() as db:
        src = await db.get(DataSource, src_id)

    # First enqueue creates QUEUED run.
    r1, created1 = await q.enqueue_sync_run(src, trigger_type="manual", initiated_by_user_id=uid, idempotency_key="idem-1")
    assert created1 is True
    assert r1.status == "QUEUED"

    # Second enqueue with same idempotency_key returns existing run.
    r2, created2 = await q.enqueue_sync_run(src, trigger_type="manual", initiated_by_user_id=uid, idempotency_key="idem-1")
    assert created2 is False
    assert r2.id == r1.id

    # Third enqueue without idempotency key still deduplicates via partial unique active index.
    r3, created3 = await q.enqueue_sync_run(src, trigger_type="manual", initiated_by_user_id=uid)
    assert created3 is False
    assert r3.id == r1.id

    # Competing workers claim the run exactly once (FOR UPDATE SKIP LOCKED).
    c1, c2 = await asyncio.gather(q.claim_next_run("worker-a"), q.claim_next_run("worker-b"))
    claimed = [c for c in (c1, c2) if c is not None]
    assert len(claimed) == 1
    assert claimed[0] == r1.id
    async with AsyncSessionLocal() as db:
        claimed_row = await db.get(ConnectorSyncRun, r1.id)
        assert claimed_row.status == "RUNNING"

    # Expire lease and verify recovery requeues run.
    async with AsyncSessionLocal() as db:
        row = await db.get(ConnectorSyncRun, r1.id)
        row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=10)
        row.max_retries = 2
        await db.commit()

    recovered = await q.recover_expired_leases()
    assert recovered >= 1
    async with AsyncSessionLocal() as db:
        row = await db.get(ConnectorSyncRun, r1.id)
        assert row.status == "QUEUED"

    # Cancel transitions QUEUED -> CANCELLED immediately.
    cancelled = await q.cancel_run(r1.id)
    assert cancelled is not None
    assert cancelled.status == "CANCELLED"


async def test_authoritative_deletion_preserves_assets_on_incomplete_sync(conn_env):
    org, _, uid, _, src_id, _ = conn_env
    async with AsyncSessionLocal() as db:
        doc_a = Document(organization_id=org, source_id=src_id, owner_id=uid, title="Policy A", external_id="gh://a", status=RecordStatus.ACTIVE)
        doc_b = Document(organization_id=org, source_id=src_id, owner_id=uid, title="Policy B", external_id="gh://b", status=RecordStatus.ACTIVE)
        db.add_all([doc_a, doc_b])
        await db.flush()
        asset_a = ConnectorAsset(organization_id=org, source_id=src_id, external_asset_id="gh://a", document_id=doc_a.id, asset_type="file", status="active")
        asset_b = ConnectorAsset(organization_id=org, source_id=src_id, external_asset_id="gh://b", document_id=doc_b.id, asset_type="file", status="active")
        db.add_all([asset_a, asset_b])
        await db.commit()

        src_row = await db.get(DataSource, src_id)
        engine = SyncEngine(db)
        # Reconciling with only gh://a marks gh://b deleted/inactive when authoritative.
        deleted = await engine._reconcile_authoritative_deletions(src_row, seen_asset_ids={"gh://a"}, run_id=None)
        await db.commit()
        assert deleted == 1

        refreshed_b = await db.get(Document, doc_b.id)
        refreshed_a = await db.get(Document, doc_a.id)
        assert refreshed_b.status == RecordStatus.INACTIVE
        assert refreshed_a.status == RecordStatus.ACTIVE


async def test_api_rbac_rotation_and_cross_tenant_run_isolation(conn_env):
    from httpx import ASGITransport, AsyncClient
    from app.core.security import create_access_token
    from app.main import app

    org, other, uid, sid, src_id, src_other_id = conn_env
    token = create_access_token(subject=str(uid), claims={"session_id": sid})
    headers = {"Authorization": f"Bearer {token}", "X-Workspace-Id": "ws_conn"}

    # Seed encrypted credential under k1 then rotate to k2.
    k1 = Fernet.generate_key().decode("ascii")
    k2 = Fernet.generate_key().decode("ascii")
    old_keys = settings.credential_encryption_keys
    old_kid = settings.credential_encryption_active_kid
    try:
        settings.credential_encryption_keys = f"k1:{k1}"
        settings.credential_encryption_active_kid = "k1"
        enc = EncryptionService.encrypt_payload({"token": "ghp_rotate_me"})
        async with AsyncSessionLocal() as db:
            src = await db.get(DataSource, src_id)
            src.connection_config = {**(src.connection_config or {}), "_encrypted_credentials": enc}
            await db.commit()

        settings.credential_encryption_keys = f"k2:{k2},k1:{k1}"
        settings.credential_encryption_active_kid = "k2"

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Rotate endpoint re-encrypts without returning plaintext.
            rot_resp = await client.post(f"/v1/sources/{src_id}/rotate-credentials", headers=headers)
            assert rot_resp.status_code == 200
            rot_json = rot_resp.json()
            assert rot_json["rotated"] is True
            assert rot_json["key_id"] == "k2"
            assert "ghp_rotate_me" not in rot_resp.text

            # Cross-tenant run & asset access is denied.
            other_runs = await client.get(f"/v1/sources/{src_other_id}/runs", headers=headers)
            assert other_runs.status_code in (403, 404)
            other_assets = await client.get(f"/v1/sources/{src_other_id}/assets", headers=headers)
            assert other_assets.status_code in (403, 404)

            # Own source runs endpoint succeeds.
            own_runs = await client.get(f"/v1/sources/{src_id}/runs", headers=headers)
            assert own_runs.status_code == 200
            assert "runs" in own_runs.json()
    finally:
        settings.credential_encryption_keys = old_keys
        settings.credential_encryption_active_kid = old_kid
