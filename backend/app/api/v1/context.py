from fastapi import Header, APIRouter, Depends, HTTPException, Response
from sqlalchemy import func, select
from app.api.resource_access import active_member, folder_scope
from app.db.models.user import User
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.schemas.context import ContextQueryRequest, ContextQueryResponse

from app.retrieval.engine import ContextRetrievalEngine

router = APIRouter(prefix="/context", tags=["context"])


@router.get("/bootstrap")
async def get_workspace_bootstrap(
    response: Response,
    user: User = Depends(active_member),
    scope: tuple = Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    """Single authenticated, permission- and workspace-scoped summary.

    Response contract:
    - Always includes ``organization_id``, ``workspace_id``, ``documents_count``,
      ``sources_count`` (all requiring ``SOURCES_READ`` via ``folder_scope``),
      and ``available_sections`` listing which permission-gated optional fields
      are present.
    - Optional fields are **omitted** (never fabricated as ``0``) when the
      caller lacks the corresponding permission:
        * ``claims_lifecycle`` requires ``CLAIMS_READ``
        * ``pending_conflicts_count`` requires ``CONFLICTS_READ``
        * ``pending_hitl_count`` requires ``DECISIONS_AUDIT`` and reuses
          ``hitl._tickets(db, scope)`` with ``status == "PENDING"``.
    - ``Cache-Control: private, no-store`` is always enforced.
    """
    from app.api.resource_access import workspace_claim_ids, workspace_sources
    from app.api.v1.hitl import _tickets as hitl_tickets_query
    from app.core.permissions import Permission, has_permission
    from app.db.enums import ConflictStatus, RecordStatus
    from app.db.models.claim import Claim
    from app.db.models.claim_conflict import ClaimConflict
    from app.db.models.claim_trust_score import ClaimTrustScore
    from app.db.models.document import Document
    from app.db.models.folder import Folder
    from app.db.models.hitl_escalation import HitlEscalation
    from app.db.repositories.claim_repository import claim_folder_scope, conflict_scope
    from app.services.folder_service import FolderService

    org_id, workspace_id = scope
    response.headers["Cache-Control"] = "private, no-store"

    allowed_folders = FolderService(db, workspace_id).folder_ids(org_id)

    # 1. Active documents count in workspace (SOURCES_READ enforced by folder_scope)
    docs_count = int(
        (
            await db.execute(
                select(func.count(Document.id)).where(
                    Document.organization_id == org_id,
                    Document.folder_id.in_(
                        select(Folder.id).where(
                            Folder.organization_id == org_id,
                            Folder.workspace_id == workspace_id,
                        )
                    ),
                    Document.status.notin_([RecordStatus.INACTIVE, RecordStatus.DELETED]),
                )
            )
        ).scalar()
        or 0
    )

    # 2. Data sources count using authoritative workspace_sources() (excludes cross-workspace/inactive sources)
    sources_count = int(
        (
            await db.execute(
                select(func.count()).select_from(workspace_sources(db, scope).subquery())
            )
        ).scalar()
        or 0
    )

    payload: dict = {
        "organization_id": str(org_id),
        "workspace_id": workspace_id,
        "documents_count": docs_count,
        "sources_count": sources_count,
    }
    available_sections: list[str] = []

    # 3. Claims lifecycle summary (requires CLAIMS_READ)
    if has_permission(user.role, Permission.CLAIMS_READ):
        claim_scope = claim_folder_scope(org_id, allowed_folders)
        status_rows = (
            await db.execute(
                select(Claim.status, func.count(Claim.id))
                .where(claim_scope)
                .group_by(Claim.status)
            )
        ).all()
        status_breakdown = {
            str(r[0].value if hasattr(r[0], "value") else r[0]): int(r[1])
            for r in status_rows
        }
        avg_trust = (
            await db.execute(
                select(func.avg(ClaimTrustScore.overall_score))
                .join(Claim, Claim.id == ClaimTrustScore.claim_id)
                .where(claim_scope)
            )
        ).scalar() or 0.0
        total_claims = sum(status_breakdown.values())
        payload["claims_lifecycle"] = {
            "total_claims": total_claims,
            "status_breakdown": status_breakdown,
            "approved_claims": status_breakdown.get("verified", 0) + status_breakdown.get("active", 0),
            "review_queued_claims": status_breakdown.get("candidate", 0),
            "rejected_claims": status_breakdown.get("rejected", 0),
            "average_trust_score": round(float(avg_trust), 4),
        }
        available_sections.append("claims_lifecycle")

    # 4. Pending conflicts count in workspace (requires CONFLICTS_READ)
    if has_permission(user.role, Permission.CONFLICTS_READ):
        visible_ids = await workspace_claim_ids(scope, db)
        pending_conflicts_count = int(
            (
                await db.execute(
                    select(func.count(ClaimConflict.id)).where(
                        conflict_scope(visible_ids),
                        ClaimConflict.resolution_status == ConflictStatus.DETECTED,
                    )
                )
            ).scalar()
            or 0
        )
        payload["pending_conflicts_count"] = pending_conflicts_count
        available_sections.append("pending_conflicts_count")

    # 5. Pending HITL escalations count (requires DECISIONS_AUDIT; reuses authoritative hitl._tickets)
    if has_permission(user.role, Permission.DECISIONS_AUDIT):
        tickets_stmt = (await hitl_tickets_query(db, scope)).where(
            HitlEscalation.status == "PENDING"
        )
        pending_hitl_count = int(
            (
                await db.execute(
                    select(func.count()).select_from(tickets_stmt.subquery())
                )
            ).scalar()
            or 0
        )
        payload["pending_hitl_count"] = pending_hitl_count
        available_sections.append("pending_hitl_count")

    payload["available_sections"] = available_sections
    return payload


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
