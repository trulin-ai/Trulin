import pytest
import httpx
from app.main import app
from tests.unit._mcp_seed import create_test_auth_headers

DEMO_ORG_ID = "11111111-1111-1111-1111-111111111111"


@pytest.mark.anyio
async def test_audit_summary_endpoint():
    headers, _ = await create_test_auth_headers()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as client:
        res = await client.get(f"/v1/audit/summary?organization_id={DEMO_ORG_ID}")
        assert res.status_code == 200
        data = res.json()
        assert "total_decisions" in data
        assert "allow_rate_pct" in data
        assert "cryptographic_token_verified" in data
        assert data["cryptographic_token_verified"] is True


@pytest.mark.anyio
async def test_evaluate_and_audit_lineage_flow():
    import uuid
    from sqlalchemy import delete
    from app.db.database import AsyncSessionLocal
    from app.db.enums import ClaimStatus
    from app.db.models.claim import Claim
    from app.db.models.claim_evidence import ClaimEvidence
    from app.db.models.data_source import DataSource
    from app.db.models.document import Document
    from app.db.models.document_version import DocumentVersion
    from app.db.models.folder import Folder

    headers, _ = await create_test_auth_headers()
    org_uuid = uuid.UUID(DEMO_ORG_ID)
    folder_id = uuid.uuid4()
    source_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    claim_id = uuid.uuid4()
    claim_text = "Enterprise refund policy max approval by billing agent is $10,000"
    async with AsyncSessionLocal() as db:
        db.add(Folder(id=folder_id, organization_id=org_uuid, workspace_id="default", name=f"Audit {folder_id.hex[:6]}"))
        db.add(DataSource(id=source_id, organization_id=org_uuid, workspace_id="default", source_type="file", name=f"AuditSrc {source_id.hex[:6]}"))
        await db.flush()
        db.add(Document(id=doc_id, organization_id=org_uuid, folder_id=folder_id, source_id=source_id, title="handbook.pdf"))
        await db.flush()
        db.add(DocumentVersion(id=ver_id, document_id=doc_id, version_number=1, is_current=True))
        await db.flush()
        db.add(
            Claim(
                id=claim_id,
                organization_id=org_uuid,
                document_version_id=ver_id,
                claim_text=claim_text,
                subject="Enterprise refund policy",
                predicate="max_approval_amount",
                object="$10,000",
                claim_type="policy",
                status=ClaimStatus.VERIFIED,
            )
        )
        await db.flush()
        db.add(ClaimEvidence(claim_id=claim_id, document_id=doc_id, evidence_type="text", text_span=claim_text))
        await db.commit()

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as client:
            # 1. Trigger an evaluation via decisions API using explicit server-resolved claim_id
            eval_payload = {
                "decision": "Approve $5,000 enterprise SLA credit refund",
                "actor": {"id": "agent-compliance-qa", "role": "billing_agent"},
                "context": [
                    {
                        "claim_id": str(claim_id),
                        "claim": claim_text,
                        "source": "handbook.pdf",
                    }
                ],
                "organization_id": DEMO_ORG_ID,
            }
            eval_res = await client.post("/v1/decisions/evaluate", json=eval_payload)
            assert eval_res.status_code == 200
            eval_data = eval_res.json()
            assert "decision" in eval_data
            assert eval_data["decision"] in ("ALLOW", "REQUIRE_REVIEW", "REVIEW", "BLOCK")
            assert "audit_token" in eval_data
            assert len(eval_data["audit_token"]) == 64  # SHA-256 hash length

            # 2. Query audit logs list to find the logged evaluation
            logs_res = await client.get(f"/v1/audit/logs?organization_id={DEMO_ORG_ID}&limit=10")
            assert logs_res.status_code == 200
            logs_data = logs_res.json()
            assert logs_data["total"] >= 1
            assert len(logs_data["logs"]) >= 1

            target_log = None
            for log in logs_data["logs"]:
                if log["decision_prompt"] == "Approve $5,000 enterprise SLA credit refund":
                    target_log = log
                    break

            assert target_log is not None
            assert target_log["audit_token"] == eval_data["audit_token"]

            # 3. Query decision lineage by audit_id
            audit_id = target_log["audit_id"]
            lineage_res = await client.get(f"/v1/audit/{audit_id}/lineage")
            assert lineage_res.status_code == 200
            lineage_data = lineage_res.json()
            assert lineage_data["audit_id"] == audit_id
            assert lineage_data["stage_2_evidence"]["total_candidate_claims"] >= 1
            assert "stage_3_contradiction" in lineage_data
            assert lineage_data["stage_4_verdict"]["audit_token"] == eval_data["audit_token"]
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(ClaimEvidence).where(ClaimEvidence.claim_id == claim_id))
            await db.execute(delete(Claim).where(Claim.id == claim_id))
            await db.execute(delete(DocumentVersion).where(DocumentVersion.id == ver_id))
            await db.execute(delete(Document).where(Document.id == doc_id))
            await db.execute(delete(Folder).where(Folder.id == folder_id))
            await db.execute(delete(DataSource).where(DataSource.id == source_id))
            await db.commit()


@pytest.mark.anyio
async def test_audit_export_json_and_csv():
    headers, _ = await create_test_auth_headers()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as client:
        # JSON export
        res_json = await client.get(f"/v1/audit/export?organization_id={DEMO_ORG_ID}&format=json")
        assert res_json.status_code == 200
        assert res_json.headers["content-type"] == "application/json"
        export_data = res_json.json()
        assert "report_metadata" in export_data
        assert "audit_logs" in export_data
        assert export_data["report_metadata"]["compliance_standards"] == [
            "SOC2 Type II", "ISO/IEC 42001 (AI Management System)", "EU AI Act Article 12"
        ]

        # CSV export
        res_csv = await client.get(f"/v1/audit/export?organization_id={DEMO_ORG_ID}&format=csv")
        assert res_csv.status_code == 200
        assert "text/csv" in res_csv.headers["content-type"]
        assert "Audit ID,Timestamp,Actor ID" in res_csv.text
