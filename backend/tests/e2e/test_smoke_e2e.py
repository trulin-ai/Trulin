"""Selenium E2E smoke tests for Trulin Copilot & Document Reader.

Covers the 6 approved smoke flows against an isolated test organization and
MockLLMProvider:
1. Greeting ("Hi") returns a friendly reply with 0 citation cards.
2. Verified Q&A shows an answer, status badge, and >= 1 citation card.
3. Clicking a citation opens/highlights the evidence span.
4. Unsupported question shows the abstention state with 0 citations.
5. Quoted copy-pasted question with trailing `",` is treated as a clean question.
6. Seeded document opens in preview and the parsed download works.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from tests.e2e.conftest import send_chat_prompt, wait_for_testid


pytestmark = pytest.mark.e2e


def _open_copilot(driver: webdriver.Chrome, frontend_url: str) -> None:
    driver.get(frontend_url)
    nav_btn = WebDriverWait(driver, 25.0).until(
        EC.element_to_be_clickable((By.CSS_SELECTOR, 'button[title="AI Copilot"]'))
    )
    nav_btn.click()
    wait_for_testid(driver, "chat-input", timeout=20.0)


def test_e2e_greeting_returns_reply_with_zero_citations(
    driver: webdriver.Chrome,
    e2e_frontend_url: str,
) -> None:
    _open_copilot(driver, e2e_frontend_url)
    send_chat_prompt(driver, "Hi")

    last_msg = driver.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')[-1]
    assert "trulin" in last_msg.text.lower() or "help" in last_msg.text.lower()
    assert last_msg.find_elements(By.CSS_SELECTOR, '[data-testid="citation-source-card"]') == []


def test_e2e_verified_qa_renders_answer_badge_and_citation_card(
    driver: webdriver.Chrome,
    e2e_frontend_url: str,
) -> None:
    _open_copilot(driver, e2e_frontend_url)
    send_chat_prompt(driver, "What refund rules apply to Google Cloud billing inaccuracies?")

    last_msg = driver.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')[-1]
    badge = last_msg.find_element(By.CSS_SELECTOR, '[data-testid="answer-status-badge"]')
    assert "SUPPORTED BY VERIFIED RULES" in badge.text

    cards = last_msg.find_elements(By.CSS_SELECTOR, '[data-testid="citation-source-card"]')
    assert len(cards) >= 1
    assert "Google Cloud Platform Terms Of Service" in cards[0].text


def test_e2e_clicking_citation_shows_evidence_span(
    driver: webdriver.Chrome,
    e2e_frontend_url: str,
    e2e_seeded_corpus: dict[str, Any],
) -> None:
    _open_copilot(driver, e2e_frontend_url)
    send_chat_prompt(driver, "What refund rules apply to Google Cloud billing inaccuracies?")

    last_msg = driver.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')[-1]
    card = last_msg.find_element(By.CSS_SELECTOR, '[data-testid="citation-source-card"]')
    card.click()

    span = last_msg.find_element(By.CSS_SELECTOR, '[data-testid="evidence-span"]')
    assert "credit for the Services" in span.text or e2e_seeded_corpus["claim_text"] in span.text


def test_e2e_unsupported_question_shows_abstention_with_zero_citations(
    driver: webdriver.Chrome,
    e2e_frontend_url: str,
) -> None:
    _open_copilot(driver, e2e_frontend_url)
    send_chat_prompt(driver, "What is Google Cloud's uptime SLA percentage guarantee for 2027?")

    last_msg = driver.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')[-1]
    abstention = last_msg.find_element(By.CSS_SELECTOR, '[data-testid="abstention-message"]')
    assert abstention.text.strip() != ""
    badge = last_msg.find_element(By.CSS_SELECTOR, '[data-testid="answer-status-badge"]')
    assert "NO VERIFIED RULE FOUND" in badge.text
    assert last_msg.find_elements(By.CSS_SELECTOR, '[data-testid="citation-source-card"]') == []


def test_e2e_quoted_json_question_is_treated_as_clean_question(
    driver: webdriver.Chrome,
    e2e_frontend_url: str,
) -> None:
    _open_copilot(driver, e2e_frontend_url)
    send_chat_prompt(driver, '"What refund rules apply to Google Cloud billing inaccuracies?",')

    last_msg = driver.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')[-1]
    assert "CLARIFICATION NEEDED" not in last_msg.text
    badge = last_msg.find_element(By.CSS_SELECTOR, '[data-testid="answer-status-badge"]')
    assert "SUPPORTED BY VERIFIED RULES" in badge.text
    cards = last_msg.find_elements(By.CSS_SELECTOR, '[data-testid="citation-source-card"]')
    assert len(cards) >= 1


def test_e2e_document_preview_and_parsed_download(
    driver: webdriver.Chrome,
    e2e_frontend_url: str,
    e2e_seeded_corpus: dict[str, Any],
    download_dir: Path,
) -> None:
    driver.get(e2e_frontend_url)
    nav_btn = WebDriverWait(driver, 25.0).until(
        EC.element_to_be_clickable((By.CSS_SELECTOR, 'button[title="Document Explorer"]'))
    )
    nav_btn.click()

    doc_title = e2e_seeded_corpus["doc_title"]
    doc_item = WebDriverWait(driver, 20.0).until(
        EC.element_to_be_clickable((By.XPATH, f"//*[contains(text(), '{doc_title}')]"))
    )
    doc_item.click()

    preview = wait_for_testid(driver, "document-preview", timeout=25.0)
    assert "Billing and refunds" in preview.text or "credit for the Services" in preview.text

    export_btn = WebDriverWait(driver, 15.0).until(
        EC.element_to_be_clickable((By.CSS_SELECTOR, '[data-testid="document-export-trigger"]'))
    )
    export_btn.click()

    dl_link = WebDriverWait(driver, 10.0).until(
        EC.element_to_be_clickable((By.CSS_SELECTOR, '[data-testid="document-download"]'))
    )
    href = dl_link.get_attribute("href") or ""
    assert "parsed=true" in href
    dl_link.click()

    def _downloaded(_d: webdriver.Chrome) -> bool:
        files = [p for p in download_dir.iterdir() if not p.name.endswith(".crdownload")]
        return len(files) >= 1 and files[0].stat().st_size > 0

    WebDriverWait(driver, 15.0).until(_downloaded)
