"""
Phase 0 Fixed Seed Corpus with pinned document, version, claim, modality,
temporal validity, and workspace metadata for reproducible evaluation.
"""

from datetime import datetime, timedelta, timezone
import decimal
from types import SimpleNamespace
import uuid

from app.db.enums import ClaimStatus

ORG_A_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
WS_SECURITY_ID = "ws_security_001"
WS_RETAIL_ID = "ws_retail_001"
WS_HR_ID = "ws_hr_001"

_NOW = datetime.now(timezone.utc)


def _pinned_claim(
    *,
    claim_id: str,
    doc_id: str,
    doc_title: str,
    doc_version: str,
    claim_text: str,
    source_span: str,
    claim_type: str,
    modality: str,
    subject: str,
    workspace_id: str,
    valid_from: datetime | None = None,
    valid_until: datetime | None = None,
    section: str = "1.0",
    trust_score: str = "0.9600",
):
    doc_uuid = uuid.UUID(doc_id)
    doc = SimpleNamespace(
        id=doc_uuid,
        title=doc_title,
        version=doc_version,
        folder=None,
        source_type="policy",
        workspace_id=workspace_id,
    )
    ev = SimpleNamespace(
        document_id=doc_uuid,
        section=section,
        page=1,
        page_number=1,
        text_span=source_span,
        verbatim_quote=source_span,
        document=doc,
    )
    return SimpleNamespace(
        id=uuid.UUID(claim_id),
        claim_id_str=claim_id,
        document_id=doc_uuid,
        document_version=doc_version,
        claim_text=claim_text,
        canonical_text=claim_text,
        source_span=source_span,
        subject=subject,
        predicate="must" if modality in ("MUST", "CANNOT") else modality.lower(),
        object=claim_text,
        object_value=claim_text,
        modality=modality,
        polarity="negative" if modality == "CANNOT" else "positive",
        condition=None,
        exception_clause=None,
        scope=workspace_id,
        content_role="rule",
        domain=workspace_id,
        claim_type=claim_type,
        is_canonical=True,
        trust_score=float(trust_score),
        status=ClaimStatus.ACTIVE,
        review_status="approved",
        certification_tier="AUTOMATED_CERTIFIED",
        human_approved=True,
        organization_id=ORG_A_ID,
        workspace_id=workspace_id,
        valid_from=valid_from,
        valid_until=valid_until,
        validity_records=(
            [SimpleNamespace(valid_from=valid_from, valid_until=valid_until)]
            if (valid_from or valid_until)
            else []
        ),
        trust_scores=[SimpleNamespace(overall_score=decimal.Decimal(trust_score))],
        embedding=[1.0, 0.0, 0.0, 0.0],
        embedding_model="nomic-embed-text",
        embedding_dim=4,
        evidence=[ev],
    )


