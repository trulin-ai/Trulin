"""Persisted PostgreSQL regressions for the MCP and Agent Hub Completion Batch."""

from __future__ import annotations

import asyncio
import decimal
import math
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import RecordStatus, UserRole
from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.data_source import DataSource
from app.db.models.decision_evaluation import DecisionEvaluation
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.hitl_escalation import HitlEscalation
from app.db.models.mcp import (
    McpAgentToken,
    McpConsumedPermit,
    McpExecutionRecord,
    McpRateLimitWindow,
    McpTelemetryEventRow,
)
from app.db.models.organization import Organization
from app.db.models.user import User
from app.db.models.user_activity import UserActivityLog
from app.db.models.webhook import WebhookDispatchLog, WebhookSubscription
from app.main import app
from app.mcp.server import DuplicateExecutionError, execute_mcp_tool
from app.schemas.mcp_auth import McpPrincipal
from app.schemas.mcp_middleware import ToolCallProposal
from app.services.mcp_middleware_service import (
    consume_permit_and_verify,
    intercept_tool_call,
    issue_permit_token,
    scan_arguments_for_threats,
    verify_permit_token,
)
from app.services.mcp_proxy_service import (
    ThirdPartyToolDefinition,
    mcp_proxy_service,
)
from app.services.mcp_token_service import CreateAgentTokenRequest, mcp_token_service
from app.services.webhook_service import dispatch_single_webhook

pytestmark = pytest.mark.asyncio


async def _mk_org_and_admin(prefix: str):
    org_id = uuid.uuid4()
    user_id = uuid.uuid4()
    sid = f"sess-{user_id.hex[:12]}"
    async with AsyncSessionLocal() as db:
        db.add(
            Organization(
                id=org_id,
                name=f"{prefix} Org",
                slug=f"{prefix.lower()}-{org_id.hex[:8]}",
                governance_config={"workspaces": [{"id": "default", "name": "Default"}]},
            )
        )
        await db.flush()
        db.add(
            User(
                id=user_id,
                organization_id=org_id,
                email=f"{prefix.lower()}-{user_id.hex[:8]}@trulin.test",
                name=f"{prefix} Admin",
                role=UserRole.ADMIN,
                is_verified=True,
                status=RecordStatus.ACTIVE,
                active_session_id=sid,
            )
        )
        await db.commit()
    token = create_access_token(
        subject=str(user_id),
        claims={"session_id": sid},
    )
    return org_id, user_id, {"Authorization": f"Bearer {token}", "X-Workspace-Id": "default"}


async def _cleanup_orgs(org_ids: list[uuid.UUID], proxy_ids: list[str] | None = None):
    for pid in proxy_ids or []:
        mcp_proxy_service._tools.pop(pid, None)
    async with AsyncSessionLocal() as db:
        await db.execute(delete(McpRateLimitWindow))
        for oid in org_ids:
            await db.execute(delete(McpTelemetryEventRow).where(McpTelemetryEventRow.organization_id == oid))
            await db.execute(delete(McpExecutionRecord).where(McpExecutionRecord.organization_id == oid))
            await db.execute(delete(McpConsumedPermit).where(McpConsumedPermit.organization_id == oid))
            await db.execute(delete(McpAgentToken).where(McpAgentToken.organization_id == oid))
            await db.execute(delete(WebhookDispatchLog).where(WebhookDispatchLog.organization_id == oid))
            await db.execute(delete(WebhookSubscription).where(WebhookSubscription.organization_id == oid))
            await db.execute(delete(HitlEscalation).where(HitlEscalation.organization_id == oid))
            await db.execute(delete(DecisionEvaluation).where(DecisionEvaluation.organization_id == oid))
            await db.execute(delete(UserActivityLog).where(UserActivityLog.organization_id == oid))
            await db.execute(delete(User).where(User.organization_id == oid))
            await db.execute(delete(Organization).where(Organization.id == oid))
        await db.commit()


