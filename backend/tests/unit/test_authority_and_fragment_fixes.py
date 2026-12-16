"""Regression tests for Priority 3C (approval authority) and Priority 3D (fragment explanation)."""

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.input_understanding import InputUnderstandingService
from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer


def test_group_owner_approval_authority_recognized():
    citations = [
        {
            "claim_id": "8ccc38d1-6e05-5619-bb19-e62ccba0e020",
            "claim_text": "The owner of the group can approve or deny membership requests and can delegate control of group membership.",
            "subject": "owner of the group",
            "evidence": "The owner of the group can approve or deny membership requests and can delegate control of group membership.",
        }
    ]
    assert PolicyAnswerSynthesizer._has_approver_authority_evidence(citations) is True


def test_explain_requirement_not_flagged_as_fragment():
    query = (
        "Explain what this requirement means: "
        "'The owner of the group can approve or deny membership requests and can delegate control of group membership.'"
    )
    res = InputUnderstandingService.analyze(query)
    assert res.clarification_needed is False
    assert res.input_type == "clean_question"
