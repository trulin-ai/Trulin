import logging
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.resource_access import active_member, decision_scope, workspace_access, workspace_claim_ids
from app.core.permissions import Permission
from app.db.database import get_db
from app.db.models.decision_evaluation import DecisionEvaluation
from app.db.models.hitl_escalation import HitlEscalation
from app.db.models.mcp import McpAgentToken, McpIssuedPermit
from app.db.models.user import User
from app.db.models.user_activity import UserActivityLog
from app.schemas.hitl import (
    HitlEscalationResponse,
    HitlIssuePermitRequest,
    HitlIssuePermitResponse,
    HitlResolveRequest,
    HitlRevokeRequest,
    HitlSummaryResponse,
)
from app.services.hitl_service import (
    compute_action_args_hash,
    effective_approval_status,
    revalidate_approval_authoritative_state,
    validate_approval_for_authorization,
)
from app.services.mcp_middleware_service import (
    DEFAULT_PERMIT_TTL_SECONDS,
    issue_and_record_permit,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/hitl", tags=["hitl"])


async def _tickets(db: AsyncSession, scope):
    visible = await workspace_claim_ids(scope, db)
    audits = select(DecisionEvaluation.audit_id).where(decision_scope(scope, visible))
    return select(HitlEscalation).where(
        HitlEscalation.organization_id == scope[0],
        or_(
            HitlEscalation.workspace_id == scope[1],
            HitlEscalation.audit_id.in_(audits),
        ),
        or_(
            HitlEscalation.workspace_id.is_(None),
            HitlEscalation.workspace_id == scope[1],
        ),
    )


def _to_escalation_response(record: HitlEscalation, now: Optional[datetime] = None) -> HitlEscalationResponse:
    eff = effective_approval_status(record, now)
    resp = HitlEscalationResponse.model_validate(record, from_attributes=True)
    resp.status = eff
    resp.execution_status = "PERMIT_CONSUMED" if record.consumed_at is not None else "NOT_EXECUTED"
    return resp


async def _is_self_or_agent_owner_approval(
    db: AsyncSession,
    record: HitlEscalation,
    current_user: User,
) -> tuple[bool, str]:
    """
    Separation of Duties (A2, A3, A4):
    - Reject direct self-approval (actor_id == current_user.id).
    - Reject requester self-approval (requested_by_user_id == current_user.id).
    - Reject agent-owner-mediated self-approval when requesting_token_id or matching
      org agent_id token was created by current_user.
    - Fail closed if requesting_token_id is set but cannot be resolved to verify ownership.
    """
    if str(record.actor_id) == str(current_user.id):
        return True, "Separation of Duties violation: cannot approve your own escalated action."
    if record.requested_by_user_id is not None and record.requested_by_user_id == current_user.id:
        return True, "Separation of Duties violation: requester cannot approve their own escalated action."

    if record.requesting_token_id is not None:
        tok = await db.scalar(
            select(McpAgentToken)
            .where(
                McpAgentToken.id == record.requesting_token_id,
                McpAgentToken.organization_id == record.organization_id,
            )
            .with_for_update(read=True)
        )
        if tok is None:
            return True, "Separation of Duties check failed closed: requesting agent token ownership could not be verified."
        if tok.created_by_user_id == current_user.id or tok.created_by == current_user.id:
            return True, "Separation of Duties violation: agent token owner cannot approve actions requested by their agent."
    else:
        owner_tok = await db.scalar(
            select(McpAgentToken.id)
            .where(
                McpAgentToken.organization_id == record.organization_id,
                McpAgentToken.agent_id == record.actor_id,
                or_(
                    McpAgentToken.created_by_user_id == current_user.id,
                    McpAgentToken.created_by == current_user.id,
                ),
            )
            .limit(1)
        )
        if owner_tok is not None:
            return True, "Separation of Duties violation: agent token owner cannot approve actions requested by their agent."

    return False, ""


@router.get("/escalations", response_model=List[HitlEscalationResponse])
async def list_escalations(
    status_filter: Optional[str] = Query(None, alias="status"),
    scope=Depends(workspace_access(Permission.DECISIONS_AUDIT)),
    db: AsyncSession = Depends(get_db),
):
    """Retrieve all durable human-in-the-loop decision review escalations for the authorized workspace."""
    try:
        stmt = await _tickets(db, scope)
        rows = (await db.scalars(stmt.order_by(HitlEscalation.created_at.desc()))).all()
    except SQLAlchemyError:
        logger.error("HITL escalation list failed: database unavailable")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="HITL escalation store is temporarily unavailable.",
        ) from None
    now = datetime.now(timezone.utc)
    items = [_to_escalation_response(r, now) for r in rows]
    if status_filter:
        wanted = status_filter.upper()
        items = [i for i in items if i.status == wanted]
    return items


