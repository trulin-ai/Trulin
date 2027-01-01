import uuid
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.db.models.decision_evaluation import DecisionEvaluation
from app.decision_engine.evaluator import DecisionEvaluator
from app.schemas.decision import (
    DecisionEvaluateRequest,
    DecisionEvaluateResponse,
    DecisionStreamItemResponse,
)
from app.services.webhook_service import dispatch_decision_event
from app.services.hitl_service import HitlPersistenceError, record_hitl_escalation_if_needed

from app.api.resource_access import active_member, workspace_access, workspace_claim_ids, decision_scope
from app.core.decision_vocabulary import is_intercepted_verdict, is_review_required_verdict
from app.core.permissions import Permission

router = APIRouter(prefix="/decisions", tags=["decisions"])


@router.post("/evaluate", response_model=DecisionEvaluateResponse)
async def evaluate_decision(
    req: DecisionEvaluateRequest,
    background_tasks: BackgroundTasks,
    scope=Depends(workspace_access(Permission.DECISIONS_EVALUATE)),
    actor=Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    """Evaluate an AI agent's intended decision and candidate evidence for validity, risk, and policy compliance."""
    if req.organization_id is not None and req.organization_id != scope[0]:
        raise HTTPException(403, "Organization mismatch.")
    req.organization_id = scope[0]
    req.actor.id, req.actor.role = str(actor.id), actor.role.value
    visible = await workspace_claim_ids(scope, db)
    evaluator = DecisionEvaluator(session=db)
    if req.context:
        try:
            requested = {uuid.UUID(item.claim_id or "") for item in req.context}
        except ValueError:
            raise HTTPException(422, "Explicit claim references required.")
        # Only use server-derived, gate-eligible evidence, never caller text or authority.
        req.context = await evaluator._retrieve_candidate_claims(
            req.decision, scope[0], db, visible, requested
        )
        if {uuid.UUID(item.claim_id) for item in req.context} != requested:
            raise HTTPException(404, "Evidence unavailable.")
    else:
        req.context = await evaluator._retrieve_candidate_claims(req.decision, scope[0], db, visible)

    response = await evaluator.evaluate(req, session=db)

    # D04: Persist Human-in-the-Loop escalation synchronously & fail closed if DB persistence fails.
    if is_review_required_verdict(response.verdict):
        try:
            await record_hitl_escalation_if_needed(
                req=req,
                decision=response,
                organization_id=req.organization_id,
                audit_id=response.audit_id,
                db=db,
                workspace_id=scope[1],
                requested_by_user_id=actor.id,
                tool_name=req.tool_name,
                target_resource=req.target_resource,
                arguments=req.arguments,
            )
        except HitlPersistenceError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Governance escalation persistence unavailable; action cannot be queued for approval.",
            ) from None

    # Dispatch incident alert if action was intercepted by policy gate
    if is_intercepted_verdict(response.verdict):
        background_tasks.add_task(
            dispatch_decision_event,
            req=req,
            decision=response,
            organization_id=req.organization_id,
        )

    return response


@router.get("/stream", response_model=list[DecisionStreamItemResponse])
async def get_decision_stream(
    limit: int = Query(default=20, ge=1, le=100),
    scope=Depends(workspace_access(Permission.DECISIONS_AUDIT)),
    db: AsyncSession = Depends(get_db),
):
    """Fetch the real-time stream of recent agent decisions evaluated by the gateway."""
    stmt = (
        select(DecisionEvaluation)
        .where(decision_scope(scope, await workspace_claim_ids(scope, db)))
        .order_by(DecisionEvaluation.created_at.desc())
        .limit(limit)
    )
    res = await db.execute(stmt)
    records = res.scalars().all()
    return [
        DecisionStreamItemResponse(
            id=r.id,
            audit_id=r.audit_id,
            actor_id=r.actor_id,
            actor_role=r.actor_role,
            decision_prompt=r.decision_prompt,
            verdict=r.verdict,
            risk_level=r.risk_level,
            reasons=r.reasons or [],
            preferred_source=r.preferred_source,
            suggested_action=r.suggested_action,
            audit_token=r.audit_token,
            execution_ms=r.execution_ms,
            created_at=r.created_at,
        )
        for r in records
    ]
