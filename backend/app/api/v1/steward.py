import uuid
from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.services.steward_agent import StewardAgentService

from app.api.resource_access import active_member, workspace_access, workspace_claim_ids
from app.core.permissions import Permission

router = APIRouter(prefix="/steward", tags=["steward"])


class StewardActionRequest(BaseModel):
    action_type: str
    target_id: uuid.UUID
    payload: Optional[Dict[str, Any]] = None
    reviewer_id: Optional[uuid.UUID] = None
    rationale: Optional[str] = None


@router.get("/audit")
async def run_context_audit(
    scope=Depends(workspace_access(Permission.DECISIONS_AUDIT)),
    db: AsyncSession = Depends(get_db),
):
    """Executes proactive data steward heuristic scan across documents, claims, and active contradictions."""
    agent = StewardAgentService(db)
    from app.services.folder_service import FolderService
    return await agent.run_context_audit(
        scope[0], FolderService(db, scope[1]).folder_ids(scope[0]), await workspace_claim_ids(scope, db)
    )


@router.post("/actions/apply")
async def apply_steward_action(
    req: StewardActionRequest,
    scope=Depends(workspace_access(Permission.CONFLICTS_RESOLVE)),
    actor=Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    """Executes a recommended steward curation action (conflict resolution, deprecation, evidence attachment).

    Separation of Duties (SoD) Enforced:
    Only authorized roles (reviewer, compliance_officer, admin, cco) may apply curation recommendations.
    """
    from sqlalchemy import select
    from app.core.permissions import has_permission
    from app.db.models.claim import Claim
    from app.db.models.claim_conflict import ClaimConflict
    from app.db.repositories.claim_repository import conflict_scope

    visible = await workspace_claim_ids(scope, db)
    if req.action_type == "RESOLVE_CONFLICT":
        pair = await db.scalar(select(ClaimConflict).where(
            ClaimConflict.id == req.target_id, conflict_scope(visible)
        ).with_for_update())
        if pair is None:
            raise HTTPException(404, "Conflict not found.")
        winner = (req.payload or {}).get("suggested_winner_id")
        if winner is not None and winner not in (str(pair.claim_a_id), str(pair.claim_b_id)):
            raise HTTPException(404, "Invalid conflict endpoint.")
    else:
        if not has_permission(actor.role, Permission.CLAIMS_EDIT):
            raise HTTPException(403, "Claim editing permission required.")
        if not await db.scalar(select(Claim.id).where(
            Claim.id == req.target_id, Claim.id.in_(visible)
        ).with_for_update()):
            raise HTTPException(404, "Claim not found.")

    agent = StewardAgentService(db)
    payload = req.payload or {}
    if req.rationale and "rationale" not in payload:
        payload["rationale"] = req.rationale

    result = await agent.apply_steward_action(
        action_type=req.action_type,
        target_id=req.target_id,
        payload=payload,
        reviewer_id=actor.id,
        user_name=actor.name,
        user_role=actor.role.value,
        organization_id=scope[0],
    )
    if not result.get("success"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result.get("error", "Action failed"))
    return result
