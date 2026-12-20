"""Selenium E2E smoke & failure-state tests for Trulin Copilot & Document Reader.

Covers 9 read-only flows against an isolated test organization and MockLLMProvider:
1. Greeting ("Hi") returns a friendly reply with 0 citation cards.
2. Verified Q&A shows an answer, status badge, and >= 1 citation card.
3. Clicking a citation opens/highlights the evidence span.
4. Unsupported question shows the abstention state with 0 citations.
5. Quoted copy-pasted question with trailing `",` is treated as a clean question.
6. Seeded document opens in preview and extracted plain-text download works.
7. Candidate-only claim stays excluded (NO VERIFIED RULE FOUND, 0 citations).
8. Approval-authority query without approver evidence abstains cleanly.
9. Genuine same-scope conflict renders dispute pathways (Path A / Path B).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC

from tests.e2e.conftest import get_e2e_wait_timeout, send_chat_prompt, wait_for_condition, wait_for_testid


pytestmark = pytest.mark.e2e

_GLOBAL_COPILOT_BUTTON = (
    '//header[contains(@class, "global-top-bar")]//nav//button[normalize-space(.)="AI Copilot"]'
)
_GLOBAL_DOCUMENTS_BUTTON = (
    '//header[contains(@class, "global-top-bar")]//nav//button[normalize-space(.)="Documents"]'
)


def _ensure_copilot_open(driver: Any, frontend_url: str) -> None:
    if not driver.find_elements(By.CSS_SELECTOR, '[data-testid="chat-input"]'):
        if not driver.find_elements(By.XPATH, _GLOBAL_COPILOT_BUTTON):
            driver.get(frontend_url)
        nav_btn = wait_for_condition(
            driver,
            EC.element_to_be_clickable((By.XPATH, _GLOBAL_COPILOT_BUTTON)),
            timeout=get_e2e_wait_timeout(25.0),
            expected_state="Authenticated global header exposes the AI Copilot navigation button",
            failed_selector=_GLOBAL_COPILOT_BUTTON,
        )
        nav_btn.click()
        wait_for_testid(driver, "chat-input")


def test_e2e_greeting_returns_reply_with_zero_citations(
    driver: Any,
    e2e_frontend_url: str,
) -> None:
    _ensure_copilot_open(driver, e2e_frontend_url)
    send_chat_prompt(driver, "Hi")

    last_msg = driver.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')[-1]
    assert "trulin" in last_msg.text.lower() or "help" in last_msg.text.lower()
    assert last_msg.find_elements(By.CSS_SELECTOR, '[data-testid="citation-source-card"]') == []


def test_e2e_verified_qa_renders_answer_badge_and_citation_card(
    driver: Any,
    e2e_frontend_url: str,
) -> None:
    _ensure_copilot_open(driver, e2e_frontend_url)
    send_chat_prompt(driver, "What refund rules apply to Google Cloud billing inaccuracies?")

    last_msg = driver.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')[-1]
    badge = last_msg.find_element(By.CSS_SELECTOR, '[data-testid="answer-status-badge"]')
    assert "SUPPORTED BY VERIFIED RULES" in badge.text

    cards = last_msg.find_elements(By.CSS_SELECTOR, '[data-testid="citation-source-card"]')
    assert len(cards) >= 1
    assert "Google Cloud Platform Terms Of Service" in cards[0].text


def test_e2e_clicking_citation_shows_evidence_span(
    driver: Any,
    e2e_frontend_url: str,
    e2e_seeded_corpus: dict[str, Any],
) -> None:
    _ensure_copilot_open(driver, e2e_frontend_url)
    send_chat_prompt(driver, "What refund rules apply to Google Cloud billing inaccuracies?")

    last_msg = driver.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')[-1]
    card = last_msg.find_element(By.CSS_SELECTOR, '[data-testid="citation-source-card"]')
    card.click()

    span = last_msg.find_element(By.CSS_SELECTOR, '[data-testid="evidence-span"]')
    assert "credit for the Services" in span.text or e2e_seeded_corpus["claim_text"] in span.text


def test_e2e_unsupported_question_shows_abstention_with_zero_citations(
    driver: Any,
    e2e_frontend_url: str,
) -> None:
    _ensure_copilot_open(driver, e2e_frontend_url)
    send_chat_prompt(driver, "What is Google Cloud's uptime SLA percentage guarantee for 2027?")

    last_msg = driver.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')[-1]
    abstention = last_msg.find_element(By.CSS_SELECTOR, '[data-testid="abstention-message"]')
    assert abstention.text.strip() != ""
    badge = last_msg.find_element(By.CSS_SELECTOR, '[data-testid="answer-status-badge"]')
    assert "NO VERIFIED RULE FOUND" in badge.text
    assert last_msg.find_elements(By.CSS_SELECTOR, '[data-testid="citation-source-card"]') == []


def test_e2e_quoted_json_question_is_treated_as_clean_question(
    driver: Any,
    e2e_frontend_url: str,
) -> None:
    _ensure_copilot_open(driver, e2e_frontend_url)
    send_chat_prompt(driver, '"What refund rules apply to Google Cloud billing inaccuracies?",')

    last_msg = driver.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')[-1]
    assert "CLARIFICATION NEEDED" not in last_msg.text
    badge = last_msg.find_element(By.CSS_SELECTOR, '[data-testid="answer-status-badge"]')
    assert "SUPPORTED BY VERIFIED RULES" in badge.text
    cards = last_msg.find_elements(By.CSS_SELECTOR, '[data-testid="citation-source-card"]')
    assert len(cards) >= 1


def test_e2e_candidate_only_claim_shows_no_verified_rule_found(
    driver: Any,
    e2e_frontend_url: str,
) -> None:
    _ensure_copilot_open(driver, e2e_frontend_url)
    send_chat_prompt(driver, "What license does Google grant Customer to use Google Maps Core Services?")

    last_msg = driver.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')[-1]
    badge = last_msg.find_element(By.CSS_SELECTOR, '[data-testid="answer-status-badge"]')
    assert "NO VERIFIED RULE FOUND" in badge.text
    assert last_msg.find_elements(By.CSS_SELECTOR, '[data-testid="citation-source-card"]') == []


def test_e2e_approval_authority_abstains_without_approver_evidence(
    driver: Any,
    e2e_frontend_url: str,
) -> None:
    _ensure_copilot_open(driver, e2e_frontend_url)
    send_chat_prompt(driver, "Who is responsible or authorized to approve this?")

    last_msg = driver.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')[-1]
    badge = last_msg.find_element(By.CSS_SELECTOR, '[data-testid="answer-status-badge"]')
    assert "SUPPORTED BY VERIFIED RULES" not in badge.text
    assert ("NO VERIFIED RULE FOUND" in badge.text) or ("MISSING APPROVAL AUTHORITY" in badge.text)
    assert last_msg.find_elements(By.CSS_SELECTOR, '[data-testid="citation-source-card"]') == []


def test_e2e_genuine_conflict_renders_dispute_pathways(
    driver: Any,
    e2e_frontend_url: str,
) -> None:
    _ensure_copilot_open(driver, e2e_frontend_url)
    send_chat_prompt(driver, "How long is Customer Data retained after account cancellation?")

    last_msg = driver.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')[-1]
    text_low = last_msg.text.lower()
    assert "path a" in text_low and "path b" in text_low
    assert "disagree" in text_low or "dispute" in text_low or "conflict" in text_low
    # Both pathways must address the same post-cancellation retention question with incompatible durations
    assert "30 days" in text_low and "90 days" in text_low


def test_e2e_document_preview_and_parsed_download(
    driver: Any,
    e2e_frontend_url: str,
    e2e_seeded_corpus: dict[str, Any],
    download_dir: Path,
) -> None:
    if not driver.find_elements(By.CSS_SELECTOR, 'button[title="Document Explorer"]'):
        driver.get(e2e_frontend_url)
    nav_btn = wait_for_condition(
        driver,
        EC.element_to_be_clickable((By.XPATH, _GLOBAL_DOCUMENTS_BUTTON)),
        timeout=get_e2e_wait_timeout(25.0),
        expected_state="Authenticated global header exposes Documents navigation",
        failed_selector=_GLOBAL_DOCUMENTS_BUTTON,
    )
    nav_btn.click()

    doc_title = e2e_seeded_corpus["doc_title"]

    preview_selector = f"//tr[.//td[contains(normalize-space(.), '{doc_title}')]]//button[normalize-space()='Preview']"

    def _click_doc(d: Any) -> bool:
        matches = d.find_elements(By.XPATH, preview_selector)
        if not matches or not matches[0].is_displayed() or not matches[0].is_enabled():
            return False
        matches[0].click()
        return True

    wait_for_condition(
        driver,
        _click_doc,
        timeout=get_e2e_wait_timeout(20.0),
        expected_state="Seeded verified document row exposes its Preview action",
        failed_selector=preview_selector,
        ignored_exceptions=(StaleElementReferenceException,),
    )

    preview_content_selector = '[data-testid="document-preview"]'

    def _preview_shows_seeded_content(d: Any) -> Any | bool:
        for candidate in d.find_elements(By.CSS_SELECTOR, preview_content_selector):
            if not candidate.is_displayed():
                continue
            visible_text = candidate.text
            if "Billing and refunds" in visible_text or "credit for the Services" in visible_text:
                return candidate
        return False

    preview = wait_for_condition(
        driver,
        _preview_shows_seeded_content,
        timeout=get_e2e_wait_timeout(25.0),
        expected_state="Document preview renders the seeded billing heading or verified claim text",
        failed_selector=f'{preview_content_selector} with visible "Billing and refunds" or "credit for the Services" text',
    )
    assert "Billing and refunds" in preview.text or "credit for the Services" in preview.text

    export_btn = wait_for_condition(
        driver,
        EC.element_to_be_clickable((By.CSS_SELECTOR, '[data-testid="document-export-trigger"]')),
        timeout=get_e2e_wait_timeout(15.0),
        expected_state="Document preview exposes its Export menu",
        failed_selector='[data-testid="document-export-trigger"]',
    )
    export_btn.click()

    plain_text_export = wait_for_condition(
        driver,
        EC.element_to_be_clickable((By.XPATH, "//button[.//span[normalize-space()='Export Plain Text']]")),
        timeout=get_e2e_wait_timeout(10.0),
        expected_state="Export menu exposes extracted plain text download",
        failed_selector="button with accessible label Export Plain Text",
    )
    files_before = {path.name for path in download_dir.iterdir()}
    plain_text_export.click()

    is_remote = bool(
        os.getenv("SELENIUM_REMOTE_URL")
        or (os.getenv("BROWSERSTACK_USERNAME") and os.getenv("BROWSERSTACK_ACCESS_KEY"))
    )
    if not is_remote:
        def _downloaded(_d: Any) -> Path | bool:
            files = [
                path for path in download_dir.iterdir()
                if path.name not in files_before and not path.name.endswith(".crdownload") and path.is_file()
            ]
            return files[0] if files and files[0].stat().st_size > 0 else False

        downloaded = wait_for_condition(
            driver,
            _downloaded,
            timeout=15.0,
            expected_state="Extracted document text is downloaded to the isolated browser download directory",
            failed_selector="new non-empty *.txt download file",
        )
        assert "credit for the Services" in downloaded.read_text(encoding="utf-8")