@router.get("/summary", response_model=HitlSummaryResponse)
async def get_hitl_summary(
    scope=Depends(workspace_access(Permission.DECISIONS_AUDIT)),
    db: AsyncSession = Depends(get_db),
):
    try:
        escalations = (await db.scalars(await _tickets(db, scope))).all()
    except SQLAlchemyError:
        logger.error("HITL summary failed: database unavailable")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="HITL escalation store is temporarily unavailable.",
        ) from None
    now = datetime.now(timezone.utc)
    eff_statuses = [effective_approval_status(e, now) for e in escalations]
    total = len(eff_statuses)
    pending = sum(1 for s in eff_statuses if s == "PENDING")
    approved = sum(1 for s in eff_statuses if s == "APPROVED")
    rejected = sum(1 for s in eff_statuses if s == "REJECTED")
    expired = sum(1 for s in eff_statuses if s == "EXPIRED")
    revoked = sum(1 for s in eff_statuses if s == "REVOKED")
    liability = sum(float(e.liability_prevented_usd or 0.0) for e in escalations)

    resolved_count = approved + rejected
    adjudication_coverage_rate = round((resolved_count / total) * 100.0, 1) if total > 0 else 0.0

    return HitlSummaryResponse(
        total_count=total,
        pending_count=pending,
        approved_count=approved,
        rejected_count=rejected,
        expired_count=expired,
        revoked_count=revoked,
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
    """Auditor adjudication endpoint to approve or reject a durable escalated agent action."""
    decision_clean = payload.decision.upper()
    if decision_clean not in ("APPROVE", "REJECT"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Resolution decision must be either 'APPROVE' or 'REJECT'.",
        )

    now = datetime.now(timezone.utc)
    try:
        stmt = (await _tickets(db, scope)).where(HitlEscalation.id == escalation_id)
        record = await db.scalar(stmt.with_for_update())
        if record is None:
            raise HTTPException(404, "Escalation not found.")

        eff_status = effective_approval_status(record, now)
        if eff_status == "EXPIRED" and record.status == "PENDING":
            record.status = "EXPIRED"
            await db.commit()
            raise HTTPException(status.HTTP_409_CONFLICT, "Approval request has expired.")
        if record.status != "PENDING":
            raise HTTPException(status.HTTP_409_CONFLICT, f"Escalation cannot be resolved from status '{record.status}'.")

        if decision_clean == "APPROVE":
            is_sod_violation, sod_msg = await _is_self_or_agent_owner_approval(db, record, current_user)
            if is_sod_violation:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=sod_msg)

        resolved_status = "APPROVED" if decision_clean == "APPROVE" else "REJECTED"
        previous_status = record.status
        record.status = resolved_status
        record.resolution_decision = decision_clean
        record.resolution_notes = payload.notes
        if payload.suggested_action:
            record.suggested_action = payload.suggested_action
        record.resolved_by_user_id = current_user.id
        record.resolved_by_name = current_user.name
        record.resolved_by_role = current_user.role.value
        record.resolved_at = now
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
                    "workspace_id": record.workspace_id,
                    "decision": decision_clean,
                    "previous_status": previous_status,
                    "new_status": resolved_status,
                    "args_hash": record.args_hash,
                    "notes": (payload.notes or "")[:500],
                },
            )
        )
        response = _to_escalation_response(record, now)
        await db.commit()
        return response
    except HTTPException:
        raise
    except SQLAlchemyError:
        await db.rollback()
        logger.error("HITL escalation resolution failed: database error")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="HITL escalation resolution unavailable; no state change committed.",
        ) from None


@router.post("/escalations/{escalation_id}/revoke", response_model=HitlEscalationResponse)
async def revoke_escalation(
    escalation_id: uuid.UUID,
    payload: HitlRevokeRequest,
    current_user: User = Depends(active_member),
    scope=Depends(workspace_access(Permission.CONFLICTS_RESOLVE)),
    db: AsyncSession = Depends(get_db),
):
    """Revoke a PENDING or APPROVED escalation and cascade revocation to unconsumed linked permits."""
    now = datetime.now(timezone.utc)
    try:
        stmt = (await _tickets(db, scope)).where(HitlEscalation.id == escalation_id)
        record = await db.scalar(stmt.with_for_update())
        if record is None:
            raise HTTPException(404, "Escalation not found.")
        if record.status in ("REJECTED", "EXPIRED", "REVOKED"):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"Escalation in terminal status '{record.status}' cannot be revoked.",
            )

        previous_status = record.status
        record.status = "REVOKED"
        record.revoked_by_user_id = current_user.id
        record.revoked_at = now
        record.revocation_reason = (payload.reason or "Revoked by authorized operator")[:500]

        # Strict lock order: hitl_escalations -> mcp_issued_permits
        await db.execute(
            update(McpIssuedPermit)
            .where(
                McpIssuedPermit.approval_id == record.id,
                McpIssuedPermit.organization_id == record.organization_id,
                McpIssuedPermit.status == "ISSUED",
            )
            .values(
                status="REVOKED",
                revoked_at=now,
                revoked_by_user_id=current_user.id,
                revocation_reason="Linked HITL approval revoked",
            )
        )
        db.add(
            UserActivityLog(
                organization_id=record.organization_id,
                user_id=current_user.id,
                user_name=current_user.name[:255] if current_user.name else str(current_user.id),
                user_role=current_user.role.value[:50],
                action_type="hitl_escalation:revoked",
                target_type="hitl_escalation",
                target_id=str(record.id),
                target_title=f"HITL Escalation REVOKED: {record.audit_id}"[:500],
                domain="HITL",
                details={
                    "escalation_id": str(record.id),
                    "audit_id": record.audit_id,
                    "previous_status": previous_status,
                    "new_status": "REVOKED",
                },
            )
        )
        response = _to_escalation_response(record, now)
        await db.commit()
        return response
    except HTTPException:
        raise
    except SQLAlchemyError:
        await db.rollback()
        logger.error("HITL escalation revocation failed: database error")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="HITL escalation revocation unavailable; no state change committed.",
        ) from None


