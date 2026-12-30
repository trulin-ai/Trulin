"""Regression tests ensuring ChatService has `asyncio` imported for wait_for paths."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest

from app.services import chat_service as chat_service_mod
from app.services.chat_service import ChatService


def test_chat_service_imports_asyncio():
    assert hasattr(chat_service_mod, "asyncio")


@pytest.mark.asyncio
async def test_chat_service_decision_evaluator_wait_for_path():
    session = AsyncMock()
    session.commit = AsyncMock()
    llm = MagicMock()

    with patch("app.services.chat_service.get_llm_provider", return_value=llm):
        svc = ChatService(session)

    org_id = uuid.uuid4()
    sess_id = uuid.uuid4()

    svc.repo = MagicMock()
    svc._revalidate_active_citations = AsyncMock(return_value=True)
    svc.repo.get_session = AsyncMock(return_value=None)
    svc.repo.add_message = AsyncMock(
        side_effect=lambda **kwargs: SimpleNamespace(
            **kwargs,
            to_dict=lambda: {"content": kwargs.get("content"), "metadata": kwargs.get("metadata_json")},
        )
    )

    input_analysis = SimpleNamespace(
        input_type="question",
        is_greeting=False,
        is_conversational=False,
        retrieval_query="exclude Azure subscription during transfer",
        intent="POLICY_QUESTION",
        action_verb="exclude",
        object_phrase="Azure subscription",
        target_entity="user",
        scope="azure",
        is_ambiguous=False,
        clarification_question=None,
    )

    claim_item = SimpleNamespace(
        claim_id=str(uuid.uuid4()),
        claim="During a product billing ownership transfer, you can unselect any Azure subscription you want to exclude.",
        document_id="doc-1",
        trust_score=0.95,
        source=SimpleNamespace(document="Azure Billing", section="Transfer", page=1, folder_name="Billing", folder_id=None),
        validity=SimpleNamespace(status="active"),
        evidence="you can unselect any Azure subscription",
        governed_package=None,
        subject="User",
        predicate="unselect",
        object="Azure subscription",
        section_context=[],
    )
    ctx_res = SimpleNamespace(
        context=[claim_item],
        conflicts=[],
        relevance={"relevant_count": 1, "top_semantic_score": 0.9, "top_lexical_score": 0.8},
        total_evaluated_claims=1,
        warnings=[],
    )
    eval_res = SimpleNamespace(
        decision="ALLOWED",
        risk="LOW",
        audit_id="aud-1",
        reasons=["Allowed by verified policy claim."],
        matched_rules=[],
        citations=[{"claim_id": claim_item.claim_id, "claim_text": claim_item.claim}],
        answer_status="ANSWERED",
        contract_status="ANSWERED",
        final_answer="You can unselect any Azure subscription you want to exclude.",
        suggested_action="Unselect the Azure subscription during transfer.",
        conditions=[],
    )

    with (
        patch("app.services.input_understanding.InputUnderstandingService.analyze", return_value=input_analysis),
        patch("app.services.chat_service.ContextRetrievalEngine") as mock_ret_cls,
        patch("app.services.chat_service.DecisionEvaluator") as mock_eval_cls,
        patch("app.services.chat_service.AnswerVerifier") as mock_ver_cls,
    ):
        mock_ret_cls.return_value.query_context = AsyncMock(return_value=ctx_res)
        mock_eval_cls.return_value.evaluate = AsyncMock(return_value=eval_res)
        mock_ver_cls.return_value.verify_and_synthesize = AsyncMock(
            return_value=SimpleNamespace(
                answer="You can unselect any Azure subscription you want to exclude.",
                answer_status="ANSWERED",
                contract_status="ANSWERED",
                citations=[{"claim_id": claim_item.claim_id}],
                verifier_passed=True,
                missing_conditions=[],
                structured_answer=None,
            )
        )

        msg = await svc.process_user_message(
            session_id=sess_id,
            organization_id=org_id,
            user_id=uuid.uuid4(),
            content="During an Azure product billing ownership transfer, what can a user do instead if they want to exclude an Azure subscription?",
            workspace_id="microsoft_llm_v2_taxonomy",
        )

    assert msg["assistant_message"]["content"]
    assert mock_eval_cls.return_value.evaluate.await_count == 1
