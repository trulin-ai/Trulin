"""
PQ4-B Corrective Pass 1 — Integration Contract & Webhook Security Verification Suite.

Covers:
- D01 (W1-W11 + HTTP/JSON-RPC W9-A..W9-H):
  * Token creation contract (UUID + ws_<hex> slug, authz, non-root, multi-root, rootless, W8 widening).
  * Real authenticated HTTP/JSON-RPC (POST /v1/mcp and POST /v1/mcp/invoke) cross-workspace retrieval
    isolation using real API-issued tokens (NO constructed McpPrincipal).
- D02 (S1-S10):
  * Exact-byte webhook HMAC signing verified by an INDEPENDENT stdlib-only HMAC receiver
    (zero app imports) that actively rejects tampered bodies (S2) and wrong secrets (S3) with HTTP 401.
- D03 (Encryption API + migration classification unit checks):
  * MultiFernet envelope storage, API non-disclosure, masked/clear/replace/preserve, missing key 503,
    cross-tenant 404, plaintext/corrupt fail-closed delivery, and direct classification checks for
    trulin:v2:, unprefixed legacy Fernet (JSON & raw string), corrupt/wrong-key Fernet, null, plaintext.
- D08 (H1-H10 + R1-R8 diagnostic minimization):
  * Streaming byte cap, stable X-CTL-Event-ID, bounded transient retry, 4xx/redirect/oversized no-retry,
    strict metadata-only diagnostics, read-time suppression of historical unsafe rows, zero canary leakage
    across DB, API responses, return values, and Python logs.
- D06:
  * Authoritative /v1/sources/catalog containment metadata for MongoDB aliases + fail-closed runtime
    guards across test-connection, discover, stored test, sync, and queued SyncEngine execution.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import logging
import os
import threading
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from app.core.config import settings
from app.core.encryption import (
    ENVELOPE_PREFIX,
    CredentialEncryptionError,
    EncryptionService,
    _derive_legacy_fernet_key,
)
from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus, OrganizationStatus, RecordStatus, UserRole
from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.mcp import McpAgentToken
from app.db.models.organization import Organization
from app.db.models.user import User
from app.db.models.webhook import WebhookDispatchLog, WebhookSubscription
from app.ingestion.scheduler import DurableConnectorJobQueue
from app.ingestion.sync_engine import SyncEngine
from app.main import app
from app.services.webhook_service import (
    REDACTED_HISTORICAL_DIAGNOSTIC,
    build_generic_payload,
    build_pagerduty_payload,
    build_slack_payload,
    build_teams_payload,
    dispatch_single_webhook,
    sanitize_webhook_diagnostic,
)

pytestmark = pytest.mark.asyncio


def _load_m1_migration_module():
    mig_path = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "m1a2b3c4d5e6_pq4b_webhook_security.py"
    spec = importlib.util.spec_from_file_location("m1a2b3c4d5e6_pq4b_webhook_security", mig_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_auth_header(user: User) -> dict[str, str]:
    tok = create_access_token(
        subject=str(user.id),
        claims={
            "session_id": user.active_session_id,
            "role": user.role.value,
            "organization_id": str(user.organization_id),
        },
    )
    return {"Authorization": f"Bearer {tok}"}


async def _seed_org_admin_and_workspaces(label: str):
    org_id = uuid.uuid4()
    admin_id = uuid.uuid4()
    restricted_user_id = uuid.uuid4()
    ws1_slug = f"ws_{org_id.hex[:8]}a"
    ws2_slug = f"ws_{org_id.hex[:8]}b"
    ws_restricted_slug = f"ws_{org_id.hex[:8]}r"
    ws_multi_slug = f"ws_{org_id.hex[:8]}m"
    ws_noroot_slug = f"ws_{org_id.hex[:8]}n"

    gov_cfg = {
        "workspaces": [
            {"id": ws1_slug, "name": "Alpha WS"},
            {"id": ws2_slug, "name": "Beta WS"},
            {"id": ws_restricted_slug, "name": "Restricted WS", "member_ids": [str(restricted_user_id)]},
            {"id": ws_multi_slug, "name": "Multi-Root WS"},
            {"id": ws_noroot_slug, "name": "No-Root WS"},
        ]
    }
    async with AsyncSessionLocal() as db:
        org = Organization(
            id=org_id,
            name=f"PQ4B {label}",
            slug=f"pq4b-{label.lower()}-{org_id.hex[:8]}",
            status=OrganizationStatus.ACTIVE,
            governance_config=gov_cfg,
        )
        admin = User(
            id=admin_id,
            organization_id=org_id,
            email=f"admin-{org_id.hex[:8]}@example.com",
            name=f"Admin {label}",
            role=UserRole.ADMIN,
            status=RecordStatus.ACTIVE,
            is_verified=True,
            active_session_id=f"sess-a-{uuid.uuid4().hex[:10]}",
        )
        r_user = User(
            id=restricted_user_id,
            organization_id=org_id,
            email=f"rest-{org_id.hex[:8]}@example.com",
            name=f"Restricted {label}",
            role=UserRole.ADMIN,
            status=RecordStatus.ACTIVE,
            is_verified=True,
            active_session_id=f"sess-r-{uuid.uuid4().hex[:10]}",
        )
        f_ws1 = Folder(id=uuid.uuid4(), organization_id=org_id, workspace_id=ws1_slug, name=f"Root1-{org_id.hex[:6]}", depth=0)
        f_ws1_child = Folder(id=uuid.uuid4(), organization_id=org_id, workspace_id=ws1_slug, parent_id=f_ws1.id, name="Child", depth=1)
        f_ws2 = Folder(id=uuid.uuid4(), organization_id=org_id, workspace_id=ws2_slug, name=f"Root2-{org_id.hex[:6]}", depth=0)
        f_rest = Folder(id=uuid.uuid4(), organization_id=org_id, workspace_id=ws_restricted_slug, name=f"RootR-{org_id.hex[:6]}", depth=0)
        f_m1 = Folder(id=uuid.uuid4(), organization_id=org_id, workspace_id=ws_multi_slug, name=f"RootM1-{org_id.hex[:6]}", depth=0)
        f_m2 = Folder(id=uuid.uuid4(), organization_id=org_id, workspace_id=ws_multi_slug, name=f"RootM2-{org_id.hex[:6]}", depth=0)

        db.add(org)
        await db.flush()
        db.add_all([admin, r_user, f_ws1, f_ws2, f_rest, f_m1, f_m2])
        await db.flush()
        db.add(f_ws1_child)
        await db.commit()
        return {
            "org_id": org_id,
            "admin": admin,
            "r_user": r_user,
            "ws1_slug": ws1_slug,
            "ws2_slug": ws2_slug,
            "ws_restricted_slug": ws_restricted_slug,
            "ws_multi_slug": ws_multi_slug,
            "ws_noroot_slug": ws_noroot_slug,
            "f_ws1": f_ws1.id,
            "f_ws1_child": f_ws1_child.id,
            "f_ws2": f_ws2.id,
            "f_rest": f_rest.id,
        }


async def _seed_workspace_claim(
    org_id: uuid.UUID,
    owner_id: uuid.UUID,
    folder_id: uuid.UUID,
    workspace_slug: str,
    title: str,
    claim_text: str,
) -> tuple[uuid.UUID, uuid.UUID]:
    src_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    claim_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        src = DataSource(
            id=src_id,
            organization_id=org_id,
            workspace_id=workspace_slug,
            owner_id=owner_id,
            name=f"Seed {title}",
            source_type="github",
            status=RecordStatus.ACTIVE,
            connection_config={},
        )
        doc = Document(
            id=doc_id,
            organization_id=org_id,
            source_id=src_id,
            folder_id=folder_id,
            owner_id=owner_id,
            title=title,
            document_type="policy",
            status=RecordStatus.ACTIVE,
        )
        ver = DocumentVersion(
            id=uuid.uuid4(),
            document_id=doc_id,
            version_number=1,
            content_hash=hashlib.sha256(claim_text.encode("utf-8")).hexdigest(),
            is_current=True,
        )
        claim = Claim(
            id=claim_id,
            organization_id=org_id,
            document_version_id=ver.id,
            claim_text=claim_text,
            subject=title,
            predicate="states",
            object=claim_text,
            status=ClaimStatus.VERIFIED,
        )
        ev = ClaimEvidence(
            id=uuid.uuid4(),
            claim_id=claim_id,
            document_id=doc_id,
            evidence_type="direct_quote",
            page_number=1,
            section="Section 1",
            text_span=claim_text,
        )
        db.add(src)
        await db.flush()
        db.add(doc)
        await db.flush()
        db.add(ver)
        await db.flush()
        db.add(claim)
        await db.flush()
        db.add(ev)
        await db.commit()
    return doc_id, claim_id


async def _cleanup_orgs(org_ids: list[uuid.UUID]) -> None:
    async with AsyncSessionLocal() as db:
        for oid in org_ids:
            await db.execute(text("DELETE FROM mcp_agent_tokens WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM webhook_dispatch_logs WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM webhook_subscriptions WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM connector_sync_events WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM connector_sync_runs WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM claim_evidence WHERE claim_id IN (SELECT id FROM claims WHERE organization_id = :o)"), {"o": oid})
            await db.execute(text("DELETE FROM claims WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM document_versions WHERE document_id IN (SELECT id FROM documents WHERE organization_id = :o)"), {"o": oid})
            await db.execute(text("DELETE FROM documents WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM data_sources WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM folders WHERE organization_id = :o AND parent_id IS NOT NULL"), {"o": oid})
            await db.execute(text("DELETE FROM folders WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM user_activity_logs WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM users WHERE organization_id = :o"), {"o": oid})
            await db.execute(text("DELETE FROM organizations WHERE id = :o"), {"o": oid})
        await db.commit()


# ---------------------------------------------------------------------------
# D01 — MCP workspace-token contract (W1–W11 + HTTP/JSON-RPC W9-A..W9-H)
# ---------------------------------------------------------------------------

async def test_d01_mcp_workspace_token_contract_w1_to_w11_and_http_w9():
    org_a = await _seed_org_admin_and_workspaces("D01A")
    org_b = await _seed_org_admin_and_workspaces("D01B")
    sentinel_ws1 = f"ALPHA_WS1_SENTINEL_{uuid.uuid4().hex[:8]}"
    sentinel_ws2 = f"BETA_WS2_SENTINEL_{uuid.uuid4().hex[:8]}"
    sentinel_rest = f"RESTRICTED_WS_SENTINEL_{uuid.uuid4().hex[:8]}"
    sentinel_orgb = f"ORGB_SENTINEL_{uuid.uuid4().hex[:8]}"
    try:
        # Seed isolated workspace claims & evidence for HTTP/JSON-RPC retrieval proof
        await _seed_workspace_claim(
            org_a["org_id"], org_a["admin"].id, org_a["f_ws1"], org_a["ws1_slug"], "Alpha Policy",
            f"Shared retrieval marker {sentinel_ws1} refund rule applies.",
        )
        await _seed_workspace_claim(
            org_a["org_id"], org_a["admin"].id, org_a["f_ws2"], org_a["ws2_slug"], "Beta Policy",
            f"Shared retrieval marker {sentinel_ws2} refund rule applies.",
        )
        await _seed_workspace_claim(
            org_a["org_id"], org_a["r_user"].id, org_a["f_rest"], org_a["ws_restricted_slug"], "Restricted Policy",
            f"Shared retrieval marker {sentinel_rest} refund rule applies.",
        )
        await _seed_workspace_claim(
            org_b["org_id"], org_b["admin"].id, org_b["f_ws1"], org_b["ws1_slug"], "OrgB Policy",
            f"Shared retrieval marker {sentinel_orgb} refund rule applies.",
        )

        headers_a = _make_auth_header(org_a["admin"])
        headers_a["X-Workspace-Id"] = org_a["ws1_slug"]
        headers_b = _make_auth_header(org_b["admin"])
        headers_b["X-Workspace-Id"] = org_b["ws1_slug"]
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # W1: Authorized organization-wide token
            r_w1 = await client.post("/v1/mcp/tokens", headers=headers_a, json={
                "name": "Org Wide", "agent_id": "agent-w1", "role": "developer",
                "allowed_tools": ["context_trust_search_claims"], "scopes": ["mcp:tools"],
                "workspace_id": None,
            })
            assert r_w1.status_code == 200, r_w1.text
            w1_tok = r_w1.json()
            assert w1_tok["workspace_id"] is None

            # W2 & W11: Authorized workspace-scoped token via root-folder UUID
            r_w2 = await client.post("/v1/mcp/tokens", headers=headers_a, json={
                "name": "WS1 UUID", "agent_id": "agent-w2", "role": "developer",
                "allowed_tools": ["context_trust_search_claims"], "scopes": ["mcp:tools"],
                "workspace_id": str(org_a["f_ws1"]),
            })
            assert r_w2.status_code == 200, r_w2.text
            w2_tok = r_w2.json()
            assert w2_tok["workspace_id"] == str(org_a["f_ws1"])
            assert w2_tok["workspace_slug"] == org_a["ws1_slug"]
            assert w2_tok["workspace_name"] == "Alpha WS"

            # W3: Frontend ws_<hex> governance slug resolves to root-folder UUID cleanly
            r_w3 = await client.post("/v1/mcp/tokens", headers=headers_a, json={
                "name": "WS2 Slug", "agent_id": "agent-w3", "role": "developer",
                "allowed_tools": ["context_trust_search_claims"], "scopes": ["mcp:tools"],
                "workspace_id": org_a["ws2_slug"],
            })
            assert r_w3.status_code == 200, r_w3.text
            w3_tok = r_w3.json()
            assert w3_tok["workspace_id"] == str(org_a["f_ws2"])
            assert w3_tok["workspace_slug"] == org_a["ws2_slug"]
            assert w3_tok["workspace_name"] == "Beta WS"

            # Token listing exposes resolved scope metadata
            r_list = await client.get("/v1/mcp/tokens", headers=headers_a)
            assert r_list.status_code == 200
            listed_w3 = next(t for t in r_list.json()["tokens"] if t["id"] == w3_tok["id"])
            assert listed_w3["workspace_slug"] == org_a["ws2_slug"]
            assert listed_w3["workspace_name"] == "Beta WS"

            # W4: Invalid workspace identifiers fail closed (400)
            for bad_ws in ("ws_nonexistent", "all", "global", "", "   ", "ws/../evil"):
                r_bad = await client.post("/v1/mcp/tokens", headers=headers_a, json={
                    "name": "Bad WS", "agent_id": "agent-bad", "role": "developer",
                    "allowed_tools": ["context_trust_search_claims"], "scopes": ["mcp:tools"],
                    "workspace_id": bad_ws,
                })
                assert r_bad.status_code == 400, f"bad_ws={bad_ws!r} -> {r_bad.status_code}: {r_bad.text}"

            # Multi-root workspace fails closed (409); rootless workspace fails closed (400)
            r_multi = await client.post("/v1/mcp/tokens", headers=headers_a, json={
                "name": "Multi Root", "agent_id": "agent-m", "role": "developer",
                "allowed_tools": ["context_trust_search_claims"], "scopes": ["mcp:tools"],
                "workspace_id": org_a["ws_multi_slug"],
            })
            assert r_multi.status_code == 409, r_multi.text

            r_noroot = await client.post("/v1/mcp/tokens", headers=headers_a, json={
                "name": "No Root", "agent_id": "agent-n", "role": "developer",
                "allowed_tools": ["context_trust_search_claims"], "scopes": ["mcp:tools"],
                "workspace_id": org_a["ws_noroot_slug"],
            })
            assert r_noroot.status_code == 400, r_noroot.text

            # W5: Cross-organization root-folder UUID rejected (403)
            r_w5 = await client.post("/v1/mcp/tokens", headers=headers_a, json={
                "name": "Cross Org", "agent_id": "agent-x", "role": "developer",
                "allowed_tools": ["context_trust_search_claims"], "scopes": ["mcp:tools"],
                "workspace_id": str(org_b["f_ws1"]),
            })
            assert r_w5.status_code == 403, r_w5.text

            # W6: Unauthorized same-org restricted workspace rejected (slug & UUID -> 403)
            r_w6_slug = await client.post("/v1/mcp/tokens", headers=headers_a, json={
                "name": "Rest Slug", "agent_id": "agent-r1", "role": "developer",
                "allowed_tools": ["context_trust_search_claims"], "scopes": ["mcp:tools"],
                "workspace_id": org_a["ws_restricted_slug"],
            })
            assert r_w6_slug.status_code == 403, r_w6_slug.text
            r_w6_uuid = await client.post("/v1/mcp/tokens", headers=headers_a, json={
                "name": "Rest UUID", "agent_id": "agent-r2", "role": "developer",
                "allowed_tools": ["context_trust_search_claims"], "scopes": ["mcp:tools"],
                "workspace_id": str(org_a["f_rest"]),
            })
            assert r_w6_uuid.status_code == 403, r_w6_uuid.text

            # W7: Non-root child folder rejected (400)
            r_w7 = await client.post("/v1/mcp/tokens", headers=headers_a, json={
                "name": "Child Folder", "agent_id": "agent-c", "role": "developer",
                "allowed_tools": ["context_trust_search_claims"], "scopes": ["mcp:tools"],
                "workspace_id": str(org_a["f_ws1_child"]),
            })
            assert r_w7.status_code == 400, r_w7.text

            # W8: Workspace-scoped parent token cannot widen to org-wide or switch workspace (403)
            async with AsyncSessionLocal() as db:
                raw_parent = f"trulin_mcp_parent_{uuid.uuid4().hex}"
                parent_row = McpAgentToken(
                    id=uuid.uuid4(), name="WS1 Parent",
                    token_hash=hashlib.sha256(raw_parent.encode()).hexdigest(),
                    token_prefix=raw_parent[:18] + "...",
                    agent_id="parent-ws1", role="admin", is_platform_operator=False,
                    allowed_tools=["*"], scopes=["mcp:tools", "tokens:manage"],
                    organization_id=org_a["org_id"], workspace_id=org_a["f_ws1"], status="active",
                )
                db.add(parent_row)
                await db.commit()
            parent_hdr = {"Authorization": f"Bearer {raw_parent}"}
            r_w8_org = await client.post("/v1/mcp/tokens", headers=parent_hdr, json={
                "name": "Widen Org", "agent_id": "child-1", "role": "developer",
                "allowed_tools": ["context_trust_search_claims"], "scopes": ["mcp:tools"],
                "workspace_id": None,
            })
            assert r_w8_org.status_code == 403, r_w8_org.text
            r_w8_ws2 = await client.post("/v1/mcp/tokens", headers=parent_hdr, json={
                "name": "Switch WS2", "agent_id": "child-2", "role": "developer",
                "allowed_tools": ["context_trust_search_claims"], "scopes": ["mcp:tools"],
                "workspace_id": str(org_a["f_ws2"]),
            })
            assert r_w8_ws2.status_code == 403, r_w8_ws2.text

            # ---- W9-A..W9-H: REAL AUTHENTICATED HTTP / JSON-RPC BOUNDARY ----
            w1_hdr = {"Authorization": f"Bearer {w1_tok['token']}"}
            w2_hdr = {"Authorization": f"Bearer {w2_tok['token']}"}
            w3_hdr = {"Authorization": f"Bearer {w3_tok['token']}"}

            # W9-A: WS1 token + ambient X-Workspace-Id: WS2 + omitted arguments.workspace_id
            #       Must remain bound to WS1 and NEVER return WS2/Restricted/OrgB sentinels.
            r_w9a = await client.post(
                "/v1/mcp",
                headers={**w2_hdr, "X-Workspace-Id": org_a["ws2_slug"]},
                json={
                    "jsonrpc": "2.0", "id": "w9a", "method": "tools/call",
                    "params": {
                        "name": "context_trust_search_claims",
                        "arguments": {"search_text": "Shared retrieval marker", "status": "all", "limit": 20},
                    },
                },
            )
            assert r_w9a.status_code == 200, r_w9a.text
            body_w9a = r_w9a.json()
            assert body_w9a["result"]["isError"] is False, body_w9a
            text_w9a = body_w9a["result"]["content"][0]["text"]
            assert sentinel_ws1 in text_w9a
            assert sentinel_ws2 not in text_w9a
            assert sentinel_rest not in text_w9a
            assert sentinel_orgb not in text_w9a

            # W9-B: WS1 token + conflicting arguments.workspace_id (both UUID & slug) -> isError=True, zero leak
            for bad_target in (str(org_a["f_ws2"]), org_a["ws2_slug"], str(org_a["f_rest"]), org_a["ws_restricted_slug"]):
                r_w9b = await client.post(
                    "/v1/mcp",
                    headers={**w2_hdr, "X-Workspace-Id": org_a["ws2_slug"]},
                    json={
                        "jsonrpc": "2.0", "id": "w9b", "method": "tools/call",
                        "params": {
                            "name": "context_trust_search_claims",
                            "arguments": {"search_text": "Shared retrieval marker", "status": "all", "workspace_id": bad_target},
                        },
                    },
                )
                assert r_w9b.status_code == 200, r_w9b.text
                body_w9b = r_w9b.json()
                assert body_w9b.get("error") or body_w9b["result"]["isError"] is True, body_w9b
                raw_w9b = json.dumps(body_w9b)
                assert sentinel_ws2 not in raw_w9b
                assert sentinel_rest not in raw_w9b
                assert sentinel_orgb not in raw_w9b

            # W9-C: Positive same-workspace control via POST /v1/mcp
            r_w9c = await client.post(
                "/v1/mcp",
                headers=w2_hdr,
                json={
                    "jsonrpc": "2.0", "id": "w9c", "method": "tools/call",
                    "params": {
                        "name": "context_trust_search_claims",
                        "arguments": {"search_text": sentinel_ws1, "status": "all", "workspace_id": str(org_a["f_ws1"])},
                    },
                },
            )
            assert r_w9c.status_code == 200
            body_w9c = r_w9c.json()
            assert body_w9c["result"]["isError"] is False, body_w9c
            text_w9c = body_w9c["result"]["content"][0]["text"]
            assert sentinel_ws1 in text_w9c
            assert sentinel_ws2 not in text_w9c

            # W9-D: WS1 token + forged X-Organization-Id / arguments.organization_id pointing to Org B
            r_w9d = await client.post(
                "/v1/mcp",
                headers={**w2_hdr, "X-Organization-Id": str(org_b["org_id"])},
                json={
                    "jsonrpc": "2.0", "id": "w9d", "method": "tools/call",
                    "params": {
                        "name": "context_trust_search_claims",
                        "arguments": {"search_text": sentinel_orgb, "status": "all", "organization_id": str(org_b["org_id"])},
                    },
                },
            )
            assert r_w9d.status_code == 200
            body_w9d = r_w9d.json()
            assert body_w9d["result"]["isError"] is False
            parsed_w9d = json.loads(body_w9d["result"]["content"][0]["text"])
            assert parsed_w9d["count"] == 0 and parsed_w9d["claims"] == []
            assert sentinel_orgb not in json.dumps(parsed_w9d["claims"])
            assert sentinel_ws2 not in json.dumps(parsed_w9d["claims"])

            # W9-E: POST /v1/mcp/invoke rejects conflicting workspace_id with HTTP 403
            r_w9e = await client.post(
                "/v1/mcp/invoke",
                headers={**w2_hdr, "X-Workspace-Id": org_a["ws2_slug"]},
                json={
                    "tool": "context_trust_search_claims",
                    "arguments": {"search_text": sentinel_ws2, "status": "all", "workspace_id": str(org_a["f_ws2"])},
                },
            )
            assert r_w9e.status_code == 403, r_w9e.text
            assert sentinel_ws2 not in r_w9e.text

            # W9-F / W10: Revoke WS2 token -> POST /v1/mcp returns -32001 AND /v1/mcp/invoke returns 401
            r_rev = await client.delete(f"/v1/mcp/tokens/{w3_tok['id']}", headers=headers_a)
            assert r_rev.status_code == 200
            r_rpc_rev = await client.post(
                "/v1/mcp",
                headers=w3_hdr,
                json={
                    "jsonrpc": "2.0", "id": "w9f", "method": "tools/call",
                    "params": {"name": "context_trust_search_claims", "arguments": {"search_text": sentinel_ws2}},
                },
            )
            assert r_rpc_rev.status_code == 200
            assert r_rpc_rev.json().get("error", {}).get("code") == -32001
            assert sentinel_ws2 not in r_rpc_rev.text

            r_inv_rev = await client.post("/v1/mcp/invoke", headers=w3_hdr, json={
                "tool": "context_trust_search_claims", "arguments": {"search_text": sentinel_ws2},
            })
            assert r_inv_rev.status_code == 401, r_inv_rev.text

            # W9-G: Org-wide token calling workspace-bound search tool without workspace fails closed
            r_w9g = await client.post(
                "/v1/mcp",
                headers=w1_hdr,
                json={
                    "jsonrpc": "2.0", "id": "w9g", "method": "tools/call",
                    "params": {"name": "context_trust_search_claims", "arguments": {"search_text": "Shared retrieval marker"}},
                },
            )
            assert r_w9g.status_code == 200
            body_w9g = r_w9g.json()
            assert body_w9g["result"]["isError"] is True
            assert sentinel_ws1 not in json.dumps(body_w9g)
            assert sentinel_ws2 not in json.dumps(body_w9g)

            # W9-H: Restricted human UI JWT with ambient X-Workspace-Id pointing to unauthorized workspace -> 403/404 (fail-closed, non-enumerating)
            r_w9h = await client.post(
                "/v1/mcp/invoke",
                headers={**_make_auth_header(org_a["admin"]), "X-Workspace-Id": org_a["ws_restricted_slug"]},
                json={
                    "tool": "context_trust_search_claims",
                    "arguments": {"search_text": sentinel_rest, "status": "all", "workspace_id": org_a["ws_restricted_slug"]},
                },
            )
            assert r_w9h.status_code in (403, 404), r_w9h.text
            assert sentinel_rest not in r_w9h.text

            # Org B cannot list Org A's tokens
            r_b_list = await client.get("/v1/mcp/tokens", headers=headers_b)
            assert r_b_list.status_code == 200
            assert not any(t["id"] == w3_tok["id"] for t in r_b_list.json()["tokens"])
    finally:
        await _cleanup_orgs([org_a["org_id"], org_b["org_id"]])


# ---------------------------------------------------------------------------
# Independent stdlib-only HMAC verifying loopback receiver (NO app imports!)
# ---------------------------------------------------------------------------

class _IndependentHmacReceiver:
    """
    Thread-backed local HTTP server verifying X-CTL-Signature purely with Python
    stdlib hmac/hashlib over exact raw HTTP wire bytes. Returns 401 on invalid/missing
    signatures so S2 (tampered body) and S3 (wrong secret) fail at the HTTP receiver.
    """

    def __init__(self, expected_secret: str | None = None, custom_responder=None):
        self.expected_secret = expected_secret
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or "0")
                raw_body = self.rfile.read(length)
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                sig_valid = True
                if outer.expected_secret is not None:
                    received_sig = hdrs.get("x-ctl-signature", "")
                    computed_sig = "sha256=" + hmac.new(
                        outer.expected_secret.encode("utf-8"),
                        raw_body,
                        hashlib.sha256,
                    ).hexdigest()
                    sig_valid = hmac.compare_digest(received_sig, computed_sig)
                if not sig_valid:
                    status_code, resp_headers, resp_body = 401, {"Content-Type": "application/json"}, b'{"error":"invalid_signature"}'
                elif custom_responder is not None:
                    status_code, resp_headers, resp_body = custom_responder(len(outer.requests), raw_body, hdrs)
                else:
                    status_code, resp_headers, resp_body = 200, {"Content-Type": "application/json"}, b'{"ok":true}'
                outer.requests.append({
                    "raw_body": raw_body,
                    "headers": hdrs,
                    "status": status_code,
                    "sig_valid": sig_valid,
                })
                self.send_response(status_code)
                for hk, hv in (resp_headers or {}).items():
                    self.send_header(hk, hv)
                if "content-length" not in {k.lower() for k in (resp_headers or {})}:
                    self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                self.wfile.write(resp_body)

            def log_message(self, format, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/hook"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def _raw_post_to_loopback(url: str, body: bytes, headers: dict[str, str]) -> int:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status
    except urllib.error.HTTPError as err:
        return err.code


async def test_d02_d03_d08_webhook_hmac_encryption_and_diagnostic_minimization(monkeypatch, caplog):
    org_a = await _seed_org_admin_and_workspaces("WHA")
    org_b = await _seed_org_admin_and_workspaces("WHB")
    secret = "whsec_synth_pq4bc1_secret_canary_88421"
    wrong_secret = "whsec_synth_wrong_secret_99999"
    sensitive_event_canary = "SSN_CANARY_999-00-1111"
    json_error_canary = "SENSITIVE_JSON_ERROR_CANARY_7731"
    retry_canary = "RETRY_503_SENSITIVE_CANARY_6612"
    query_canary = "QUERY_TOKEN_CANARY_5504"
    legacy_canary = "LEGACY_ECHOED_DIAG_CANARY_4403"

    # Allow loopback strictly inside this test via mocked resolver (production SSRF code untouched)
    monkeypatch.setattr(
        "app.services.webhook_service.resolve_and_pin_outbound_url",
        lambda url, resolve_dns=True: (url, "127.0.0.1", "127.0.0.1", int(url.split(":")[2].split("/")[0])),
    )

    # Capture all application logs at DEBUG (excluding httpcore wire-trace DEBUG output)
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.DEBUG, logger="app")
    try:
        headers_a = _make_auth_header(org_a["admin"])
        headers_a["X-Workspace-Id"] = org_a["ws1_slug"]
        headers_b = _make_auth_header(org_b["admin"])
        headers_b["X-Workspace-Id"] = org_b["ws1_slug"]
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # D03: Reject masked placeholder
            r_masked = await client.post("/v1/webhooks", headers=headers_a, json={
                "organization_id": str(org_a["org_id"]), "name": "Masked",
                "url": "https://example.invalid/hook", "channel_type": "generic", "secret_token": "••••••••",
            })
            assert r_masked.status_code == 422

            # D03: Encryption failure returns 503
            with patch("app.api.v1.webhooks.EncryptionService.encrypt_payload", side_effect=CredentialEncryptionError("no key")):
                r_503 = await client.post("/v1/webhooks", headers=headers_a, json={
                    "organization_id": str(org_a["org_id"]), "name": "NoKey",
                    "url": "https://example.invalid/hook", "channel_type": "generic", "secret_token": secret,
                })
                assert r_503.status_code == 503

            # D03: Create encrypted generic subscription
            r_create = await client.post("/v1/webhooks", headers=headers_a, json={
                "organization_id": str(org_a["org_id"]), "name": "Generic Loopback",
                "url": "https://example.invalid/hook", "channel_type": "generic", "secret_token": secret,
            })
            assert r_create.status_code == 201, r_create.text
            wh_json = r_create.json()
            wh_id = uuid.UUID(wh_json["id"])
            assert "secret_token" not in wh_json
            assert secret not in json.dumps(wh_json)
            assert wh_json["has_secret"] is True

            # Cross-tenant access denied (404)
            r_cross = await client.patch(f"/v1/webhooks/{wh_id}", headers=headers_b, json={"secret_action": "clear"})
            assert r_cross.status_code == 404

            # Verify raw DB stores trulin:v2: envelope
            async with AsyncSessionLocal() as db:
                raw_stored = await db.scalar(
                    text("SELECT secret_token FROM webhook_subscriptions WHERE id = :id"), {"id": wh_id}
                )
                assert raw_stored and raw_stored.startswith(ENVELOPE_PREFIX)
                assert secret not in raw_stored

            # ---- D02 S1–S7: Independent HMAC verifier accepts valid exact bytes & rejects S2/S3 ----
            with _IndependentHmacReceiver(expected_secret=secret) as rx:
                async with AsyncSessionLocal() as db:
                    wh = await db.get(WebhookSubscription, wh_id)
                    wh.url = rx.url
                    await db.commit()
                    event = {
                        "event_id": "evt_pq4bc1_unicode_001",
                        "event": "agent.decision.intercepted",
                        "verdict": "BLOCK",
                        "liability_prevented_usd": 12500.5,
                        "actor_id": "agent-u",
                        "nested": {"currency": "INR ₹2,500", "note": "café naïve — ok", "empty": None, "opt": []},
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                    ok, code, diag = await dispatch_single_webhook(wh, event, db)
                    assert ok is True and code == 200
                    assert diag.startswith("delivered (status=200, bytes=")
                rec = rx.requests[0]
                assert rec["sig_valid"] is True
                assert rec["headers"]["x-ctl-event-id"] == "evt_pq4bc1_unicode_001"

                # S2: Tampered body (single trailing byte modified) MUST be rejected by receiver with HTTP 401
                tampered_status = _raw_post_to_loopback(
                    rx.url,
                    rec["raw_body"] + b" ",
                    {
                        "Content-Type": "application/json",
                        "X-CTL-Signature": rec["headers"]["x-ctl-signature"],
                        "X-CTL-Event-ID": rec["headers"]["x-ctl-event-id"],
                    },
                )
                assert tampered_status == 401
                assert rx.requests[-1]["sig_valid"] is False

                # S3: Wrong secret MUST be rejected by receiver with HTTP 401 (both raw & real dispatch)
                wrong_sig = "sha256=" + hmac.new(wrong_secret.encode("utf-8"), rec["raw_body"], hashlib.sha256).hexdigest()
                wrong_status = _raw_post_to_loopback(
                    rx.url,
                    rec["raw_body"],
                    {
                        "Content-Type": "application/json",
                        "X-CTL-Signature": wrong_sig,
                        "X-CTL-Event-ID": "evt_wrong_raw",
                    },
                )
                assert wrong_status == 401
                assert rx.requests[-1]["sig_valid"] is False

                # End-to-end dispatch with rotated wrong secret -> receiver returns 401, no retry
                async with AsyncSessionLocal() as db:
                    wh = await db.get(WebhookSubscription, wh_id)
                    wh.secret_token = EncryptionService.encrypt_payload({"secret_token": wrong_secret})
                    await db.commit()
                    before_count = len(rx.requests)
                    ok_w, code_w, diag_w = await dispatch_single_webhook(
                        wh, {"event_id": "evt_wrong_dispatch", "verdict": "BLOCK", "liability_prevented_usd": 10.0}, db
                    )
                    assert ok_w is False and code_w == 401
                    assert diag_w.startswith("http_error (status=401, bytes=")
                    assert len(rx.requests) == before_count + 1
                    wh.secret_token = EncryptionService.encrypt_payload({"secret_token": secret})
                    await db.commit()

            # S8: Provider-specific payload variants remain intact
            assert "blocks" in build_slack_payload({"verdict": "BLOCK", "liability_prevented_usd": 100.0})
            assert build_pagerduty_payload({"verdict": "BLOCK", "audit_id": "a1"}, routing_key="rk")["routing_key"] == "rk"
            assert build_teams_payload({"verdict": "BLOCK", "liability_prevented_usd": 100.0})["@type"] == "MessageCard"
            _, g_hdrs = build_generic_payload({"a": 1}, secret_token="s", event_id="evt_g")
            assert g_hdrs["X-CTL-Event-ID"] == "evt_g" and g_hdrs["X-CTL-Signature"].startswith("sha256=")

            # ---- D08 R1–R4: Echoed secret / auth / sensitive event / JSON error suppressed everywhere ----
            def echo_handler(idx, raw_body, hdrs):
                echoed = json.dumps({
                    "echo_secret": secret,
                    "echo_sig": hdrs.get("x-ctl-signature", ""),
                    "echo_event": sensitive_event_canary,
                    "error": json_error_canary,
                }).encode("utf-8")
                return (200 if idx == 0 else 422), {"Content-Type": "application/json"}, echoed

            with _IndependentHmacReceiver(custom_responder=echo_handler) as rx_echo:
                async with AsyncSessionLocal() as db:
                    wh = await db.get(WebhookSubscription, wh_id)
                    wh.url = rx_echo.url
                    await db.commit()
                    # R1/R2/R3 on 200
                    ok_e1, code_e1, diag_e1 = await dispatch_single_webhook(
                        wh, {"event_id": "evt_r1_200", "verdict": "BLOCK", "decision_prompt": sensitive_event_canary, "liability_prevented_usd": 10.0}, db
                    )
                    assert ok_e1 is True and code_e1 == 200 and diag_e1.startswith("delivered (status=200, bytes=")
                    # R4 on 422 (no retry)
                    ok_e2, code_e2, diag_e2 = await dispatch_single_webhook(
                        wh, {"event_id": "evt_r4_422", "verdict": "BLOCK", "decision_prompt": sensitive_event_canary, "liability_prevented_usd": 10.0}, db
                    )
                    assert ok_e2 is False and code_e2 == 422 and diag_e2.startswith("http_error (status=422, bytes=")
                assert len(rx_echo.requests) == 2

            # ---- D08 H3/R6: 503 retries 3 times with identical X-CTL-Event-ID & suppressed body ----
            with _IndependentHmacReceiver(custom_responder=lambda i, b, h: (503, {}, f"{retry_canary}:{secret}".encode("utf-8"))) as rx5:
                async with AsyncSessionLocal() as db:
                    wh = await db.get(WebhookSubscription, wh_id)
                    wh.url = rx5.url
                    await db.commit()
                    ok_5, code_5, diag_5 = await dispatch_single_webhook(
                        wh, {"event_id": "evt_503_retry", "verdict": "BLOCK", "liability_prevented_usd": 10.0}, db,
                        retry_backoff=(0.0, 0.0),
                    )
                    assert ok_5 is False and code_5 == 503 and diag_5.startswith("http_error (status=503, bytes=")
                    logs = (await db.scalars(
                        select(WebhookDispatchLog).where(WebhookDispatchLog.event_id == "evt_503_retry")
                        .order_by(WebhookDispatchLog.attempt_number.asc())
                    )).all()
                    assert [(l.attempt_number, l.delivery_status) for l in logs] == [
                        (1, "retrying"), (2, "retrying"), (3, "failed")
                    ]
                assert len(rx5.requests) == 3
                assert {r["headers"]["x-ctl-event-id"] for r in rx5.requests} == {"evt_503_retry"}

            # ---- D08 H5/R5: Oversized streaming response containing secret aborted immediately ----
            big_payload = (secret + "X" * 2048).encode("utf-8")
            with _IndependentHmacReceiver(custom_responder=lambda i, b, h: (200, {}, big_payload)) as rx_big:
                async with AsyncSessionLocal() as db:
                    wh = await db.get(WebhookSubscription, wh_id)
                    wh.url = rx_big.url
                    await db.commit()
                    ok_big, code_big, diag_big = await dispatch_single_webhook(
                        wh, {"event_id": "evt_big", "verdict": "BLOCK", "liability_prevented_usd": 10.0}, db,
                        max_response_bytes=1024,
                    )
                    assert ok_big is False and code_big == 0 and diag_big == "response_size_exceeded (limit_bytes=1024)"
                assert len(rx_big.requests) == 1

            # ---- D08 H6: Redirect rejected without following ----
            with _IndependentHmacReceiver(custom_responder=lambda i, b, h: (302, {"Location": f"http://127.0.0.1:9/?token={query_canary}"}, b"")) as rx_redir:
                async with AsyncSessionLocal() as db:
                    wh = await db.get(WebhookSubscription, wh_id)
                    wh.url = rx_redir.url
                    await db.commit()
                    ok_r, code_r, diag_r = await dispatch_single_webhook(
                        wh, {"event_id": "evt_redir", "verdict": "BLOCK", "liability_prevented_usd": 10.0}, db
                    )
                    assert ok_r is False and code_r == 302 and diag_r == "redirect_blocked (status=302)"
                assert len(rx_redir.requests) == 1

            # ---- D08 R7: Transport exception containing sensitive URL/query never leaks ----
            with patch(
                "app.services.webhook_service.httpx.AsyncClient.stream",
                side_effect=httpx.ConnectError(f"boom https://hook.example/path?token={query_canary}"),
            ):
                async with AsyncSessionLocal() as db:
                    wh = await db.get(WebhookSubscription, wh_id)
                    ok_t, code_t, diag_t = await dispatch_single_webhook(
                        wh, {"event_id": "evt_transport_exc", "verdict": "BLOCK", "liability_prevented_usd": 10.0}, db,
                        retry_backoff=(0.0, 0.0),
                    )
                    assert ok_t is False and code_t == 0 and diag_t == "transport_error (ConnectError)"

            # ---- D08 R8: Historical unsafe DB rows suppressed at API read time ----
            async with AsyncSessionLocal() as db:
                await db.execute(
                    text("UPDATE webhook_subscriptions SET last_error = :le WHERE id = :id"),
                    {"le": f"old raw body with {legacy_canary}", "id": wh_id},
                )
                db.add(WebhookDispatchLog(
                    webhook_id=wh_id, organization_id=org_a["org_id"], event_id="evt_legacy_unsafe",
                    attempt_number=1, delivery_status="failed", event_type="incident.block",
                    liability_prevented_usd=50.0, actor_id="legacy", verdict="BLOCK",
                    response_status=500, response_body=f"legacy raw error {legacy_canary}",
                ))
                await db.commit()

            assert sanitize_webhook_diagnostic("delivered (status=200, bytes=12)") == "delivered (status=200, bytes=12)"
            assert sanitize_webhook_diagnostic(f"freeform {legacy_canary}") == REDACTED_HISTORICAL_DIAGNOSTIC

            r_whs = await client.get("/v1/webhooks", headers=headers_a)
            assert r_whs.status_code == 200
            r_logs = await client.get("/v1/webhooks/logs?limit=50", headers=headers_a)
            assert r_logs.status_code == 200
            assert REDACTED_HISTORICAL_DIAGNOSTIC in r_whs.text
            assert REDACTED_HISTORICAL_DIAGNOSTIC in r_logs.text

            # Verify ZERO canary leakage in DB (for new rows), API responses, and Python logs
            async with AsyncSessionLocal() as db:
                new_rows = (await db.scalars(
                    select(WebhookDispatchLog).where(
                        WebhookDispatchLog.organization_id == org_a["org_id"],
                        WebhookDispatchLog.event_id != "evt_legacy_unsafe",
                    )
                )).all()
                db_blob = " | ".join(r.response_body or "" for r in new_rows)
            combined_surface = "\n".join([db_blob, r_whs.text, r_logs.text, caplog.text])
            for canary in (secret, wrong_secret, sensitive_event_canary, json_error_canary, retry_canary, query_canary):
                assert canary not in combined_surface, f"Canary leaked: {canary[:12]}..."
            assert legacy_canary not in r_whs.text
            assert legacy_canary not in r_logs.text

            # D03: Historical plaintext & corrupt ciphertext fail closed on delivery
            async with AsyncSessionLocal() as db:
                await db.execute(
                    text("UPDATE webhook_subscriptions SET secret_token = 'legacy-plaintext' WHERE id = :id"),
                    {"id": wh_id},
                )
                await db.commit()
                wh = await db.get(WebhookSubscription, wh_id)
                ok_pt, code_pt, body_pt = await dispatch_single_webhook(
                    wh, {"event_id": "evt_pt", "verdict": "BLOCK", "liability_prevented_usd": 10.0}, db
                )
                assert ok_pt is False and code_pt == 0 and body_pt.startswith("secret_decryption_failed (")
                assert "legacy-plaintext" not in body_pt

                wh.secret_token = f"{ENVELOPE_PREFIX}v1:corrupted-token"
                await db.commit()
                ok_corrupt, _, body_c = await dispatch_single_webhook(
                    wh, {"event_id": "evt_corrupt", "verdict": "BLOCK", "liability_prevented_usd": 10.0}, db
                )
                assert ok_corrupt is False and body_c.startswith("secret_decryption_failed (")

            # D03: secret_action replace & clear semantics
            r_rep = await client.patch(f"/v1/webhooks/{wh_id}", headers=headers_a, json={
                "secret_action": "replace", "secret_token": "whsec_new_rotated_secret_99999"
            })
            assert r_rep.status_code == 200 and r_rep.json()["has_secret"] is True
            assert "whsec_new_rotated_secret_99999" not in r_rep.text
            r_clr = await client.patch(f"/v1/webhooks/{wh_id}", headers=headers_a, json={"secret_action": "clear"})
            assert r_clr.status_code == 200 and r_clr.json()["has_secret"] is False
    finally:
        await _cleanup_orgs([org_a["org_id"], org_b["org_id"]])


# ---------------------------------------------------------------------------
# D03 — Migration classification unit verification (all supported formats & errors)
# ---------------------------------------------------------------------------

def test_d03_migration_secret_classification_matrix(monkeypatch):
    mod = _load_m1_migration_module()
    test_secret = "pq4bc1-synthetic-master-secret-key-32-bytes-ok"
    wrong_secret_key = "pq4bc1-wrong-master-secret-key-32-bytes-other"
    f_legacy_good = Fernet(_derive_legacy_fernet_key(test_secret))
    f_wrong = Fernet(_derive_legacy_fernet_key(wrong_secret_key))

    monkeypatch.setattr(settings, "credential_encryption_keys", f"v1:{test_secret}")
    monkeypatch.setattr(settings, "credential_encryption_active_kid", "v1")
    monkeypatch.setattr(settings, "credential_encryption_key", None)

    # Case A: NULL / whitespace
    assert mod.classify_and_convert_webhook_secret(None) == ("null", None)
    assert mod.classify_and_convert_webhook_secret("   ") == ("empty", None)

    # Case B: Plaintext -> encrypted once
    kind, enc = mod.classify_and_convert_webhook_secret("plain-whsec-12345")
    assert kind == "plaintext_encrypted" and enc and enc.startswith(ENVELOPE_PREFIX)
    assert EncryptionService.decrypt_payload(enc)["secret_token"] == "plain-whsec-12345"

    # Case C1: Unprefixed legacy Fernet JSON {"secret_token": ...} -> converted cleanly without double-encrypting
    legacy_json_tok = f_legacy_good.encrypt(json.dumps({"secret_token": "legacy-json-secret-99"}).encode("utf-8")).decode("ascii")
    kind, conv = mod.classify_and_convert_webhook_secret(legacy_json_tok)
    assert kind == "legacy_fernet_converted" and conv and conv.startswith(ENVELOPE_PREFIX)
    assert EncryptionService.decrypt_payload(conv)["secret_token"] == "legacy-json-secret-99"

    # Case C2: Unprefixed legacy Fernet raw UTF-8 string -> converted cleanly without double-encrypting
    legacy_raw_tok = f_legacy_good.encrypt(b"legacy-raw-secret-88").decode("ascii")
    kind, conv_raw = mod.classify_and_convert_webhook_secret(legacy_raw_tok)
    assert kind == "legacy_fernet_converted" and conv_raw and conv_raw.startswith(ENVELOPE_PREFIX)
    assert EncryptionService.decrypt_payload(conv_raw)["secret_token"] == "legacy-raw-secret-88"

    # Case D: Valid current trulin:v2: envelope -> untouched
    current_env = EncryptionService.encrypt_payload({"secret_token": "already-v2"})
    assert mod.classify_and_convert_webhook_secret(current_env) == ("current_prefixed_valid", None)

    # Case E: Corrupt trulin:v2: envelope -> aborts without echoing value
    corrupt_v2 = f"{ENVELOPE_PREFIX}v1:not-valid-fernet-token"
    with pytest.raises(RuntimeError) as exc_v2:
        mod.classify_and_convert_webhook_secret(corrupt_v2)
    assert "not-valid-fernet-token" not in str(exc_v2.value)

    # Case F1: Corrupt/truncated legacy Fernet token -> aborts (NEVER double-encrypted as plaintext)
    corrupt_legacy = "gAAAAAB" + "corrupt_payload_canary_123"
    with pytest.raises(RuntimeError) as exc_leg:
        mod.classify_and_convert_webhook_secret(corrupt_legacy)
    assert "corrupt_payload_canary_123" not in str(exc_leg.value)

    # Case F2: Wrong-key legacy Fernet token -> aborts (NEVER double-encrypted as plaintext)
    wrong_key_tok = f_wrong.encrypt(b"secret-under-other-key").decode("ascii")
    with pytest.raises(RuntimeError) as exc_wk:
        mod.classify_and_convert_webhook_secret(wrong_key_tok)
    assert wrong_key_tok not in str(exc_wk.value)
    assert "secret-under-other-key" not in str(exc_wk.value)

    # Missing keyring outside dev -> aborts safely
    monkeypatch.setattr(settings, "credential_encryption_keys", None)
    monkeypatch.setattr(settings, "credential_encryption_key", None)
    monkeypatch.setattr(settings, "app_env", "production")
    with pytest.raises(RuntimeError):
        mod.classify_and_convert_webhook_secret("plain-secret-needs-key")


def test_d03_c1_to_c12_ambiguous_fernet_classification_matrix(monkeypatch):
    """
    PQ4-B Corrective Pass 2 (D03): Full C1-C12 classification regression matrix.
    Does not claim perfect separation for every arbitrarily damaged ciphertext vs
    arbitrary plaintext; asserts fail-closed refusal on Fernet-shaped ambiguous inputs.
    """
    import base64
    import struct

    mod = _load_m1_migration_module()
    test_secret = "pq4bc2-synthetic-master-secret-key-32-bytes-ok"
    wrong_secret_key = "pq4bc2-wrong-master-secret-key-32-bytes-other"
    f_legacy_good = Fernet(_derive_legacy_fernet_key(test_secret))
    f_wrong = Fernet(_derive_legacy_fernet_key(wrong_secret_key))

    monkeypatch.setattr(settings, "credential_encryption_keys", f"v1:{test_secret}")
    monkeypatch.setattr(settings, "credential_encryption_active_kid", "v1")
    monkeypatch.setattr(settings, "credential_encryption_key", None)

    # C1: Valid supported legacy Fernet ciphertext migrates cleanly (JSON & raw UTF-8)
    c1_secret = "whsec_c1_valid_legacy_secret"
    c1_tok = f_legacy_good.encrypt(c1_secret.encode("utf-8")).decode("ascii")
    k1, conv1 = mod.classify_and_convert_webhook_secret(c1_tok)
    assert k1 == "legacy_fernet_converted" and conv1 and conv1.startswith(ENVELOPE_PREFIX)
    assert EncryptionService.decrypt_payload(conv1)["secret_token"] == c1_secret

    # C2: Exact independent reproduction — damaged first encoded character ('g' -> 'f')
    c2_mutated = ("f" if c1_tok[0] != "f" else "e") + c1_tok[1:]
    with pytest.raises(RuntimeError) as exc_c2:
        mod.classify_and_convert_webhook_secret(c2_mutated)
    assert "ambiguous Fernet-shaped" in str(exc_c2.value)
    assert c2_mutated not in str(exc_c2.value) and c1_secret not in str(exc_c2.value)

    # C3: Structurally plausible Fernet envelope with invalid version byte (0x81, 2026 ts, 73B)
    c3_raw = bytes([0x81]) + struct.pack(">Q", 1798700000) + (b"\x11" * 16) + (b"\x22" * 16) + (b"\x33" * 32)
    c3_tok = base64.urlsafe_b64encode(c3_raw).decode("ascii")
    with pytest.raises(RuntimeError) as exc_c3:
        mod.classify_and_convert_webhook_secret(c3_tok)
    assert "ambiguous Fernet-shaped" in str(exc_c3.value)
    assert c3_tok not in str(exc_c3.value)

    # C4: Valid-version (0x80) Fernet envelope with damaged authentication data (flipped final HMAC byte)
    c4_raw = bytearray(base64.urlsafe_b64decode(c1_tok.encode("ascii")))
    c4_raw[-1] ^= 0xFF
    c4_tok = base64.urlsafe_b64encode(bytes(c4_raw)).decode("ascii")
    with pytest.raises(RuntimeError) as exc_c4:
        mod.classify_and_convert_webhook_secret(c4_tok)
    assert c4_tok not in str(exc_c4.value) and c1_secret not in str(exc_c4.value)

    # C5: Recognizable ciphertext encrypted with an incorrect key
    c5_tok = f_wrong.encrypt(b"whsec_c5_wrong_key_secret").decode("ascii")
    with pytest.raises(RuntimeError) as exc_c5:
        mod.classify_and_convert_webhook_secret(c5_tok)
    assert c5_tok not in str(exc_c5.value) and "whsec_c5_wrong_key_secret" not in str(exc_c5.value)

    # C6: Malformed current-format (trulin:v2:) ciphertext
    c6_tok = f"{ENVELOPE_PREFIX}v1:malformed_envelope_payload_xyz"
    with pytest.raises(RuntimeError) as exc_c6:
        mod.classify_and_convert_webhook_secret(c6_tok)
    assert "malformed_envelope_payload_xyz" not in str(exc_c6.value)

    # C7: Valid current-format ciphertext remains unchanged
    c7_env = EncryptionService.encrypt_payload({"secret_token": "whsec_c7_current_v2"})
    assert mod.classify_and_convert_webhook_secret(c7_env) == ("current_prefixed_valid", None)

    # C8: Ordinary historical plaintext is encrypted exactly once
    k8, enc8 = mod.classify_and_convert_webhook_secret("whsec_c8_ordinary_plaintext_9876")
    assert k8 == "plaintext_encrypted" and enc8 and enc8.startswith(ENVELOPE_PREFIX)
    assert EncryptionService.decrypt_payload(enc8)["secret_token"] == "whsec_c8_ordinary_plaintext_9876"

    # C9: Revised under PQ4-B Corrective Pass 3 conservative classification boundary:
    #     - 32B, 48B, 64B, and 80B (non-Fernet-aligned) base64url strings remain unambiguous plaintext.
    #     - 89B Fernet-aligned base64url strings ((89 - 57) % 16 == 0) collide with Fernet envelope
    #       geometry and MUST now fail closed as ambiguous rather than relying on timestamp heuristics.
    c9_unambiguous_samples = [
        base64.urlsafe_b64encode(bytes(range(32))).decode("ascii"),
        base64.urlsafe_b64encode(bytes(range(48))).decode("ascii"),
        base64.urlsafe_b64encode(bytes(range(64))).decode("ascii"),
        base64.urlsafe_b64encode(bytes((i * 7 + 3) % 256 for i in range(80))).decode("ascii"),
    ]
    for sample in c9_unambiguous_samples:
        k9, enc9 = mod.classify_and_convert_webhook_secret(sample)
        assert k9 == "plaintext_encrypted" and enc9 and enc9.startswith(ENVELOPE_PREFIX)
        assert EncryptionService.decrypt_payload(enc9)["secret_token"] == sample

    c9_colliding_89b = base64.urlsafe_b64encode(bytes((i * 13 + 5) % 256 for i in range(89))).decode("ascii")
    with pytest.raises(RuntimeError) as exc_c9_col:
        mod.classify_and_convert_webhook_secret(c9_colliding_89b)
    assert "ambiguous Fernet-shaped" in str(exc_c9_col.value)
    assert c9_colliding_89b not in str(exc_c9_col.value)

    # C10: Null and empty-value semantics remain unchanged
    assert mod.classify_and_convert_webhook_secret(None) == ("null", None)
    assert mod.classify_and_convert_webhook_secret("") == ("empty", None)
    assert mod.classify_and_convert_webhook_secret("   \t\n") == ("empty", None)

    # C11: Second-char mutation, dual first-two-char mutation, post-2106, AND version+timestamp mutation all rejected
    c11_tok_b = c1_tok[0] + ("B" if c1_tok[1] != "B" else "C") + c1_tok[2:]
    c11_tok_ab = ("f" if c1_tok[0] != "f" else "e") + ("B" if c1_tok[1] != "B" else "C") + c1_tok[2:]
    c11_tok_2106 = base64.urlsafe_b64encode(
        bytes([0x82]) + struct.pack(">Q", 4_300_000_000) + (b"\x44" * 16) + (b"\x55" * 16) + (b"\x66" * 32)
    ).decode("ascii")
    for ambig in (c11_tok_b, c11_tok_ab, c11_tok_2106):
        with pytest.raises(RuntimeError) as exc_c11:
            mod.classify_and_convert_webhook_secret(ambig)
        # C12: Error diagnostics contain zero secret or raw ciphertext material
        assert ambig not in str(exc_c11.value)
        assert c1_secret not in str(exc_c11.value)


def test_d03_p1_to_p16_conservative_classification_and_mutation_matrix(monkeypatch):
    """
    PQ4-B Corrective Pass 3 (D03): P1-P16 conservative classification controls plus
    deterministic bounded structural mutation matrix derived from valid synthetic
    Fernet tokens. No value retaining Fernet envelope geometry may return
    plaintext_encrypted.
    """
    import base64
    import struct

    mod = _load_m1_migration_module()
    test_secret = "pq4-final-synthetic-master-key-32-bytes"
    wrong_secret = "pq4-wrong-synthetic-master-key-32-bytes"
    fernet = Fernet(_derive_legacy_fernet_key(test_secret))
    fernet_wrong = Fernet(_derive_legacy_fernet_key(wrong_secret))

    monkeypatch.setattr(settings, "credential_encryption_keys", f"v1:{test_secret}")
    monkeypatch.setattr(settings, "credential_encryption_active_kid", "v1")
    monkeypatch.setattr(settings, "credential_encryption_key", None)

    original = "x" * 23  # Matches independent probe: 120 encoded chars, 89 decoded bytes, 1 '=' pad
    valid = fernet.encrypt(original.encode("utf-8")).decode("ascii")
    raw = bytearray(base64.urlsafe_b64decode(valid.encode("ascii")))

    def assert_rejected_sanitized(val: str, secret_hint: str = original):
        with pytest.raises(RuntimeError) as exc_info:
            mod.classify_and_convert_webhook_secret(val)
        msg = str(exc_info.value)
        assert val not in msg
        assert secret_hint not in msg

    # P1: Exact original g-to-f damaged-first-character reproduction
    p1 = ("f" if valid[0] != "f" else "e") + valid[1:]
    assert_rejected_sanitized(p1)

    # P2: Actual valid legacy token with modified version and timestamp bytes
    raw_p2 = bytearray(raw)
    raw_p2[0] = 0x7C
    raw_p2[1] = 1
    raw_p2[4] = 1
    assert_rejected_sanitized(base64.urlsafe_b64encode(bytes(raw_p2)).decode("ascii"))

    # P3: Actual valid legacy token with damaged version and removed padding
    assert_rejected_sanitized(p1.rstrip("="))

    # P4: Invalid version with otherwise valid Fernet envelope geometry
    raw_p4 = bytearray(raw)
    raw_p4[0] = 0x7C
    assert_rejected_sanitized(base64.urlsafe_b64encode(bytes(raw_p4)).decode("ascii"))

    # P5: Invalid version with non-zero upper timestamp bytes
    p5_raw = bytes([0x91]) + bytes([0xAA, 0xBB, 0xCC, 0xDD, 0xEE, 0xFF, 0x11, 0x22]) + (b"\x33" * 16) + (b"\x44" * 16) + (b"\x55" * 32)
    assert_rejected_sanitized(base64.urlsafe_b64encode(p5_raw).decode("ascii"))

    # P6: Structurally plausible ciphertext with damaged authentication data
    raw_p6 = bytearray(raw)
    raw_p6[-1] ^= 0xFF
    assert_rejected_sanitized(base64.urlsafe_b64encode(bytes(raw_p6)).decode("ascii"))

    # P7: Valid legacy ciphertext encrypted with wrong key
    p7 = fernet_wrong.encrypt(b"whsec_p7_wrong_key").decode("ascii")
    assert_rejected_sanitized(p7, secret_hint="whsec_p7_wrong_key")

    # P8: Valid-version recognizable ciphertext with removed/partial padding (never falls back to plaintext)
    p8_valid_2pad = fernet.encrypt(b"a").decode("ascii")  # 100 chars, 73 bytes, ends with '=='
    for p8_variant in (valid.rstrip("="), p8_valid_2pad.rstrip("="), p8_valid_2pad[:-1]):
        try:
            k8, conv8 = mod.classify_and_convert_webhook_secret(p8_variant)
            assert k8 == "legacy_fernet_converted" and conv8 and conv8.startswith(ENVELOPE_PREFIX)
        except RuntimeError as exc_p8:
            assert p8_variant not in str(exc_p8)

    # P9: Legitimate plaintext deliberately colliding with Fernet envelope geometry -> rejected as ambiguous
    p9_col_73 = base64.urlsafe_b64encode(bytes((i * 11 + 7) % 256 for i in range(73))).decode("ascii")
    p9_col_89 = base64.urlsafe_b64encode(bytes((i * 13 + 5) % 256 for i in range(89))).decode("ascii")
    assert_rejected_sanitized(p9_col_73, secret_hint=p9_col_73)
    assert_rejected_sanitized(p9_col_89, secret_hint=p9_col_89)
    assert_rejected_sanitized(p9_col_73.rstrip("="), secret_hint=p9_col_73.rstrip("="))

    # P10: Ordinary historical plaintext -> encrypted once
    k10, enc10 = mod.classify_and_convert_webhook_secret("whsec_p10_ordinary_plaintext")
    assert k10 == "plaintext_encrypted" and enc10 and enc10.startswith(ENVELOPE_PREFIX)
    assert EncryptionService.decrypt_payload(enc10)["secret_token"] == "whsec_p10_ordinary_plaintext"

    # P11: Unambiguous base64url plaintext outside Fernet geometry -> encrypted once
    for nbytes in (24, 32, 48, 64, 72, 74, 80, 88, 90, 100):
        sample = base64.urlsafe_b64encode(bytes((i * 17 + 3) % 256 for i in range(nbytes))).decode("ascii")
        k11, enc11 = mod.classify_and_convert_webhook_secret(sample)
        assert k11 == "plaintext_encrypted" and enc11 and enc11.startswith(ENVELOPE_PREFIX)
        assert EncryptionService.decrypt_payload(enc11)["secret_token"] == sample

    # P12: Valid legacy ciphertext in every historically supported payload format (raw UTF-8 & JSON dict)
    for raw_payload, expected_val in (
        (b"whsec_p12_raw_utf8", "whsec_p12_raw_utf8"),
        (json.dumps({"secret_token": "whsec_p12_json_dict"}).encode("utf-8"), "whsec_p12_json_dict"),
    ):
        tok12 = fernet.encrypt(raw_payload).decode("ascii")
        k12, conv12 = mod.classify_and_convert_webhook_secret(tok12)
        assert k12 == "legacy_fernet_converted" and conv12 and conv12.startswith(ENVELOPE_PREFIX)
        assert EncryptionService.decrypt_payload(conv12)["secret_token"] == expected_val

    # P13: Valid current-format ciphertext -> preserved unchanged
    p13 = EncryptionService.encrypt_payload({"secret_token": "whsec_p13_current_v2"})
    assert mod.classify_and_convert_webhook_secret(p13) == ("current_prefixed_valid", None)

    # P14: Corrupt current-format ciphertext -> rejected
    p14 = f"{ENVELOPE_PREFIX}v1:corrupt_envelope_xyz_99"
    assert_rejected_sanitized(p14, secret_hint="corrupt_envelope_xyz_99")

    # P15: Null & empty semantics preserved
    assert mod.classify_and_convert_webhook_secret(None) == ("null", None)
    assert mod.classify_and_convert_webhook_secret("") == ("empty", None)
    assert mod.classify_and_convert_webhook_secret("   ") == ("empty", None)

    # P16: Bounded deterministic structural mutation matrix (derived from real synthetic Fernet tokens)
    # Cover 3 token sizes (15B -> 73B/2-pad, 23B -> 89B/1-pad, 40B -> 105B/0-pad),
    # 4 invalid version values, 3 timestamp modifications, and padded/unpadded/single-stripped representations.
    base_secrets = [
        b"whsec_len15_pad",
        b"whsec_len23_secret_key!",
        b"whsec_len40_secret_key_for_fernet_000000",
    ]
    ver_mutations = [0x00, 0x7C, 0x81, 0xFF]
    ts_mutations = [
        lambda b: None,  # untouched ts
        lambda b: b.__setitem__(slice(1, 5), b"\x01\x02\x03\x04"),  # non-zero upper ts
        lambda b: b.__setitem__(slice(1, 9), struct.pack(">Q", 4_300_000_000)),  # post-2106 ts
    ]
    checked = 0
    for bs in base_secrets:
        vtok = fernet.encrypt(bs).decode("ascii")
        vraw = bytearray(base64.urlsafe_b64decode(vtok.encode("ascii")))
        # Unmutated valid token (padded + unpadded)
        for rep in (vtok, vtok.rstrip("=")):
            checked += 1
            try:
                rk, rc = mod.classify_and_convert_webhook_secret(rep)
                assert rk == "legacy_fernet_converted" and EncryptionService.decrypt_payload(rc)["secret_token"] == bs.decode("utf-8")
            except RuntimeError as r_exc:
                assert rep not in str(r_exc)
        # Mutated invalid-version x timestamp x padding variants: MUST ALL REJECT (never plaintext_encrypted)
        for vm in ver_mutations:
            for tm in ts_mutations:
                mr = bytearray(vraw)
                mr[0] = vm
                tm(mr)
                mtok = base64.urlsafe_b64encode(bytes(mr)).decode("ascii")
                variants = {mtok, mtok.rstrip("=")}
                if mtok.endswith("=="):
                    variants.add(mtok[:-1])
                for variant in sorted(variants):
                    checked += 1
                    assert_rejected_sanitized(variant, secret_hint=bs.decode("utf-8"))
    assert checked >= 70, f"Unexpectedly small mutation matrix: {checked}"


# ---------------------------------------------------------------------------
# D06 — MongoDB fail-closed containment & authoritative catalog metadata
# ---------------------------------------------------------------------------

async def test_d06_mongodb_fail_closed_containment_and_catalog_metadata():
    org_a = await _seed_org_admin_and_workspaces("MGO")
    enc_creds = EncryptionService.encrypt_payload({"connection_string": "mongodb+srv://u:p@cluster.example.net/db"})
    src_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    try:
        async with AsyncSessionLocal() as db:
            src = DataSource(
                id=src_id,
                organization_id=org_a["org_id"],
                workspace_id=org_a["ws1_slug"],
                owner_id=org_a["admin"].id,
                name="Contained Atlas",
                source_type="mongodb_atlas",
                status=RecordStatus.ACTIVE,
                connection_config={"_encrypted_credentials": enc_creds, "database": "corp", "connection_status": "connected"},
            )
            doc = Document(
                id=doc_id, organization_id=org_a["org_id"], source_id=src_id,
                folder_id=org_a["f_ws1"], owner_id=org_a["admin"].id,
                title="Prior Evidence", document_type="data_contract", status=RecordStatus.ACTIVE,
            )
            ver = DocumentVersion(id=uuid.uuid4(), document_id=doc_id, version_number=1, content_hash="abc123", is_current=True)
            db.add_all([src, doc])
            await db.flush()
            db.add(ver)
            await db.commit()

        headers = _make_auth_header(org_a["admin"])
        headers["X-Workspace-Id"] = org_a["ws1_slug"]
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Authoritative catalog metadata marks MongoDB aliases temporarily_unavailable & containment_active=True
            r_cat = await client.get("/v1/sources/catalog", headers=headers)
            assert r_cat.status_code == 200
            connectors = r_cat.json()["connectors"]
            mongo_entries = [c for c in connectors if c["id"] in {"mongodb", "mongodb_atlas", "mongodb_self", "documentdb"}]
            assert mongo_entries, "Expected MongoDB entries in catalog"
            for mc in mongo_entries:
                assert mc["live_supported"] is False
                assert mc["availability_status"] == "temporarily_unavailable"
                assert mc["containment_notice"]
                assert mc["capability_manifest"]["containment_active"] is True
                assert mc["capability_manifest"]["containment_reason"] == "egress_unqualified"
                assert mc["capability_manifest"]["live_supported"] is False

            # Other live providers remain available
            gh_entry = next(c for c in connectors if c["id"] == "github")
            assert gh_entry["live_supported"] is True
            assert gh_entry["availability_status"] == "available"
            assert gh_entry["capability_manifest"]["containment_active"] is False

            r_test = await client.post("/v1/sources/test-connection", headers=headers, json={
                "source_type": "mongodb_atlas", "connection_config": {"connection_string": "mongodb+srv://u:p@cluster.example.net/db"},
            })
            assert r_test.status_code == 200
            assert r_test.json()["success"] is False
            assert r_test.json()["status"] == "blocked"
            assert "contained" in r_test.json()["message"].lower()

            r_disc = await client.post("/v1/sources/discover", headers=headers, json={
                "source_type": "mongodb_atlas", "connection_config": {"connection_string": "mongodb+srv://u:p@cluster.example.net/db"},
            })
            assert r_disc.status_code == 503

            r_stored = await client.post(f"/v1/sources/{src_id}/test-connection", headers=headers)
            assert r_stored.status_code == 200
            assert r_stored.json()["success"] is False and r_stored.json()["status"] == "blocked"

            r_sync = await client.post(f"/v1/sources/{src_id}/sync", headers=headers)
            assert r_sync.status_code == 503

        # Direct SyncEngine / queue path also fails closed without destroying credentials/evidence
        async with AsyncSessionLocal() as db:
            src_row = await db.get(DataSource, src_id)
            run, _ = await DurableConnectorJobQueue().enqueue_sync_run(src_row, trigger_type="manual", initiated_by_user_id=org_a["admin"].id)
            res = await SyncEngine(db)._sync_owned(src_id, run.id, user_id=org_a["admin"].id)
            assert res.status == "error"
            assert res.error_code == "egress_unqualified"
        async with AsyncSessionLocal() as db:
            fresh_src = await db.get(DataSource, src_id)
            fresh_doc = await db.get(Document, doc_id)
            assert fresh_src.connection_config["_encrypted_credentials"] == enc_creds
            assert fresh_src.health_status == "blocked"
            assert fresh_doc is not None and fresh_doc.status == RecordStatus.ACTIVE
    finally:
        await _cleanup_orgs([org_a["org_id"]])