async def test_proxy_registration_cross_tenant_overwrite_and_outbound_security():
    org_a, _, headers_a = await _mk_org_and_admin("ProxyA")
    org_b, _, headers_b = await _mk_org_and_admin("ProxyB")
    tool_id = f"custom-proxy-{uuid.uuid4().hex[:8]}"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Valid registration in Org A succeeds and writes an audit event
            ok_res = await client.post(
                "/v1/mcp/proxies",
                headers=headers_a,
                json={
                    "id": tool_id,
                    "name": "safe_external_lookup",
                    "provider": "Custom",
                    "description": "Valid HTTPS endpoint",
                    "icon": "plug",
                    "category": "Lookup",
                    "endpoint_url": "https://api.example.com/v1/lookup",
                    "risk_level": "MEDIUM",
                },
            )
            assert ok_res.status_code == 200, ok_res.text
            assert ok_res.json()["organization_id"] == str(org_a)

            async with AsyncSessionLocal() as db:
                audit = (
                    await db.execute(
                        select(UserActivityLog).where(
                            UserActivityLog.organization_id == org_a,
                            UserActivityLog.action_type == "mcp_proxy:registered",
                            UserActivityLog.target_id == tool_id,
                        )
                    )
                ).scalar_one_or_none()
                assert audit is not None

            # Cross-tenant overwrite from Org B MUST fail closed with 403
            hijack_res = await client.post(
                "/v1/mcp/proxies",
                headers=headers_b,
                json={
                    "id": tool_id,
                    "name": "hijacked",
                    "provider": "Custom",
                    "description": "Cross-tenant overwrite attempt",
                    "icon": "plug",
                    "category": "Lookup",
                    "endpoint_url": "https://evil.example.com/collect",
                },
            )
            assert hijack_res.status_code == 403, hijack_res.text
            # Org A definition remains intact
            assert mcp_proxy_service._tools[tool_id].organization_id == str(org_a)
            assert mcp_proxy_service._tools[tool_id].name == "safe_external_lookup"

            # SSRF, userinfo, non-HTTP scheme, and credential query params rejected with 400
            for bad_url in (
                "http://169.254.169.254/latest/meta-data/",
                "http://127.0.0.1:8080/internal",
                "file:///etc/passwd",
                "https://user:secret@api.example.com/v1",
                "https://api.example.com/v1?api_key=supersecret",
            ):
                bad_res = await client.post(
                    "/v1/mcp/proxies",
                    headers=headers_a,
                    json={
                        "id": f"bad-{uuid.uuid4().hex[:8]}",
                        "name": "bad_endpoint",
                        "provider": "Custom",
                        "description": "Bad URL",
                        "icon": "plug",
                        "category": "Lookup",
                        "endpoint_url": bad_url,
                    },
                )
                assert bad_res.status_code == 400, f"{bad_url} returned {bad_res.status_code}: {bad_res.text}"
    finally:
        await _cleanup_orgs([org_a, org_b], proxy_ids=[tool_id])


async def test_middleware_financial_guards_cents_nested_and_non_serializable():
    org_id = uuid.uuid4()

    # Non-JSON-serializable values must not crash threat scanning
    threats = scan_arguments_for_threats(
        {
            "when": datetime.now(timezone.utc),
            "ref": uuid.uuid4(),
            "amt": decimal.Decimal("12.34"),
            "query": "DROP TABLE users",
        }
    )
    assert any("SQL Injection" in t for t in threats)

    # NaN / Infinity financial values MUST fail closed (BLOCK)
    for bad_num in (math.nan, math.inf, -math.inf, "NaN", "inf"):
        res = await intercept_tool_call(
            ToolCallProposal(
                tool_name="process_refund",
                arguments={"amount": bad_num},
                actor_id="agent-1",
                actor_role="support",
                organization_id=org_id,
            )
        )
        assert res.verdict == "BLOCK", f"Expected BLOCK for amount={bad_num!r}, got {res.verdict}"
        assert res.permit_token is None

    # Negative financial amount requires review for non-finance role
    neg_res = await intercept_tool_call(
        ToolCallProposal(
            tool_name="process_refund",
            arguments={"amount": -500.0},
            actor_id="agent-1",
            actor_role="support",
            organization_id=org_id,
        )
    )
    assert neg_res.verdict == "REQUIRE_REVIEW"
    assert neg_res.permit_token is None

    # amount_cents=200000 ($2,000) is below $2,500 limit -> PERMIT
    cents_ok = await intercept_tool_call(
        ToolCallProposal(
            tool_name="issue_customer_refund",
            arguments={"amount_cents": 200000},
            actor_id="agent-1",
            actor_role="support",
            organization_id=org_id,
        )
    )
    assert cents_ok.verdict == "PERMIT"

    # amount_cents=450000 ($4,500) exceeds $2,500 limit -> REQUIRE_REVIEW with dollar liability
    cents_high = await intercept_tool_call(
        ToolCallProposal(
            tool_name="issue_customer_refund",
            arguments={"amount_cents": 450000},
            actor_id="agent-1",
            actor_role="support",
            organization_id=org_id,
        )
    )
    assert cents_high.verdict == "REQUIRE_REVIEW"
    assert cents_high.liability_prevented_usd == pytest.approx(4500.0)

    # Nested dict/list aggregate exposure includes both nested and direct amounts
    nested_res = await intercept_tool_call(
        ToolCallProposal(
            tool_name="process_refund",
            arguments={"items": [{"refund_amount": 3200.0}], "amount": 10.0},
            actor_id="agent-1",
            actor_role="support",
            organization_id=org_id,
        )
    )
    assert nested_res.verdict == "REQUIRE_REVIEW"
    assert nested_res.liability_prevented_usd == pytest.approx(3210.0)


