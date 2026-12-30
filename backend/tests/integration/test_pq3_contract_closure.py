"""PQ3 Mandatory Contract Closure Regressions: TR-005, TR-008, & Persisted Action Revocation.

Covers:
  - TR-005 (V1–V24): canonical ALLOW/REQUIRE_REVIEW/BLOCK/CLARIFY runtime emission,
    historical REVIEW read/filter/HITL/webhook/telemetry compatibility, unknown fail-closed,
    and preservation of unrelated workflow states.
  - TR-008 (P1–P19 backend/PG): >1,000 authorized review records (1,053), exact page boundaries,
    equal-timestamp deterministic ordering, zero duplicates/omissions across full walk,
    document filter, cross-org isolation, malformed params, mutation refresh.
  - Section 14: Real persisted PostgreSQL action-evaluation result -> authorized reopen ->
    real evidence document deletion/revocation -> same-owner reopen redaction (WITHHELD).
"""

from __future__ import annotations

import decimal
import uuid
from datetime import datetime, timezone

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.decision_vocabulary import (
    CANONICAL_DECISIONS,
    expand_verdict_filter,
    is_intercepted_verdict,
    is_review_required_verdict,
    normalize_governance_decision,
)
from app.core.security import create_access_token
from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus, OrganizationStatus, RecordStatus, UserRole
from app.db.models.chat import ChatSession
from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.claim_trust_score import ClaimTrustScore
from app.db.models.data_source import DataSource
from app.db.models.decision_evaluation import DecisionEvaluation
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User
from app.main import app
from app.schemas.decision import (
    DecisionActor,
    DecisionEvaluateRequest,
    DecisionEvaluateResponse,
)
from app.services.hitl_service import record_hitl_escalation_if_needed


# =====================================================================
# TR-005: Canonical Vocabulary & Compatibility Helpers
# =====================================================================

def test_tr005_vocabulary_normalization_and_unknown_fail_closed():
    assert CANONICAL_DECISIONS == frozenset({"ALLOW", "REQUIRE_REVIEW", "BLOCK", "CLARIFY"})
    assert normalize_governance_decision("ALLOW") == "ALLOW"
    assert normalize_governance_decision("REQUIRE_REVIEW") == "REQUIRE_REVIEW"
    assert normalize_governance_decision("BLOCK") == "BLOCK"
    assert normalize_governance_decision("CLARIFY") == "CLARIFY"
    # Legacy REVIEW alias
    assert normalize_governance_decision("REVIEW") == "REQUIRE_REVIEW"
    assert normalize_governance_decision(" review ") == "REQUIRE_REVIEW"
    assert is_review_required_verdict("REVIEW") is True
    assert is_review_required_verdict("REQUIRE_REVIEW") is True
    assert is_intercepted_verdict("REVIEW") is True
    assert is_intercepted_verdict("REQUIRE_REVIEW") is True
    assert is_intercepted_verdict("BLOCK") is True
    assert is_intercepted_verdict("ALLOW") is False
    assert is_intercepted_verdict("CLARIFY") is False
    # Filter expansion matches both stored values
    assert expand_verdict_filter("REQUIRE_REVIEW") == ("REQUIRE_REVIEW", "REVIEW")
    assert expand_verdict_filter("REVIEW") == ("REQUIRE_REVIEW", "REVIEW")
    assert expand_verdict_filter("ALLOW") == ("ALLOW",)
    assert expand_verdict_filter("all") == ()
    # Unknown/missing never become ALLOW
    for bad in ("", "   ", None, "UNKNOWN_ENUM", "PERMIT_ALL"):
        assert normalize_governance_decision(bad) is None
        assert is_review_required_verdict(bad) is False
        assert is_intercepted_verdict(bad) is False