@router.post("/escalations/{escalation_id}/issue-permit", response_model=HitlIssuePermitResponse)
async def issue_permit_from_approval(
    escalation_id: uuid.UUID,
    payload: HitlIssuePermitRequest,
    current_user: User = Depends(active_member),
    scope=Depends(workspace_access(Permission.DECISIONS_EVALUATE)),
    db: AsyncSession = Depends(get_db),
):
    """
    Issue a short-lived durable execution permit strictly bound to a valid, APPROVED,
    unexpired, unrevoked, unconsumed, binding-complete HITL escalation.
    Does NOT execute the action and does NOT imply customer authorization.
    """
    now = datetime.now(timezone.utc)
    stmt = (await _tickets(db, scope)).where(HitlEscalation.id == escalation_id)
    record = await db.scalar(stmt.with_for_update())
    if record is None:
        raise HTTPException(404, "Escalation not found.")

    # D07C: Fail closed on unbound approvals and NEVER allow caller overrides of
    # authoritative approval binding or policy/evidence state.
    if not record.binding_complete or not record.tool_name or not record.target_resource:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Approval is incomplete or unbound; re-approval with bound tool, target, and arguments is required.",
        )

    auth_ok, auth_reason, live_policy_digest, live_evidence_digest = await revalidate_approval_authoritative_state(
        db, record, lock_for_share=True
    )
    if not auth_ok or not live_policy_digest or not live_evidence_digest:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=auth_reason)

    if payload.policy_digest is not None and payload.policy_digest != live_policy_digest:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Approval policy digest mismatch",
        )
    if payload.evidence_digest is not None and payload.evidence_digest != live_evidence_digest:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Approval evidence digest mismatch",
        )

    args_hash = compute_action_args_hash(payload.arguments)
    ok, reason = validate_approval_for_authorization(
        record,
        organization_id=str(scope[0]),
        workspace_id=scope[1],
        tool_name=payload.tool_name,
        target_resource=payload.target_resource,
        args_hash=args_hash,
        policy_digest=live_policy_digest,
        evidence_digest=live_evidence_digest,
        now=now,
    )
    if not ok:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=reason)

    # Cap permit TTL at remaining approval validity window
    exp = record.expires_at if record.expires_at.tzinfo else record.expires_at.replace(tzinfo=timezone.utc)
    remaining_secs = int((exp - now).total_seconds())
    if remaining_secs <= 0:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Approval has expired")
    requested_ttl = payload.ttl_seconds or DEFAULT_PERMIT_TTL_SECONDS
    effective_ttl = max(1, min(requested_ttl, remaining_secs, 300))

    try:
        permit_token, issued_row = await issue_and_record_permit(
            db=db,
            tool_name=record.tool_name,
            arguments=payload.arguments,
            organization_id=str(record.organization_id),
            actor_id=record.actor_id,
            workspace_id=record.workspace_id,
            policy_decision_id=record.decision_id or record.audit_id,
            target_resource=record.target_resource,
            approval_id=str(record.id),
            policy_digest=live_policy_digest,
            evidence_digest=live_evidence_digest,
            token_id=str(record.requesting_token_id) if record.requesting_token_id else None,
            ttl_seconds=effective_ttl,
            simulated=False,
        )
    except Exception:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Durable permit issuance unavailable.",
        ) from None

    return HitlIssuePermitResponse(
        approval_id=record.id,
        permit_token=permit_token,
        jti=issued_row.jti,
        expires_at=issued_row.expires_at,
        execution_status="PERMIT_ISSUED_NOT_EXECUTED",
    )
