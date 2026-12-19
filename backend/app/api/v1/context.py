from fastapi import Header, APIRouter, Depends, HTTPException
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
    workspace: str | None = Header(None, alias="X-Workspace-Id"),
    user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    """Query trusted context for an AI agent with trust scoring, validity checks, and provenance."""
    if req.organization_id != user.organization_id:
        raise HTTPException(403, "Organization scope mismatch.")
    if workspace and req.workspace_id and workspace != req.workspace_id:
        raise HTTPException(403, "Workspace scope mismatch.")
    req.workspace_id = workspace or req.workspace_id
    if not req.workspace_id:
        # No implicit expansion across workspaces. Preserve the abstention response.
        req.authorized_workspace_ids = []
    req.user_id = user.id
    req.require_user_scope = True
    engine = ContextRetrievalEngine(db)
    response = await engine.query_context(req)
    await db.commit()
    return response
