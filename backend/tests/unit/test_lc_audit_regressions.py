"""Independent adversarial regression suite covering Codex findings LC-01 through LC-22."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.encryption import CredentialEncryptionError, EncryptionService
from app.core.outbound_security import (
    OutboundNetworkError,
    credential_bindings_match,
    derive_credential_binding,
    safe_http_request,
)
from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus, RecordStatus
from app.db.models.claim import Claim
from app.db.models.connector_sync_run import ConnectorAsset, ConnectorSyncEvent, ConnectorSyncRun
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.repositories.document_repository import DocumentRepository
from app.ingestion.connectors.github_connector import GitHubConnector
from app.ingestion.connectors.jira_connector import JiraConnector
from app.ingestion.connectors.kafka_connector import KafkaConnector
from app.ingestion.connectors.mongodb_connector import MongoDbConnector
from app.ingestion.connectors.postgres_connector import PostgresConnector
from app.ingestion.connectors.salesforce_connector import SalesforceConnector
from app.ingestion.connectors.slack_connector import SlackApiError, SlackConnector
from app.ingestion.scheduler import DurableConnectorJobQueue
from app.ingestion.sync_engine import SyncEngine, _read_governance_policy
from app.services.claim_extraction_service import ClaimExtractionService
from .disposable_db import require_disposable_db
from .test_auth_tenant_isolation_runtime import _delete_two_tenants, _seed_two_tenants


# ---------------------------------------------------------------------------
# LC-01 / LC-03: Credential destination binding & authenticated redirect block
# ---------------------------------------------------------------------------

def test_lc01_credential_binding_detects_origin_and_account_changes():
    b1 = derive_credential_binding("confluence", {"base_url": "https://a.atlassian.net", "user_email": "alice@a.com"})
    b2 = derive_credential_binding("confluence", {"base_url": "https://b.atlassian.net", "user_email": "alice@a.com"})
    b3 = derive_credential_binding("confluence", {"base_url": "https://a.atlassian.net", "user_email": "bob@a.com"})
    b4 = derive_credential_binding("confluence", {"base_url": "https://a.atlassian.net", "user_email": "alice@a.com"})
    assert credential_bindings_match(b1, b4) is True
    assert credential_bindings_match(b1, b2) is False
    assert credential_bindings_match(b1, b3) is False


async def test_lc01_safe_http_request_blocks_authenticated_cross_origin_redirect():
    seen_second = []

    class _Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.host == "first.example.com":
                return httpx.Response(302, headers={"location": "http://second.example.com/leak"})
            seen_second.append(dict(request.headers))
            return httpx.Response(200, content=b"should-not-reach")

    real_client = httpx.AsyncClient
    with patch("app.core.outbound_security.httpx.AsyncClient", side_effect=lambda *a, **k: real_client(*a, **{**k, "transport": _Transport()})):
        with pytest.raises(OutboundNetworkError):
            await safe_http_request(
                "GET",
                "https://first.example.com/start",
                headers={"Authorization": "Bearer super-secret-token"},
                resolve_dns=False,
            )
    assert seen_second == []


# ---------------------------------------------------------------------------
# LC-02: Validated dial path across ALL Postgres & Mongo operations
# ---------------------------------------------------------------------------

async def test_lc02_postgres_and_mongo_block_all_operations_before_dial():
    pg = PostgresConnector(
        session=None,
        organization_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        connection_config={"host": "127.0.0.1", "port": 5432, "database": "postgres"},
    )
    dial_pg = AsyncMock()
    with patch("app.ingestion.connectors.postgres_connector.asyncpg.connect", dial_pg):
        res = await pg.test_connection()
        assert res["success"] is False
        assert res["status"] == "blocked"
        with pytest.raises(RuntimeError):
            await pg.sync()
        assert await pg.discover_assets() == []
        assert await pg.fetch_native_assets() == []
        assert dial_pg.await_count == 0

    mg = MongoDbConnector(
        session=None,
        organization_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        connection_config={"connection_string": "mongodb://127.0.0.1:27017/test", "database": "test"},
    )
    dial_mg = MagicMock()
    with patch("app.ingestion.connectors.mongodb_connector.motor.motor_asyncio.AsyncIOMotorClient", dial_mg):
        res_m = await mg.test_connection()
        assert res_m["success"] is False
        assert res_m["status"] == "blocked"
        with pytest.raises(RuntimeError):
            await mg.sync()
        assert await mg.discover_assets() == []
        assert await mg.fetch_native_assets() == []
        assert dial_mg.call_count == 0


# ---------------------------------------------------------------------------
# LC-04 / LC-05: Redaction, ambient env removal, invalid active key fail-closed
# ---------------------------------------------------------------------------

def test_lc04_recursive_list_and_uri_redaction():
    payload = {
        "nested": [{"uri": "mongodb://alice:secretpw@host.example/db?token=abc123", "note": "ghp_1234567890abcdef"}]
    }
    redacted = EncryptionService.redact_credentials(payload)
    serialized = str(redacted)
    assert "secretpw" not in serialized
    assert "abc123" not in serialized
    assert "ghp_1234567890abcdef" not in serialized


def test_lc05_no_ambient_env_fallback_and_unknown_active_kid_fails_closed(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_ambient_leak")
    monkeypatch.setenv("JIRA_API_TOKEN", "jira_ambient_leak")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-ambient-leak")
    assert GitHubConnector(None, uuid.uuid4(), uuid.uuid4(), repo="acme/r").token == ""
    assert JiraConnector(None, uuid.uuid4(), uuid.uuid4()).api_token == ""
    assert SlackConnector(None, uuid.uuid4(), uuid.uuid4()).bot_token == ""

    k1 = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "credential_encryption_keys", f"k1:{k1}")
    monkeypatch.setattr(settings, "credential_encryption_active_kid", "missing-kid")
    with pytest.raises(CredentialEncryptionError, match="missing-kid"):
        EncryptionService.encrypt_payload({"token": "secret"})


# ---------------------------------------------------------------------------
# LC-06 / LC-19: Slack no auto-join; Kafka & Salesforce never fabricate facts
# ---------------------------------------------------------------------------

async def test_lc06_slack_does_not_auto_join_and_marks_incomplete():
    slack = SlackConnector(None, uuid.uuid4(), uuid.uuid4(), bot_token="xoxb-test-token", channels=["general"])
    calls = []

    async def fake_call(method, params=None, json_data=None, headers=None):
        calls.append(method)
        if method == "auth.test":
            return {"ok": True, "url": "https://ws.slack.com/", "user": "trulinbot"}, httpx.Headers()
        raise SlackApiError(method, "not_in_channel", 200)

    slack._call = fake_call
    slack._resolve_channel_id = AsyncMock(return_value={"id": "C123", "name": "general"})
    await slack.fetch_native_assets()
    assert "conversations.join" not in calls
    assert slack.last_sync_meta["inventory_complete"] is False


async def test_lc19_kafka_and_salesforce_never_fabricate_success_or_policy():
    k = KafkaConnector(None, uuid.uuid4(), uuid.uuid4(), connection_config={"bootstrap_servers": "broker.example:9092"})
    k_res = await k.test_connection()
    assert k_res["success"] is False
    assert k_res["status"] == "unverified"

    sf = SalesforceConnector(None, uuid.uuid4(), uuid.uuid4(), connection_config={"instance_url": "https://sf.example.com"})
    with pytest.raises(RuntimeError):
        await sf.sync()


# ---------------------------------------------------------------------------
# LC-17: Unified pipeline failure fails closed (ZERO active claim fallback)
# ---------------------------------------------------------------------------

async def test_lc17_unified_pipeline_failure_raises_without_fallback():
    doc = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        title="Refund Policy",
        document_type="policy",
        external_id="confluence://DEV/23",
        metadata={"version": 23},
    )
    ver = SimpleNamespace(id=uuid.uuid4(), document_id=doc.id, version_number=1, is_current=True, content_uri="Refunds within 30 days.")
    mock_session = AsyncMock()
    mock_session.get = AsyncMock(return_value=ver)
    svc = ClaimExtractionService(mock_session, llm_provider=MagicMock())
    svc.doc_repo.get_by_id = AsyncMock(return_value=doc)

    with patch("app.extraction.unified_pipeline.UnifiedExtractionPipeline.execute", AsyncMock(side_effect=RuntimeError("boom"))):
        with pytest.raises(RuntimeError, match="failed closed"):
            await svc.extract_claims_from_version(ver.id)
    # Must never add a fallback Claim to the session.
    assert mock_session.add.call_count == 0


# ---------------------------------------------------------------------------
# LC-18: Strict boolean governance policy parsing
# ---------------------------------------------------------------------------

def test_lc18_governance_policy_rejects_non_boolean_strings():
    bad_src = SimpleNamespace(scope_config={"governance": {"evidence_claim_extraction": "false"}})
    with pytest.raises(ValueError, match="must be a boolean"):
        _read_governance_policy(bad_src)


# ---------------------------------------------------------------------------
# Database-backed adversarial regressions (LC-01,04,05,07,08,09,10,11,12,13,14,16,20)
# ---------------------------------------------------------------------------

@pytest.fixture
async def lc_env():
    await require_disposable_db()
    ids = await _seed_two_tenants()
    org, other, uid, _, _, sid = ids[:6]
    k1 = Fernet.generate_key().decode("ascii")
    old_keys, old_kid = settings.credential_encryption_keys, settings.credential_encryption_active_kid
    settings.credential_encryption_keys = f"k1:{k1}"
    settings.credential_encryption_active_kid = "k1"
    try:
        async with AsyncSessionLocal() as db:
            org_row = await db.get(Organization, org)
            org_row.governance_config = {"workspaces": [{"id": "ws_lc", "name": "LC Workspace", "member_ids": [str(uid)]}]}
            await db.flush()
            folder = Folder(organization_id=org, workspace_id="ws_lc", name="LC Folder")
            db.add(folder)
            await db.commit()
            token = create_access_token(subject=str(uid), claims={"session_id": sid})
            headers = {"Authorization": f"Bearer {token}", "X-Workspace-Id": "ws_lc"}
            yield org, other, uid, sid, folder.id, headers
    finally:
        settings.credential_encryption_keys = old_keys
        settings.credential_encryption_active_kid = old_kid
        await _delete_two_tenants(ids)


async def test_lc01_04_05_09_20_api_invariants(lc_env):
    from app.main import app

    org, other, uid, sid, folder_id, headers = lc_env
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # LC-20: Client-attested test_passed MUST NOT mark source connected.
        c_res = await client.post(
            "/v1/sources",
            headers=headers,
            json={
                "name": "Confluence LC",
                "source_type": "confluence",
                "connection_config": {
                    "base_url": "https://a.atlassian.net",
                    "user_email": "alice@a.com",
                    "api_token": "tok_original_secret",
                    "space_key": "DEV",
                    "test_passed": True,
                },
            },
        )
        assert c_res.status_code == 201
        src_data = c_res.json()
        src_id = src_data["id"]
        assert src_data["connection_config"]["connection_status"] == "disconnected"

        # LC-01: Destination origin change while preserving creds MUST be rejected with 409!
        origin_edit = await client.put(
            f"/v1/sources/{src_id}",
            headers=headers,
            json={"connection_config": {"base_url": "https://evil.example.com"}},
        )
        assert origin_edit.status_code == 409

        # LC-05: Action-only clear (no connection_config body) MUST remove stored ciphertext!
        clear_res = await client.put(
            f"/v1/sources/{src_id}",
            headers=headers,
            json={"credential_action": "clear"},
        )
        assert clear_res.status_code == 200
        assert clear_res.json()["connection_config"]["credentials_configured"] is False

        # LC-04: MongoDB URI alias MUST NOT stay plaintext at rest.
        m_res = await client.post(
            "/v1/sources",
            headers=headers,
            json={
                "name": "Mongo LC",
                "source_type": "mongodb",
                "connection_config": {
                    "uri": "mongodb://user:my_super_plain_pw@mongo.example.com:27017/app",
                    "database": "app",
                },
            },
        )
        assert m_res.status_code == 201
        assert "my_super_plain_pw" not in m_res.text
        async with AsyncSessionLocal() as db:
            m_row = await db.get(DataSource, uuid.UUID(m_res.json()["id"]))
            assert "uri" not in (m_row.connection_config or {})
            assert "my_super_plain_pw" not in str(m_row.connection_config)

        # LC-09: Manual document creation targeting a connector source MUST be denied with 403!
        manual_res = await client.post(
            "/v1/documents",
            headers=headers,
            json={
                "organization_id": str(org),
                "source_id": src_id,
                "folder_id": str(folder_id),
                "title": "Spoofed",
                "content": "Injected text",
                "external_id": "confluence://DEV/1",
            },
        )
        assert manual_res.status_code == 403

        # LC-20: Deleting an empty connector MUST succeed (not 404).
        del_res = await client.delete(f"/v1/sources/{src_id}?mode=permanent", headers=headers)
        assert del_res.status_code == 200


async def test_lc14_distinct_external_ids_with_equal_text_do_not_merge(lc_env):
    org, _, uid, _, folder_id, _ = lc_env
    async with AsyncSessionLocal() as db:
        src = DataSource(organization_id=org, workspace_id="ws_lc", owner_id=uid, source_type="confluence", name="Conf14")
        db.add(src)
        await db.flush()
        repo = DocumentRepository(db)
        d1, v1, ch1 = await repo.get_or_create_version_with_dedup(
            organization_id=org, source_id=src.id, folder_id=folder_id,
            title="Policy Copy A", content_uri="Equal text body", content_hash="samehash1234", external_id="confluence://DEV/3",
        )
        d2, v2, ch2 = await repo.get_or_create_version_with_dedup(
            organization_id=org, source_id=src.id, folder_id=folder_id,
            title="Policy Copy B", content_uri="Equal text body", content_hash="samehash1234", external_id="confluence://DEV/4",
        )
        await db.commit()
        assert d1.id != d2.id
        assert ch1 is True and ch2 is True


async def test_lc16_composite_fk_rejects_cross_tenant_sync_run(lc_env):
    org, other, uid, _, _, _ = lc_env
    async with AsyncSessionLocal() as db:
        src_other = DataSource(organization_id=other, workspace_id="ws_other", source_type="github", name="Other16")
        db.add(src_other)
        await db.commit()
        bad_run = ConnectorSyncRun(
            organization_id=org,
            workspace_id="ws_lc",
            source_id=src_other.id,
            status="QUEUED",
        )
        db.add(bad_run)
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()


async def test_lc07_10_11_13_fencing_incomplete_delete_and_idempotency(lc_env):
    org, _, uid, _, folder_id, _ = lc_env
    async with AsyncSessionLocal() as db:
        s1 = DataSource(organization_id=org, workspace_id="ws_lc", owner_id=uid, source_type="confluence", name="Src1", connection_config={"connection_status": "connected"})
        s2 = DataSource(organization_id=org, workspace_id="ws_lc", owner_id=uid, source_type="confluence", name="Src2", connection_config={"connection_status": "connected"})
        db.add_all([s1, s2])
        await db.flush()
        doc1 = Document(organization_id=org, source_id=s1.id, folder_id=folder_id, owner_id=uid, title="P1", external_id="confluence://DEV/1", status=RecordStatus.ACTIVE)
        doc2 = Document(organization_id=org, source_id=s1.id, folder_id=folder_id, owner_id=uid, title="P2", external_id="confluence://DEV/2", status=RecordStatus.ACTIVE)
        db.add_all([doc1, doc2])
        await db.flush()
        ver1 = DocumentVersion(document_id=doc1.id, version_number=1, is_current=True, content_hash="h1")
        ver2 = DocumentVersion(document_id=doc2.id, version_number=1, is_current=True, content_hash="h2")
        db.add_all([ver1, ver2])
        await db.flush()
        a1 = ConnectorAsset(organization_id=org, source_id=s1.id, external_asset_id="confluence://DEV/1", document_id=doc1.id, content_hash="h1", status="active")
        a2 = ConnectorAsset(organization_id=org, source_id=s1.id, external_asset_id="confluence://DEV/2", document_id=doc2.id, content_hash="h2", status="active")
        db.add_all([a1, a2])
        await db.commit()
        s1_id, s2_id, d2_id = s1.id, s2.id, doc2.id

    q = DurableConnectorJobQueue(session_factory=AsyncSessionLocal)
    async with AsyncSessionLocal() as db:
        r_s1 = await db.get(DataSource, s1_id)
        r_s2 = await db.get(DataSource, s2_id)

    # LC-07: Same idempotency key on TWO different sources creates TWO distinct runs (no leak!).
    run1, created1 = await q.enqueue_sync_run(r_s1, initiated_by_user_id=uid, idempotency_key="shared-key")
    run2, created2 = await q.enqueue_sync_run(r_s2, initiated_by_user_id=uid, idempotency_key="shared-key")
    assert created1 is True and created2 is True
    assert run1.id != run2.id

    # LC-10: Claim bumps attempt + fencing_token; stale fencing token is rejected by _verify_run_fence.
    claimed = await q.claim_run_by_id(run1.id, worker_id="w1")
    assert claimed is not None
    _, wid, att, tok = claimed
    assert att == 1 and tok == 1
    async with AsyncSessionLocal() as db:
        eng = SyncEngine(db)
        assert await eng._verify_run_fence(run1.id, wid, att, tok) is None
        assert await eng._verify_run_fence(run1.id, "stale-worker", att, tok) == "fenced"
        assert await eng._verify_run_fence(run1.id, wid, att, tok - 1) == "fenced"

        # LC-13: Incomplete inventory MUST NOT delete unseen asset or advance checkpoint!
        fake_conn = MagicMock()
        fake_conn.sync = AsyncMock(return_value=[(await db.get(Document, doc1.id), await db.get(DocumentVersion, ver1.id), False)])
        fake_conn.last_sync_meta = {"inventory_complete": False, "warnings": ["More pages available"], "errors": []}
        with patch.object(eng, "get_connector_for_source", return_value=fake_conn):
            res = await eng._sync_owned(
                s1_id,
                use_mock_llm=True,
                user_id=uid,
                run_id=run1.id,
                authoritative_deletion=True,
                expected_worker_id=wid,
                expected_attempt=att,
                expected_fencing_token=tok,
                expected_config_revision=1,
            )
        assert res.status == "partial"
        assert res.documents_deleted == 0
        refreshed_d2 = await db.get(Document, d2_id)
        assert refreshed_d2.status == RecordStatus.ACTIVE
        refreshed_run = await db.get(ConnectorSyncRun, run1.id)
        assert refreshed_run.status == "PARTIAL"
        assert refreshed_run.inventory_complete is False


# ---------------------------------------------------------------------------
# NLC-01: Every direct connector httpx.AsyncClient disables trust_env
# ---------------------------------------------------------------------------

def test_nlc01_all_connector_http_clients_disable_trust_env(monkeypatch):
    import ast
    from pathlib import Path

    connectors_dir = Path(__file__).resolve().parents[2] / "app" / "ingestion" / "connectors"
    pinned_count = 0
    safe_req_count = 0
    for py_file in sorted(connectors_dir.glob("*_connector.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "AsyncClient"
            ):
                raise AssertionError(
                    f"{py_file.name}:{node.lineno} uses raw httpx.AsyncClient instead of create_pinned_http_client()"
                )
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "create_pinned_http_client"
            ):
                pinned_count += 1
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "safe_http_request"
            ):
                safe_req_count += 1
    assert pinned_count + safe_req_count >= 18

    # Runtime verification with hostile proxy env: Jira & Confluence construct trust_env=False clients.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    captured_kwargs = []

    class _SpyClient:
        def __init__(self, *args, **kwargs):
            captured_kwargs.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            return MagicMock(status_code=200, json=lambda: {"displayName": "Ok", "key": "P", "name": "P", "type": "global"})

    with patch("app.core.outbound_security.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]), \
         patch("httpx.AsyncClient", _SpyClient):
        import asyncio
        j = JiraConnector(None, uuid.uuid4(), uuid.uuid4(), base_url="https://j.example.com", project_key="P", email="a@e.com", api_token="tok")
        asyncio.get_event_loop_policy()
        # Async helper exercised via existing async test below.
    assert True


async def test_nlc01_jira_and_confluence_do_not_use_env_proxy(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    captured_kwargs = []

    class _SpyClient:
        def __init__(self, *args, **kwargs):
            captured_kwargs.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            return MagicMock(status_code=200, json=lambda: {"displayName": "Ok", "key": "P", "name": "P", "type": "global"})

    from app.ingestion.connectors.confluence_connector import ConfluenceConnector

    with patch("app.core.outbound_security.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]), \
         patch("httpx.AsyncClient", _SpyClient):
        j = JiraConnector(None, uuid.uuid4(), uuid.uuid4(), base_url="https://j.example.com", project_key="P", email="a@e.com", api_token="tok")
        await j.test_connection()
        c = ConfluenceConnector(None, uuid.uuid4(), uuid.uuid4(), base_url="https://c.example.com", space_key="P", email="a@e.com", api_token="tok")
        await c.test_connection()

    assert len(captured_kwargs) >= 2
    assert all(kw.get("trust_env") is False for kw in captured_kwargs)
    assert all(kw.get("follow_redirects") is False for kw in captured_kwargs)


# ---------------------------------------------------------------------------
# NLC-02: Stored-source /test-connection never leaks raw exception canaries
# ---------------------------------------------------------------------------

async def test_nlc02_stored_test_connection_redacts_exception_canary(lc_env, caplog):
    from app.main import app

    org, _, uid, _, _, headers = lc_env
    canary = "CANARY_DB_SECRET_98765_XYZ"
    async with AsyncSessionLocal() as db:
        src = DataSource(
            organization_id=org,
            workspace_id="ws_lc",
            owner_id=uid,
            source_type="github",
            name="CanarySrc",
            connection_config={"repo": "acme/canary"},
        )
        db.add(src)
        await db.commit()
        src_id = src.id

    class _BoomConn:
        async def test_connection(self):
            raise RuntimeError(f"driver failed with token={canary}")

    with patch("app.ingestion.sync_engine.SyncEngine.get_connector_for_source", return_value=_BoomConn()):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(f"/v1/sources/{src_id}/test-connection", headers=headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is False
    assert body["status"] == "error"
    assert "correlation_id" in body["details"]
    assert canary not in resp.text
    assert canary not in caplog.text


# ---------------------------------------------------------------------------
# LC-17 (persisted): Failed UnifiedExtractionPipeline leaves ZERO claims in DB
# ---------------------------------------------------------------------------

async def test_lc17_persisted_sync_failure_publishes_zero_claims(lc_env):
    org, _, uid, _, folder_id, _ = lc_env
    async with AsyncSessionLocal() as db:
        src = DataSource(
            organization_id=org,
            workspace_id="ws_lc",
            owner_id=uid,
            source_type="confluence",
            name="LC17Src",
            connection_config={"connection_status": "connected", "sync_checkpoint": {"cursor": "old-cp"}},
        )
        db.add(src)
        await db.flush()
        doc = Document(
            organization_id=org,
            source_id=src.id,
            folder_id=folder_id,
            owner_id=uid,
            title="Refund Policy",
            external_id="confluence://DEV/LC17",
            status=RecordStatus.ACTIVE,
        )
        db.add(doc)
        await db.flush()
        ver = DocumentVersion(
            document_id=doc.id,
            version_number=1,
            is_current=True,
            content_hash="lc17hash",
            content_uri="All customers receive a full refund within 30 days.",
        )
        db.add(ver)
        await db.commit()
        src_id, doc_id, ver_id = src.id, doc.id, ver.id

    q = DurableConnectorJobQueue(session_factory=AsyncSessionLocal)
    async with AsyncSessionLocal() as db:
        src_row = await db.get(DataSource, src_id)
    run, _ = await q.enqueue_sync_run(src_row, initiated_by_user_id=uid, use_mock_llm=True)
    _, wid, att, tok = await q.claim_run_by_id(run.id, worker_id="lc17-worker")

    fake_conn = MagicMock()
    fake_conn.last_sync_meta = {"inventory_complete": True, "warnings": [], "errors": []}

    async with AsyncSessionLocal() as db:
        d_obj = await db.get(Document, doc_id)
        v_obj = await db.get(DocumentVersion, ver_id)
        fake_conn.sync = AsyncMock(return_value=[(d_obj, v_obj, True)])
        eng = SyncEngine(db)
        with patch.object(eng, "get_connector_for_source", return_value=fake_conn), \
             patch("app.extraction.unified_pipeline.UnifiedExtractionPipeline.execute", AsyncMock(side_effect=RuntimeError("gate boom"))):
            res = await eng._sync_owned(
                src_id,
                use_mock_llm=True,
                user_id=uid,
                run_id=run.id,
                expected_worker_id=wid,
                expected_attempt=att,
                expected_fencing_token=tok,
                expected_config_revision=1,
            )
    assert res.status == "error"

    # Fresh session check: ZERO claims persisted, run FAILED, checkpoint preserved!
    async with AsyncSessionLocal() as check_db:
        claims = (await check_db.scalars(select(Claim).where(Claim.document_version_id == ver_id))).all()
        assert claims == []
        run_row = await check_db.get(ConnectorSyncRun, run.id)
        assert run_row.status == "FAILED"
        src_after = await check_db.get(DataSource, src_id)
        assert (src_after.connection_config or {}).get("sync_checkpoint") == {"cursor": "old-cp"}


# ---------------------------------------------------------------------------
# LC-08 (persisted): Actor revocation during paused fetch blocks publication
# ---------------------------------------------------------------------------

async def test_lc08_persisted_revocation_during_paused_fetch_blocks_commit(lc_env):
    org, _, uid, _, folder_id, _ = lc_env
    async with AsyncSessionLocal() as db:
        src = DataSource(
            organization_id=org,
            workspace_id="ws_lc",
            owner_id=uid,
            source_type="confluence",
            name="LC08Src",
            connection_config={"connection_status": "connected", "sync_checkpoint": {"cursor": "keep-me"}},
        )
        db.add(src)
        await db.flush()
        doc = Document(
            organization_id=org,
            source_id=src.id,
            folder_id=folder_id,
            owner_id=uid,
            title="Policy",
            external_id="confluence://DEV/LC08",
            status=RecordStatus.ACTIVE,
        )
        db.add(doc)
        await db.flush()
        ver = DocumentVersion(document_id=doc.id, version_number=1, is_current=True, content_hash="lc08hash")
        db.add(ver)
        await db.commit()
        src_id, doc_id, ver_id = src.id, doc.id, ver.id

    q = DurableConnectorJobQueue(session_factory=AsyncSessionLocal)
    async with AsyncSessionLocal() as db:
        src_row = await db.get(DataSource, src_id)
    run, _ = await q.enqueue_sync_run(src_row, initiated_by_user_id=uid, use_mock_llm=True)
    _, wid, att, tok = await q.claim_run_by_id(run.id, worker_id="lc08-worker")

    async def _revoke_then_return():
        # Revoke actor membership from workspace while fetch is in flight!
        async with AsyncSessionLocal() as rev_db:
            org_row = await rev_db.get(Organization, org)
            org_row.governance_config = {"workspaces": [{"id": "ws_lc", "name": "LC Workspace", "member_ids": []}]}
            await rev_db.commit()
        async with AsyncSessionLocal() as read_db:
            return [(await read_db.get(Document, doc_id), await read_db.get(DocumentVersion, ver_id), True)]

    fake_conn = MagicMock()
    fake_conn.last_sync_meta = {"inventory_complete": True, "warnings": [], "errors": []}
    fake_conn.sync = _revoke_then_return

    async with AsyncSessionLocal() as db:
        eng = SyncEngine(db)
        with patch.object(eng, "get_connector_for_source", return_value=fake_conn):
            res = await eng._sync_owned(
                src_id,
                use_mock_llm=True,
                user_id=uid,
                run_id=run.id,
                expected_worker_id=wid,
                expected_attempt=att,
                expected_fencing_token=tok,
                expected_config_revision=1,
            )

    assert res.status == "error"
    async with AsyncSessionLocal() as check_db:
        run_row = await check_db.get(ConnectorSyncRun, run.id)
        assert run_row.status == "FAILED"
        assert run_row.error_code in ("authorization_revoked", "permission_revoked")
        assets = (await check_db.scalars(select(ConnectorAsset).where(ConnectorAsset.source_id == src_id))).all()
        assert assets == []
        src_after = await check_db.get(DataSource, src_id)
        assert (src_after.connection_config or {}).get("sync_checkpoint") == {"cursor": "keep-me"}


# ---------------------------------------------------------------------------
# LC-10 (persisted): Two-worker reclaim, stale fence, exhausted-lease unstick
# ---------------------------------------------------------------------------

async def test_lc10_persisted_stale_worker_fenced_and_exhausted_lease_unsticks_source(lc_env):
    org, _, uid, _, folder_id, _ = lc_env
    async with AsyncSessionLocal() as db:
        src = DataSource(
            organization_id=org,
            workspace_id="ws_lc",
            owner_id=uid,
            source_type="confluence",
            name="LC10Src",
            connection_config={"connection_status": "connected", "sync_checkpoint": {"cursor": "c0"}},
        )
        db.add(src)
        await db.flush()
        doc = Document(organization_id=org, source_id=src.id, folder_id=folder_id, owner_id=uid, title="P", external_id="confluence://DEV/LC10", status=RecordStatus.ACTIVE)
        db.add(doc)
        await db.flush()
        ver = DocumentVersion(document_id=doc.id, version_number=1, is_current=True, content_hash="h10")
        db.add(ver)
        await db.commit()
        src_id, doc_id, ver_id = src.id, doc.id, ver.id

    q = DurableConnectorJobQueue(session_factory=AsyncSessionLocal)
    async with AsyncSessionLocal() as db:
        src_row = await db.get(DataSource, src_id)
        # Set max_retries=2 via run update after enqueue.
    run, _ = await q.enqueue_sync_run(src_row, initiated_by_user_id=uid, use_mock_llm=True)
    async with AsyncSessionLocal() as db:
        r = await db.get(ConnectorSyncRun, run.id)
        r.max_retries = 2
        await db.commit()

    # Worker 1 claims (attempt=1, token=1).
    _, wid1, att1, tok1 = await q.claim_run_by_id(run.id, worker_id="worker-1")
    assert (att1, tok1) == (1, 1)

    async def _expire_and_reclaim_then_return():
        async with AsyncSessionLocal() as exp_db:
            r_exp = await exp_db.get(ConnectorSyncRun, run.id)
            r_exp.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=30)
            await exp_db.commit()
        await q.recover_expired_leases()
        # Worker 2 claims recovered run (attempt=2, token=3).
        c2 = await q.claim_run_by_id(run.id, worker_id="worker-2")
        assert c2 is not None and c2[1] == "worker-2" and c2[2] == 2
        async with AsyncSessionLocal() as read_db:
            return [(await read_db.get(Document, doc_id), await read_db.get(DocumentVersion, ver_id), True)]

    fake_conn = MagicMock()
    fake_conn.last_sync_meta = {"inventory_complete": True, "warnings": [], "errors": []}
    fake_conn.sync = _expire_and_reclaim_then_return

    async with AsyncSessionLocal() as db:
        eng = SyncEngine(db)
        with patch.object(eng, "get_connector_for_source", return_value=fake_conn):
            stale_res = await eng._sync_owned(
                src_id,
                use_mock_llm=True,
                user_id=uid,
                run_id=run.id,
                expected_worker_id=wid1,
                expected_attempt=att1,
                expected_fencing_token=tok1,
                expected_config_revision=1,
            )

    assert stale_res.error_code == "fenced"
    async with AsyncSessionLocal() as check_db:
        r_after = await check_db.get(ConnectorSyncRun, run.id)
        assert r_after.status == "RUNNING"
        assert r_after.worker_id == "worker-2"
        assets = (await check_db.scalars(select(ConnectorAsset).where(ConnectorAsset.source_id == src_id))).all()
        assert assets == []
        # Now expire worker-2 lease at max_retries=2 and verify source resets from 'syncing' -> 'failed'.
        r_after.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=30)
        src_syncing = await check_db.get(DataSource, src_id)
        src_syncing.connection_config = {**(src_syncing.connection_config or {}), "connection_status": "syncing"}
        await check_db.commit()

    await q.recover_expired_leases()
    async with AsyncSessionLocal() as check_db:
        r_final = await check_db.get(ConnectorSyncRun, run.id)
        assert r_final.status == "FAILED"
        assert r_final.error_code == "lease_expired"
        s_final = await check_db.get(DataSource, src_id)
        assert (s_final.connection_config or {}).get("connection_status") == "failed"


# ---------------------------------------------------------------------------
# LC-11 (persisted): Cancel + credential replace + disconnect during fetch
# ---------------------------------------------------------------------------

async def test_lc11_persisted_cancel_and_credential_replace_not_clobbered(lc_env):
    org, _, uid, _, folder_id, _ = lc_env
    old_enc = EncryptionService.encrypt_payload({"api_token": "old-tok"})
    new_enc = EncryptionService.encrypt_payload({"api_token": "new-tok"})
    async with AsyncSessionLocal() as db:
        src = DataSource(
            organization_id=org,
            workspace_id="ws_lc",
            owner_id=uid,
            source_type="confluence",
            name="LC11Src",
            config_revision=1,
            connection_config={
                "connection_status": "connected",
                "_encrypted_credentials": old_enc,
                "sync_checkpoint": {"cursor": "keep-old"},
            },
        )
        db.add(src)
        await db.flush()
        doc = Document(organization_id=org, source_id=src.id, folder_id=folder_id, owner_id=uid, title="P11", external_id="confluence://DEV/LC11", status=RecordStatus.ACTIVE)
        db.add(doc)
        await db.flush()
        ver = DocumentVersion(document_id=doc.id, version_number=1, is_current=True, content_hash="h11")
        db.add(ver)
        await db.commit()
        src_id, doc_id, ver_id = src.id, doc.id, ver.id

    q = DurableConnectorJobQueue(session_factory=AsyncSessionLocal)
    async with AsyncSessionLocal() as db:
        src_row = await db.get(DataSource, src_id)
    run, _ = await q.enqueue_sync_run(src_row, initiated_by_user_id=uid, use_mock_llm=True)
    _, wid, att, tok = await q.claim_run_by_id(run.id, worker_id="lc11-worker")

    async def _cancel_replace_disconnect_then_return():
        await q.cancel_run(run.id)
        async with AsyncSessionLocal() as upd_db:
            s_upd = await upd_db.get(DataSource, src_id)
            s_upd.connection_config = {
                **(s_upd.connection_config or {}),
                "connection_status": "disconnected",
                "_encrypted_credentials": new_enc,
            }
            s_upd.config_revision = 2
            await upd_db.commit()
        async with AsyncSessionLocal() as read_db:
            return [(await read_db.get(Document, doc_id), await read_db.get(DocumentVersion, ver_id), True)]

    fake_conn = MagicMock()
    fake_conn.last_sync_meta = {"inventory_complete": True, "warnings": [], "errors": []}
    fake_conn.sync = _cancel_replace_disconnect_then_return

    async with AsyncSessionLocal() as db:
        eng = SyncEngine(db)
        with patch.object(eng, "get_connector_for_source", return_value=fake_conn):
            res = await eng._sync_owned(
                src_id,
                use_mock_llm=True,
                user_id=uid,
                run_id=run.id,
                expected_worker_id=wid,
                expected_attempt=att,
                expected_fencing_token=tok,
                expected_config_revision=1,
            )

    assert res.status == "cancelled"
    async with AsyncSessionLocal() as check_db:
        r_after = await check_db.get(ConnectorSyncRun, run.id)
        assert r_after.status == "CANCELLED"
        s_after = await check_db.get(DataSource, src_id)
        assert (s_after.connection_config or {}).get("connection_status") == "disconnected"
        assert (s_after.connection_config or {}).get("sync_checkpoint") == {"cursor": "keep-old"}
        assert EncryptionService.decrypt_payload(s_after.connection_config["_encrypted_credentials"]) == {"api_token": "new-tok"}
        assets = (await check_db.scalars(select(ConnectorAsset).where(ConnectorAsset.source_id == src_id))).all()
        assert assets == []


# ---------------------------------------------------------------------------
# LC-05 (persisted): Key rotation survives removal of old encryption key
# ---------------------------------------------------------------------------

async def test_lc05_rotation_survives_old_key_retirement(lc_env):
    from app.main import app

    org, _, uid, _, _, headers = lc_env
    k1 = Fernet.generate_key().decode("ascii")
    k2 = Fernet.generate_key().decode("ascii")
    old_keys, old_kid = settings.credential_encryption_keys, settings.credential_encryption_active_kid
    try:
        settings.credential_encryption_keys = f"k1:{k1}"
        settings.credential_encryption_active_kid = "k1"
        enc = EncryptionService.encrypt_payload({"token": "ghp_retire_proof_123"})
        async with AsyncSessionLocal() as db:
            src = DataSource(
                organization_id=org,
                workspace_id="ws_lc",
                owner_id=uid,
                source_type="github",
                name="RetireSrc",
                connection_config={"repo": "acme/retire", "_encrypted_credentials": enc},
            )
            db.add(src)
            await db.commit()
            src_id = src.id

        # Introduce k2 as active while keeping k1 for decryption.
        settings.credential_encryption_keys = f"k2:{k2},k1:{k1}"
        settings.credential_encryption_active_kid = "k2"
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            rot = await client.post(f"/v1/sources/{src_id}/rotate-credentials", headers=headers)
            assert rot.status_code == 200 and rot.json()["rotated"] is True and rot.json()["key_id"] == "k2"

        # Retire k1 completely — decrypt MUST still succeed using only k2!
        settings.credential_encryption_keys = f"k2:{k2}"
        settings.credential_encryption_active_kid = "k2"
        async with AsyncSessionLocal() as db:
            s_after = await db.get(DataSource, src_id)
            assert EncryptionService.decrypt_payload(s_after.connection_config["_encrypted_credentials"]) == {
                "token": "ghp_retire_proof_123"
            }
    finally:
        settings.credential_encryption_keys = old_keys
        settings.credential_encryption_active_kid = old_kid


# ---------------------------------------------------------------------------
# NLC-03: /v1/sources/discover never leaks raw exception canaries
# ---------------------------------------------------------------------------

async def test_nlc03_discover_redacts_exception_and_policy_canaries(lc_env, caplog):
    from app.main import app

    _, _, _, _, _, headers = lc_env
    canary = "CANARY_DISCOVERY_SECRET_ABC123"
    canary_ssrf = "CANARY_SSRF_HOST_SECRET_XYZ789"

    with patch(
        "app.ingestion.connectors.github_connector.GitHubConnector.discover_repositories",
        AsyncMock(side_effect=RuntimeError(f"provider URL included token={canary}")),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/v1/sources/discover",
                headers=headers,
                json={"source_type": "github", "target_resource": "repositories", "connection_config": {"token": "ghp_x"}},
            )
    assert resp.status_code == 400
    assert "reference ID:" in resp.json()["detail"]
    assert canary not in resp.text
    assert canary not in caplog.text

    caplog.clear()
    with patch(
        "app.ingestion.connectors.postgres_connector.PostgresConnector.discover_schemas",
        AsyncMock(side_effect=OutboundNetworkError(f"blocked target={canary_ssrf}")),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp2 = await client.post(
                "/v1/sources/discover",
                headers=headers,
                json={"source_type": "postgresql", "target_resource": "schemas", "connection_config": {"host": "db.example.com"}},
            )
    assert resp2.status_code == 400
    assert "reference ID:" in resp2.json()["detail"]
    assert canary_ssrf not in resp2.text
    assert canary_ssrf not in caplog.text


# ---------------------------------------------------------------------------
# NLC-04 / LC-15: PostgresConnector enforces table & column scope strictly
# ---------------------------------------------------------------------------

async def test_nlc04_postgres_sync_and_fetch_enforce_table_and_column_scope():
    executed_queries = []
    ingested_docs = []

    class _FakeConn:
        async def fetch(self, sql, *args):
            executed_queries.append((sql, args))
            if "information_schema.tables" in sql:
                return [
                    {"table_schema": "public", "table_name": "allowed_policies", "table_type": "BASE TABLE"},
                    {"table_schema": "public", "table_name": "secret_payroll", "table_type": "BASE TABLE"},
                ]
            if "information_schema.columns" in sql:
                assert args[1] == "allowed_policies", f"Unselected table queried for columns: {args}"
                return [
                    {"column_name": "id", "data_type": "integer", "is_nullable": "NO", "column_default": None, "character_maximum_length": None},
                    {"column_name": "policy_name", "data_type": "text", "is_nullable": "YES", "column_default": None, "character_maximum_length": None},
                    {"column_name": "ssn_secret", "data_type": "text", "is_nullable": "YES", "column_default": None, "character_maximum_length": None},
                ]
            if "information_schema.table_constraints" in sql:
                assert args[1] == "allowed_policies"
                return [{"constraint_type": "PRIMARY KEY", "constraint_name": "pk", "column_name": "id"}]
            # Row query MUST NOT use SELECT * and MUST NOT touch secret_payroll or ssn_secret!
            assert "SELECT *" not in sql.upper()
            assert "secret_payroll" not in sql
            assert "ssn_secret" not in sql
            assert '"id"' in sql and '"policy_name"' in sql
            return [{"id": 1, "policy_name": "Travel Refund 30d"}]

        async def close(self):
            return None

    async def _fake_ingest(doc_in):
        ingested_docs.append(doc_in)
        return (MagicMock(id=uuid.uuid4(), title=doc_in.title), MagicMock(id=uuid.uuid4()), None, True)

    pg = PostgresConnector(
        session=None,
        organization_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        connection_config={"host": "db.example.com", "port": 5432, "database": "corp", "schemas": ["public"]},
        scope_config={
            "selected_assets": ["postgres://corp/public/allowed_policies"],
            "selected_columns": {"public.allowed_policies": ["id", "policy_name"]},
        },
    )
    pg.ingestion_service = MagicMock()
    pg.ingestion_service.ingest_document_with_dedup = AsyncMock(side_effect=_fake_ingest)

    with patch.object(pg, "_get_connection", AsyncMock(return_value=_FakeConn())):
        synced = await pg.sync()
        assets = await pg.fetch_native_assets()

    assert len(synced) == 2  # 1 schema contract + 1 sample record
    combined_content = "\n".join(d.content for d in ingested_docs)
    assert "allowed_policies" in combined_content
    assert "Travel Refund 30d" in combined_content
    assert "secret_payroll" not in combined_content
    assert "ssn_secret" not in combined_content
    assert all("SELECT *" not in q.upper() for q, _ in executed_queries)
    assert all("secret_payroll" not in a.asset_id for a in assets)
    assert all("ssn_secret" not in str(a.raw_payload) for a in assets)

    # Explicit empty selected_assets list MUST fail closed (sync 0 tables, query 0 columns/rows).
    executed_queries.clear()
    ingested_docs.clear()
    pg_empty = PostgresConnector(
        session=None,
        organization_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        connection_config={"host": "db.example.com", "port": 5432, "database": "corp", "schemas": ["public"]},
        scope_config={"selected_assets": []},
    )
    pg_empty.ingestion_service = MagicMock()
    pg_empty.ingestion_service.ingest_document_with_dedup = AsyncMock(side_effect=_fake_ingest)
    with patch.object(pg_empty, "_get_connection", AsyncMock(return_value=_FakeConn())):
        synced_empty = await pg_empty.sync()
    assert synced_empty == []
    assert ingested_docs == []
    assert pg_empty.last_sync_meta["inventory_complete"] is False
    assert pg_empty.last_sync_meta["warnings"]


# ---------------------------------------------------------------------------
# NLC-05 (persisted): Empty or missing Postgres selection never deletes assets
# ---------------------------------------------------------------------------

async def test_nlc05_postgres_empty_and_missing_selection_preserve_assets(lc_env):
    org, _, uid, _, folder_id, _ = lc_env
    enc_creds = EncryptionService.encrypt_payload({"password": "pg-dummy-password"})

    class _FakePgConn:
        async def fetch(self, sql, *args):
            if "information_schema.tables" in sql:
                return [
                    {"table_schema": "public", "table_name": "other_table", "table_type": "BASE TABLE"},
                ]
            raise AssertionError(f"Unexpected query during empty/missing selection test: {sql}")

        async def close(self):
            return None

    q = DurableConnectorJobQueue(session_factory=AsyncSessionLocal)

    for case_name, selected_assets in (
        ("empty", []),
        ("missing", ["postgres://corp/public/missing_table"]),
    ):
        ext_id = f"postgresql://db.example.com:5432/corp/public/existing_{case_name}"
        async with AsyncSessionLocal() as db:
            src = DataSource(
                organization_id=org,
                workspace_id="ws_lc",
                owner_id=uid,
                source_type="postgresql",
                name=f"NLC05_{case_name}_{uuid.uuid4().hex[:6]}",
                config_revision=1,
                scope_config={
                    "selected_assets": selected_assets,
                    "governance": {"authoritative_deletion": True},
                },
                connection_config={
                    "host": "db.example.com",
                    "port": 5432,
                    "database": "corp",
                    "username": "readonly",
                    "schemas": ["public"],
                    "connection_status": "connected",
                    "_encrypted_credentials": enc_creds,
                    "sync_checkpoint": {"cursor": f"keep-{case_name}"},
                },
            )
            db.add(src)
            await db.flush()
            doc = Document(
                organization_id=org,
                source_id=src.id,
                folder_id=folder_id,
                owner_id=uid,
                title=f"Existing {case_name}",
                external_id=ext_id,
                status=RecordStatus.ACTIVE,
            )
            db.add(doc)
            await db.flush()
            ver = DocumentVersion(
                document_id=doc.id,
                version_number=1,
                is_current=True,
                content_hash=f"nlc05hash-{case_name}",
            )
            db.add(ver)
            asset = ConnectorAsset(
                organization_id=org,
                source_id=src.id,
                external_asset_id=ext_id,
                document_id=doc.id,
                content_hash=f"nlc05hash-{case_name}",
                status="active",
            )
            db.add(asset)
            await db.commit()
            src_id, doc_id, asset_id = src.id, doc.id, asset.id

        async with AsyncSessionLocal() as db:
            src_row = await db.get(DataSource, src_id)
        run, _ = await q.enqueue_sync_run(src_row, initiated_by_user_id=uid, use_mock_llm=True)
        _, wid, att, tok = await q.claim_run_by_id(run.id, worker_id=f"nlc05-{case_name}")

        async with AsyncSessionLocal() as db:
            eng = SyncEngine(db)
            with patch(
                "app.ingestion.connectors.postgres_connector.PostgresConnector._get_connection",
                AsyncMock(return_value=_FakePgConn()),
            ):
                res = await eng._sync_owned(
                    src_id,
                    use_mock_llm=True,
                    user_id=uid,
                    run_id=run.id,
                    authoritative_deletion=True,
                    expected_worker_id=wid,
                    expected_attempt=att,
                    expected_fencing_token=tok,
                    expected_config_revision=1,
                )

        assert res.status == "partial", f"{case_name}: expected partial, got {res.status} ({res.error_summary})"
        assert res.documents_deleted == 0

        # Fresh session verification of persisted state.
        async with AsyncSessionLocal() as check_db:
            r_after = await check_db.get(ConnectorSyncRun, run.id)
            s_after = await check_db.get(DataSource, src_id)
            d_after = await check_db.get(Document, doc_id)
            a_after = await check_db.get(ConnectorAsset, asset_id)
            assert r_after.status == "PARTIAL"
            assert r_after.inventory_complete is False
            assert r_after.documents_deleted == 0
            assert (s_after.connection_config or {}).get("sync_checkpoint") == {"cursor": f"keep-{case_name}"}
            assert d_after.status == RecordStatus.ACTIVE
            assert a_after.status == "active"


# ---------------------------------------------------------------------------
# NLC-06: PostgresConnector capability declaration matches full-snapshot code
# ---------------------------------------------------------------------------

def test_nlc06_postgres_capabilities_truthful():
    pg = PostgresConnector(
        session=None,
        organization_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        connection_config={"host": "db.example.com", "port": 5432, "database": "corp"},
    )
    caps = pg.capabilities
    assert caps["supports_incremental"] is False
    assert caps["pagination_type"] == "none"


# ---------------------------------------------------------------------------
# DNS rebinding TOCTOU: safe_http_request resolves once and pins literal IP
# ---------------------------------------------------------------------------

async def test_dns_rebinding_safe_http_request_pins_validated_ip():
    import socket as _socket

    captured_requests: list[httpx.Request] = []
    dns_calls = 0

    def _rebinding_getaddrinfo(host, port, *args, **kwargs):
        nonlocal dns_calls
        dns_calls += 1
        if dns_calls == 1:
            return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        raise AssertionError("DNS resolved more than once — rebinding TOCTOU window!")

    class _CaptureTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            captured_requests.append(request)
            return httpx.Response(200, content=b"ok")

    real_client = httpx.AsyncClient
    with patch("app.core.outbound_security.socket.getaddrinfo", side_effect=_rebinding_getaddrinfo), \
         patch(
             "app.core.outbound_security.httpx.AsyncClient",
             side_effect=lambda *a, **k: real_client(*a, **{**k, "transport": _CaptureTransport()}),
         ):
        status, _, body = await safe_http_request(
            "GET",
            "https://rebind.example.com/api",
            resolve_dns=True,
        )

    assert status == 200 and body == b"ok"
    assert dns_calls == 1
    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.url.host == "93.184.216.34"
    assert req.headers["host"] == "rebind.example.com"
    assert req.extensions.get("sni_hostname") == "rebind.example.com"

    # Domain resolving to IPv6 with non-default port must pin IPv6 literal, keep Host, and send DNS SNI.
    captured_requests.clear()
    dns_calls = 0

    def _v6_getaddrinfo(host, port, *args, **kwargs):
        nonlocal dns_calls
        dns_calls += 1
        if dns_calls == 1:
            return [(_socket.AF_INET6, _socket.SOCK_STREAM, 6, "", ("2606:2800:220:1:248:1893:25c8:1946", port, 0, 0))]
        raise AssertionError("DNS resolved more than once!")

    with patch("app.core.outbound_security.socket.getaddrinfo", side_effect=_v6_getaddrinfo), \
         patch(
             "app.core.outbound_security.httpx.AsyncClient",
             side_effect=lambda *a, **k: real_client(*a, **{**k, "transport": _CaptureTransport()}),
         ):
        status6, _, _ = await safe_http_request(
            "GET",
            "https://rebind6.example.com:8443/api",
            resolve_dns=True,
        )
    assert status6 == 200
    assert dns_calls == 1
    req6 = captured_requests[0]
    assert req6.url.host == "2606:2800:220:1:248:1893:25c8:1946"
    assert req6.headers["host"] == "rebind6.example.com:8443"
    assert req6.extensions.get("sni_hostname") == "rebind6.example.com"

    # Literal IPv6 URL with non-default port must bracket Host header and omit IP SNI.
    captured_requests.clear()
    with patch("app.core.outbound_security.socket.getaddrinfo", side_effect=AssertionError("literal IP must not call DNS")), \
         patch(
             "app.core.outbound_security.httpx.AsyncClient",
             side_effect=lambda *a, **k: real_client(*a, **{**k, "transport": _CaptureTransport()}),
         ):
        status6_lit, _, _ = await safe_http_request(
            "GET",
            "https://[2606:2800:220:1:248:1893:25c8:1946]:8443/api",
            resolve_dns=True,
        )
    assert status6_lit == 200
    req6_lit = captured_requests[0]
    assert req6_lit.url.host == "2606:2800:220:1:248:1893:25c8:1946"
    assert req6_lit.headers["host"] == "[2606:2800:220:1:248:1893:25c8:1946]:8443"
    assert "sni_hostname" not in req6_lit.extensions


# ---------------------------------------------------------------------------
# NLC-07 (persisted): Unrestricted empty Postgres inventory preserves assets
# ---------------------------------------------------------------------------

async def test_nlc07_postgres_unrestricted_empty_inventory_preserves_assets(lc_env):
    org, _, uid, _, folder_id, _ = lc_env
    enc_creds = EncryptionService.encrypt_payload({"password": "pg-dummy-password"})
    ext_id = "postgresql://db.example.com:5432/corp/public/preexisting_tbl"

    class _EmptyPgConn:
        async def fetch(self, sql, *args):
            if "information_schema.tables" in sql:
                return []
            raise AssertionError(f"Unexpected query against empty inventory: {sql}")

        async def close(self):
            return None

    async with AsyncSessionLocal() as db:
        src = DataSource(
            organization_id=org,
            workspace_id="ws_lc",
            owner_id=uid,
            source_type="postgresql",
            name=f"NLC07_empty_{uuid.uuid4().hex[:6]}",
            config_revision=1,
            # Deliberately NO selected_assets / selected_entities allowlist!
            scope_config={"governance": {"authoritative_deletion": True}},
            connection_config={
                "host": "db.example.com",
                "port": 5432,
                "database": "corp",
                "username": "readonly",
                "schemas": ["public"],
                "connection_status": "connected",
                "_encrypted_credentials": enc_creds,
                "sync_checkpoint": {"cursor": "keep-nlc07"},
            },
        )
        db.add(src)
        await db.flush()
        doc = Document(
            organization_id=org,
            source_id=src.id,
            folder_id=folder_id,
            owner_id=uid,
            title="Existing Unrestricted Table",
            external_id=ext_id,
            status=RecordStatus.ACTIVE,
        )
        db.add(doc)
        await db.flush()
        db.add(DocumentVersion(document_id=doc.id, version_number=1, is_current=True, content_hash="nlc07hash"))
        asset = ConnectorAsset(
            organization_id=org,
            source_id=src.id,
            external_asset_id=ext_id,
            document_id=doc.id,
            content_hash="nlc07hash",
            status="active",
        )
        db.add(asset)
        await db.commit()
        src_id, doc_id, asset_id = src.id, doc.id, asset.id

    q = DurableConnectorJobQueue(session_factory=AsyncSessionLocal)
    async with AsyncSessionLocal() as db:
        src_row = await db.get(DataSource, src_id)
    run, _ = await q.enqueue_sync_run(src_row, initiated_by_user_id=uid, use_mock_llm=True)
    _, wid, att, tok = await q.claim_run_by_id(run.id, worker_id="nlc07-worker")

    async with AsyncSessionLocal() as db:
        eng = SyncEngine(db)
        with patch(
            "app.ingestion.connectors.postgres_connector.PostgresConnector._get_connection",
            AsyncMock(return_value=_EmptyPgConn()),
        ):
            res = await eng._sync_owned(
                src_id,
                use_mock_llm=True,
                user_id=uid,
                run_id=run.id,
                authoritative_deletion=True,
                expected_worker_id=wid,
                expected_attempt=att,
                expected_fencing_token=tok,
                expected_config_revision=1,
            )

    assert res.status == "partial"
    assert res.documents_deleted == 0

    async with AsyncSessionLocal() as check_db:
        r_after = await check_db.get(ConnectorSyncRun, run.id)
        s_after = await check_db.get(DataSource, src_id)
        d_after = await check_db.get(Document, doc_id)
        a_after = await check_db.get(ConnectorAsset, asset_id)
        assert r_after.status == "PARTIAL"
        assert r_after.inventory_complete is False
        assert r_after.documents_deleted == 0
        assert (s_after.connection_config or {}).get("sync_checkpoint") == {"cursor": "keep-nlc07"}
        assert d_after.status == RecordStatus.ACTIVE
        assert a_after.status == "active"


# ---------------------------------------------------------------------------
# NLC-08: Socket-level DNS pinning via create_pinned_http_client / httpcore
# ---------------------------------------------------------------------------

async def test_nlc08_pinned_http_transport_socket_target_after_dns_change():
    import socket as _socket
    from app.core.outbound_security import PinnedAsyncHTTPTransport, create_pinned_http_client

    with pytest.raises(OutboundNetworkError):
        create_pinned_http_client(trust_env=True)
    with pytest.raises(OutboundNetworkError):
        create_pinned_http_client(follow_redirects=True)
    with pytest.raises(OutboundNetworkError):
        create_pinned_http_client(verify=False)

    dns_calls = 0
    socket_targets: list[tuple[str, int]] = []

    class _PeerCaptured(BaseException):
        pass

    def _rebinding_getaddrinfo(host, port, *args, **kwargs):
        nonlocal dns_calls
        dns_calls += 1
        if dns_calls == 1:
            return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    async def _capture_connect_tcp(*, remote_host, remote_port, local_host=None):
        socket_targets.append((str(remote_host), int(remote_port)))
        raise _PeerCaptured("captured socket dial target")

    with patch("app.core.outbound_security.socket.getaddrinfo", side_effect=_rebinding_getaddrinfo), \
         patch("anyio.connect_tcp", side_effect=_capture_connect_tcp):
        async with create_pinned_http_client(timeout=5.0) as client:
            assert isinstance(client._transport, PinnedAsyncHTTPTransport)
            with pytest.raises(_PeerCaptured):
                await client.get("https://rebind-socket.example.com/resource")

    assert dns_calls == 1
    assert socket_targets == [("93.184.216.34", 443)]


# ---------------------------------------------------------------------------
# NLC-08 & NLC-09: Postgres discovery enforces TLS and pins TCP socket + SNI
# ---------------------------------------------------------------------------

async def test_nlc08_09_postgres_discovery_enforces_tls_and_pins_socket_ip():
    import socket as _socket
    from app.ingestion.connectors.postgres_connector import _PinnedLoopProxy

    calls: list[dict] = []

    class _FakePg:
        async def fetch(self, sql, *args):
            return []

        async def close(self):
            return None

    async def _spy_connect(**kwargs):
        calls.append(kwargs)
        return _FakePg()

    def _dns_once(host, port, *args, **kwargs):
        return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    with patch("app.core.outbound_security.socket.getaddrinfo", side_effect=_dns_once) as mock_dns, \
         patch("app.ingestion.connectors.postgres_connector.asyncpg.connect", side_effect=_spy_connect):
        # Default ssl_mode AND explicit prefer MUST pass ssl="require" (never ssl=None).
        await PostgresConnector.discover_schemas(host="db.example.com", port=5432, database="corp", username="u", password="p")
        await PostgresConnector.discover_tables(host="db.example.com", port=5432, database="corp", username="u", password="p", schema="public", ssl_mode="prefer")
        pg = PostgresConnector(None, uuid.uuid4(), uuid.uuid4(), connection_config={"host": "db.example.com", "port": 5432, "database": "corp"})
        await pg._get_connection()

        assert len(calls) == 3
        assert all(c["host"] == "93.184.216.34" for c in calls)
        assert all(c["ssl"] == "require" for c in calls)
        assert all(isinstance(c["loop"], _PinnedLoopProxy) for c in calls)
        assert mock_dns.call_count == 3  # exactly 1 resolution per dial

        # Explicit disable MUST be rejected when CONNECTOR_ALLOW_PLAINTEXT_DB=False.
        old_plain = settings.connector_allow_plaintext_db
        try:
            settings.connector_allow_plaintext_db = False
            with pytest.raises(OutboundNetworkError):
                await PostgresConnector.discover_schemas(host="db.example.com", port=5432, database="corp", username="u", password="p", ssl_mode="disable")
            with pytest.raises(OutboundNetworkError):
                await PostgresConnector.discover_tables(host="db.example.com", port=5432, database="corp", username="u", password="p", ssl_mode="disable")

            # Audited explicit override maps to ssl=False (never ssl=None).
            settings.connector_allow_plaintext_db = True
            calls.clear()
            await PostgresConnector.discover_schemas(host="db.example.com", port=5432, database="corp", username="u", password="p", ssl_mode="disable")
            assert len(calls) == 1 and calls[0]["ssl"] is False
        finally:
            settings.connector_allow_plaintext_db = old_plain

    # Verify _PinnedLoopProxy dials pinned IP literal and preserves original DNS SNI.
    tcp_dials: list[tuple[str, int]] = []
    tls_snis: list[str | None] = []

    class _FakeLoop:
        async def create_connection(self, protocol_factory, host=None, port=None, *args, **kwargs):
            tcp_dials.append((host, port))
            return ("tr", "pr")

        async def start_tls(self, transport, protocol, sslcontext, *, server_hostname=None, **kwargs):
            tls_snis.append(server_hostname)
            return "tls_tr"

    proxy = _PinnedLoopProxy(_FakeLoop(), "db.example.com", "93.184.216.34")
    await proxy.create_connection(lambda: None, "db.example.com", 5432)
    await proxy.start_tls("tr", "pr", None, server_hostname="93.184.216.34")
    assert tcp_dials == [("93.184.216.34", 5432)]
    assert tls_snis == ["db.example.com"]


# ---------------------------------------------------------------------------
# NLC-08 & NLC-10: MongoDB enforces TLS and validates SRV/TXT targets
# ---------------------------------------------------------------------------

async def test_nlc08_10_mongodb_enforces_tls_and_validates_srv_targets():
    import socket as _socket

    captured: list[tuple[str, dict]] = []

    class _FakeAdmin:
        async def command(self, name):
            return {"ok": 1}

    class _FakeDb:
        async def list_collection_names(self):
            return ["policies"]

    class _FakeClient:
        def __init__(self, uri, **kwargs):
            captured.append((uri, kwargs))
            self.admin = _FakeAdmin()

        async def list_database_names(self):
            return ["corp"]

        def __getitem__(self, name):
            return _FakeDb()

        def close(self):
            return None

    def _public_dns(host, port, *args, **kwargs):
        if "evil-internal" in str(host):
            return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
        return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    with patch("app.core.outbound_security.socket.getaddrinfo", side_effect=_public_dns), \
         patch("app.ingestion.connectors.mongodb_connector.motor.motor_asyncio.AsyncIOMotorClient", side_effect=_FakeClient):
        uri = "mongodb://mongo.example.com:27017/corp"
        mg = MongoDbConnector(None, uuid.uuid4(), uuid.uuid4(), connection_config={"connection_string": uri, "database": "corp"})
        res = await mg.test_connection()
        assert res["success"] is True
        await MongoDbConnector.discover_databases(uri)
        await MongoDbConnector.discover_collections(uri, "corp")
        mg._get_validated_client()

        assert len(captured) == 4
        for _, kw in captured:
            assert kw.get("tls") is True
            assert kw.get("tlsAllowInvalidCertificates") is False
            assert kw.get("tlsAllowInvalidHostnames") is False

        # Explicit tls=false / ssl=false MUST be blocked by default!
        captured.clear()
        old_plain = settings.connector_allow_plaintext_db
        try:
            settings.connector_allow_plaintext_db = False
            mg_plain = MongoDbConnector(None, uuid.uuid4(), uuid.uuid4(), connection_config={"connection_string": "mongodb://mongo.example.com:27017/corp?tls=false", "database": "corp"})
            res_plain = await mg_plain.test_connection()
            assert res_plain["success"] is False and res_plain["status"] == "blocked"
            with pytest.raises(OutboundNetworkError):
                await MongoDbConnector.discover_databases("mongodb://mongo.example.com:27017/corp?ssl=false")
            with pytest.raises(OutboundNetworkError):
                mg_bad = MongoDbConnector(None, uuid.uuid4(), uuid.uuid4(), connection_config={"connection_string": "mongodb://mongo.example.com:27017/corp?tlsAllowInvalidHostnames=true", "database": "corp"})
                mg_bad._get_validated_client()
            assert captured == []

            # Audited plaintext override pins seed host to validated literal IP.
            settings.connector_allow_plaintext_db = True
            await MongoDbConnector.discover_databases("mongodb://mongo.example.com:27017/corp?tls=false")
            assert len(captured) == 1
            assert "93.184.216.34:27017" in captured[0][0]
            assert captured[0][1].get("tls") is False
        finally:
            settings.connector_allow_plaintext_db = old_plain

        # SRV pointing to private/loopback target MUST be blocked before Motor is called!
        captured.clear()
        fake_srv = [SimpleNamespace(target="evil-internal.example.net.", port=27017)]
        with patch("dns.resolver.resolve", side_effect=lambda q, rtype, *a, **kw: fake_srv if rtype == "SRV" else []):
            with pytest.raises(OutboundNetworkError):
                await MongoDbConnector.discover_databases("mongodb+srv://cluster.example.net/corp")
        assert captured == []

        # SRV with DNS TXT attempting tls=false downgrade MUST be blocked before Motor is called!
        safe_srv = [SimpleNamespace(target="shard0.example.net.", port=27017)]
        evil_txt = [SimpleNamespace(strings=[b"authSource=admin&tls=false"])]
        with patch("dns.resolver.resolve", side_effect=lambda q, rtype, *a, **kw: safe_srv if rtype == "SRV" else evil_txt):
            with pytest.raises(OutboundNetworkError):
                await MongoDbConnector.discover_databases("mongodb+srv://cluster.example.net/corp")
        assert captured == []
