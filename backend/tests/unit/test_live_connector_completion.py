"""Targeted regressions for the Live Connector Completion Batch (shared bounds, 6 live connectors, LC-13/15/18)."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from sqlalchemy import delete, select

from app.core.encryption import EncryptionService
from app.core.outbound_security import (
    OutboundNetworkError,
    PinnedAsyncHTTPTransport,
    _BoundedAsyncByteStream,
    create_pinned_http_client,
    safe_http_request,
)
from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus, ConflictStatus, ConflictType, OrganizationStatus, RecordStatus, UserRole
from app.db.models.claim import Claim
from app.db.models.claim_conflict import ClaimConflict
from app.db.models.connector_sync_run import ConnectorAsset, ConnectorSyncEvent, ConnectorSyncRun
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User
from app.ingestion.base import SyncMode
from app.ingestion.connector_registry import get_default_capabilities
from app.ingestion.connectors.confluence_connector import ConfluenceConnector
from app.ingestion.connectors.github_connector import GitHubConnector
from app.ingestion.connectors.jira_connector import JiraConnector
from app.ingestion.connectors.mongodb_connector import MongoDbConnector
from app.ingestion.connectors.postgres_connector import PostgresConnector
from app.ingestion.connectors.slack_connector import SlackConnector
from app.ingestion.scheduler import DurableConnectorJobQueue
from app.ingestion.sync_engine import SyncEngine
from tests.unit.disposable_db import require_disposable_db


class _ChunkedStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks
        self.closed = False

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_shared_streaming_bounds_reject_oversized_content_length_and_chunked():
    # 1. Stream wrapper aborts immediately when cumulative chunk size exceeds max_bytes and closes inner stream.
    inner = _ChunkedStream([b"a" * 40, b"b" * 40, b"c" * 40])
    bounded = _BoundedAsyncByteStream(inner, max_bytes=60)
    collected = bytearray()
    with pytest.raises(OutboundNetworkError, match="exceeded maximum allowed size"):
        async for part in bounded:
            collected.extend(part)
    assert inner.closed is True
    assert len(collected) == 40  # stopped before appending overflowing chunk

    # 2. PinnedAsyncHTTPTransport rejects oversized declared Content-Length before reading body.
    big_stream = _ChunkedStream([b"x" * 10])
    fake_resp = httpx.Response(200, headers={"content-length": "500"}, stream=big_stream)
    transport = PinnedAsyncHTTPTransport(max_bytes=100)
    with (
        patch("app.core.outbound_security.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]),
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", AsyncMock(return_value=fake_resp)),
    ):
        req = httpx.Request("GET", "https://api.example.com/data")
        with pytest.raises(OutboundNetworkError, match="Content-Length"):
            await transport.handle_async_request(req)
    assert big_stream.closed is True

    # 3. create_pinned_http_client forwards max_bytes to PinnedAsyncHTTPTransport.
    async with create_pinned_http_client(max_bytes=2048) as client:
        assert isinstance(client._transport, PinnedAsyncHTTPTransport)
        assert client._transport._max_bytes == 2048

    # 4. safe_http_request rejects oversized Content-Length fast-fail without buffering.
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": "9999"}, content=b"small")

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with (
        patch("app.core.outbound_security.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]),
        patch("app.core.outbound_security.httpx.AsyncClient", return_value=mock_client),
    ):
        with pytest.raises(OutboundNetworkError, match="Content-Length"):
            await safe_http_request("GET", "https://api.example.com/big", max_bytes=128)


@pytest.mark.asyncio
async def test_github_resumable_pagination_over_50_files_and_empty_selection():
    org_id, src_id = uuid.uuid4(), uuid.uuid4()
    # Explicit empty selection -> 0 files, incomplete metadata
    empty_conn = GitHubConnector(
        session=MagicMock(),
        organization_id=org_id,
        source_id=src_id,
        repo="acme/policies",
        token="ghp_test",
        scope_config={"selected_assets": []},
    )
    def repo_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"default_branch": "main"})

    with patch("app.ingestion.connectors.github_connector.create_pinned_http_client", return_value=httpx.AsyncClient(transport=httpx.MockTransport(repo_handler))):
        assert await empty_conn.sync() == []
    assert empty_conn.last_sync_meta["inventory_complete"] is False
    assert any("empty" in w.lower() for w in empty_conn.last_sync_meta["warnings"])

    # Repo with 65 markdown files -> Batch 1 (50) + Batch 2 (15) with zero overlap
    tree_entries = [
        {"path": f"docs/policy_{i:03d}.md", "type": "blob", "sha": f"sha_{i:03d}"}
        for i in range(65)
    ]
    fetched_shas: list[str] = []

    def gh_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/acme/policies":
            return httpx.Response(200, json={"default_branch": "main"})
        if path == "/repos/acme/policies/git/trees/main":
            return httpx.Response(200, json={"tree": tree_entries, "truncated": False})
        if path.startswith("/repos/acme/policies/git/blobs/"):
            sha = path.rsplit("/", 1)[-1]
            fetched_shas.append(sha)
            return httpx.Response(200, text=f"# Policy {sha}\nContent for {sha}.")
        return httpx.Response(404)

    async def fake_ingest(doc_in):
        return (SimpleNamespace(id=uuid.uuid4(), external_id=doc_in.external_id), SimpleNamespace(id=uuid.uuid4(), version_number=1), None, True)

    conn = GitHubConnector(
        session=MagicMock(),
        organization_id=org_id,
        source_id=src_id,
        repo="acme/policies",
        token="ghp_test",
    )
    conn.ingestion_service = MagicMock(ingest_document_with_dedup=AsyncMock(side_effect=fake_ingest))

    with patch("app.ingestion.connectors.github_connector.create_pinned_http_client", return_value=httpx.AsyncClient(transport=httpx.MockTransport(gh_handler))):
        batch1 = await conn.sync()
    assert len(batch1) == 50
    assert conn.last_sync_meta["inventory_complete"] is False
    assert conn.last_sync_meta["clear_continuation"] is False
    cp = conn.last_sync_meta["next_cursor"]
    assert cp["branch"] == "main"
    assert cp["last_path"] == "docs/policy_049.md"
    assert cp["processed"] == 50
    assert cp["total"] == 65
    assert cp["had_errors"] is False
    assert cp["snapshot_id"] == conn.last_sync_meta["snapshot_id"]

    # Resume batch 2 from persisted snapshot-bound continuation cursor -> terminal completion
    conn._sync_checkpoint = {"continuation": cp}
    with patch("app.ingestion.connectors.github_connector.create_pinned_http_client", return_value=httpx.AsyncClient(transport=httpx.MockTransport(gh_handler))):
        batch2 = await conn.sync()
    assert len(batch2) == 15
    assert len(fetched_shas) == 65
    assert len(set(fetched_shas)) == 65  # zero repeated files
    assert conn.last_sync_meta["next_cursor"] is None
    assert conn.last_sync_meta["clear_continuation"] is True
    assert conn.last_sync_meta["inventory_complete"] is True
    assert conn.last_sync_meta["expected_snapshot_count"] == 65

    # Malformed continuation cursor restarts safely without crashing or looping
    conn._sync_checkpoint = {"continuation": "corrupt-cursor"}
    with patch("app.ingestion.connectors.github_connector.create_pinned_http_client", return_value=httpx.AsyncClient(transport=httpx.MockTransport(gh_handler))):
        batch_reset = await conn.sync()
    assert len(batch_reset) == 50
    assert any("malformed" in w.lower() for w in conn.last_sync_meta["warnings"])


@pytest.mark.asyncio
async def test_jira_token_and_offset_pagination_selection_and_cursor_safety():
    org_id, src_id = uuid.uuid4(), uuid.uuid4()
    dns_ok = [(2, 1, 6, "", ("93.184.216.34", 443))]

    async def fake_ingest(doc_in):
        return (SimpleNamespace(id=uuid.uuid4(), external_id=doc_in.external_id), SimpleNamespace(id=uuid.uuid4(), version_number=1), None, True)

    # 1. Explicit empty selection -> 0 synced, incomplete
    empty_jira = JiraConnector(
        session=MagicMock(),
        organization_id=org_id,
        source_id=src_id,
        base_url="https://acme.atlassian.net",
        user_email="ops@acme.com",
        api_token="tok",
        project_key="OPS",
        scope_config={"selected_assets": []},
    )
    assert await empty_jira.sync() == []
    assert empty_jira.last_sync_meta["inventory_complete"] is False

    # 2. Token pagination + selection filter
    calls: list[str | None] = []

    def token_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/project/OPS":
            return httpx.Response(200, json={"key": "OPS"})
        tok = request.url.params.get("nextPageToken")
        calls.append(tok)
        if tok is None:
            return httpx.Response(200, json={"issues": [{"key": "OPS-1", "fields": {"summary": "First"}}], "nextPageToken": "p2", "isLast": False})
        return httpx.Response(200, json={"issues": [{"key": "OPS-2", "fields": {"summary": "Second"}}], "isLast": True})

    jira_tok = JiraConnector(
        session=MagicMock(),
        organization_id=org_id,
        source_id=src_id,
        base_url="https://acme.atlassian.net",
        user_email="ops@acme.com",
        api_token="tok",
        project_key="OPS",
        scope_config={"selected_assets": ["jira://OPS/issue/OPS-2"]},
    )
    jira_tok.ingestion_service = MagicMock(ingest_document_with_dedup=AsyncMock(side_effect=fake_ingest))
    with (
        patch("app.core.outbound_security.socket.getaddrinfo", return_value=dns_ok),
        patch("app.ingestion.connectors.jira_connector.create_pinned_http_client", return_value=httpx.AsyncClient(transport=httpx.MockTransport(token_handler))),
    ):
        res = await jira_tok.sync()
    assert calls == [None, "p2"]
    assert len(res) == 1
    assert res[0][0].external_id == "jira://OPS/OPS-2"
    assert jira_tok.last_sync_meta["inventory_complete"] is True

    # 3. Repeated token detected -> stops safely, incomplete
    def repeat_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/project/OPS":
            return httpx.Response(200, json={"key": "OPS"})
        return httpx.Response(200, json={"issues": [{"key": "OPS-1", "fields": {"summary": "Loop"}}], "nextPageToken": "same", "isLast": False})

    jira_loop = JiraConnector(
        session=MagicMock(), organization_id=org_id, source_id=src_id,
        base_url="https://acme.atlassian.net", user_email="ops@acme.com", api_token="tok", project_key="OPS",
    )
    jira_loop.ingestion_service = MagicMock(ingest_document_with_dedup=AsyncMock(side_effect=fake_ingest))
    with (
        patch("app.core.outbound_security.socket.getaddrinfo", return_value=dns_ok),
        patch("app.ingestion.connectors.jira_connector.create_pinned_http_client", return_value=httpx.AsyncClient(transport=httpx.MockTransport(repeat_handler))),
    ):
        await jira_loop.sync()
    assert jira_loop.last_sync_meta["inventory_complete"] is False
    assert any("repeated" in w.lower() for w in jira_loop.last_sync_meta["warnings"])

    # 4. Legacy offset pagination advances startAt and completes cleanly
    starts: list[str | None] = []

    def offset_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/project/OPS":
            return httpx.Response(200, json={"key": "OPS"})
        sa = request.url.params.get("startAt")
        starts.append(sa)
        if not sa or sa == "0":
            return httpx.Response(200, json={"issues": [{"key": "OPS-1", "fields": {"summary": "One"}}], "startAt": 0, "maxResults": 1, "total": 2})
        return httpx.Response(200, json={"issues": [{"key": "OPS-2", "fields": {"summary": "Two"}}], "startAt": 1, "maxResults": 1, "total": 2})

    jira_off = JiraConnector(
        session=MagicMock(), organization_id=org_id, source_id=src_id,
        base_url="https://acme.atlassian.net", user_email="ops@acme.com", api_token="tok", project_key="OPS",
    )
    jira_off.ingestion_service = MagicMock(ingest_document_with_dedup=AsyncMock(side_effect=fake_ingest))
    with (
        patch("app.core.outbound_security.socket.getaddrinfo", return_value=dns_ok),
        patch("app.ingestion.connectors.jira_connector.create_pinned_http_client", return_value=httpx.AsyncClient(transport=httpx.MockTransport(offset_handler))),
    ):
        res_off = await jira_off.sync()
    assert starts == [None, "1"]
    assert len(res_off) == 2
    assert jira_off.last_sync_meta["inventory_complete"] is True


@pytest.mark.asyncio
async def test_slack_incremental_checkpoint_bounds_and_cursor_safety():
    org_id, src_id = uuid.uuid4(), uuid.uuid4()
    dns_ok = [(2, 1, 6, "", ("93.184.216.34", 443))]
    seen_oldest: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/auth.test":
            return httpx.Response(200, json={"ok": True, "url": "https://acme.slack.com/"})
        if path == "/api/conversations.list":
            return httpx.Response(200, json={"ok": True, "channels": [{"id": "C1", "name": "ops", "is_member": True}]})
        if path == "/api/conversations.history":
            seen_oldest.append(request.url.params.get("oldest", ""))
            return httpx.Response(200, json={"ok": True, "messages": [{"ts": "1700000100.0", "user": "U1", "text": "hi"}]})
        if path == "/api/users.info":
            return httpx.Response(200, json={"ok": True, "user": {"id": "U1", "name": "alice"}})
        if path == "/files/big.txt":
            return httpx.Response(200, headers={"content-type": "text/plain"}, stream=_ChunkedStream([b"x" * 100, b"y" * 100]))
        return httpx.Response(404)

    cp_dt = datetime(2026, 12, 20, 0, 0, 0, tzinfo=timezone.utc)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    conn = SlackConnector(
        organization_id=org_id,
        source_id=src_id,
        bot_token="xoxb-test",
        channels=["ops"],
        http_client=client,
        connection_config={"sync_checkpoint": {"last_synced_at": cp_dt.isoformat()}},
    )
    conn.ingestion_service = MagicMock(ingest_document_with_dedup=AsyncMock(return_value=(MagicMock(id=uuid.uuid4()), MagicMock(), None, True)))
    await conn.sync()
    assert conn.last_sync_meta["is_incremental"] is True
    assert conn.last_sync_meta["inventory_complete"] is True
    assert float(seen_oldest[0]) == pytest.approx(cp_dt.timestamp() - 120.0, abs=1.0)

    # Oversized Slack file download rejected safely and marks incomplete
    with patch("app.core.outbound_security.socket.getaddrinfo", return_value=dns_ok):
        got = await conn.download_file_bytes("https://files.slack.com/files/big.txt", max_bytes=120)
    assert got is None
    assert conn.last_sync_meta["inventory_complete"] is False

    # Empty selected_asset_ids returns []
    assert await conn.fetch_native_assets(selected_asset_ids=[]) == []
    assert conn.last_sync_meta["inventory_complete"] is False

    # Repeated Slack cursor halts safely
    def loop_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "channels": [{"id": "C1"}], "response_metadata": {"next_cursor": "dup"}})

    loop_conn = SlackConnector(bot_token="xoxb-test", http_client=httpx.AsyncClient(transport=httpx.MockTransport(loop_handler)))
    await loop_conn._paginate("conversations.list", item_key="channels")
    assert loop_conn.last_sync_meta["inventory_complete"] is False
    assert any("repeated" in w.lower() for w in loop_conn.last_sync_meta["warnings"])


@pytest.mark.asyncio
async def test_confluence_empty_selection_and_consistent_pagination():
    org_id, src_id = uuid.uuid4(), uuid.uuid4()
    dns_ok = [(2, 1, 6, "", ("93.184.216.34", 443))]

    # Empty selection returns 0 docs and incomplete metadata
    empty_conf = ConfluenceConnector(
        session=MagicMock(), organization_id=org_id, source_id=src_id,
        base_url="https://acme.atlassian.net", user_email="a@acme.com", api_token="tok",
        space_key="POL", scope_config={"selected_assets": []},
    )
    assert await empty_conf.sync() == []
    assert empty_conf.last_sync_meta["inventory_complete"] is False
    assert await empty_conf.fetch_native_assets(selected_asset_ids=[]) == []

    async def fake_safe_req(method, url, **kwargs):
        if "start=50" in url:
            body = {"results": [{"id": "2", "title": "P2", "body": {"storage": {"value": "<p>two</p>"}}, "version": {"number": 1}}]}
        else:
            body = {
                "results": [{"id": "1", "title": "P1", "body": {"storage": {"value": "<p>one</p>"}}, "version": {"number": 1}}],
                "_links": {"next": "/wiki/rest/api/content?spaceKey=POL&start=50&limit=50"},
            }
        return 200, {}, json.dumps(body).encode("utf-8")

    conf = ConfluenceConnector(
        session=MagicMock(), organization_id=org_id, source_id=src_id,
        base_url="https://acme.atlassian.net", user_email="a@acme.com", api_token="tok", space_key="POL",
    )
    conf.ingestion_service = MagicMock(
        ingest_document_with_dedup=AsyncMock(return_value=(SimpleNamespace(id=uuid.uuid4()), SimpleNamespace(id=uuid.uuid4()), None, True))
    )
    with (
        patch("app.core.outbound_security.socket.getaddrinfo", return_value=dns_ok),
        patch("app.core.outbound_security.safe_http_request", side_effect=fake_safe_req),
    ):
        disc = await conf.discover_assets()
        native = await conf.fetch_native_assets()
        synced = await conf.sync()
    assert len([a for a in disc if a.asset_type == "page"]) == 2
    assert len(native) == 2
    assert len(synced) == 2
    assert conf.last_sync_meta["inventory_complete"] is True

    # Loop detection on repeated _links.next
    async def loop_safe_req(method, url, **kwargs):
        body = {
            "results": [{"id": "1", "title": "P1"}],
            "_links": {"next": url},
        }
        return 200, {}, json.dumps(body).encode("utf-8")

    with (
        patch("app.core.outbound_security.socket.getaddrinfo", return_value=dns_ok),
        patch("app.core.outbound_security.safe_http_request", side_effect=loop_safe_req),
    ):
        await conf.sync()
    assert conf.last_sync_meta["inventory_complete"] is False
    assert any("loop" in w.lower() for w in conf.last_sync_meta["warnings"])


@pytest.mark.asyncio
async def test_capabilities_alignment_and_mongodb_sampling_metadata():
    org_id, src_id = uuid.uuid4(), uuid.uuid4()
    connectors = {
        "postgresql": PostgresConnector(MagicMock(), org_id, src_id),
        "mongodb": MongoDbConnector(MagicMock(), org_id, src_id),
        "github": GitHubConnector(MagicMock(), org_id, src_id),
        "jira": JiraConnector(MagicMock(), org_id, src_id),
        "confluence": ConfluenceConnector(MagicMock(), org_id, src_id),
        "slack": SlackConnector(organization_id=org_id, source_id=src_id),
    }
    for stype, conn in connectors.items():
        reg_caps = get_default_capabilities(stype)
        drv_caps = conn.capabilities
        assert reg_caps["supports_incremental"] == drv_caps["supports_incremental"], stype
        assert reg_caps["pagination_type"] == drv_caps["pagination_type"], stype

    # MongoDB explicit empty selection -> incomplete
    empty_mongo = MongoDbConnector(MagicMock(), org_id, src_id, scope_config={"selected_assets": []})
    assert await empty_mongo.sync() == []
    assert empty_mongo.last_sync_meta["inventory_complete"] is False

    # MongoDB non-authoritative sampling metadata + markdown transparency
    class _FakeCursor:
        def __init__(self, docs):
            self._docs = docs
        async def to_list(self, length):
            return self._docs[:length]

    class _FakeCol:
        async def index_information(self):
            return {"_id_": {"key": [("_id", 1)], "unique": True}}
        def find(self):
            return _FakeCursor([{"_id": "d1", "policy": "MFA required"}])

    class _FakeDb:
        async def list_collection_names(self):
            return ["policies"]
        def __getitem__(self, name):
            return _FakeCol()

    class _FakeClient:
        def __getitem__(self, name):
            return _FakeDb()
        def close(self):
            pass

    ingested_contents: list[str] = []

    async def fake_ingest(doc_in):
        ingested_contents.append(doc_in.content)
        return (SimpleNamespace(id=uuid.uuid4()), SimpleNamespace(id=uuid.uuid4()), None, True)

    mongo = MongoDbConnector(MagicMock(), org_id, src_id, database="appdb", sample_size=10)
    mongo.ingestion_service = MagicMock(ingest_document_with_dedup=AsyncMock(side_effect=fake_ingest))
    with patch.object(mongo, "_get_validated_client", return_value=_FakeClient()):
        await mongo.sync()
    assert mongo.last_sync_meta["document_inventory_authoritative"] is False
    assert mongo.last_sync_meta["sampling_mode"] == "bounded_sample"
    assert any("bounded sample limit" in c.lower() for c in ingested_contents)


async def _seed_sync_env():
    await require_disposable_db()
    suffix = uuid.uuid4().hex[:8]
    org_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    user_id = uuid.uuid4()
    src_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(Organization(
            id=org_id, name=f"LCC Org {suffix}", slug=f"lcc-{suffix}",
            status=OrganizationStatus.ACTIVE, setup_completed=True,
            governance_config={"workspaces": [{"id": str(ws_id), "name": "WS"}]},
        ))
        await db.flush()
        db.add(User(
            id=user_id, organization_id=org_id, name="Owner", email=f"lcc-{suffix}@example.com",
            hashed_password="h", role=UserRole.ADMIN, status=RecordStatus.ACTIVE, is_verified=True,
        ))
        db.add(Folder(id=ws_id, organization_id=org_id, workspace_id=str(ws_id), name="WS", depth=0))
        await db.flush()
        db.add(DataSource(
            id=src_id, organization_id=org_id, workspace_id=str(ws_id), owner_id=user_id,
            name="LCC Source", source_type="github", external_id=f"acme/repo-{suffix}",
            connection_config={
                "connection_status": "connected",
                "sync_checkpoint": {"last_synced_at": "2026-12-01T00:00:00+00:00", "cursor": "orig"},
            },
            scope_config={"governance": {"authoritative_deletion": True}},
            config_revision=1, status=RecordStatus.ACTIVE,
        ))
        await db.flush()
        db.add(Document(
            id=doc_id, organization_id=org_id, source_id=src_id, folder_id=ws_id,
            owner_id=user_id, title="Existing Policy", external_id="existing://1", status=RecordStatus.ACTIVE,
        ))
        await db.flush()
        db.add(DocumentVersion(id=ver_id, document_id=doc_id, version_number=1, content_hash="h1", is_current=True))
        await db.flush()
        db.add(ConnectorAsset(
            organization_id=org_id, source_id=src_id, external_asset_id="existing://1",
            document_id=doc_id, asset_type="policy", source_version="1", content_hash="h1", status="active",
        ))
        await db.commit()
    return org_id, ws_id, user_id, src_id, doc_id, ver_id


@pytest.mark.asyncio
@pytest.mark.parametrize("meta_override", [
    {"inventory_complete": True, "is_incremental": True, "warnings": [], "errors": [], "next_cursor": None},
    {"inventory_complete": True, "document_inventory_authoritative": False, "warnings": [], "errors": [], "next_cursor": None},
])
async def test_lc13_incremental_and_sampling_never_delete_existing_assets(meta_override):
    org_id, _, user_id, src_id, doc_id, _ = await _seed_sync_env()
    try:
        q = DurableConnectorJobQueue()
        async with AsyncSessionLocal() as db:
            src = await db.get(DataSource, src_id)
            run, created = await q.enqueue_sync_run(src, trigger_type="manual", initiated_by_user_id=user_id, use_mock_llm=True)
            assert created is True

        fake_conn = SimpleNamespace(last_sync_meta=meta_override, sync=AsyncMock(return_value=[]))
        with patch.object(SyncEngine, "get_connector_for_source", return_value=fake_conn):
            res = await q.execute_run(run.id)
        assert res["documents_deleted"] == 0

        async with AsyncSessionLocal() as db:
            doc = await db.get(Document, doc_id)
            assert doc.status == RecordStatus.ACTIVE
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(ConnectorSyncEvent).where(ConnectorSyncEvent.organization_id == org_id))
            await db.execute(delete(ConnectorSyncRun).where(ConnectorSyncRun.organization_id == org_id))
            await db.execute(delete(ConnectorAsset).where(ConnectorAsset.organization_id == org_id))
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()


@pytest.mark.asyncio
async def test_lc13_resumable_partial_and_oversized_failure_checkpoint_safety():
    org_id, _, user_id, src_id, _, _ = await _seed_sync_env()
    try:
        q = DurableConnectorJobQueue()
        # 1. Resumable partial run saves continuation cursor WITHOUT advancing last_synced_at
        async with AsyncSessionLocal() as db:
            src = await db.get(DataSource, src_id)
            run1, _ = await q.enqueue_sync_run(src, trigger_type="manual", initiated_by_user_id=user_id, use_mock_llm=True)

        cont_cursor = {"branch": "main", "last_path": "docs/policy_049.md", "processed": 50, "total": 65}
        fake_conn1 = SimpleNamespace(
            last_sync_meta={"inventory_complete": False, "warnings": ["batch 1/2"], "errors": [], "next_cursor": cont_cursor},
            sync=AsyncMock(return_value=[]),
        )
        with patch.object(SyncEngine, "get_connector_for_source", return_value=fake_conn1):
            res1 = await q.execute_run(run1.id)
        assert res1["status"] == "partial"

        async with AsyncSessionLocal() as db:
            s_after = await db.get(DataSource, src_id)
            cp = s_after.connection_config["sync_checkpoint"]
            assert cp["last_synced_at"] == "2026-12-01T00:00:00+00:00"
            assert cp["continuation"] == cont_cursor

        # 2. Oversized response error fails cleanly without modifying checkpoint
        async with AsyncSessionLocal() as db:
            src = await db.get(DataSource, src_id)
            run2, _ = await q.enqueue_sync_run(src, trigger_type="manual", initiated_by_user_id=user_id, use_mock_llm=True)

        fake_conn2 = SimpleNamespace(
            last_sync_meta={"inventory_complete": False, "warnings": [], "errors": [], "next_cursor": None},
            sync=AsyncMock(side_effect=OutboundNetworkError("Outbound response exceeded maximum allowed size (100 bytes).")),
        )
        with patch.object(SyncEngine, "get_connector_for_source", return_value=fake_conn2):
            res2 = await q.execute_run(run2.id)
        assert res2["status"] == "error"
        assert res2["error_code"] == "network_blocked"

        async with AsyncSessionLocal() as db:
            s_after2 = await db.get(DataSource, src_id)
            assert s_after2.connection_config["sync_checkpoint"]["last_synced_at"] == "2026-12-01T00:00:00+00:00"
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(ConnectorSyncEvent).where(ConnectorSyncEvent.organization_id == org_id))
            await db.execute(delete(ConnectorSyncRun).where(ConnectorSyncRun.organization_id == org_id))
            await db.execute(delete(ConnectorAsset).where(ConnectorAsset.organization_id == org_id))
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,expected_event", [
    ("quarantine", "CONFLICT_QUARANTINED"),
    ("supersede", "CONFLICT_SUPERSESSION_REQUIRES_REVIEW"),
])
async def test_lc18_quarantine_and_supersede_never_auto_supersede_verified(mode, expected_event):
    org_id, ws_id, user_id, src_id, existing_doc_id, existing_ver_id = await _seed_sync_env()
    new_doc_id = uuid.uuid4()
    new_ver_id = uuid.uuid4()
    existing_claim_id = uuid.uuid4()
    incoming_claim_id = uuid.uuid4()
    try:
        async with AsyncSessionLocal() as db:
            src = await db.get(DataSource, src_id)
            src.scope_config = {"governance": {"conflict_handling": mode, "policy_evaluation": False}}
            db.add(Document(
                id=new_doc_id, organization_id=org_id, source_id=src_id, folder_id=ws_id,
                owner_id=user_id, title="Incoming Policy", external_id="incoming://2", status=RecordStatus.ACTIVE,
            ))
            await db.flush()
            db.add(DocumentVersion(id=new_ver_id, document_id=new_doc_id, version_number=1, content_hash="h2", is_current=True))
            await db.flush()
            db.add(Claim(
                id=existing_claim_id, organization_id=org_id, document_version_id=existing_ver_id,
                claim_text="MFA is mandatory for all admins.", status=ClaimStatus.VERIFIED,
            ))
            db.add(Claim(
                id=incoming_claim_id, organization_id=org_id, document_version_id=new_ver_id,
                claim_text="MFA is optional for admins.", status=ClaimStatus.ACTIVE,
            ))
            await db.commit()

        q = DurableConnectorJobQueue()
        async with AsyncSessionLocal() as db:
            src = await db.get(DataSource, src_id)
            run, _ = await q.enqueue_sync_run(src, trigger_type="manual", initiated_by_user_id=user_id, use_mock_llm=True)

        async def fake_extract(self, ver_id):
            c = await self.session.get(Claim, incoming_claim_id)
            return [c]

        async def fake_detect(self, ver_id):
            from decimal import Decimal
            cf = ClaimConflict(
                claim_a_id=existing_claim_id,
                claim_b_id=incoming_claim_id,
                conflict_type=ConflictType.DIRECT_CONTRADICTION.value,
                severity="high",
                confidence=Decimal("0.9500"),
                resolution_status=ConflictStatus.HUMAN_REVIEW_REQUIRED,
            )
            self.session.add(cf)
            await self.session.flush()
            return [cf]

        async def fake_sync():
            async with AsyncSessionLocal() as s:
                d = await s.get(Document, new_doc_id)
                v = await s.get(DocumentVersion, new_ver_id)
            return [(d, v, True)]

        fake_conn = SimpleNamespace(
            last_sync_meta={"inventory_complete": True, "warnings": [], "errors": [], "next_cursor": None},
            sync=fake_sync,
        )
        with (
            patch.object(SyncEngine, "get_connector_for_source", return_value=fake_conn),
            patch("app.services.claim_extraction_service.ClaimExtractionService.extract_claims_from_version", fake_extract),
            patch("app.services.conflict_service.ConflictService.run_conflict_detection_for_version", fake_detect),
        ):
            res = await q.execute_run(run.id)
        assert res["status"] == "success"

        async with AsyncSessionLocal() as db:
            existing_c = await db.get(Claim, existing_claim_id)
            incoming_c = await db.get(Claim, incoming_claim_id)
            assert existing_c.status == ClaimStatus.VERIFIED  # NEVER auto-superseded!
            assert incoming_c.status == ClaimStatus.CONFLICTED
            evt_types = set((await db.scalars(select(ConnectorSyncEvent.event_type).where(ConnectorSyncEvent.run_id == run.id))).all())
            assert expected_event in evt_types
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(ConnectorSyncEvent).where(ConnectorSyncEvent.organization_id == org_id))
            await db.execute(delete(ConnectorSyncRun).where(ConnectorSyncRun.organization_id == org_id))
            await db.execute(delete(ConnectorAsset).where(ConnectorAsset.organization_id == org_id))
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()


async def _seed_github_multibatch_env():
    await require_disposable_db()
    suffix = uuid.uuid4().hex[:8]
    org_id, ws_id, user_id, src_id, stale_doc_id, stale_ver_id = [uuid.uuid4() for _ in range(6)]
    initial_ts = "2026-12-01T00:00:00+00:00"
    async with AsyncSessionLocal() as db:
        db.add(Organization(
            id=org_id, name=f"GHMB Org {suffix}", slug=f"ghmb-{suffix}",
            status=OrganizationStatus.ACTIVE, setup_completed=True,
            governance_config={"workspaces": [{"id": str(ws_id), "name": "WS"}]},
        ))
        await db.flush()
        db.add(User(
            id=user_id, organization_id=org_id, name="Owner", email=f"ghmb-{suffix}@example.com",
            hashed_password="h", role=UserRole.ADMIN, status=RecordStatus.ACTIVE, is_verified=True,
        ))
        db.add(Folder(id=ws_id, organization_id=org_id, workspace_id=str(ws_id), name="WS", depth=0))
        await db.flush()
        db.add(DataSource(
            id=src_id, organization_id=org_id, workspace_id=str(ws_id), owner_id=user_id,
            name="GH MultiBatch", source_type="github", external_id="acme/policies",
            connection_config={
                "connection_status": "connected",
                "repository": "acme/policies",
                "branch": "main",
                "sync_checkpoint": {"last_synced_at": initial_ts},
            },
            scope_config={"governance": {"authoritative_deletion": True, "evidence_claim_extraction": False}},
            config_revision=1, status=RecordStatus.ACTIVE,
        ))
        await db.flush()
        db.add(Document(
            id=stale_doc_id, organization_id=org_id, source_id=src_id, folder_id=ws_id,
            owner_id=user_id, title="Deleted Old Policy",
            external_id="github://acme/policies/docs/deleted_old.md", status=RecordStatus.ACTIVE,
        ))
        await db.flush()
        db.add(DocumentVersion(id=stale_ver_id, document_id=stale_doc_id, version_number=1, content_hash="oldh", is_current=True))
        await db.flush()
        db.add(ConnectorAsset(
            organization_id=org_id, source_id=src_id,
            external_asset_id="github://acme/policies/docs/deleted_old.md",
            document_id=stale_doc_id, asset_type="policy", source_version="1",
            content_hash="oldh", status="active",
        ))
        await db.commit()
    return org_id, user_id, src_id, stale_doc_id, initial_ts


async def _cleanup_org(org_id: uuid.UUID):
    async with AsyncSessionLocal() as db:
        await db.execute(delete(ConnectorSyncEvent).where(ConnectorSyncEvent.organization_id == org_id))
        await db.execute(delete(ConnectorSyncRun).where(ConnectorSyncRun.organization_id == org_id))
        await db.execute(delete(ConnectorAsset).where(ConnectorAsset.organization_id == org_id))
        await db.execute(delete(Organization).where(Organization.id == org_id))
        await db.commit()


def _make_gh_handler(tree_sha: str, count: int, fetched: list[str], fail_shas: set[str] | None = None, raise_on_sha: str | None = None):
    tree_entries = [{"path": f"docs/policy_{i:03d}.md", "type": "blob", "sha": f"{tree_sha}_sha_{i:03d}"} for i in range(count)]

    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if p == "/repos/acme/policies":
            return httpx.Response(200, json={"default_branch": "main"})
        if p == "/repos/acme/policies/git/trees/main":
            return httpx.Response(200, json={"sha": tree_sha, "truncated": False, "tree": tree_entries})
        if p.startswith("/repos/acme/policies/git/blobs/"):
            sha = p.rsplit("/", 1)[-1]
            fetched.append(sha)
            if raise_on_sha and sha == raise_on_sha:
                raise httpx.ReadTimeout("simulated transient timeout")
            if fail_shas and sha in fail_shas:
                return httpx.Response(500, text="boom")
            return httpx.Response(200, text=f"# Policy {sha}\nBody for {sha}.")
        return httpx.Response(404)

    return handler


async def _run_scheduled_gh(q: DurableConnectorJobQueue, src_id: uuid.UUID, user_id: uuid.UUID, handler):
    async with AsyncSessionLocal() as db:
        src = await db.get(DataSource, src_id)
        run, created = await q.enqueue_sync_run(src, trigger_type="scheduled", initiated_by_user_id=user_id, use_mock_llm=True)
        assert created is True
    with patch("app.ingestion.connectors.github_connector.create_pinned_http_client", side_effect=lambda *a, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler))):
        return await q.execute_run(run.id)


@pytest.mark.asyncio
async def test_github_multibatch_persisted_completion_reconciliation_and_subsequent_sync():
    org_id, user_id, src_id, stale_doc_id, initial_ts = await _seed_github_multibatch_env()
    fetched: list[str] = []
    handler = _make_gh_handler("tree_v1", 65, fetched)
    q = DurableConnectorJobQueue()
    try:
        # Run 1: batch 1 (50 files), partial, stale doc NOT deleted, continuation persisted
        res1 = await _run_scheduled_gh(q, src_id, user_id, handler)
        assert res1["status"] == "partial"
        assert res1["documents_synced"] == 50
        assert res1["documents_deleted"] == 0
        run1_fetched = list(fetched)
        assert run1_fetched[0] == "tree_v1_sha_000" and run1_fetched[-1] == "tree_v1_sha_049"

        async with AsyncSessionLocal() as db:
            src1 = await db.get(DataSource, src_id)
            cp1 = src1.connection_config["sync_checkpoint"]
            assert cp1["last_synced_at"] == initial_ts
            assert cp1["continuation"]["snapshot_sha"] == "tree_v1"
            assert cp1["continuation"]["last_path"] == "docs/policy_049.md"
            assert (await db.get(Document, stale_doc_id)).status == RecordStatus.ACTIVE

        # Run 2: batch 2 (15 files), terminal success, reconciles stale doc, clears continuation
        fetched.clear()
        res2 = await _run_scheduled_gh(q, src_id, user_id, handler)
        assert res2["status"] == "success"
        assert res2["documents_synced"] == 15
        assert res2["documents_deleted"] == 1
        assert fetched[0] == "tree_v1_sha_050" and fetched[-1] == "tree_v1_sha_064"
        assert len(set(run1_fetched) | set(fetched)) == 65
        assert len(set(run1_fetched) & set(fetched)) == 0

        async with AsyncSessionLocal() as db:
            src2 = await db.get(DataSource, src_id)
            cp2 = src2.connection_config["sync_checkpoint"]
            assert "continuation" not in cp2
            assert cp2["last_synced_at"] != initial_ts
            assert cp2["documents_count"] == 65
            assert (await db.get(Document, stale_doc_id)).status == RecordStatus.INACTIVE
            stale_asset = await db.scalar(
                select(ConnectorAsset).where(
                    ConnectorAsset.source_id == src_id,
                    ConnectorAsset.external_asset_id == "github://acme/policies/docs/deleted_old.md",
                )
            )
            assert stale_asset.status == "deleted"
            active_docs = (
                await db.scalars(
                    select(Document).where(Document.source_id == src_id, Document.status == RecordStatus.ACTIVE)
                )
            ).all()
            assert len(active_docs) == 65

        # Run 3: subsequent scheduled sync starts cleanly from index 0 (NO stuck repeat of 50..64)
        fetched.clear()
        res3 = await _run_scheduled_gh(q, src_id, user_id, handler)
        assert res3["status"] == "partial"
        assert res3["documents_deleted"] == 0
        assert fetched[0] == "tree_v1_sha_000" and fetched[-1] == "tree_v1_sha_049"
    finally:
        await _cleanup_org(org_id)


@pytest.mark.asyncio
async def test_github_snapshot_change_mid_scan_restarts_safely_and_reconciles():
    org_id, user_id, src_id, stale_doc_id, initial_ts = await _seed_github_multibatch_env()
    fetched: list[str] = []
    q = DurableConnectorJobQueue()
    try:
        # Run 1: partial scan on tree_v1 (0..49)
        res1 = await _run_scheduled_gh(q, src_id, user_id, _make_gh_handler("tree_v1", 65, fetched))
        assert res1["status"] == "partial"
        assert res1["documents_deleted"] == 0

        # Snapshot changes to tree_v2 containing only 20 files (000..019); 020..049 and deleted_old.md removed
        fetched.clear()
        res2 = await _run_scheduled_gh(q, src_id, user_id, _make_gh_handler("tree_v2", 20, fetched))
        assert res2["status"] == "success"
        assert fetched[0] == "tree_v2_sha_000" and fetched[-1] == "tree_v2_sha_019"
        # 30 removed from tree_v1 (020..049) + 1 deleted_old.md = 31 deleted
        assert res2["documents_deleted"] == 31

        async with AsyncSessionLocal() as db:
            src2 = await db.get(DataSource, src_id)
            cp2 = src2.connection_config["sync_checkpoint"]
            assert "continuation" not in cp2
            assert cp2["last_synced_at"] != initial_ts
            assert (await db.get(Document, stale_doc_id)).status == RecordStatus.INACTIVE
            active_docs = (
                await db.scalars(
                    select(Document).where(Document.source_id == src_id, Document.status == RecordStatus.ACTIVE)
                )
            ).all()
            assert len(active_docs) == 20
    finally:
        await _cleanup_org(org_id)


@pytest.mark.asyncio
async def test_github_interrupted_sync_and_earlier_blob_error_recover_safely():
    org_id, user_id, src_id, stale_doc_id, initial_ts = await _seed_github_multibatch_env()
    fetched: list[str] = []
    q = DurableConnectorJobQueue()
    try:
        # Case A: Earlier batch had HTTP 500 on sha_012 -> terminal batch inherits error, clears continuation, NO delete
        res_err1 = await _run_scheduled_gh(
            q, src_id, user_id, _make_gh_handler("tree_err", 65, fetched, fail_shas={"tree_err_sha_012"})
        )
        assert res_err1["status"] == "partial"
        assert res_err1["documents_deleted"] == 0

        res_err2 = await _run_scheduled_gh(q, src_id, user_id, _make_gh_handler("tree_err", 65, fetched))
        assert res_err2["status"] == "partial"
        assert res_err2["documents_deleted"] == 0
        async with AsyncSessionLocal() as db:
            src_e = await db.get(DataSource, src_id)
            cp_e = src_e.connection_config["sync_checkpoint"]
            assert "continuation" not in cp_e  # cleared so next run retries from index 0
            assert cp_e["last_synced_at"] == initial_ts
            assert (await db.get(Document, stale_doc_id)).status == RecordStatus.ACTIVE

        # Case B: Clean batch 1 -> interrupted Run 2 (timeout) -> Run 3 recovers cleanly & reconciles
        fetched.clear()
        clean_handler = _make_gh_handler("tree_rec", 65, fetched)
        assert (await _run_scheduled_gh(q, src_id, user_id, clean_handler))["status"] == "partial"

        res_int = await _run_scheduled_gh(
            q, src_id, user_id, _make_gh_handler("tree_rec", 65, fetched, raise_on_sha="tree_rec_sha_055")
        )
        assert res_int["status"] == "error"
        async with AsyncSessionLocal() as db:
            src_i = await db.get(DataSource, src_id)
            cp_i = src_i.connection_config["sync_checkpoint"]
            assert cp_i["continuation"]["last_path"] == "docs/policy_049.md"
            assert cp_i["last_synced_at"] == initial_ts
            assert (await db.get(Document, stale_doc_id)).status == RecordStatus.ACTIVE

        fetched.clear()
        res_rec = await _run_scheduled_gh(q, src_id, user_id, clean_handler)
        assert res_rec["status"] == "success"
        assert res_rec["documents_deleted"] == 1
        assert fetched[0] == "tree_rec_sha_050" and fetched[-1] == "tree_rec_sha_064"
        async with AsyncSessionLocal() as db:
            cp_r = (await db.get(DataSource, src_id)).connection_config["sync_checkpoint"]
            assert "continuation" not in cp_r
            assert (await db.get(Document, stale_doc_id)).status == RecordStatus.INACTIVE
    finally:
        await _cleanup_org(org_id)


@pytest.mark.asyncio
async def test_github_accumulated_count_mismatch_fails_closed():
    org_id, user_id, src_id, stale_doc_id, initial_ts = await _seed_github_multibatch_env()
    fetched: list[str] = []
    handler = _make_gh_handler("tree_mis", 65, fetched)
    q = DurableConnectorJobQueue()
    try:
        assert (await _run_scheduled_gh(q, src_id, user_id, handler))["status"] == "partial"
        # Simulate missing accumulated asset row from batch 1 before terminal batch runs
        async with AsyncSessionLocal() as db:
            await db.execute(
                delete(ConnectorAsset).where(
                    ConnectorAsset.source_id == src_id,
                    ConnectorAsset.external_asset_id == "github://acme/policies/docs/policy_005.md",
                )
            )
            await db.commit()

        res2 = await _run_scheduled_gh(q, src_id, user_id, handler)
        assert res2["status"] == "partial"
        assert res2["documents_deleted"] == 0
        async with AsyncSessionLocal() as db:
            cp2 = (await db.get(DataSource, src_id)).connection_config["sync_checkpoint"]
            assert "continuation" not in cp2
            assert cp2["last_synced_at"] == initial_ts
            assert (await db.get(Document, stale_doc_id)).status == RecordStatus.ACTIVE
    finally:
        await _cleanup_org(org_id)