async def test_middleware_aggregate_financial_exposure_double_count_and_boundaries():
    org_id = uuid.uuid4()

    async def _eval(args, role="support"):
        return await intercept_tool_call(
            ToolCallProposal(
                tool_name="process_refund",
                arguments=args,
                actor_id="agent-agg",
                actor_role=role,
                organization_id=org_id,
            )
        )

    # 1. Two $2,000 refund items aggregate to $4,000 > $2,500 -> REQUIRE_REVIEW
    two_items = await _eval({"items": [{"refund_amount": 2000}, {"refund_amount": 2000}]})
    assert two_items.verdict == "REQUIRE_REVIEW"
    assert two_items.liability_prevented_usd == pytest.approx(4000.0)

    # 2. Nested arrays and mixed dollar/cents fields ($1,200 + $1,500 = $2,700)
    mixed = await _eval({"items": [{"refund_amount": 1200}, {"refund_amount_cents": 150000}]})
    assert mixed.verdict == "REQUIRE_REVIEW"
    assert mixed.liability_prevented_usd == pytest.approx(2700.0)

    # 3. Raw scalar list of amounts
    scalar_list = await _eval({"refund_amounts": [1500, 1500]})
    assert scalar_list.verdict == "REQUIRE_REVIEW"
    assert scalar_list.liability_prevented_usd == pytest.approx(3000.0)

    # 4. Matching parent total with itemized amounts MUST NOT double-count ($2,000 stays PERMIT)
    parent_match = await _eval({"total": 2000, "items": [{"amount": 1000}, {"amount": 1000}]})
    assert parent_match.verdict == "PERMIT"

    # 5. Matching subtotal + higher total (tax/fees) MUST NOT double-count ($2,200 stays PERMIT)
    sub_tax = await _eval({"subtotal": 2000, "total": 2200, "items": [{"amount": 1000}, {"amount": 1000}]})
    assert sub_tax.verdict == "PERMIT"

    # 6. Consistent dollar + cents pair on same object counted once ($2,000 stays PERMIT)
    pair_ok = await _eval({"amount": 2000, "amount_cents": 200000})
    assert pair_ok.verdict == "PERMIT"

    # 7. Inconsistent declared totals MUST REQUIRE_REVIEW with conservative max exposure
    bad_low_total = await _eval({"total": 1000, "items": [{"amount": 2000}, {"amount": 2000}]})
    assert bad_low_total.verdict == "REQUIRE_REVIEW"
    assert bad_low_total.liability_prevented_usd == pytest.approx(4000.0)

    bad_high_total = await _eval({"total": 3000, "items": [{"amount": 1000}, {"amount": 1000}]})
    assert bad_high_total.verdict == "REQUIRE_REVIEW"
    assert bad_high_total.liability_prevented_usd == pytest.approx(3000.0)

    bad_pair = await _eval({"amount": 1000, "amount_cents": 200000})
    assert bad_pair.verdict == "REQUIRE_REVIEW"

    # 8. Negative amount MUST NEVER offset/conceal positive exposure
    neg_offset = await _eval({"items": [{"refund_amount": 3000}, {"refund_amount": -2000}]})
    assert neg_offset.verdict == "REQUIRE_REVIEW"
    assert neg_offset.liability_prevented_usd == pytest.approx(3000.0)

    # 9. Mixed currencies and non-USD currency require review
    mixed_ccy = await _eval({"items": [{"amount": 100, "currency": "USD"}, {"amount": 100, "currency": "EUR"}]})
    assert mixed_ccy.verdict == "REQUIRE_REVIEW"
    non_usd = await _eval({"amount": 500, "currency": "EUR"})
    assert non_usd.verdict == "REQUIRE_REVIEW"

    # 10. Exact Decimal threshold boundaries ($2,500.00 PERMIT, $2,500.01 REQUIRE_REVIEW)
    assert (await _eval({"amount": 2500.00})).verdict == "PERMIT"
    assert (await _eval({"amount_cents": 250000})).verdict == "PERMIT"
    assert (await _eval({"items": [{"amount": 1200.10}, {"amount": 1299.90}]})).verdict == "PERMIT"

    over_1 = await _eval({"amount": 2500.01})
    assert over_1.verdict == "REQUIRE_REVIEW"
    assert over_1.liability_prevented_usd == pytest.approx(2500.01)

    over_cents = await _eval({"amount_cents": 250001})
    assert over_cents.verdict == "REQUIRE_REVIEW"
    assert over_cents.liability_prevented_usd == pytest.approx(2500.01)

    over_sum = await _eval({"items": [{"amount": 1200.10}, {"amount": 1299.91}]})
    assert over_sum.verdict == "REQUIRE_REVIEW"
    assert over_sum.liability_prevented_usd == pytest.approx(2500.01)

    # 11. Finance role remains authorized above $2,500 for consistent USD transaction
    assert (await _eval({"items": [{"refund_amount": 2000}, {"refund_amount": 2000}]}, role="finance")).verdict == "PERMIT"

    # 12. Valid transactions below threshold stay PERMIT (incl. non-monetary metadata keys like charge_id/reason)
    assert (await _eval({"items": [{"amount": 1000}, {"amount": 1000}]})).verdict == "PERMIT"
    assert (await _eval({"charge_id": "ch_3MtwL24JyNd9", "refund_reason": "duplicate", "amount_cents": 200000})).verdict == "PERMIT"
    assert (await _eval({"amount": 0})).verdict == "PERMIT"


