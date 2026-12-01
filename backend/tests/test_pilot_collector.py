"""Unit tests for pilot question collector: greeting filtering, PII masking, secret exclusion, and response linkage."""

import json
from pathlib import Path

from scripts.collect_and_label_pilot_questions import (
    contains_secret,
    is_noise_message,
    mask_pii,
    write_queue,
)


def test_noise_greeting_and_short_fragment_filtering():
    assert is_noise_message("hello")
    assert is_noise_message("Hi!")
    assert is_noise_message("Thanks")
    assert is_noise_message("yes")
    assert is_noise_message("   ")
    assert is_noise_message("ok")
    assert not is_noise_message("Can I get a refund?")
    assert not is_noise_message("What is the notice period for termination?")


def test_pii_masking_and_secret_exclusion():
    raw = "Contact alice@contoso.com or 415-555-1234 for employee emp-123456 account 1234567890"
    masked = mask_pii(raw)
    assert "[EMAIL]" in masked
    assert "[PHONE]" in masked
    assert "[EMP_ID]" in masked
    assert "[ACCOUNT_NUM]" in masked
    assert "alice@contoso.com" not in masked

    assert contains_secret("Here is my key sk-abcd1234efgh5678ijkl")
    assert contains_secret("Authorization: Bearer abcdefghijklmnopqrstuvwxyz")
    assert contains_secret("password=mysecretvalue")
    assert not contains_secret("What is the standard refund window?")


def test_write_queue_preserves_response_linkage_and_filters(tmp_path: Path):
    out = tmp_path / "queue.jsonl"
    items = [
        {"question": "hi"},
        {"question": "Bearer abcdefghijklmnopqrstuvwxyz123456"},
        {
            "question": "Can alice@contoso.com transfer a license?",
            "organization_id": "org-1",
            "workspace_id": "microsoft_llm_v1",
            "source": "chat_logs",
            "response_id": "resp-1",
            "agent_status": "ANSWERED",
            "agent_decision": "ANSWERED",
            "cited_claim_ids": ["claim-1"],
            "user_feedback": "helpful",
        },
        {
            "question": "Can alice@contoso.com transfer a license?",
            "organization_id": "org-1",
            "workspace_id": "microsoft_llm_v1",
            "source": "chat_logs",
        },
    ]
    added = write_queue(items, out, rebuild=True)
    assert added == 1
    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["question"] == "Can [EMAIL] transfer a license?"
    assert row["response_id"] == "resp-1"
    assert row["agent_status"] == "ANSWERED"
    assert row["cited_claim_ids"] == ["claim-1"]
    assert row["user_feedback"] == "helpful"


def test_weekly_pilot_review_buckets_and_golden_export(tmp_path: Path):
    from scripts.weekly_pilot_review import build_weekly_review, export_labeled_golden_split

    items = [
        {
            "question_id": "pq_1",
            "question": "Can we transfer a license?",
            "agent_status": "ANSWERED",
            "user_feedback": "helpful",
            "label_status": "LABELED",
            "expected_status": "ANSWERED",
            "expected_claim_ids": ["c1"],
            "required_facts": ["transfer"],
        },
        {
            "question_id": "pq_2",
            "question": "What is the Palo Alto port?",
            "agent_status": "ABSTAINED",
            "user_feedback": "should_have_answered",
            "label_status": "PENDING_SME_LABEL",
        },
        {
            "question_id": "pq_3",
            "question": "Slow query example?",
            "agent_status": "ERROR_TIMEOUT",
            "user_feedback": None,
            "label_status": "PENDING_SME_LABEL",
        },
    ]
    rep = build_weekly_review(items, claim_backlog=800, sample_pct=1.0)
    assert rep["total_queue_items"] == 3
    assert rep["labeled_items"] == 1
    assert rep["claim_review_backlog"] == 800
    assert rep["counts"]["negative_feedback"] == 1
    assert rep["counts"]["abstentions"] == 1
    assert rep["counts"]["timeouts_and_provider_errors"] == 1
    assert rep["counts"]["answered_random_sample"] == 1

    out_golden = tmp_path / "pilot_real.jsonl"
    exported = export_labeled_golden_split(items, out_golden)
    assert exported == 1
    case = json.loads(out_golden.read_text(encoding="utf-8").splitlines()[0])
    assert case["case_id"] == "pq_1"
    assert case["expected_claim_ids"] == ["c1"]
