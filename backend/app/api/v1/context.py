from fastapi import APIRouter, Depends, HTTPException
from app.api.resource_access import active_member
from app.db.models.user import User
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.schemas.context import ContextQueryRequest, ContextQueryResponse

from app.retrieval.engine import ContextRetrievalEngine

router = APIRouter(prefix="/context", tags=["context"])


@router.post("/query", response_model=ContextQueryResponse)
async def query_trusted_context(
    req: ContextQueryRequest,
    user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    """Query trusted context for an AI agent with trust scoring, validity checks, and provenance."""
    if req.organization_id != user.organization_id:
        raise HTTPException(403, "Organization scope mismatch.")
    req.user_id = user.id
    req.require_user_scope = True
    engine = ContextRetrievalEngine(db)
    response = await engine.query_context(req)
    await db.commit()
    return response
