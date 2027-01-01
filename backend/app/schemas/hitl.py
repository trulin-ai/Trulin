from datetime import datetime
from typing import Any, List, Optional
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field


class HitlEscalationResponse(BaseModel):
    id: UUID
    organization_id: UUID
    workspace_id: Optional[str] = None
    requesting_token_id: Optional[UUID] = None
    requested_by_user_id: Optional[UUID] = None
    audit_id: str
    decision_id: Optional[str] = None
    actor_id: str
    actor_role: str
    action_prompt: str
    tool_name: Optional[str] = None
    target_resource: Optional[str] = None
    args_hash: Optional[str] = None
    policy_digest: Optional[str] = None
    evidence_digest: Optional[str] = None
    binding_complete: bool = False
    reasons: List[str] = Field(default_factory=list)
    category: str = "Operational Triage"
    liability_prevented_usd: float = 0.0
    status: str = "PENDING"  # "PENDING" | "APPROVED" | "REJECTED" | "EXPIRED" | "REVOKED"
    suggested_action: Optional[str] = None
    expires_at: Optional[datetime] = None
    resolved_by_user_id: Optional[UUID] = None
    resolved_by_name: Optional[str] = None
    resolved_by_role: Optional[str] = None
    resolution_decision: Optional[str] = None  # "APPROVE" | "REJECT"
    resolution_notes: Optional[str] = None
    resolved_at: Optional[datetime] = None
    revoked_by_user_id: Optional[UUID] = None
    revoked_at: Optional[datetime] = None
    revocation_reason: Optional[str] = None
    consumed_at: Optional[datetime] = None
    consumed_permit_jti: Optional[str] = None
    execution_status: str = "NOT_EXECUTED"  # "NOT_EXECUTED" | "PERMIT_CONSUMED"
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class HitlResolveRequest(BaseModel):
    decision: str = Field(..., description="'APPROVE' (override & proceed) or 'REJECT' (block action)")
    notes: Optional[str] = Field(None, description="Auditor justification and sign-off rationale")
    suggested_action: Optional[str] = Field(None, description="Corrective action recommendation or instructions")


class HitlRevokeRequest(BaseModel):
    reason: Optional[str] = Field(None, description="Operator rationale for revoking this approval")


class HitlIssuePermitRequest(BaseModel):
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    target_resource: Optional[str] = None
    policy_digest: Optional[str] = None
    evidence_digest: Optional[str] = None
    ttl_seconds: Optional[int] = Field(default=None, ge=1, le=300)


class HitlIssuePermitResponse(BaseModel):
    approval_id: UUID
    permit_token: str
    jti: str
    expires_at: datetime
    execution_status: str = "PERMIT_ISSUED_NOT_EXECUTED"


class HitlSummaryResponse(BaseModel):
    total_count: int
    pending_count: int
    approved_count: int
    rejected_count: int
    expired_count: int = 0
    revoked_count: int = 0
    total_liability_prevented_usd: float
    adjudication_coverage_rate: float = Field(
        ...,
        description=(
            "Percentage of escalations within the authorized scope that have been resolved "
            "((approved_count + rejected_count) / total_count * 100.0; 0.0 when total_count is 0). "
            "This is an operational adjudication coverage ratio and does not certify EU AI Act "
            "or other regulatory compliance."
        ),
    )