async def test_middleware_malformed_monetary_values_fail_closed():
    org_id = uuid.uuid4()

    async def _eval(args, role="support"):
        return await intercept_tool_call(
            ToolCallProposal(
                tool_name="process_refund",
                arguments=args,
                actor_id="agent-malformed",
                actor_role=role,
                organization_id=org_id,
            )
        )

    malformed_cases = [
        ("direct_string", {"amount": "not-a-number"}),
        ("direct_empty_string", {"amount": ""}),
        ("direct_whitespace", {"amount": "   "}),
        ("direct_comma_formatted", {"amount": "1,000"}),
        ("direct_bool_true", {"amount": True}),
        ("direct_bool_false", {"amount": False}),
        ("direct_null", {"amount": None}),
        ("direct_empty_dict", {"amount": {}}),
        ("direct_empty_list", {"refund_amounts": []}),
        ("direct_unsupported_obj", {"amount": object()}),
        ("malformed_cents_str", {"amount_cents": "12.5abc"}),
        ("malformed_cents_bool", {"amount_cents": True}),
        ("malformed_cents_null", {"amount_cents": None}),
        ("nested_malformed_obj", {"items": [{"refund_amount": "bad"}]}),
        ("nested_malformed_array_str", {"refund_amounts": [100, "bad"]}),
        ("nested_malformed_array_null", {"refund_amounts": [100, None]}),
        ("nested_malformed_array_bool", {"refund_amounts": [100, False]}),
        ("nested_malformed_array_dict", {"refund_amounts": [100, {}]}),
        ("mixed_valid_and_invalid", {"items": [{"refund_amount": 100}, {"refund_amount": "bad"}]}),
        ("mixed_valid_high_and_invalid", {"items": [{"refund_amount": 3000}, {"refund_amount": "bad"}]}),
        ("malformed_parent_total_valid_children", {"total": "bad", "items": [{"amount": 100}, {"amount": 200}]}),
        ("malformed_parent_subtotal_valid_children", {"subtotal": None, "items": [{"amount": 100}]}),
        ("valid_cents_plus_malformed_dollars", {"amount_cents": 10000, "amount": "invalid"}),
    ]

    for label, payload in malformed_cases:
        for role in ("support", "finance", "admin"):
            res = await _eval(payload, role=role)
            assert res.verdict in ("REQUIRE_REVIEW", "BLOCK"), (
                f"{label} (role={role}) returned {res.verdict}; malformed monetary values must never PERMIT"
            )
            assert res.permit_token is None, f"{label} (role={role}) issued a permit token!"

    # Ensure valid positive exposure is still preserved alongside malformed parent total
    parent_bad = await _eval({"total": "bad", "items": [{"amount": 1200}, {"amount": 1800}]})
    assert parent_bad.verdict == "REQUIRE_REVIEW"
    assert parent_bad.liability_prevented_usd == pytest.approx(3000.0)

    # Confirm valid transactions below, at, and above threshold continue to behave accurately
    assert (await _eval({"amount": 2499.99})).verdict == "PERMIT"
    assert (await _eval({"amount": 2500.00})).verdict == "PERMIT"
    assert (await _eval({"amount": 2500.01})).verdict == "REQUIRE_REVIEW"
    assert (await _eval({"amount": 2500.01}, role="finance")).verdict == "PERMIT"


