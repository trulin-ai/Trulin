import logging
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.schemas.drift import (
    ClaimRemediateRequest,
    ClaimRemediateResponse,
    DriftAnalysisResponse,
)
from app.services.drift_decay_service import (
    analyze_context_drift,
    remediate_claim_decay,
)

logger = logging.getLogger(__name__)

from app.api.resource_access import active_member, governance_claim_ids, workspace_membership
from app.core.permissions import Permission

router = APIRouter(prefix="/steward/drift", tags=["Context Drift & Claim Decay Detection"])


@router.get("", response_model=DriftAnalysisResponse)
async def get_drift_analysis(
    scope=Depends(workspace_membership),
    visible=Depends(governance_claim_ids(Permission.DECISIONS_AUDIT)),
    db: AsyncSession = Depends(get_db),
):
    """Retrieve full context freshness index, decay radar, and list of stale claims."""
    return await analyze_context_drift(scope[0], session=db, visible=visible)


@router.post("/scan", response_model=DriftAnalysisResponse)
async def trigger_drift_scan(
    scope=Depends(workspace_membership),
    visible=Depends(governance_claim_ids(Permission.DECISIONS_AUDIT)),
    db: AsyncSession = Depends(get_db),
):
    """Triggers an active background sweep that computes temporal decay and drift metrics."""
    return await analyze_context_drift(scope[0], session=db, visible=visible)


@router.post("/remediate", response_model=ClaimRemediateResponse)
async def remediate_decayed_claim(
    payload: ClaimRemediateRequest,
    actor=Depends(active_member),
    visible=Depends(governance_claim_ids(Permission.CLAIMS_EDIT)),
    db: AsyncSession = Depends(get_db),
):
    from sqlalchemy import select
    from app.db.models.claim import Claim

    if not await db.scalar(select(Claim.id).where(
        Claim.id == payload.claim_id, Claim.id.in_(visible)
    ).with_for_update()):
        raise HTTPException(404, "Claim not found.")
    payload.attester_id = actor.id
    return await remediate_claim_decay(payload, session=db, actor=actor)