def build_seed_corpus() -> list[SimpleNamespace]:
    """Returns the 11+ pinned seed corpus claims for Phase 0 baseline evaluation."""
    return [
        # 1. VPN policy requiring VPN on public Wi-Fi
        _pinned_claim(
            claim_id="00000000-0000-0000-0000-000000000101",
            doc_id="10000000-0000-0000-0000-000000000001",
            doc_title="Remote Access Security Policy",
            doc_version="2.0",
            claim_text="Remote employees must not work from public Wi-Fi without an active corporate VPN.",
            source_span="Remote employees must not work from public Wi-Fi without an active corporate VPN.",
            claim_type="rule",
            modality="CANNOT",
            subject="Remote Employees",
            workspace_id=WS_SECURITY_ID,
            section="4.2",
        ),
        # 2. VPN policy with managed-device exception
        _pinned_claim(
            claim_id="00000000-0000-0000-0000-000000000102",
            doc_id="10000000-0000-0000-0000-000000000001",
            doc_title="Remote Access Security Policy",
            doc_version="2.0",
            claim_text="Contractors may access corporate portals from managed devices using corporate VPN, unless explicitly exempted by SecOps.",
            source_span="Contractors may access corporate portals from managed devices using corporate VPN, unless explicitly exempted by SecOps.",
            claim_type="rule",
            modality="MAY",
            subject="Contractors",
            workspace_id=WS_SECURITY_ID,
            section="4.3",
        ),
        # 3. VPN session timeout (trap: must NOT return refund window!)
        _pinned_claim(
            claim_id="00000000-0000-0000-0000-000000000103",
            doc_id="10000000-0000-0000-0000-000000000001",
            doc_title="Remote Access Security Policy",
            doc_version="2.0",
            claim_text="The corporate VPN session timeout is 8 hours of continuous connection.",
            source_span="The corporate VPN session timeout is 8 hours of continuous connection.",
            claim_type="rule",
            modality="IS",
            subject="VPN Session Timeout",
            workspace_id=WS_SECURITY_ID,
            section="4.5",
        ),
        # 4. Claim typed 'security' (claim-type retrieval test)
        _pinned_claim(
            claim_id="00000000-0000-0000-0000-000000000104",
            doc_id="10000000-0000-0000-0000-000000000002",
            doc_title="Endpoint Security Standard",
            doc_version="1.4",
            claim_text="All corporate VPN endpoints must enforce multi-factor authentication prior to tunnel establishment.",
            source_span="All corporate VPN endpoints must enforce multi-factor authentication prior to tunnel establishment.",
            claim_type="security",
            modality="MUST",
            subject="VPN Endpoints",
            workspace_id=WS_SECURITY_ID,
            section="2.1",
        ),
        # 5. Expired policy (temporal filtering test)
        _pinned_claim(
            claim_id="00000000-0000-0000-0000-000000000105",
            doc_id="10000000-0000-0000-0000-000000000003",
            doc_title="Legacy VPN Policy 2022",
            doc_version="1.0",
            claim_text="Legacy VPN tokens remain valid for 30 days without MFA.",
            source_span="Legacy VPN tokens remain valid for 30 days without MFA.",
            claim_type="rule",
            modality="MAY",
            subject="Legacy VPN",
            workspace_id=WS_SECURITY_ID,
            valid_until=_NOW - timedelta(days=30),
            section="1.2",
        ),
        # 6. Future-effective policy (temporal filtering test)
        _pinned_claim(
            claim_id="00000000-0000-0000-0000-000000000106",
            doc_id="10000000-0000-0000-0000-000000000004",
            doc_title="2027 Zero Trust Draft",
            doc_version="3.0",
            claim_text="All VPN gateways will be decommissioned in favor of Zero Trust proxy.",
            source_span="All VPN gateways will be decommissioned in favor of Zero Trust proxy.",
            claim_type="rule",
            modality="MUST",
            subject="VPN Gateways",
            workspace_id=WS_SECURITY_ID,
            valid_from=_NOW + timedelta(days=60),
            section="1.0",
        ),
        # 7. Firewall approval matrix
        _pinned_claim(
            claim_id="00000000-0000-0000-0000-000000000107",
            doc_id="10000000-0000-0000-0000-000000000005",
            doc_title="Network Firewall Standard",
            doc_version="2.1",
            claim_text="Production ingress firewall exceptions must be approved by the CISO and Change Advisory Board.",
            source_span="Production ingress firewall exceptions must be approved by the CISO and Change Advisory Board.",
            claim_type="rule",
            modality="MUST",
            subject="Firewall Exceptions",
            workspace_id=WS_SECURITY_ID,
            section="5.1",
        ),
        # 8. Supplier assessment policy
        _pinned_claim(
            claim_id="00000000-0000-0000-0000-000000000108",
            doc_id="10000000-0000-0000-0000-000000000006",
            doc_title="Supplier Governance Policy",
            doc_version="1.2",
            claim_text="Suppliers are required to complete an annual self-assessment questionnaire conducted by a qualified third party.",
            source_span="Suppliers are required to complete an annual self-assessment questionnaire conducted by a qualified third party.",
            claim_type="rule",
            modality="MUST",
            subject="Suppliers",
            workspace_id=WS_SECURITY_ID,
            section="3.4",
        ),
        # 9. Refund-only corpus item
        _pinned_claim(
            claim_id="00000000-0000-0000-0000-000000000109",
            doc_id="10000000-0000-0000-0000-000000000007",
            doc_title="Microsoft Store Refund Policy",
            doc_version="1.0",
            claim_text="Microsoft Store digital purchases may be returned for a refund within 14 days of purchase.",
            source_span="Microsoft Store digital purchases may be returned for a refund within 14 days of purchase.",
            claim_type="rule",
            modality="MAY",
            subject="Digital Purchases",
            workspace_id=WS_RETAIL_ID,
            section="2.0",
        ),
        # 10. Malformed PDF excerpt
        _pinned_claim(
            claim_id="00000000-0000-0000-0000-000000000110",
            doc_id="10000000-0000-0000-0000-000000000008",
            doc_title="Human Rights Transparency Report",
            doc_version="2025",
            claim_text="Employees can also make a distributed to workers in a simple and report through managers, HR Business comprehensible language workers can Partners, the Global Compliance and understand.",
            source_span="Employees can also make a distributed to workers in a simple and report through managers, HR Business comprehensible language workers can Partners, the Global Compliance and understand.",
            claim_type="rule",
            modality="MAY",
            subject="Employees",
            workspace_id=WS_HR_ID,
            section="7.1",
        ),
        # 11. Data transfer rule (trap: must NOT return canned license-transfer text!)
        _pinned_claim(
            claim_id="00000000-0000-0000-0000-000000000111",
            doc_id="10000000-0000-0000-0000-000000000009",
            doc_title="Data Protection Addendum",
            doc_version="2026",
            claim_text="Cross-border customer data transfers must be governed by Standard Contractual Clauses.",
            source_span="Cross-border customer data transfers must be governed by Standard Contractual Clauses.",
            claim_type="rule",
            modality="MUST",
            subject="Data Transfers",
            workspace_id=WS_SECURITY_ID,
            section="8.2",
        ),
    ]