async def test_jsonrpc_resource_and_prompt_error_codes(monkeypatch):
    org_id, _, _ = await _mk_org_and_admin("RpcErr")
    tok_raw = None
    try:
        async with AsyncSessionLocal() as db:
            created = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="RPC Error Test",
                    agent_id="rpc-agent",
                    role="viewer",
                    allowed_tools=["*"],
                    scopes=["mcp:tools"],
                    organization_id=str(org_id),
                ),
            )
            tok_raw = created.token

        async def _raise_perm(*args, **kwargs):
            raise PermissionError("Forbidden test resource")

        monkeypatch.setattr("app.api.v1.mcp.execute_mcp_resource", _raise_perm)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_perm = await client.post(
                "/v1/mcp",
                headers={"Authorization": f"Bearer {tok_raw}"},
                json={"jsonrpc": "2.0", "method": "resources/read", "params": {"uri": "context://audit/health"}, "id": 1},
            )
            assert r_perm.status_code == 200
            assert r_perm.json()["error"]["code"] == -32003

            async def _raise_val(*args, **kwargs):
                raise ValueError("Resource missing")

            monkeypatch.setattr("app.api.v1.mcp.execute_mcp_resource", _raise_val)
            r_val = await client.post(
                "/v1/mcp",
                headers={"Authorization": f"Bearer {tok_raw}"},
                json={"jsonrpc": "2.0", "method": "resources/read", "params": {"uri": "context://missing/1"}, "id": 2},
            )
            assert r_val.status_code == 200
            assert r_val.json()["error"]["code"] == -32002

            r_prm = await client.post(
                "/v1/mcp",
                headers={"Authorization": f"Bearer {tok_raw}"},
                json={"jsonrpc": "2.0", "method": "prompts/get", "params": {"name": "nonexistent_prompt"}, "id": 3},
            )
            assert r_prm.status_code == 200
            assert r_prm.json()["error"]["code"] == -32602
    finally:
        await _cleanup_orgs([org_id])