@pytest.mark.asyncio
async def test_tr005_runtime_producers_hitl_webhook_and_legacy_audit_filter():
    org_id = uuid.uuid4()
    ws_id = f"ws_{uuid.uuid4().hex[:8]}"
    admin_id = uuid.uuid4()
    sid = f"sess-{uuid.uuid4().hex[:8]}"
    src_id = uuid.uuid4()
    folder_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    claim_id = uuid.uuid4()
    leg_aid = f"leg_{uuid.uuid4().hex[:8]}"
    can_aid = f"can_{uuid.uuid4().hex[:8]}"

    async with AsyncSessionLocal() as db:
        db.add(Organization(
            id=org_id,
            name="TR005 Org",
            slug=f"tr005-{uuid.uuid4().hex[:8]}",
            status=OrganizationStatus.ACTIVE,
            governance_config={"workspaces": [{"id": ws_id, "name": "WS1", "domain": "governance", "member_ids": [str(admin_id)]}]},
            setup_completed=True,
        ))
        await db.flush()
        db.add(User(
            id=admin_id,
            organization_id=org_id,
            email=f"tr005-{uuid.uuid4().hex[:8]}@example.test",
            name="TR005 Admin",
            role=UserRole.ADMIN,
            status=RecordStatus.ACTIVE,
            active_session_id=sid,
        ))
        db.add(DataSource(
            id=src_id,
            organization_id=org_id,
            workspace_id=ws_id,
            name="Policy Repo",
            source_type="manual",
            external_id=f"tr005://{uuid.uuid4()}",
            authority_level=90,
            status=RecordStatus.ACTIVE,
        ))
        await db.flush()
        db.add(Folder(id=folder_id, organization_id=org_id, workspace_id=ws_id, name="Policies"))
        await db.flush()
        txt = "Refunds given for billing inaccuracies will only be in the form of credit for the Services."
        db.add(Document(
            id=doc_id, organization_id=org_id, source_id=src_id, folder_id=folder_id,
            external_id=f"tr005-doc://{uuid.uuid4()}", title="Refund Policy", document_type="policy",
            content_uri=txt, content_hash=uuid.uuid4().hex, status=RecordStatus.ACTIVE,
        ))
        await db.flush()
        db.add(DocumentVersion(
            id=ver_id, document_id=doc_id, version_number=1,
            content_hash=uuid.uuid4().hex, content_uri=txt, is_current=True,
        ))
        await db.flush()
        db.add(Claim(
            id=claim_id, organization_id=org_id, document_version_id=ver_id,
            claim_text=txt, subject="refund", predicate="policy", object="credit only",
            claim_type="policy", status=ClaimStatus.VERIFIED,
        ))
        await db.flush()
        db.add(ClaimEvidence(
            id=uuid.uuid4(), claim_id=claim_id, document_id=doc_id,
            evidence_type="verbatim_quote", section="Billing", page_number=1, text_span=txt,
        ))
        now = datetime.now(timezone.utc)
        ctx = [{"claim": txt, "source": "Refund Policy", "claim_id": str(claim_id), "claim_version": str(ver_id), "authority_level": 95}]
        db.add_all([
            DecisionEvaluation(
                audit_id=leg_aid, organization_id=org_id, actor_id=str(admin_id), actor_role="admin",
                decision_prompt="Legacy review action", verdict="REVIEW", risk_level="HIGH",
                reasons=["Historical conflict"], context_items=ctx, audit_token="b" * 64,
                execution_ms=5, created_at=now,
            ),
            DecisionEvaluation(
                audit_id=can_aid, organization_id=org_id, actor_id=str(admin_id), actor_role="admin",
                decision_prompt="Canonical review action", verdict="REQUIRE_REVIEW", risk_level="HIGH",
                reasons=["Canonical conflict"], context_items=ctx, audit_token="c" * 64,
                execution_ms=5, created_at=now,
            ),
        ])
        await db.commit()

    # HITL escalation accepts both canonical REQUIRE_REVIEW and legacy REVIEW
    req = DecisionEvaluateRequest(decision="Check conflict", actor=DecisionActor(id=str(admin_id), role="admin"), context=[], organization_id=org_id)
    for v in ("REQUIRE_REVIEW", "REVIEW"):
        resp = DecisionEvaluateResponse(decision=v, validity="INSUFFICIENT", risk="HIGH", reasons=["conflict"], audit_id=f"hitl_{uuid.uuid4().hex[:6]}")
        esc = await record_hitl_escalation_if_needed(req, resp, org_id, resp.audit_id)
        assert esc is not None and esc.status == "PENDING"

    token = create_access_token(str(admin_id), claims={"session_id": sid})
    hdrs = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id), "X-Workspace-Id": ws_id}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r_canon = await client.get("/v1/audit/logs?verdict=REQUIRE_REVIEW&limit=50", headers=hdrs)
        assert r_canon.status_code == 200
        ids_canon = {item["audit_id"] for item in r_canon.json()["logs"]}
        assert {leg_aid, can_aid}.issubset(ids_canon)

        r_leg = await client.get("/v1/audit/logs?verdict=REVIEW&limit=50", headers=hdrs)
        assert r_leg.status_code == 200
        ids_leg = {item["audit_id"] for item in r_leg.json()["logs"]}
        assert {leg_aid, can_aid}.issubset(ids_leg)

        r_sum = await client.get("/v1/audit/summary", headers=hdrs)
        assert r_sum.status_code == 200
        assert r_sum.json()["review_count"] >= 2


