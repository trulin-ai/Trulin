import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.resource_access import active_member, decision_scope
from app.core.workspace_scope import visible_workspaces
from app.db.database import get_db
from app.db.models.chat import ChatMessage, ChatSession
from app.db.models.claim import Claim
from app.db.models.decision_evaluation import DecisionEvaluation
from app.db.models.document import Document
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User
from app.db.repositories.claim_repository import scoped_claim_ids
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


def _parse_uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return uuid.UUID(value.strip())
    except ValueError:
        return None


def _extract_message_refs(meta: dict[str, Any]) -> tuple[set[str], set[str], str | None]:
    """Collect claim IDs, document IDs, and audit ID referenced in stored message metadata."""
    claim_refs: set[str] = set()
    doc_refs: set[str] = set()

    for cit in meta.get("citations") or []:
        if isinstance(cit, dict):
            if cit.get("claim_id") is not None:
                claim_refs.add(str(cit["claim_id"]))
            if cit.get("document_id") is not None:
                doc_refs.add(str(cit["document_id"]))

    for key in ("retrieved_claim_ids", "omitted_retrieved_claims"):
        for cid in meta.get(key) or []:
            if cid is not None:
                claim_refs.add(str(cid))

    for item in meta.get("retrieval_trust_breakdown") or []:
        if isinstance(item, dict) and item.get("claim_id") is not None:
            claim_refs.add(str(item["claim_id"]))

    for conflict in meta.get("conflicts") or []:
        if isinstance(conflict, dict):
            for field in ("claim_a_id", "claim_b_id", "resolved_claim_id"):
                if conflict.get(field) is not None:
                    claim_refs.add(str(conflict[field]))

    structured = meta.get("structured_answer")
    if isinstance(structured, dict):
        for cit in structured.get("citations") or []:
            if isinstance(cit, dict):
                if cit.get("claim_id") is not None:
                    claim_refs.add(str(cit["claim_id"]))
                if cit.get("document_id") is not None:
                    doc_refs.add(str(cit["document_id"]))
        for claim_item in structured.get("claims") or []:
            if isinstance(claim_item, dict) and claim_item.get("claim_id") is not None:
                claim_refs.add(str(claim_item["claim_id"]))

    audit_id = meta.get("audit_id")
    return claim_refs, doc_refs, (str(audit_id) if audit_id else None)


def _redact_message_dict(message: ChatMessage, reason: str) -> dict[str, Any]:
    """Fail-closed redaction for stored messages whose workspace or evidence access was revoked."""
    data = message.to_dict()
    meta = data.get("metadata_json") or {}
    if message.role == "user":
        data["content"] = "[Message withheld: workspace access has been revoked.]"
        data["metadata_json"] = {"revoked": True, "reason": reason}
    else:
        data["content"] = "[Content withheld: underlying workspace or evidence access has been revoked.]"
        data["metadata_json"] = {
            "revoked": True,
            "answer_status": "WITHHELD",
            "mode": meta.get("mode"),
            "reason": reason,
        }
    return data


