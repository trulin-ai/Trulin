"""Live pilot quality monitoring endpoints."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from uuid import UUID
from app.db.models.claim import Claim
from app.db.models.chat import ChatMessage, ChatSession
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.services.quality_monitor import QualityMonitorService

from app.api.resource_access import active_member, workspace_access, workspace_claim_ids
from app.core.permissions import Permission

router = APIRouter(prefix="/monitoring", tags=["Monitoring"])


class PilotFeedbackRequest(BaseModel):
    feedback_type: str
    organization_id: str
    message_id: Optional[str] = None
    notes: Optional[str] = None


@router.post("/feedback")
async def submit_pilot_feedback(
    payload: PilotFeedbackRequest,
    actor=Depends(active_member),
    scope=Depends(workspace_access(Permission.CLAIMS_READ)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Record structured pilot user feedback (helpful, incorrect, incomplete, wrong_source, should_have_abstained, should_have_answered)."""
    if payload.organization_id != str(scope[0]):
        raise HTTPException(403, "Organization mismatch.")
    if payload.message_id is not None:
        try:
            key = UUID(payload.message_id)
        except ValueError:
            raise HTTPException(422, "Invalid message ID.")
        if not await db.scalar(select(ChatMessage.id).join(
            ChatSession, ChatSession.id == ChatMessage.session_id
        ).where(ChatMessage.id == key, ChatSession.user_id == actor.id,
                ChatSession.organization_id == scope[0], ChatSession.workspace_id == scope[1])):
            raise HTTPException(404, "Message not found.")
    try:
        return QualityMonitorService.record_feedback(
            feedback_type=payload.feedback_type,
            organization_id=str(scope[0]),
            workspace_id=scope[1],
            message_id=payload.message_id,
            notes=payload.notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/quality")
async def get_live_quality_metrics(
    scope=Depends(workspace_access(Permission.DECISIONS_AUDIT)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    visible = await workspace_claim_ids(scope, db)
    backlog = await db.scalar(select(func.count(Claim.id)).where(
        Claim.status == "candidate", Claim.id.in_(visible)
    ))
    return QualityMonitorService.get_summary(
        organization_id=str(scope[0]), workspace_id=scope[1], claim_review_backlog=backlog,
    )