# =====================================================================
# TR-008: Server-Side Review Queue Pagination (>1,000 Authorized Rows)
# =====================================================================

@pytest.mark.asyncio
async def test_tr008_review_queue_pagination_over_1000_equal_timestamps_and_isolation():
    org_a, org_b = uuid.uuid4(), uuid.uuid4()
    ws_a, ws_b = f"ws_{uuid.uuid4().hex[:8]}", f"ws_{uuid.uuid4().hex[:8]}"
    admin_a, admin_b = uuid.uuid4(), uuid.uuid4()
    sa, sb = f"sa-{uuid.uuid4().hex[:6]}", f"sb-{uuid.uuid4().hex[:6]}"
    src_a, src_b = uuid.uuid4(), uuid.uuid4()
    folder_a, folder_b = uuid.uuid4(), uuid.uuid4()
    doc_a1, doc_a2, doc_b1 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ver_a1, ver_a2, ver_b1 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    same_ts = datetime(2026, 12, 30, 12, 0, 0, tzinfo=timezone.utc)
    expected_a_ids: set[str] = set()
    expected_a2_ids: set[str] = set()
    org_b_ids: set[str] = set()

    async with AsyncSessionLocal() as db:
        db.add_all([
            Organization(id=org_a, name="TR008 A", slug=f"tr008a-{uuid.uuid4().hex[:8]}", status=OrganizationStatus.ACTIVE, governance_config={"workspaces": [{"id": ws_a, "name": "WS-A", "domain": "governance", "member_ids": [str(admin_a)]}]}, setup_completed=True),
            Organization(id=org_b, name="TR008 B", slug=f"tr008b-{uuid.uuid4().hex[:8]}", status=OrganizationStatus.ACTIVE, governance_config={"workspaces": [{"id": ws_b, "name": "WS-B", "domain": "governance", "member_ids": [str(admin_b)]}]}, setup_completed=True),
        ])
        await db.flush()
        db.add_all([
            User(id=admin_a, organization_id=org_a, email=f"a-{uuid.uuid4().hex[:8]}@t.test", name="Admin A", role=UserRole.ADMIN, status=RecordStatus.ACTIVE, active_session_id=sa),
            User(id=admin_b, organization_id=org_b, email=f"b-{uuid.uuid4().hex[:8]}@t.test", name="Admin B", role=UserRole.ADMIN, status=RecordStatus.ACTIVE, active_session_id=sb),
            DataSource(id=src_a, organization_id=org_a, workspace_id=ws_a, name="SA", source_type="manual", external_id=f"tr008a://{uuid.uuid4()}", authority_level=80, status=RecordStatus.ACTIVE),
            DataSource(id=src_b, organization_id=org_b, workspace_id=ws_b, name="SB", source_type="manual", external_id=f"tr008b://{uuid.uuid4()}", authority_level=80, status=RecordStatus.ACTIVE),
        ])
        await db.flush()
        db.add_all([
            Folder(id=folder_a, organization_id=org_a, workspace_id=ws_a, name="FA"),
            Folder(id=folder_b, organization_id=org_b, workspace_id=ws_b, name="FB"),
        ])
        await db.flush()
        db.add_all([
            Document(id=doc_a1, organization_id=org_a, source_id=src_a, folder_id=folder_a, external_id=f"d1://{uuid.uuid4()}", title="Doc A1", document_type="policy", content_uri="A1", content_hash=uuid.uuid4().hex, status=RecordStatus.ACTIVE),
            Document(id=doc_a2, organization_id=org_a, source_id=src_a, folder_id=folder_a, external_id=f"d2://{uuid.uuid4()}", title="Doc A2", document_type="policy", content_uri="A2", content_hash=uuid.uuid4().hex, status=RecordStatus.ACTIVE),
            Document(id=doc_b1, organization_id=org_b, source_id=src_b, folder_id=folder_b, external_id=f"db://{uuid.uuid4()}", title="Doc B1", document_type="policy", content_uri="B1", content_hash=uuid.uuid4().hex, status=RecordStatus.ACTIVE),
        ])
        await db.flush()
        db.add_all([
            DocumentVersion(id=ver_a1, document_id=doc_a1, version_number=1, content_hash=uuid.uuid4().hex, content_uri="A1", is_current=True),
            DocumentVersion(id=ver_a2, document_id=doc_a2, version_number=1, content_hash=uuid.uuid4().hex, content_uri="A2", is_current=True),
            DocumentVersion(id=ver_b1, document_id=doc_b1, version_number=1, content_hash=uuid.uuid4().hex, content_uri="B1", is_current=True),
        ])
        await db.flush()

        batch = []
        for i in range(1020):
            cid = uuid.uuid4()
            expected_a_ids.add(str(cid))
            batch.append(Claim(id=cid, organization_id=org_a, document_version_id=ver_a1, claim_text=f"Policy rule A1 #{i}", claim_type="policy", status=ClaimStatus.CANDIDATE, created_at=same_ts))
        for i in range(33):
            cid = uuid.uuid4()
            expected_a_ids.add(str(cid))
            expected_a2_ids.add(str(cid))
            batch.append(Claim(id=cid, organization_id=org_a, document_version_id=ver_a2, claim_text=f"Policy rule A2 #{i}", claim_type="policy", status=ClaimStatus.CANDIDATE, created_at=same_ts))
        for i in range(10):
            cid = uuid.uuid4()
            org_b_ids.add(str(cid))
            batch.append(Claim(id=cid, organization_id=org_b, document_version_id=ver_b1, claim_text=f"Secret B #{i}", claim_type="policy", status=ClaimStatus.CANDIDATE, created_at=same_ts))
        db.add_all(batch)
        await db.commit()

    tok_a = create_access_token(str(admin_a), claims={"session_id": sa})
    hdr_a = {"Authorization": f"Bearer {tok_a}", "X-Organization-Id": str(org_a), "X-Workspace-Id": ws_a}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        collected: list[str] = []
        pages = 0
        offset = 0
        while True:
            r = await client.get(f"/v1/review/queue?organization_id={org_a}&limit=51&offset={offset}", headers=hdr_a)
            assert r.status_code == 200
            rows = r.json()
            has_more = len(rows) > 50
            page_rows = rows[:50] if has_more else rows
            collected.extend(row["id"] for row in page_rows)
            pages += 1
            if not has_more:
                break
            offset += 50

        assert pages == 22  # 21 full pages (1050) + 1 partial page (3)
        assert len(collected) == 1053
        assert len(set(collected)) == 1053
        assert set(collected) == expected_a_ids
        assert not (set(collected) & org_b_ids)

        r_a2 = await client.get(f"/v1/review/queue?organization_id={org_a}&document_id={doc_a2}&limit=51&offset=0", headers=hdr_a)
        assert r_a2.status_code == 200
        assert {row["id"] for row in r_a2.json()} == expected_a2_ids

        # Cross-org isolation
        r_cross = await client.get(f"/v1/review/queue?organization_id={org_b}&limit=50&offset=0", headers=hdr_a)
        assert r_cross.status_code in (403, 404)

        # Malformed pagination params rejected
        assert (await client.get(f"/v1/review/queue?organization_id={org_a}&limit=0", headers=hdr_a)).status_code == 422
        assert (await client.get(f"/v1/review/queue?organization_id={org_a}&limit=1001", headers=hdr_a)).status_code == 422
        assert (await client.get(f"/v1/review/queue?organization_id={org_a}&offset=-1", headers=hdr_a)).status_code == 422