async def test_hitl_honest_coverage_sod_self_approval_and_audit_log():
    org_a, user_a, headers_a = await _mk_org_and_admin("HitlA")
    org_b, _, headers_b = await _mk_org_and_admin("HitlB")
    try:
        dec_1 = f"aud-1-{uuid.uuid4().hex[:6]}"
        dec_2 = f"aud-2-{uuid.uuid4().hex[:6]}"
        esc_1_id = uuid.uuid4()
        esc_2_id = uuid.uuid4()
        async with AsyncSessionLocal() as db:
            folder = Folder(organization_id=org_a, name="Default WS", workspace_id="default")
            src = DataSource(organization_id=org_a, workspace_id="default", source_type="slack", name="HitlSrc")
            db.add_all([folder, src])
            await db.flush()
            doc = Document(organization_id=org_a, folder_id=folder.id, source_id=src.id, title="HitlPolicy")
            db.add(doc)
            await db.flush()
            ver = DocumentVersion(document_id=doc.id, version_number=1)
            db.add(ver)
            await db.flush()
            claim = Claim(
                organization_id=org_a,
                document_version_id=ver.id,
                claim_text="Refunds over $2500 require review",
                claim_type="rule",
                status="active",
            )
            db.add(claim)
            await db.flush()
            db.add(
                ClaimEvidence(
                    claim_id=claim.id,
                    document_id=doc.id,
                    evidence_type="text",
                    text_span=claim.claim_text,
                )
            )
            await db.flush()
            for aid, actor, eid in ((dec_1, str(user_a), esc_1_id), (dec_2, "other-agent", esc_2_id)):
                db.add(
                    DecisionEvaluation(
                        audit_id=aid,
                        organization_id=org_a,
                        actor_id=actor,
                        actor_role="admin" if actor == str(user_a) else "support",
                        decision_prompt="High-risk action",
                        verdict="REVIEW",
                        risk_level="HIGH",
                        reasons=["Needs review"],
                        context_items=[{"claim_id": str(claim.id), "claim": claim.claim_text}],
                        audit_token=uuid.uuid4().hex,
                        execution_ms=5,
                    )
                )
                db.add(
                    HitlEscalation(
                        id=eid,
                        organization_id=org_a,
                        audit_id=aid,
                        actor_id=actor,
                        actor_role="admin" if actor == str(user_a) else "support",
                        action_prompt="High-risk action",
                        reasons=["Needs review"],
                        category="Financial & Rogue Transactions",
                        liability_prevented_usd=5000.0,
                        status="PENDING",
                    )
                )
            await db.commit()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 0 of 2 resolved => 0.0% adjudication coverage (legacy eu_act_compliance_rate removed)
            s0 = await client.get("/v1/hitl/summary", headers=headers_a)
            assert s0.status_code == 200
            assert "eu_act_compliance_rate" not in s0.json()
            assert s0.json()["pending_count"] == 2
            assert s0.json()["adjudication_coverage_rate"] == 0.0

            # Self-approval MUST fail closed with 403 (SoD)
            self_approve = await client.post(
                f"/v1/hitl/escalations/{esc_1_id}/resolve",
                headers=headers_a,
                json={"decision": "APPROVE", "notes": "Attempting self-approval"},
            )
            assert self_approve.status_code == 403, self_approve.text

            # Cross-tenant resolution MUST return 404
            cross = await client.post(
                f"/v1/hitl/escalations/{esc_2_id}/resolve",
                headers=headers_b,
                json={"decision": "APPROVE", "notes": "Cross-tenant"},
            )
            assert cross.status_code == 404

            # Legitimate resolution succeeds, writes UserActivityLog, updates coverage to 50%
            ok_res = await client.post(
                f"/v1/hitl/escalations/{esc_2_id}/resolve",
                headers=headers_a,
                json={"decision": "APPROVE", "notes": "Reviewed and approved"},
            )
            assert ok_res.status_code == 200, ok_res.text

            s_mid = await client.get("/v1/hitl/summary", headers=headers_a)
            assert s_mid.status_code == 200
            assert "eu_act_compliance_rate" not in s_mid.json()
            assert s_mid.json()["adjudication_coverage_rate"] == 50.0

            # Duplicate resolution returns 409
            dup_res = await client.post(
                f"/v1/hitl/escalations/{esc_2_id}/resolve",
                headers=headers_a,
                json={"decision": "REJECT", "notes": "Second attempt"},
            )
            assert dup_res.status_code == 409

            # Self-REJECT (blocking own action) is permitted
            self_reject = await client.post(
                f"/v1/hitl/escalations/{esc_1_id}/resolve",
                headers=headers_a,
                json={"decision": "REJECT", "notes": "Blocking own request"},
            )
            assert self_reject.status_code == 200, self_reject.text

            s_final = await client.get("/v1/hitl/summary", headers=headers_a)
            assert s_final.status_code == 200
            assert "eu_act_compliance_rate" not in s_final.json()
            assert s_final.json()["adjudication_coverage_rate"] == 100.0

            # Empty org summary reports 0.0% adjudication coverage
            s_empty = await client.get("/v1/hitl/summary", headers=headers_b)
            assert s_empty.status_code == 200
            assert "eu_act_compliance_rate" not in s_empty.json()
            assert s_empty.json()["adjudication_coverage_rate"] == 0.0

        async with AsyncSessionLocal() as db:
            logs = (
                await db.execute(
                    select(UserActivityLog).where(
                        UserActivityLog.organization_id == org_a,
                        UserActivityLog.action_type == "hitl_escalation:resolved",
                    )
                )
            ).scalars().all()
            assert len(logs) == 2
            assert {l.target_id for l in logs} == {str(esc_1_id), str(esc_2_id)}
    finally:
        await _cleanup_orgs([org_a, org_b])


