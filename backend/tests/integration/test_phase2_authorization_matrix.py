from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import uuid
import pytest

from app.db.enums import RecordStatus
from app.retrieval.engine import ContextRetrievalEngine
from app.schemas.context import ContextQueryRequest
from tests.eval.seed_corpus import ORG_A_ID, WS_RETAIL_ID, WS_SECURITY_ID, build_seed_corpus


def _make_auth_session(*, user_obj, claims):
    session = AsyncMock()
    session.add = MagicMock()
    user_obj.role = "viewer"
    session.scalar.return_value = {"workspaces": [{"id": WS_SECURITY_ID}]}
    folder_id = uuid.UUID("11111111-1111-1111-1111-111111111111")
    session.scalars.return_value = [folder_id]
    for claim in claims:
        for evidence in claim.evidence:
            if not getattr(evidence.document, "folder_id", None):
                evidence.document.folder_id = folder_id

    user_res = MagicMock()
    user_res.scalar_one_or_none.return_value = user_obj

    agent_res = MagicMock()
    agent_res.scalar_one_or_none.return_value = uuid.uuid4()

    claims_res = MagicMock()
    claims_res.scalars.return_value.all.return_value = claims

    empty_res = MagicMock()
    empty_res.scalar_one_or_none.return_value = None
    empty_res.scalars.return_value.all.return_value = []
    empty_res.all.return_value = []

    session.execute = AsyncMock(side_effect=[user_res, agent_res, claims_res, empty_res, empty_res])
    return session


def _make_llm():
    llm = MagicMock()
    llm.emb_model = "nomic-embed-text"
    llm.last_embedding_source = "provider_embedding"
    llm.get_embedding = AsyncMock(return_value=[1.0, 0.0, 0.0, 0.0])
    llm.get_embeddings = AsyncMock(return_value=[[1.0, 0.0, 0.0, 0.0]] * 12)
    return llm


@pytest.mark.asyncio
async def test_auth_matrix_user_a_org_a_workspace_a_authorized():
    corpus = [c for c in build_seed_corpus() if c.claim_id_str == "00000000-0000-0000-0000-000000000101"]
    user_a = SimpleNamespace(id=uuid.uuid4(), organization_id=ORG_A_ID, is_active=True, status=RecordStatus.ACTIVE)
    session = _make_auth_session(user_obj=user_a, claims=corpus)
    engine = ContextRetrievalEngine(session=session, llm_provider=_make_llm())

    res = await engine.query_context(
        ContextQueryRequest(
            organization_id=ORG_A_ID,
            agent_id=uuid.uuid4(),
            user_id=user_a.id,
            workspace_id=WS_SECURITY_ID,
            authorized_workspace_ids=[WS_SECURITY_ID],
            require_user_scope=True,
            query="Can remote employees work from public Wi-Fi without VPN?",
        )
    )
    assert len(res.context) == 1
    assert res.relevance_metadata["scope_filters"]["user_scoped"] is True
    assert res.relevance_metadata["scope_filters"]["temporal_enforced"] is True


@pytest.mark.asyncio
async def test_auth_matrix_user_a_org_a_workspace_b_denied_when_not_permitted():
    corpus = [c for c in build_seed_corpus() if c.claim_id_str == "00000000-0000-0000-0000-000000000109"]
    user_a = SimpleNamespace(id=uuid.uuid4(), organization_id=ORG_A_ID, is_active=True, status=RecordStatus.ACTIVE)
    session = _make_auth_session(user_obj=user_a, claims=corpus)
    engine = ContextRetrievalEngine(session=session, llm_provider=_make_llm())

    res = await engine.query_context(
        ContextQueryRequest(
            organization_id=ORG_A_ID,
            agent_id=uuid.uuid4(),
            user_id=user_a.id,
            workspace_id=WS_RETAIL_ID,
            authorized_workspace_ids=[WS_SECURITY_ID],  # User A only has WS_SECURITY_ID, NOT WS_RETAIL_ID
            require_user_scope=True,
            query="What is the refund window for digital purchases?",
        )
    )
    assert res.context == []
    assert res.relevance_metadata["abstained"] is True
    assert res.relevance_metadata["abstention_reason"] == "unauthorized_workspace_scope"


@pytest.mark.asyncio
async def test_auth_matrix_user_a_org_b_denied():
    org_b_id = uuid.UUID("22222222-2222-2222-2222-222222222222")
    user_a = SimpleNamespace(id=uuid.uuid4(), organization_id=ORG_A_ID, is_active=True, status=RecordStatus.ACTIVE)
    session = _make_auth_session(user_obj=user_a, claims=[])
    engine = ContextRetrievalEngine(session=session, llm_provider=_make_llm())

    res = await engine.query_context(
        ContextQueryRequest(
            organization_id=org_b_id,
            agent_id=uuid.uuid4(),
            user_id=user_a.id,
            require_user_scope=True,
            query="Can remote employees work from public Wi-Fi without VPN?",
        )
    )
    assert res.context == []
    assert res.relevance_metadata["abstained"] is True
    assert res.relevance_metadata["abstention_reason"] == "unauthorized_user_or_org"


@pytest.mark.asyncio
async def test_auth_matrix_unauthorized_folder_excluded():
    corpus = [c for c in build_seed_corpus() if c.claim_id_str == "00000000-0000-0000-0000-000000000101"]
    corpus[0].evidence[0].document.folder_id = uuid.UUID("99999999-9999-9999-9999-999999999999")
    user_a = SimpleNamespace(id=uuid.uuid4(), organization_id=ORG_A_ID, is_active=True, status=RecordStatus.ACTIVE)
    session = _make_auth_session(user_obj=user_a, claims=corpus)
    engine = ContextRetrievalEngine(session=session, llm_provider=_make_llm())

    res = await engine.query_context(
        ContextQueryRequest(
            organization_id=ORG_A_ID,
            agent_id=uuid.uuid4(),
            user_id=user_a.id,
            authorized_folder_ids=["11111111-1111-1111-1111-111111111111"],
            require_user_scope=True,
            query="Can remote employees work from public Wi-Fi without VPN?",
        )
    )
    assert res.context == []
    assert res.relevance_metadata["abstained"] is True


@pytest.mark.asyncio
async def test_auth_matrix_unauthenticated_caller_denied():
    session = AsyncMock()
    engine = ContextRetrievalEngine(session=session, llm_provider=_make_llm())

    res = await engine.query_context(
        ContextQueryRequest(
            organization_id=ORG_A_ID,
            agent_id=uuid.uuid4(),
            user_id=None,
            require_user_scope=True,
            query="Can remote employees work from public Wi-Fi without VPN?",
        )
    )
    assert res.context == []
    assert res.relevance_metadata["abstained"] is True
    assert res.relevance_metadata["abstention_reason"] == "unauthorized_unauthenticated_caller"


@pytest.mark.asyncio
async def test_auth_matrix_revoked_user_denied():
    revoked_user = SimpleNamespace(id=uuid.uuid4(), organization_id=ORG_A_ID, is_active=False, status="revoked")
    session = _make_auth_session(user_obj=revoked_user, claims=[])
    engine = ContextRetrievalEngine(session=session, llm_provider=_make_llm())

    res = await engine.query_context(
        ContextQueryRequest(
            organization_id=ORG_A_ID,
            agent_id=uuid.uuid4(),
            user_id=revoked_user.id,
            require_user_scope=True,
            query="Can remote employees work from public Wi-Fi without VPN?",
        )
    )
    assert res.context == []
    assert res.relevance_metadata["abstained"] is True
    assert res.relevance_metadata["abstention_reason"] == "unauthorized_user_or_org"
