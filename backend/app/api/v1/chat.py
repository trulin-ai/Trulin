import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.resource_access import active_member
from app.core.workspace_scope import visible_workspaces
from app.db.database import get_db
from app.db.models.chat import ChatMessage, ChatSession
from app.db.models.organization import Organization
from app.db.models.user import User
from app.services.chat_service import ChatService
from app.services.feedback_telemetry_service import (
    FeedbackSubmitRequest,
    FeedbackTelemetryService,
    PilotFeedbackRequest,
)

router = APIRouter(prefix="/chat", tags=["chat"])


class CreateSessionRequest(BaseModel):
    organization_id: uuid.UUID
    user_id: uuid.UUID | None = None
    user_name: str = "Anonymous"
    user_role: str = "developer"
    title: str = "New Conversation"
    workspace_id: str | None = "all"
    domain: str | None = "global"


class SendMessageRequest(BaseModel):
    organization_id: uuid.UUID
    content: str = Field(..., min_length=1)
    user_id: uuid.UUID | None = None
    user_name: str = "User"
    user_role: str = "developer"
    workspace_id: str | None = None
    domain: str | None = None
    requested_depth: str | None = None


class UpdateSessionRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)


def _require_active_organization(user: User, requested_org_id: uuid.UUID | None) -> uuid.UUID:
    org_id = user.organization_id
    if not org_id or (requested_org_id is not None and requested_org_id != org_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Requested organization is outside the active session.")
    return org_id


async def _resolve_workspace(
    db: AsyncSession,
    organization_id: uuid.UUID,
    requested_workspace_id: str | None,
    user_id: uuid.UUID,
) -> tuple[str, str]:
    workspace_id = (requested_workspace_id or "all").strip()
    if not workspace_id or workspace_id == "all":
        return "all", "global"

    organization = await db.get(Organization, organization_id)
    if not organization:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found.")

    workspace = visible_workspaces(organization.governance_config, user_id).get(workspace_id)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found.")
    return workspace_id, str(workspace.get("domain") or "global")


async def _get_owned_session(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
) -> ChatSession:
    result = await db.execute(
        select(ChatSession)
        .options(selectinload(ChatSession.messages))
        .where(
            ChatSession.id == session_id,
            ChatSession.organization_id == user.organization_id,
            ChatSession.user_id == user.id,
        )
    )
    session = result.scalar_one_or_none()
    # Null-owner legacy sessions are intentionally not adopted or exposed.
    if session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found.")
    await _resolve_workspace(db, user.organization_id, session.workspace_id, user.id)
    return session


def _serialize_session(session: ChatSession, include_messages: bool = False) -> dict[str, Any]:
    result = session.to_dict()
    if include_messages:
        result["messages"] = [message.to_dict() for message in (session.messages or [])]
    return result


async def _owned_session_ids(db: AsyncSession, user: User) -> set[str]:
    result = await db.execute(
        select(ChatSession.id).where(
            ChatSession.organization_id == user.organization_id,
            ChatSession.user_id == user.id,
        )
    )
    return {str(session_id) for session_id in result.scalars().all()}


async def _require_owned_message(
    db: AsyncSession,
    user: User,
    session_id: uuid.UUID,
    message_id: str,
) -> ChatSession:
    session = await _get_owned_session(db, session_id, user)
    try:
        parsed_message_id = uuid.UUID(message_id)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat message not found.")
    message = await db.scalar(
        select(ChatMessage.id).where(
            ChatMessage.id == parsed_message_id,
            ChatMessage.session_id == session.id,
        )
    )
    if message is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat message not found.")
    return session


@router.get("/sessions")
async def list_chat_sessions(
    organization_id: uuid.UUID | None = Query(None),
    user_id: uuid.UUID | None = Query(None),
    workspace_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=100),
    current_user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    org_id = _require_active_organization(current_user, organization_id)
    # user_id remains a compatibility filter in the request contract only; the
    # authenticated user is always the effective owner scope.
    resolved_workspace, _ = await _resolve_workspace(db, org_id, workspace_id, current_user.id)
    service = ChatService(db)
    organization = await db.get(Organization, org_id)
    visible = visible_workspaces(organization.governance_config, current_user.id)
    return await service.list_sessions(org_id, current_user.id, resolved_workspace, limit, set(visible))


@router.post("/sessions")
async def create_chat_session(
    req: CreateSessionRequest,
    current_user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    org_id = _require_active_organization(current_user, req.organization_id)
    workspace_id, domain = await _resolve_workspace(db, org_id, req.workspace_id, current_user.id)
    service = ChatService(db)
    return await service.create_session(
        organization_id=org_id,
        user_id=current_user.id,
        user_name=current_user.name,
        user_role=current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role),
        title=req.title,
        workspace_id=workspace_id,
        domain=domain,
    )


@router.get("/sessions/{session_id}")
async def get_chat_session(
    session_id: uuid.UUID,
    current_user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    session = await _get_owned_session(db, session_id, current_user)
    return _serialize_session(session, include_messages=True)


@router.patch("/sessions/{session_id}")
async def update_chat_session(
    session_id: uuid.UUID,
    req: UpdateSessionRequest,
    current_user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    session = await _get_owned_session(db, session_id, current_user)
    session.title = req.title.strip()
    await db.commit()
    await db.refresh(session)
    return _serialize_session(session)


@router.delete("/sessions/{session_id}")
async def delete_chat_session(
    session_id: uuid.UUID,
    current_user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    session = await _get_owned_session(db, session_id, current_user)
    await db.delete(session)
    await db.commit()
    return {"status": "deleted", "session_id": str(session_id)}


async def _message_context(
    req: SendMessageRequest,
    session: ChatSession,
    current_user: User,
) -> dict[str, Any]:
    _require_active_organization(current_user, req.organization_id)
    if req.workspace_id is not None and req.workspace_id != (session.workspace_id or "all"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Requested workspace is outside this chat session.")
    return {
        "session_id": session.id,
        "organization_id": current_user.organization_id,
        "content": req.content,
        "user_id": current_user.id,
        "user_name": current_user.name,
        "user_role": current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role),
        "workspace_id": session.workspace_id or "all",
        "domain": session.domain or "global",
        "requested_depth": req.requested_depth,
    }


@router.post("/sessions/{session_id}/messages")
async def send_chat_message(
    session_id: uuid.UUID,
    req: SendMessageRequest,
    current_user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    session = await _get_owned_session(db, session_id, current_user)
    context = await _message_context(req, session, current_user)
    return await ChatService(db).process_user_message(**context)


@router.post("/sessions/{session_id}/messages/stream")
async def send_chat_message_stream(
    session_id: uuid.UUID,
    req: SendMessageRequest,
    current_user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    session = await _get_owned_session(db, session_id, current_user)
    context = await _message_context(req, session, current_user)
    service = ChatService(db)

    async def event_generator():
        import asyncio
        import json

        yield f"event: status\ndata: {json.dumps({'stage': 'retrieving', 'message': 'Searching approved policy context...'})}\n\n"
        result = await service.process_user_message(**context)
        yield f"event: status\ndata: {json.dumps({'stage': 'verified', 'message': 'Grounding & verification complete'})}\n\n"
        full_text = (result.get("assistant_message") or {}).get("content") or ""
        for index in range(0, len(full_text), 48):
            yield f"event: delta\ndata: {json.dumps({'text': full_text[index:index + 48]})}\n\n"
            await asyncio.sleep(0.01)
        yield f"event: done\ndata: {json.dumps(result)}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.post("/sessions/{session_id}/messages/{message_id}/feedback")
async def submit_message_feedback(
    session_id: uuid.UUID,
    message_id: str,
    req: FeedbackSubmitRequest,
    current_user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    await _require_owned_message(db, current_user, session_id, message_id)
    req.session_id = str(session_id)
    req.message_id = message_id
    req.user_id = str(current_user.id)
    req.user_role = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    return FeedbackTelemetryService.record_feedback(req)


@router.post("/sessions/{session_id}/messages/{message_id}/pilot-feedback")
async def submit_pilot_feedback(
    session_id: uuid.UUID,
    message_id: str,
    req: PilotFeedbackRequest,
    current_user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    await _require_owned_message(db, current_user, session_id, message_id)
    req.session_id = str(session_id)
    req.message_id = message_id
    req.reviewer_name = current_user.name
    req.reviewer_role = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    return FeedbackTelemetryService.record_pilot_feedback(req)


@router.get("/telemetry/feedback")
async def get_feedback_telemetry(
    current_user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    return FeedbackTelemetryService.get_stage_distribution(await _owned_session_ids(db, current_user))


@router.get("/telemetry/pilot-feedback")
async def get_pilot_feedback_telemetry(
    session_id: str | None = None,
    current_user: User = Depends(active_member),
    db: AsyncSession = Depends(get_db),
):
    owned_session_ids = await _owned_session_ids(db, current_user)
    if session_id is not None:
        try:
            session_uuid = uuid.UUID(session_id)
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found.")
        await _get_owned_session(db, session_uuid, current_user)
    evaluations = FeedbackTelemetryService.list_pilot_feedback(
        session_id=session_id,
        session_ids=owned_session_ids,
    )
    summary = FeedbackTelemetryService.get_pilot_summary(owned_session_ids)
    return {"evaluations": evaluations, "summary": summary}