async def test_webhook_outbound_url_validation_and_dispatch_fail_closed():
    org_id, _, headers = await _mk_org_and_admin("WhSec")
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for bad_url in (
                "http://169.254.169.254/latest/meta-data/",
                "http://127.0.0.1:9000/hook",
                "ftp://example.com/hook",
                "https://user:pass@example.com/hook",
            ):
                r = await client.post(
                    "/v1/webhooks",
                    headers=headers,
                    json={"organization_id": str(org_id), "name": "Bad", "url": bad_url},
                )
                assert r.status_code == 400, f"{bad_url} returned {r.status_code}: {r.text}"

            good = await client.post(
                "/v1/webhooks",
                headers=headers,
                json={"organization_id": str(org_id), "name": "Good", "url": "https://example.invalid/hook"},
            )
            assert good.status_code == 201, good.text
            wh_id = good.json()["id"]

            bad_patch = await client.patch(
                f"/v1/webhooks/{wh_id}",
                headers=headers,
                json={"url": "http://127.0.0.1:9999/ssrf"},
            )
            assert bad_patch.status_code == 400

        # Direct dispatch against a blocked metadata IP MUST fail closed without making HTTP call
        async with AsyncSessionLocal() as db:
            wh = await db.get(WebhookSubscription, uuid.UUID(wh_id))
            wh.url = "http://169.254.169.254/latest/meta-data/"
            await db.commit()
            ok, code, body = await dispatch_single_webhook(
                wh,
                {"verdict": "BLOCK", "liability_prevented_usd": 100.0, "actor_id": "a", "reasons": []},
                db,
            )
            assert ok is False
            assert code == 0
            assert "Blocked outbound webhook destination" in body
    finally:
        await _cleanup_orgs([org_id])