async def _serialize_scoped_session(
    db: AsyncSession,
    session: ChatSession,
    user: User,
) -> dict[str, Any]:
    """Serialize a chat session while redacting stored messages referencing revoked context."""
    result = session.to_dict()
    if not session.workspace_id or session.workspace_id == "all":
        result["title"] = "Workspace conversation"
    messages = list(session.messages or [])
    if not messages:
        result["messages"] = []
        return result

    org = await db.get(Organization, user.organization_id)
    visible = set(visible_workspaces(org.governance_config if org else None, user.id))
    session_ws = session.workspace_id or "all"
    allowed_workspaces = visible if session_ws == "all" else {session_ws}
    allowed_folders = select(Folder.id).where(
        Folder.organization_id == user.organization_id,
        Folder.workspace_id.in_(allowed_workspaces),
    )
    allowed_claims_subq = scoped_claim_ids(user.organization_id, allowed_folders)

    parsed_claims: set[uuid.UUID] = set()
    parsed_docs: set[uuid.UUID] = set()
    audit_ids: set[str] = set()
    per_msg_refs: list[tuple[set[str], set[str], str | None]] = []

    for msg in messages:
        meta = msg.metadata_json or {}
        c_refs, d_refs, a_id = _extract_message_refs(meta)
        per_msg_refs.append((c_refs, d_refs, a_id))
        for raw in c_refs:
            if (uid := _parse_uuid(raw)) is not None:
                parsed_claims.add(uid)
        for raw in d_refs:
            if (uid := _parse_uuid(raw)) is not None:
                parsed_docs.add(uid)
        if a_id:
            audit_ids.add(a_id)

    visible_claims: set[uuid.UUID] = set()
    if parsed_claims:
        res = await db.execute(allowed_claims_subq.where(Claim.id.in_(parsed_claims)))
        visible_claims = set(res.scalars().all())

    visible_docs: set[uuid.UUID] = set()
    if parsed_docs:
        res = await db.execute(
            select(Document.id).where(
                Document.organization_id == user.organization_id,
                Document.folder_id.in_(allowed_folders),
                Document.id.in_(parsed_docs),
            )
        )
        visible_docs = set(res.scalars().all())

    revoked_audits = set(audit_ids)
    if audit_ids:
        existing_res = await db.execute(
            select(DecisionEvaluation.audit_id).where(
                DecisionEvaluation.organization_id == user.organization_id,
                DecisionEvaluation.audit_id.in_(audit_ids),
            )
        )
        existing_audits = set(existing_res.scalars().all())
        if existing_audits:
            scoped_res = await db.execute(
                select(DecisionEvaluation.audit_id).where(
                    DecisionEvaluation.organization_id == user.organization_id,
                    DecisionEvaluation.audit_id.in_(existing_audits),
                    decision_scope((user.organization_id, session_ws), allowed_claims_subq),
                )
            )
            allowed_audits = set(scoped_res.scalars().all())
            revoked_audits = audit_ids - allowed_audits

    serialized: list[dict[str, Any]] = []
    for msg, (c_refs, d_refs, a_id) in zip(messages, per_msg_refs):
        meta = msg.metadata_json or {}
        msg_ws = meta.get("workspace_id")
        has_evidence_refs = bool(c_refs or d_refs or a_id)
        is_scoped_conversation = (
            msg.role == "assistant"
            and meta.get("mode") == "conversational"
            and meta.get("answer_status") in {"CONVERSATIONAL", "CLARIFICATION_NEEDED"}
        )
        is_scoped_abstention = (
            msg.role == "assistant"
            and meta.get("mode") == "document_qa"
            and meta.get("contract_status") == "ABSTAINED"
            and meta.get("is_abstention") is True
            and not has_evidence_refs
        )
        if (not msg_ws or msg_ws not in allowed_workspaces or msg_ws not in visible
                or (msg.role == "assistant" and not has_evidence_refs and not is_scoped_conversation and not is_scoped_abstention)):
            serialized.append(_redact_message_dict(msg, "workspace_access_revoked"))
            continue
        if any((_parse_uuid(raw) not in visible_claims) for raw in c_refs):
            serialized.append(_redact_message_dict(msg, "evidence_access_revoked"))
            continue
        if any((_parse_uuid(raw) not in visible_docs) for raw in d_refs):
            serialized.append(_redact_message_dict(msg, "document_access_revoked"))
            continue
        if a_id and a_id in revoked_audits:
            serialized.append(_redact_message_dict(msg, "decision_access_revoked"))
            continue
        serialized.append(msg.to_dict())

    if any((entry.get("metadata_json") or {}).get("revoked") for entry in serialized):
        result["title"] = "Workspace conversation"
    result["messages"] = serialized
    return result


async def _owned_session_ids(db: AsyncSession, user: User) -> set[str]:
    org = await db.get(Organization, user.organization_id)
    visible = visible_workspaces(org.governance_config, user.id)
    result = await db.execute(
        select(ChatSession.id).where(
            ChatSession.organization_id == user.organization_id,
            ChatSession.user_id == user.id,
            ChatSession.workspace_id.in_(set(visible) | {"all"}),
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
    return await _serialize_scoped_session(db, session, current_user)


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
        assistant_meta = (result.get("assistant_message") or {}).get("metadata_json") or {}
        if assistant_meta.get("answer_verified") is True:
            stage_payload = {"stage": "verified", "message": "Grounding & verification complete"}
        elif assistant_meta.get("mode") == "conversational":
            stage_payload = {"stage": "conversational", "message": "Response ready"}
        else:
            stage_payload = {"stage": "abstained", "message": "Evidence check complete — answer abstained."}
        yield f"event: status\ndata: {json.dumps(stage_payload)}\n\n"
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
