import uuid
import pytest
import httpx
from app.main import app
from app.core.security import create_access_token
from tests.unit.test_auth_tenant_isolation_runtime import _seed_two_tenants, _delete_two_tenants


@pytest.fixture
async def chat_identity():
    ids = await _seed_two_tenants()
    try:
        yield ids
    finally:
        await _delete_two_tenants(ids)

@pytest.mark.anyio
async def test_chat_session_lifecycle_and_message_processing(chat_identity):
    org_id = str(chat_identity[0])
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        token = create_access_token(subject=str(chat_identity[2]), claims={"session_id": chat_identity[5]})
        client.headers["Authorization"] = f"Bearer {token}"
        test_user = {"id": str(chat_identity[2]), "name": "Tenant A user", "role": "admin"}

        # 2. Create a new chat session for this user
        create_res = await client.post(
            "/v1/chat/sessions",
            json={
                "organization_id": org_id,
                "user_id": test_user["id"],
                "user_name": test_user["name"],
                "user_role": test_user["role"],
                "title": "Refund Policy Inquiry",
            }
        )
        assert create_res.status_code == 200
        session = create_res.json()
        session_id = session["id"]
        assert session["title"] == "Refund Policy Inquiry"
        assert session["user_name"] == test_user["name"]

        # 3. List sessions for this user
        list_res = await client.get(f"/v1/chat/sessions?organization_id={org_id}&user_id={test_user['id']}")
        assert list_res.status_code == 200
        sessions = list_res.json()
        assert any(s["id"] == session_id for s in sessions)

        # 4. Post a user message and get grounded response
        msg_res = await client.post(
            f"/v1/chat/sessions/{session_id}/messages",
            json={
                "organization_id": org_id,
                "content": "What is our company refund window for enterprise tiers?",
                "user_id": test_user["id"],
                "user_name": test_user["name"],
                "user_role": test_user["role"],
            }
        )
        assert msg_res.status_code == 200
        msg_data = msg_res.json()
        assert "user_message" in msg_data
        assert "assistant_message" in msg_data
        assert msg_data["user_message"]["content"] == "What is our company refund window for enterprise tiers?"
        
        assistant_msg = msg_data["assistant_message"]
        assert assistant_msg["role"] == "assistant"
        assert "metadata_json" in assistant_msg
        assert assistant_msg["metadata_json"]["mode"] == "document_qa"
        assert "answer_status" in assistant_msg["metadata_json"]
        assert "decision" in assistant_msg["metadata_json"]
        assert "citations" in assistant_msg["metadata_json"]
        assert "verification" in assistant_msg["metadata_json"]
        assert "is_verified" in assistant_msg["metadata_json"]["verification"]
        if assistant_msg["metadata_json"]["citations"]:
            first_c = assistant_msg["metadata_json"]["citations"][0]
            assert "evidence_lane" in first_c

        # 4b. Test Mode B: Action Evaluation request
        action_res = await client.post(
            f"/v1/chat/sessions/{session_id}/messages",
            json={
                "organization_id": org_id,
                "content": "Can I approve a $5000 refund exception for enterprise client Acme?",
                "user_id": test_user["id"],
                "user_name": test_user["name"],
                "user_role": test_user["role"],
            }
        )
        assert action_res.status_code == 200
        action_data = action_res.json()
        action_assistant = action_data["assistant_message"]
        assert action_assistant["metadata_json"]["mode"] == "action_evaluation"
        assert action_assistant["metadata_json"]["decision"] in ["ALLOW", "BLOCK", "REQUIRE_REVIEW", "CLARIFY"]
        assert action_assistant["metadata_json"]["audit_id"] is not None

        # 5. Fetch complete session with messages
        detail_res = await client.get(f"/v1/chat/sessions/{session_id}")
        assert detail_res.status_code == 200
        detail = detail_res.json()
        assert len(detail["messages"]) >= 4

        # 5b. Rename the chat session via PATCH
        rename_res = await client.patch(
            f"/v1/chat/sessions/{session_id}",
            json={"title": "Updated Refund Policy Inquiry Title"}
        )
        assert rename_res.status_code == 200
        assert rename_res.json()["title"] == "Updated Refund Policy Inquiry Title"

        # 6. Delete the chat session
        del_res = await client.delete(f"/v1/chat/sessions/{session_id}")
        assert del_res.status_code == 200
        assert del_res.json()["status"] == "deleted"

        # 7. Confirm 404 after deletion
        get_deleted = await client.get(f"/v1/chat/sessions/{session_id}")
        assert get_deleted.status_code == 404
