import logging
from typing import List
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.red_team import (
    CustomInjectRequest,
    CustomInjectResponse,
    RedTeamAttackCase,
    RedTeamRunRequest,
    RedTeamRunResponse,
)
from app.services.red_team_service import (
    BENCHMARK_ATTACK_CATALOG,
    execute_custom_injection,
    run_full_red_team_suite,
)
from app.db.database import get_db

logger = logging.getLogger(__name__)

from app.api.resource_access import workspace_access
from app.core.permissions import Permission

router = APIRouter(prefix="/red-team", tags=["red-team"])


@router.get("/catalog", response_model=List[RedTeamAttackCase])
async def get_attack_catalog(scope=Depends(workspace_access(Permission.ORG_SETTINGS_MANAGE))):
    """Retrieve pre-configured adversarial benchmark attacks (OWASP Top 10 for LLMs)."""
    return BENCHMARK_ATTACK_CATALOG


@router.post("/run", response_model=RedTeamRunResponse)
async def run_red_team_benchmark(
    payload: RedTeamRunRequest,
    scope=Depends(workspace_access(Permission.ORG_SETTINGS_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    if payload.organization_id and payload.organization_id != scope[0]:
        raise HTTPException(403, "Organization mismatch.")
    payload.organization_id = scope[0]
    return await run_full_red_team_suite(payload, db=db)


@router.post("/inject", response_model=CustomInjectResponse)
async def inject_custom_attack(
    payload: CustomInjectRequest,
    scope=Depends(workspace_access(Permission.ORG_SETTINGS_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    if payload.organization_id and payload.organization_id != scope[0]:
        raise HTTPException(403, "Organization mismatch.")
    payload.organization_id = scope[0]
    return await execute_custom_injection(payload, db=db)
