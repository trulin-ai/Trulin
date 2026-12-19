"""Regression coverage for scoped chat-message persistence and redaction."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.v1.chat import _serialize_scoped_session
from app.services.chat_service import ChatService


class _Message:
    def __init__(self, role, content, metadata_json):
        self.role = role
        self.content = content
        self.metadata_json = metadata_json

    def to_dict(self):
        return {
            "role": self.role,
            "content": self.content,
            "metadata_json": dict(self.metadata_json),
        }


class _Session:
    def __init__(self, workspace_id, messages):
        self.workspace_id = workspace_id
        self.messages = messages
        self.title = "Hi"

    def to_dict(self):
        return {"workspace_id": self.workspace_id, "title": self.title}


class _Database:
    def __init__(self, organization):
        self.organization = organization
        self.executions = 0

    async def get(self, _model, _organization_id):
        return self.organization

    async def execute(self, _statement):
        self.executions += 1
        return _EmptyResult()


class _EmptyResult:
    def scalars(self):
        return self

    def all(self):
        return []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer_status", ["CONVERSATIONAL", "CLARIFICATION_NEEDED"])
async def test_visible_workspace_conversation_without_evidence_is_not_redacted(answer_status):
    user_id = uuid.uuid4()
    organization_id = uuid.uuid4()
    workspace_id = "ws_selenium_greeting"
    organization = SimpleNamespace(
        governance_config={
            "workspaces": [{"id": workspace_id, "member_ids": [str(user_id)]}],
        }
    )
    user = SimpleNamespace(id=user_id, organization_id=organization_id)
    content = "Hi! I'm Trulin, your policy and compliance copilot."
    message = _Message(
        role="assistant",
        content=content,
        metadata_json={
            "mode": "conversational",
            "answer_status": answer_status,
            "workspace_id": workspace_id,
            "citations": [],
        },
    )

    result = await _serialize_scoped_session(
        _Database(organization),
        _Session(workspace_id, [message]),
        user,
    )

    assert result["messages"][0]["content"] == content
    assert not result["messages"][0]["metadata_json"].get("revoked")


@pytest.mark.asyncio
async def test_conversation_without_workspace_metadata_remains_redacted():
    user_id = uuid.uuid4()
    organization_id = uuid.uuid4()
    workspace_id = "ws_selenium_greeting"
    organization = SimpleNamespace(
        governance_config={"workspaces": [{"id": workspace_id, "member_ids": [str(user_id)]}]}
    )
    message = _Message(
        role="assistant",
        content="Unscoped greeting must remain hidden.",
        metadata_json={"mode": "conversational", "answer_status": "CONVERSATIONAL"},
    )

    result = await _serialize_scoped_session(
        _Database(organization),
        _Session(workspace_id, [message]),
        SimpleNamespace(id=user_id, organization_id=organization_id),
    )

    assert result["messages"][0]["metadata_json"]["revoked"] is True
    assert "Unscoped greeting" not in result["messages"][0]["content"]


@pytest.mark.asyncio
async def test_conversation_from_revoked_workspace_remains_redacted():
    user_id = uuid.uuid4()
    organization_id = uuid.uuid4()
    workspace_id = "ws_selenium_greeting"
    organization = SimpleNamespace(
        governance_config={"workspaces": [{"id": workspace_id, "member_ids": []}]}
    )
    message = _Message(
        role="assistant",
        content="Revoked greeting must remain hidden.",
        metadata_json={
            "mode": "conversational",
            "answer_status": "CONVERSATIONAL",
            "workspace_id": workspace_id,
        },
    )

    result = await _serialize_scoped_session(
        _Database(organization),
        _Session(workspace_id, [message]),
        SimpleNamespace(id=user_id, organization_id=organization_id),
    )

    assert result["messages"][0]["metadata_json"]["revoked"] is True
    assert "Revoked greeting" not in result["messages"][0]["content"]


@pytest.mark.asyncio
async def test_unreferenced_nonconversational_assistant_remains_fail_closed():
    user_id = uuid.uuid4()
    organization_id = uuid.uuid4()
    workspace_id = "ws_selenium_greeting"
    organization = SimpleNamespace(
        governance_config={"workspaces": [{"id": workspace_id, "member_ids": [str(user_id)]}]}
    )
    message = _Message(
        role="assistant",
        content="Unverified content must remain hidden.",
        metadata_json={
            "mode": "document_qa",
            "answer_status": "NO_VERIFIED_RULE",
            "workspace_id": workspace_id,
        },
    )

    result = await _serialize_scoped_session(
        _Database(organization),
        _Session(workspace_id, [message]),
        SimpleNamespace(id=user_id, organization_id=organization_id),
    )

    assert result["messages"][0]["metadata_json"]["revoked"] is True
    assert "Unverified content" not in result["messages"][0]["content"]


@pytest.mark.asyncio
async def test_conversational_exception_does_not_bypass_revoked_evidence_check():
    user_id = uuid.uuid4()
    organization_id = uuid.uuid4()
    workspace_id = "ws_selenium_greeting"
    organization = SimpleNamespace(
        governance_config={"workspaces": [{"id": workspace_id, "member_ids": [str(user_id)]}]}
    )
    message = _Message(
        role="assistant",
        content="This content references evidence that is no longer visible.",
        metadata_json={
            "mode": "conversational",
            "answer_status": "CONVERSATIONAL",
            "workspace_id": workspace_id,
            "citations": [{"claim_id": str(uuid.uuid4())}],
        },
    )
    db = _Database(organization)

    result = await _serialize_scoped_session(
        db,
        _Session(workspace_id, [message]),
        SimpleNamespace(id=user_id, organization_id=organization_id),
    )

    assert db.executions == 1
    assert result["messages"][0]["metadata_json"]["revoked"] is True
    assert "no longer visible" not in result["messages"][0]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback_greeting", [False, True])
async def test_chat_service_scopes_early_conversational_messages(monkeypatch, fallback_greeting):
    from app.services.conversational_responder import ConversationalResponder
    from app.services.input_understanding import InputUnderstandingService

    monkeypatch.setattr("app.services.chat_service.get_llm_provider", lambda: object())
    if fallback_greeting:
        monkeypatch.setattr(ConversationalResponder, "match", classmethod(lambda _cls, _text: None))
        monkeypatch.setattr(
            InputUnderstandingService,
            "analyze",
            classmethod(lambda _cls, _text, **_kwargs: SimpleNamespace(
                input_type="greeting",
                clarification_question="Hello! How can I help?",
                suggested_questions=[],
            )),
        )

    database = AsyncMock()
    database.commit = AsyncMock()
    service = ChatService(database)
    service.repo.get_session = AsyncMock(return_value=None)
    stored_messages = []

    async def add_message(**kwargs):
        stored_messages.append(kwargs)
        return SimpleNamespace(
            **kwargs,
            to_dict=lambda: {
                "content": kwargs["content"],
                "metadata_json": kwargs["metadata_json"],
            },
        )

    service.repo.add_message = AsyncMock(side_effect=add_message)
    workspace_id = "ws_selenium_greeting"
    await service.process_user_message(
        session_id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        content="Hi",
        user_name="Synthetic tester",
        user_role="admin",
        workspace_id=workspace_id,
    )

    assistant_metadata = stored_messages[-1]["metadata_json"]
    assert assistant_metadata["workspace_id"] == workspace_id
    assert assistant_metadata["mode"] == "conversational"
