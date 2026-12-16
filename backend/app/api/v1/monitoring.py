"""Live pilot quality monitoring endpoints."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.services.quality_monitor import QualityMonitorService

router = APIRouter(prefix="/monitoring", tags=["Monitoring"])


class PilotFeedbackRequest(BaseModel):
    feedback_type: str
    organization_id: str
    message_id: Optional[str] = None
    notes: Optional[str] = None


@router.post("/feedback")
async def submit_pilot_feedback(payload: PilotFeedbackRequest) -> dict:
    """Record structured pilot user feedback (helpful, incorrect, incomplete, wrong_source, should_have_abstained, should_have_answered)."""
    try:
        return QualityMonitorService.record_feedback(
            feedback_type=payload.feedback_type,
            organization_id=payload.organization_id,
            message_id=payload.message_id,
            notes=payload.notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/quality")
async def get_live_quality_metrics(
    organization_id: Optional[str] = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return live quality, latency, timeout, gate-rejection, and claim-review backlog metrics."""
    if organization_id:
        res = await db.execute(
            text("SELECT COUNT(*) FROM claims WHERE status = 'candidate' AND organization_id::text = :oid"),
            {"oid": organization_id},
        )
    else:
        res = await db.execute(text("SELECT COUNT(*) FROM claims WHERE status = 'candidate'"))
    backlog = int(res.scalar() or 0)
    return QualityMonitorService.get_summary(
        organization_id=organization_id,
        claim_review_backlog=backlog,
    )