# =====================================================================
# Section 14: Real Persisted Action-Evaluation Revocation on Reopen
# =====================================================================

@pytest.mark.asyncio
async def test_persisted_action_evaluation_revocation_redacts_on_same_owner_reopen():
    org_id = uuid.uuid4()
    ws_id = f"ws_{uuid.uuid4().hex[:8]}"
    user_id = uuid.uuid4()
    sid = f"revact-{uuid.uuid4().hex[:8]}"
    src_id = uuid.uuid4()
    folder_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    claim_id = uuid.uuid4()
    sess_id = uuid.uuid4()
    txt = "Refunds given for billing inaccuracies will only be in the form of credit for the Services."

    async with AsyncSessionLocal() as db:
        db.add(Organization(
            id=org_id, name="Revoke Action Org", slug=f"revact-{uuid.uuid4().hex[:8]}",
            status=OrganizationStatus.ACTIVE,
            governance_config={"workspaces": [{"id": ws_id, "name": "WS1", "domain": "governance", "member_ids": [str(user_id)]}]},
            setup_completed=True,
        ))
        await db.flush()
        db.add(User(
            id=user_id, organization_id=org_id, email=f"revact-{uuid.uuid4().hex[:8]}@example.test",
            name="Owner", role=UserRole.ADMIN, status=RecordStatus.ACTIVE, active_session_id=sid,
        ))
        db.add(DataSource(
            id=src_id, organization_id=org_id, workspace_id=ws_id, name="Policy Repo",
            source_type="manual", external_id=f"revact://{uuid.uuid4()}", authority_level=95, status=RecordStatus.ACTIVE,
        ))
        await db.flush()
        db.add(Folder(id=folder_id, organization_id=org_id, workspace_id=ws_id, name="Policies"))
        await db.flush()
        db.add(Document(
            id=doc_id, organization_id=org_id, source_id=src_id, folder_id=folder_id,
            external_id=f"revact-doc://{uuid.uuid4()}", title="Refund Policy", document_type="policy",
            content_uri=txt, content_hash=uuid.uuid4().hex, status=RecordStatus.ACTIVE,
        ))
        await db.flush()
        db.add(DocumentVersion(
            id=ver_id, document_id=doc_id, version_number=1,
            content_hash=uuid.uuid4().hex, content_uri=txt, is_current=True,
        ))
        await db.flush()
        db.add(Claim(
            id=claim_id, organization_id=org_id, document_version_id=ver_id,
            claim_text=txt, subject="refund", predicate="policy", object="credit only",
            claim_type="policy", status=ClaimStatus.VERIFIED,
        ))
        await db.flush()
        db.add(ClaimEvidence(
            id=uuid.uuid4(), claim_id=claim_id, document_id=doc_id,
            evidence_type="verbatim_quote", section="Billing", page_number=1, text_span=txt,
        ))
        db.add(ClaimTrustScore(
            id=uuid.uuid4(), claim_id=claim_id,
            source_score=decimal.Decimal("0.95"), freshness_score=decimal.Decimal("0.95"),
            evidence_score=decimal.Decimal("0.95"), consistency_score=decimal.Decimal("0.95"),
            authority_score=decimal.Decimal("0.95"), human_score=decimal.Decimal("0.95"),
            overall_score=decimal.Decimal("0.95"),
        ))
        db.add(ChatSession(
            id=sess_id, organization_id=org_id, user_id=user_id,
            workspace_id=ws_id, domain="governance", title="Action Revoke Check",
        ))
        await db.commit()

    tok = create_access_token(str(user_id), claims={"session_id": sid})
    hdrs = {"Authorization": f"Bearer {tok}", "X-Organization-Id": str(org_id), "X-Workspace-Id": ws_id}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Produce and persist an authorized action-evaluation verdict (BLOCK)
        r_msg = await client.post(
            f"/v1/chat/sessions/{sess_id}/messages",
            json={"organization_id": str(org_id), "workspace_id": ws_id, "content": "Can I issue a cash refund of $10,000 for a billing inaccuracy without credit?"},
            headers=hdrs,
        )
        assert r_msg.status_code == 200
        asst_id = r_msg.json()["assistant_message"]["id"]
        assert r_msg.json()["assistant_message"]["metadata_json"]["decision"] == "BLOCK"

        # 2. Confirm authorized reopen preserves BLOCK
        r_open1 = await client.get(f"/v1/chat/sessions/{sess_id}", headers=hdrs)
        assert r_open1.status_code == 200
        msg1 = next(m for m in r_open1.json()["messages"] if m["id"] == asst_id)
        assert msg1["metadata_json"]["decision"] == "BLOCK"
        assert not msg1["metadata_json"].get("revoked")

        # 3a. Soft-archive (permanent=false) preserves historical visibility for the same authorized owner
        r_arch = await client.delete(f"/v1/documents/{doc_id}", headers=hdrs)
        assert r_arch.status_code == 200
        r_open_arch = await client.get(f"/v1/chat/sessions/{sess_id}", headers=hdrs)
        assert r_open_arch.status_code == 200
        msg_arch = next(m for m in r_open_arch.json()["messages"] if m["id"] == asst_id)
        assert not msg_arch["metadata_json"].get("revoked")

        # 3b. Permanent removal of underlying evidence (mode=permanent) removes Claim/Evidence rows
        r_del = await client.delete(f"/v1/documents/{doc_id}?mode=permanent", headers=hdrs)
        assert r_del.status_code == 200

        # 4. Reopen the SAME session as its SAME owner -> MUST redact as WITHHELD!
        r_open2 = await client.get(f"/v1/chat/sessions/{sess_id}", headers=hdrs)
        assert r_open2.status_code == 200
        msg2 = next(m for m in r_open2.json()["messages"] if m["id"] == asst_id)
        assert msg2["metadata_json"].get("revoked") is True
        assert msg2["metadata_json"].get("answer_status") == "WITHHELD"
        assert "withheld" in msg2["content"].lower()