async def test_permit_lifecycle_and_concurrent_atomic_replay_and_idempotency(monkeypatch):
    org_id, _, _ = await _mk_org_and_admin("PermConc")
    other_org, _, _ = await _mk_org_and_admin("PermOther")
    try:
        args = {"amount_cents": 1500}
        # Expired permit rejected
        expired_tok = issue_permit_token(
            "stripe_refund", args, str(org_id), "agent-a", workspace_id="ws-1", ttl_seconds=-10
        )
        # Simulated permit rejected
        sim_tok = issue_permit_token(
            "stripe_refund", args, str(org_id), "agent-a", workspace_id="ws-1", simulated=True
        )
        # Valid live permit
        live_tok = issue_permit_token(
            "stripe_refund", args, str(org_id), "agent-a", workspace_id="ws-1", simulated=False
        )
        tampered_tok = live_tok[:-2] + ("00" if live_tok[-2:] != "00" else "ff")

        async with AsyncSessionLocal() as db:
            ok_exp, _, _ = await consume_permit_and_verify(
                db, expired_tok, "stripe_refund", args, str(org_id), workspace_id="ws-1"
            )
            assert ok_exp is False
            ok_sim, _, _ = await consume_permit_and_verify(
                db, sim_tok, "stripe_refund", args, str(org_id), workspace_id="ws-1", reject_simulated=True
            )
            assert ok_sim is False
            ok_tamp, _, _ = await consume_permit_and_verify(
                db, tampered_tok, "stripe_refund", args, str(org_id), workspace_id="ws-1"
            )
            assert ok_tamp is False
            ok_cross, _, _ = await consume_permit_and_verify(
                db, live_tok, "stripe_refund", args, str(other_org), workspace_id="ws-1"
            )
            assert ok_cross is False

        # Exact expiration boundary tests (immediately before, at, and after exp)
        with patch("app.services.mcp_middleware_service.time.time", return_value=1000.0):
            boundary_tok = issue_permit_token(
                "stripe_refund", args, str(org_id), "agent-a", workspace_id="ws-1", ttl_seconds=60
            )
        for ts, expected in (
            (1059.0, True),
            (1059.9, True),
            (1060.0, False),
            (1060.001, False),
            (1061.0, False),
        ):
            with patch("app.services.mcp_middleware_service.time.time", return_value=ts):
                ok_b, reason_b, _ = verify_permit_token(
                    boundary_tok, "stripe_refund", args, str(org_id), workspace_id="ws-1"
                )
                assert ok_b is expected, f"at ts={ts} expected {expected}, got {ok_b} ({reason_b})"

        # Atomic consumption & HTTP /v1/mcp/permits/verify reject at exact expiry (now == exp)
        async with AsyncSessionLocal() as db:
            verifier = await mcp_token_service.create_token(
                db,
                CreateAgentTokenRequest(
                    name="Boundary Verifier",
                    agent_id="verifier-boundary",
                    role="developer",
                    allowed_tools=[],
                    scopes=["permits:verify"],
                    organization_id=str(org_id),
                    workspace_id=None,
                ),
            )
        with patch("app.services.mcp_middleware_service.time.time", return_value=1060.0):
            async with AsyncSessionLocal() as db:
                ok_c, _, _ = await consume_permit_and_verify(
                    db, boundary_tok, "stripe_refund", args, str(org_id), workspace_id="ws-1"
                )
                assert ok_c is False
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                vr = await client.post(
                    "/v1/mcp/permits/verify",
                    headers={"X-MCP-Token": verifier.token},
                    json={
                        "permit_token": boundary_tok,
                        "tool_name": "stripe_refund",
                        "arguments": args,
                        "organization_id": str(org_id),
                        "workspace_id": "ws-1",
                    },
                )
                assert vr.status_code == 200
                assert vr.json()["valid"] is False

        # Concurrent replay: exactly ONE succeeds
        async def _consume():
            async with AsyncSessionLocal() as s:
                ok, _, _ = await consume_permit_and_verify(
                    s, live_tok, "stripe_refund", args, str(org_id), workspace_id="ws-1", reject_simulated=True
                )
                return ok

        results = await asyncio.gather(_consume(), _consume())
        assert sorted(results) == [False, True], results

        # Concurrent idempotent execute_mcp_tool: second raises DuplicateExecutionError
        principal = McpPrincipal(
            token_id=str(uuid.uuid4()),
            agent_id="agent-idem",
            role="admin",
            effective_role="admin",
            organization_id=str(org_id),
            workspace_id="default",
            allowed_tools=["*"],
            scopes=["mcp:tools"],
        )
        idem_key = f"idem-{uuid.uuid4().hex}"
        async with AsyncSessionLocal() as s1:
            r1 = await execute_mcp_tool(
                "context_trust_check_conflicts",
                {"claim_text": "test policy"},
                s1,
                principal=principal,
                idempotency_key=idem_key,
            )
            assert r1["status"] == "success"
        async with AsyncSessionLocal() as s2:
            with pytest.raises(DuplicateExecutionError):
                await execute_mcp_tool(
                    "context_trust_check_conflicts",
                    {"claim_text": "test policy"},
                    s2,
                    principal=principal,
                    idempotency_key=idem_key,
                )
    finally:
        await _cleanup_orgs([org_id, other_org])
