import uuid
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.db.models.hitl_escalation import HitlEscalation
from app.db.models.user import User
from app.db.models.user_activity import UserActivityLog
from app.schemas.hitl import (
    HitlEscalationResponse,
    HitlResolveRequest,
    HitlSummaryResponse,
)
from app.api.resource_access import active_member, decision_scope, workspace_access, workspace_claim_ids
from app.core.permissions import Permission
from app.db.models.decision_evaluation import DecisionEvaluation


router = APIRouter(prefix="/hitl", tags=["hitl"])


async def _tickets(db, scope):
    visible = await workspace_claim_ids(scope, db)
    audits = select(DecisionEvaluation.audit_id).where(decision_scope(scope, visible))
    return select(HitlEscalation).where(
        HitlEscalation.organization_id == scope[0], HitlEscalation.audit_id.in_(audits)
    )


@router.get("/escalations", response_model=List[HitlEscalationResponse])
async def list_escalations(
    status_filter: Optional[str] = Query(None, alias="status"),
    scope=Depends(workspace_access(Permission.DECISIONS_AUDIT)),
    db: AsyncSession = Depends(get_db),
):
    """Retrieve all human-in-the-loop decision review escalations for the organization."""
    stmt = await _tickets(db, scope)
    if status_filter:
        stmt = stmt.where(HitlEscalation.status == status_filter.upper())
    return (await db.scalars(stmt.order_by(HitlEscalation.created_at.desc()))).all()


@router.get("/summary", response_model=HitlSummaryResponse)
async def get_hitl_summary(
    scope=Depends(workspace_access(Permission.DECISIONS_AUDIT)),
    db: AsyncSession = Depends(get_db),
):
    escalations = (await db.scalars(await _tickets(db, scope))).all()
    total = len(escalations)
    pending = sum(1 for e in escalations if e.status == "PENDING")
    approved = sum(1 for e in escalations if e.status == "APPROVED")
    rejected = sum(1 for e in escalations if e.status == "REJECTED")
    liability = sum(float(e.liability_prevented_usd or 0.0) for e in escalations)

    # Real adjudication coverage rate: resolved / total within authorized scope (not a compliance certification)
    resolved_count = approved + rejected
    adjudication_coverage_rate = round((resolved_count / total) * 100.0, 1) if total > 0 else 0.0

    return HitlSummaryResponse(
        total_count=total,
        pending_count=pending,
        approved_count=approved,
        rejected_count=rejected,
        total_liability_prevented_usd=liability,
        adjudication_coverage_rate=adjudication_coverage_rate,
    )


@router.post("/escalations/{escalation_id}/resolve", response_model=HitlEscalationResponse)
async def resolve_escalation(
    escalation_id: uuid.UUID,
    payload: HitlResolveRequest,
    current_user: User = Depends(active_member),
    scope=Depends(workspace_access(Permission.CONFLICTS_RESOLVE)),
    db: AsyncSession = Depends(get_db),
):
    """Auditor adjudication endpoint to approve (with override) or reject an escalated agent action."""
    decision_clean = payload.decision.upper()
    if decision_clean not in ("APPROVE", "REJECT"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Resolution decision must be either 'APPROVE' or 'REJECT'.",
        )

    resolved_status = "APPROVED" if decision_clean == "APPROVE" else "REJECTED"
    stmt = (await _tickets(db, scope)).where(HitlEscalation.id == escalation_id)
    record = await db.scalar(stmt.with_for_update())
    if record is None:
        raise HTTPException(404, "Escalation not found.")
    if record.status != "PENDING":
        raise HTTPException(409, "Already resolved.")
    # Separation of Duties: an actor cannot approve their own escalated action
    if decision_clean == "APPROVE" and str(record.actor_id) == str(current_user.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Separation of Duties violation: cannot approve your own escalated action.",
        )
    previous_status = record.status
    record.status = resolved_status
    record.resolution_decision = decision_clean
    record.resolution_notes = payload.notes
    if payload.suggested_action:
        record.suggested_action = payload.suggested_action
    record.resolved_by_name = current_user.name
    record.resolved_by_role = current_user.role.value
    record.resolved_at = datetime.now(timezone.utc)
    db.add(
        UserActivityLog(
            organization_id=record.organization_id,
            user_id=current_user.id,
            user_name=current_user.name[:255] if current_user.name else str(current_user.id),
            user_role=current_user.role.value[:50],
            action_type="hitl_escalation:resolved",
            target_type="hitl_escalation",
            target_id=str(record.id),
            target_title=f"HITL Escalation {decision_clean}: {record.audit_id}"[:500],
            domain="HITL",
            details={
                "escalation_id": str(record.id),
                "audit_id": record.audit_id,
                "actor_id": record.actor_id,
                "decision": decision_clean,
                "previous_status": previous_status,
                "new_status": resolved_status,
                "notes": (payload.notes or "")[:500],
            },
        )
    )
    response = HitlEscalationResponse.model_validate(record, from_attributes=True)
    await db.commit()
    return response
