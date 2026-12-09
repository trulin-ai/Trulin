"""Selenium E2E test harness fixtures.

Starts isolated backend (with LLM_PROVIDER=mock) and frontend (Vite) processes,
seeds a dedicated test Organization/User/Document/Verified-Claim in PostgreSQL,
configures headless Chrome via Selenium Manager, captures screenshot + page source
on failure, and cleans up all seeded data on teardown.
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Generator

import pytest
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from sqlalchemy import delete

from app.core.security import create_access_token, get_password_hash
from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus, RecordStatus, UserRole
from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.claim_trust_score import ClaimTrustScore
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.organization import Organization
from app.db.models.user import User
from app.llm.mock_provider import MockLLMProvider


REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIR = REPO_ROOT / "frontend"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--headed",
        action="store_true",
        default=False,
        help="Run Selenium Chrome browser in headed (visible) mode.",
    )


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[Any]):
    outcome = yield
    rep = outcome.get_result()
    setattr(item, f"rep_{rep.when}", rep)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_http_ready(url: str, timeout_s: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                if resp.status < 500:
                    return
        except Exception as exc:
            last_err = exc
        time.sleep(0.25)
    raise RuntimeError(f"Service at {url} did not become ready within {timeout_s}s: {last_err}")


@pytest.fixture(scope="session")
def e2e_backend_url() -> Generator[str, None, None]:
    port = _find_free_port()
    env = os.environ.copy()
    env["LLM_PROVIDER"] = "mock"
    env["PYTHONPATH"] = str(BACKEND_DIR)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_http_ready(f"{base_url}/docs", timeout_s=30.0)
        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture(scope="session")
def e2e_frontend_url(e2e_backend_url: str) -> Generator[str, None, None]:
    port = _find_free_port()
    env = os.environ.copy()
    env["VITE_API_BASE_URL"] = e2e_backend_url
    npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
    proc = subprocess.Popen(
        [npm_cmd, "run", "dev", "--", "--port", str(port), "--host", "127.0.0.1"],
        cwd=str(FRONTEND_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_http_ready(base_url, timeout_s=30.0)
        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture(scope="session")
def e2e_seeded_corpus() -> Generator[dict[str, Any], None, None]:
    uid = uuid.uuid4().hex[:8]
    provider = MockLLMProvider()
    state: dict[str, Any] = {}

    async def _seed() -> None:
        async with AsyncSessionLocal() as session:
            org = Organization(name=f"E2E Smoke Org {uid}", slug=f"e2e-smoke-{uid}", setup_completed=True)
            session.add(org)
            await session.flush()

            user = User(
                organization_id=org.id,
                email=f"e2e_{uid}@trulin.test",
                name="E2E Smoke Tester",
                hashed_password=get_password_hash("e2e-pass-not-used"),
                role=UserRole.ADMIN,
                status=RecordStatus.ACTIVE,
            )
            session.add(user)
            await session.flush()

            ds = DataSource(
                organization_id=org.id,
                name="E2E Smoke Source",
                source_type="file_upload",
                external_id=f"e2e-src-{uid}",
                authority_level=90,
            )
            session.add(ds)
            await session.flush()

            doc_title = "Google Cloud Platform Terms Of Service"
            claim_text = "Refunds given by Google for billing inaccuracies will only be in the form of credit for the Services."
            doc_content = f"# Billing and refunds\n\n{claim_text}\n"
            doc = Document(
                organization_id=org.id,
                source_id=ds.id,
                title=doc_title,
                document_type="policy",
                content_uri=doc_content,
                content_hash=f"e2e-doc-{uid}",
                status=RecordStatus.ACTIVE,
            )
            session.add(doc)
            await session.flush()

            ver = DocumentVersion(
                document_id=doc.id,
                version_number=1,
                is_current=True,
                content_uri=doc_content,
                content_hash=f"e2e-ver-{uid}",
            )
            session.add(ver)
            await session.flush()

            emb = await provider.get_embedding(f"{claim_text} Google will_issue_refunds_solely_as_service_credits Billing and refunds")
            claim = Claim(
                organization_id=org.id,
                document_version_id=ver.id,
                claim_text=claim_text,
                subject="Google",
                predicate="will_issue_refunds_solely_as_service_credits",
                object=claim_text,
                claim_type="policy",
                status=ClaimStatus.VERIFIED,
                embedding=emb,
                embedding_model="mock-v2",
                embedding_dim=len(emb),
            )
            session.add(claim)
            await session.flush()

            session.add(
                ClaimEvidence(
                    claim_id=claim.id,
                    document_id=doc.id,
                    evidence_type="verbatim_quote",
                    page_number=1,
                    section="Billing and refunds",
                    text_span=claim_text,
                )
            )
            session.add(
                ClaimTrustScore(
                    claim_id=claim.id,
                    source_score=0.95,
                    freshness_score=0.95,
                    evidence_score=0.95,
                    consistency_score=0.95,
                    authority_score=0.95,
                    overall_score=0.95,
                )
            )
            await session.commit()

            token = create_access_token(
                subject=str(user.id),
                claims={
                    "email": user.email,
                    "role": user.role.value,
                    "org_id": str(org.id),
                },
            )
            state["org_id"] = str(org.id)
            state["org_name"] = org.name
            state["org_slug"] = org.slug
            state["user_id"] = str(user.id)
            state["user_email"] = user.email
            state["user_name"] = user.name
            state["user_role"] = user.role.value
            state["doc_id"] = str(doc.id)
            state["doc_title"] = doc_title
            state["claim_text"] = claim_text
            state["token"] = token

    async def _cleanup() -> None:
        if "org_id" not in state:
            return
        async with AsyncSessionLocal() as session:
            await session.execute(delete(Organization).where(Organization.id == uuid.UUID(state["org_id"])))
            await session.commit()

    asyncio.run(_seed())
    try:
        yield state
    finally:
        asyncio.run(_cleanup())


@pytest.fixture
def download_dir(tmp_path: Path) -> Path:
    d = tmp_path / "downloads"
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def driver(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    download_dir: Path,
    e2e_frontend_url: str,
    e2e_seeded_corpus: dict[str, Any],
) -> Generator[webdriver.Chrome, None, None]:
    options = Options()
    if not request.config.getoption("--headed"):
        options.add_argument("--headless=new")
    options.add_argument("--window-size=1440,960")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_experimental_option(
        "prefs",
        {
            "download.default_directory": str(download_dir),
            "download.prompt_for_download": False,
            "download.directory_upgrade": True,
        },
    )

    drv = webdriver.Chrome(options=options)
    try:
        # Inject authenticated test user + isolated org into localStorage on the frontend origin
        import json

        user_obj = {
            "id": e2e_seeded_corpus["user_id"],
            "email": e2e_seeded_corpus["user_email"],
            "name": e2e_seeded_corpus["user_name"],
            "role": e2e_seeded_corpus["user_role"],
            "organization_id": e2e_seeded_corpus["org_id"],
        }
        org_obj = {
            "id": e2e_seeded_corpus["org_id"],
            "name": e2e_seeded_corpus["org_name"],
            "slug": e2e_seeded_corpus["org_slug"],
            "setup_completed": True,
        }
        drv.get(e2e_frontend_url)
        drv.execute_script(
            "window.localStorage.setItem('ctl_token', arguments[0]);"
            "window.localStorage.setItem('ctl_user', arguments[1]);"
            "window.localStorage.setItem('ctl_org', arguments[2]);"
            "window.localStorage.setItem('ctl_my_orgs', arguments[3]);"
            "window.localStorage.setItem('context_layer_active_org_id', arguments[4]);",
            e2e_seeded_corpus["token"],
            json.dumps(user_obj),
            json.dumps(org_obj),
            json.dumps([org_obj]),
            e2e_seeded_corpus["org_id"],
        )
        yield drv
    finally:
        rep = getattr(request.node, "rep_call", None)
        if rep is not None and rep.failed:
            fail_dir = tmp_path / "e2e_failures"
            fail_dir.mkdir(parents=True, exist_ok=True)
            safe_name = request.node.name.replace("/", "_").replace(":", "_")
            try:
                drv.save_screenshot(str(fail_dir / f"{safe_name}.png"))
                (fail_dir / f"{safe_name}.html").write_text(drv.page_source, encoding="utf-8")
            except Exception:
                pass
        drv.quit()


def wait_for_testid(drv: webdriver.Chrome, testid: str, timeout: float = 20.0):
    return WebDriverWait(drv, timeout).until(
        EC.visibility_of_element_located((By.CSS_SELECTOR, f'[data-testid="{testid}"]'))
    )


def wait_for_all_testid(drv: webdriver.Chrome, testid: str, timeout: float = 20.0):
    return WebDriverWait(drv, timeout).until(
        EC.presence_of_all_elements_located((By.CSS_SELECTOR, f'[data-testid="{testid}"]'))
    )


def send_chat_prompt(drv: webdriver.Chrome, prompt: str, timeout: float = 25.0) -> None:
    prior_count = len(drv.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]'))
    chat_input = WebDriverWait(drv, timeout).until(
        EC.element_to_be_clickable((By.CSS_SELECTOR, '[data-testid="chat-input"]'))
    )
    chat_input.clear()
    chat_input.send_keys(prompt)
    send_btn = WebDriverWait(drv, timeout).until(
        EC.element_to_be_clickable((By.CSS_SELECTOR, '[data-testid="chat-send"]'))
    )
    send_btn.click()

    # Wait for the new assistant message to appear AND finish streaming/rendering
    def _done(d: webdriver.Chrome) -> bool:
        msgs = d.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')
        if len(msgs) <= prior_count:
            return False
        inp = d.find_element(By.CSS_SELECTOR, '[data-testid="chat-input"]')
        if inp.get_attribute("disabled") is not None:
            return False
        return bool(msgs[-1].text.strip())

    WebDriverWait(drv, timeout).until(_done)
