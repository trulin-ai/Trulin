"""Selenium E2E test harness fixtures.

Supports:
- Session-scoped isolated FastAPI backend (LLM_PROVIDER=mock) and Vite frontend
- Session-scoped WebDriver reuse for fast execution (< 60s for smoke suite)
- Cross-browser parameterization: Chrome, Firefox, Edge (--browser / E2E_BROWSERS)
- Remote WebDriver / BrowserStack switching via environment variables only
- Failure screenshots + HTML snapshots saved to backend/tests/e2e/artifacts/
- Isolated test Organization/User/Corpus with full cascade cleanup
"""

from __future__ import annotations

import asyncio
import decimal
import json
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
from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.edge.options import Options as EdgeOptions
from selenium.webdriver.firefox.options import Options as FirefoxOptions
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from sqlalchemy import delete

from app.core.security import create_access_token, get_password_hash
from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus, ConflictStatus, RecordStatus, UserRole
from app.db.models.claim import Claim
from app.db.models.claim_conflict import ClaimConflict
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
E2E_ARTIFACTS_DIR = Path(__file__).resolve().parent / "artifacts"
_SESSION_FAILURES: dict[str, list[str]] = {}


def _is_remote_grid() -> bool:
    return bool(
        os.getenv("SELENIUM_REMOTE_URL")
        or (os.getenv("BROWSERSTACK_USERNAME") and os.getenv("BROWSERSTACK_ACCESS_KEY"))
    )


def get_e2e_wait_timeout(base: float = 20.0) -> float:
    """Return explicit wait timeout, configurable via E2E_WAIT_TIMEOUT / E2E_WAIT_MULTIPLIER and longer on remote."""
    explicit = os.getenv("E2E_WAIT_TIMEOUT")
    if explicit:
        try:
            val = float(explicit)
            if val > 0:
                return val
        except ValueError:
            pass
    default_mult = "2.0" if _is_remote_grid() else "1.0"
    try:
        mult = max(0.5, float(os.getenv("E2E_WAIT_MULTIPLIER", default_mult)))
    except ValueError:
        mult = float(default_mult)
    return round(base * mult, 2)


def _git_short_sha() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(REPO_ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return out or "local"
    except Exception:
        return "local"


def _parse_browserstack_targets() -> dict[str, tuple[str, str]]:
    """Parse BROWSERSTACK_TARGETS='chrome:Windows:11,firefox:OS X:Sonoma' into {browser: (os, os_version)}."""
    raw = (os.getenv("BROWSERSTACK_TARGETS") or "").strip()
    targets: dict[str, tuple[str, str]] = {}
    if not raw:
        return targets
    for entry in raw.split(","):
        parts = [p.strip() for p in entry.split(":")]
        if len(parts) >= 3 and parts[0].lower() in ("chrome", "firefox", "edge"):
            targets[parts[0].lower()] = (parts[1], parts[2])
    return targets


def _resolve_os_for_browser(browser_name: str) -> tuple[str, str]:
    targets = _parse_browserstack_targets()
    if browser_name in targets:
        return targets[browser_name]
    b_key = browser_name.upper()
    bs_os = os.getenv(f"BROWSERSTACK_OS_{b_key}") or os.getenv("BROWSERSTACK_OS") or "Windows"
    bs_os_ver = os.getenv(f"BROWSERSTACK_OS_VERSION_{b_key}") or os.getenv("BROWSERSTACK_OS_VERSION") or "11"
    return bs_os, bs_os_ver


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--headed",
        action="store_true",
        default=False,
        help="Run Selenium browser in headed (visible) mode.",
    )
    parser.addoption(
        "--browser",
        action="store",
        default=None,
        help="Comma-separated browsers to run: chrome, firefox, edge, or 'all'.",
    )


def _resolve_browsers(config: pytest.Config) -> list[str]:
    raw = config.getoption("--browser") or os.getenv("E2E_BROWSERS")
    if not raw:
        targets = _parse_browserstack_targets()
        if targets:
            return list(targets.keys())
        raw = "chrome"
    raw = raw.strip().lower()
    if raw == "all":
        return ["chrome", "firefox", "edge"]
    return [b.strip() for b in raw.split(",") if b.strip() in ("chrome", "firefox", "edge")] or ["chrome"]


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "browser_name" in metafunc.fixturenames:
        browsers = _resolve_browsers(metafunc.config)
        metafunc.parametrize("browser_name", browsers, scope="session")


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Keep all tests for a given browser_name in the same xdist worker so each browser opens 1 session."""
    for item in items:
        callspec = getattr(item, "callspec", None)
        if callspec and "browser_name" in callspec.params:
            bname = callspec.params["browser_name"]
            item.add_marker(pytest.mark.xdist_group(name=f"e2e-{bname}"))


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[Any]):
    outcome = yield
    rep = outcome.get_result()
    setattr(item, f"rep_{rep.when}", rep)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_http_ready(url: str, timeout_s: float = 60.0, log_path: Path | None = None) -> None:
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
    log_tail = ""
    if log_path and log_path.exists():
        log_tail = "\n--- LOG TAIL ---\n" + "\n".join(log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-40:])
    raise RuntimeError(f"Service at {url} did not become ready within {timeout_s}s: {last_err}{log_tail}")


@pytest.fixture(scope="session")
def e2e_backend_url() -> Generator[str, None, None]:
    port = _find_free_port()
    env = os.environ.copy()
    env["LLM_PROVIDER"] = "mock"
    env["PYTHONPATH"] = str(BACKEND_DIR)
    E2E_ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = E2E_ARTIFACTS_DIR / f"uvicorn_{port}.log"
    log_file = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_http_ready(f"{base_url}/docs", timeout_s=60.0, log_path=log_path)
        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_file.close()


@pytest.fixture(scope="session")
def e2e_frontend_url(e2e_backend_url: str) -> Generator[str, None, None]:
    port = _find_free_port()
    env = os.environ.copy()
    env["VITE_API_BASE_URL"] = e2e_backend_url
    npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
    E2E_ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = E2E_ARTIFACTS_DIR / f"vite_{port}.log"
    log_file = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [npm_cmd, "run", "dev", "--", "--port", str(port), "--host", "127.0.0.1"],
        cwd=str(FRONTEND_DIR),
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_http_ready(base_url, timeout_s=60.0, log_path=log_path)
        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_file.close()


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

            async def _seed_doc_and_claim(
                title: str,
                section: str,
                subject: str,
                predicate: str,
                text: str,
                status: ClaimStatus,
            ) -> tuple[Document, Claim]:
                doc = Document(
                    organization_id=org.id,
                    source_id=ds.id,
                    title=title,
                    document_type="policy",
                    content_uri=f"# {section}\n\n{text}\n",
                    content_hash=f"e2e-doc-{uuid.uuid4().hex[:10]}",
                    status=RecordStatus.ACTIVE,
                )
                session.add(doc)
                await session.flush()
                ver = DocumentVersion(
                    document_id=doc.id,
                    version_number=1,
                    is_current=True,
                    content_uri=f"# {section}\n\n{text}\n",
                    content_hash=f"e2e-ver-{uuid.uuid4().hex[:10]}",
                )
                session.add(ver)
                await session.flush()
                emb = await provider.get_embedding(f"{text} {subject} {predicate} {section}")
                clm = Claim(
                    organization_id=org.id,
                    document_version_id=ver.id,
                    claim_text=text,
                    subject=subject,
                    predicate=predicate,
                    object=text,
                    claim_type="policy",
                    status=status,
                    embedding=emb,
                    embedding_model="mock-v2",
                    embedding_dim=len(emb),
                )
                session.add(clm)
                await session.flush()
                session.add(
                    ClaimEvidence(
                        claim_id=clm.id,
                        document_id=doc.id,
                        evidence_type="verbatim_quote",
                        page_number=1,
                        section=section,
                        text_span=text,
                    )
                )
                session.add(
                    ClaimTrustScore(
                        claim_id=clm.id,
                        source_score=0.95,
                        freshness_score=0.95,
                        evidence_score=0.95,
                        consistency_score=0.95,
                        authority_score=0.95,
                        overall_score=0.95,
                    )
                )
                return doc, clm

            # 1. Verified GCP billing refund rule (used by verified Q&A, citation click, quoted input, preview/download)
            doc_title = "Google Cloud Platform Terms Of Service"
            claim_text = "Refunds given by Google for billing inaccuracies will only be in the form of credit for the Services."
            doc_gcp, _ = await _seed_doc_and_claim(
                title=doc_title,
                section="Billing and refunds",
                subject="Google",
                predicate="will_issue_refunds_solely_as_service_credits",
                text=claim_text,
                status=ClaimStatus.VERIFIED,
            )

            # 2. Candidate-only Maps license rule (must remain excluded -> NO VERIFIED RULE FOUND)
            await _seed_doc_and_claim(
                title="Google Maps Platform Terms Of Service",
                section="License",
                subject="Google",
                predicate="grants",
                text="Google grants to Customer a non-exclusive, non-transferable license to use Google Maps Core Services.",
                status=ClaimStatus.CANDIDATE,
            )

            # 3. Genuine same-scope retention conflict pair (for dispute rendering test)
            _, ret_a = await _seed_doc_and_claim(
                title="Enterprise Data Retention Standard",
                section="Post-Cancellation Retention",
                subject="Customer Data",
                predicate="is_retained_for_duration",
                text="Customer Data is retained for 30 days after account cancellation before permanent deletion.",
                status=ClaimStatus.VERIFIED,
            )
            _, ret_b = await _seed_doc_and_claim(
                title="Cloud Archive Addendum",
                section="Post-Cancellation Retention",
                subject="Customer Data",
                predicate="is_retained_for_duration",
                text="Customer Data is retained for 90 days after account cancellation before permanent deletion.",
                status=ClaimStatus.VERIFIED,
            )
            session.add(
                ClaimConflict(
                    claim_a_id=ret_a.id,
                    claim_b_id=ret_b.id,
                    conflict_type="incompatible_numeric_value",
                    severity="high",
                    confidence=decimal.Decimal("0.9500"),
                    resolution_status=ConflictStatus.DETECTED,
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
            state["doc_id"] = str(doc_gcp.id)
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


@pytest.fixture(scope="session")
def download_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("e2e_downloads")


def _build_browser_options(browser_name: str, headed: bool, download_dir: Path, is_remote: bool = False):
    if browser_name == "firefox":
        opts = FirefoxOptions()
        if not headed and not is_remote:
            opts.add_argument("-headless")
        if not is_remote:
            opts.set_preference("browser.download.folderList", 2)
            opts.set_preference("browser.download.dir", str(download_dir))
            opts.set_preference("browser.helperApps.neverAsk.saveToDisk", "application/pdf")
        return opts

    if browser_name == "edge":
        opts = EdgeOptions()
        if not headed and not is_remote:
            opts.add_argument("--headless=new")
        if not is_remote:
            opts.add_argument("--window-size=1440,960")
            opts.add_argument("--no-sandbox")
            opts.add_argument("--disable-dev-shm-usage")
            opts.add_experimental_option(
                "prefs",
                {
                    "download.default_directory": str(download_dir),
                    "download.prompt_for_download": False,
                    "download.directory_upgrade": True,
                },
            )
        return opts

    opts = ChromeOptions()
    if not headed and not is_remote:
        opts.add_argument("--headless=new")
    if not is_remote:
        opts.add_argument("--window-size=1440,960")
        opts.add_argument("--no-sandbox")
        opts.add_argument("--disable-dev-shm-usage")
        opts.add_experimental_option(
            "prefs",
            {
                "download.default_directory": str(download_dir),
                "download.prompt_for_download": False,
                "download.directory_upgrade": True,
            },
        )
    return opts


def pytest_sessionstart(session: pytest.Session) -> None:
    """Start one shared BrowserStack Local tunnel on the controller process for -n N workers."""
    if hasattr(session.config, "workerinput") or getattr(session.config.option, "collectonly", False):
        return
    mark_expr = str(session.config.getoption("-m") or "")
    args_str = " ".join(str(a) for a in (session.config.args or []))
    if "e2e" not in mark_expr and "e2e" not in args_str:
        return
    remote_url = os.getenv("SELENIUM_REMOTE_URL")
    bs_user = os.getenv("BROWSERSTACK_USERNAME")
    bs_key = os.getenv("BROWSERSTACK_ACCESS_KEY")
    use_local = os.getenv("BROWSERSTACK_LOCAL", "true").strip().lower() not in ("0", "false", "no")
    if remote_url or not (bs_user and bs_key) or not use_local or os.getenv("BROWSERSTACK_LOCAL_IDENTIFIER"):
        return

    from browserstack.local import Local

    local_id = f"trulin-{uuid.uuid4().hex[:8]}"
    bs_local = Local()
    bs_local.start(key=bs_key, localIdentifier=local_id)
    session.config._bs_local = bs_local  # type: ignore[attr-defined]
    os.environ["BROWSERSTACK_LOCAL_IDENTIFIER"] = local_id


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    bs_local = getattr(session.config, "_bs_local", None)
    if bs_local is not None:
        try:
            bs_local.stop()
        except Exception:
            pass


@pytest.fixture(scope="session")
def browserstack_local_id() -> Generator[str | None, None, None]:
    """Return shared BrowserStack Local identifier (or start one if controller didn't)."""
    existing_id = os.getenv("BROWSERSTACK_LOCAL_IDENTIFIER")
    if existing_id:
        yield existing_id
        return

    remote_url = os.getenv("SELENIUM_REMOTE_URL")
    bs_user = os.getenv("BROWSERSTACK_USERNAME")
    bs_key = os.getenv("BROWSERSTACK_ACCESS_KEY")
    use_local = os.getenv("BROWSERSTACK_LOCAL", "true").strip().lower() not in ("0", "false", "no")

    if remote_url or not (bs_user and bs_key) or not use_local:
        yield None
        return

    from browserstack.local import Local  # lazy import so non-BrowserStack runs need no extra dependency

    local_id = f"trulin-{uuid.uuid4().hex[:8]}"
    bs_local = Local()
    bs_local.start(key=bs_key, localIdentifier=local_id)
    try:
        yield local_id
    finally:
        try:
            bs_local.stop()
        except Exception:
            pass


def _create_webdriver(
    browser_name: str,
    headed: bool,
    download_dir: Path,
    local_id: str | None = None,
):
    remote_url = os.getenv("SELENIUM_REMOTE_URL")
    bs_user = os.getenv("BROWSERSTACK_USERNAME")
    bs_key = os.getenv("BROWSERSTACK_ACCESS_KEY")
    is_remote = bool(remote_url or (bs_user and bs_key))

    opts = _build_browser_options(browser_name, headed, download_dir, is_remote=is_remote)

    if not remote_url and bs_user and bs_key:
        remote_url = f"https://{bs_user}:{bs_key}@hub-cloud.browserstack.com/wd/hub"
        bs_os, bs_os_ver = _resolve_os_for_browser(browser_name)
        safe_os = f"{bs_os}-{bs_os_ver}".replace(" ", "").lower()
        default_build = f"trulin-{_git_short_sha()}-{browser_name}-{safe_os}"
        bstack_opts: dict[str, Any] = {
            "os": bs_os,
            "osVersion": bs_os_ver,
            "browserVersion": os.getenv("BROWSERSTACK_BROWSER_VERSION", "latest"),
            "projectName": os.getenv("BROWSERSTACK_PROJECT", "Trulin E2E"),
            "buildName": os.getenv("BROWSERSTACK_BUILD") or default_build,
            "sessionName": f"trulin-{browser_name}-{safe_os}",
        }
        if local_id:
            bstack_opts["local"] = True
            bstack_opts["localIdentifier"] = local_id
        opts.set_capability("bstack:options", bstack_opts)

    if remote_url:
        return webdriver.Remote(command_executor=remote_url, options=opts)
    if browser_name == "firefox":
        return webdriver.Firefox(options=opts)
    if browser_name == "edge":
        return webdriver.Edge(options=opts)
    return webdriver.Chrome(options=opts)


@pytest.fixture(scope="session")
def session_driver(
    request: pytest.FixtureRequest,
    browser_name: str,
    download_dir: Path,
    e2e_frontend_url: str,
    e2e_seeded_corpus: dict[str, Any],
    browserstack_local_id: str | None,
):
    headed = bool(request.config.getoption("--headed"))
    _SESSION_FAILURES[browser_name] = []
    drv = _create_webdriver(browser_name, headed, download_dir, local_id=browserstack_local_id)
    try:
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
        drv.get(e2e_frontend_url)
        yield drv
    finally:
        if not os.getenv("SELENIUM_REMOTE_URL") and os.getenv("BROWSERSTACK_USERNAME") and os.getenv("BROWSERSTACK_ACCESS_KEY"):
            bs_os, bs_os_ver = _resolve_os_for_browser(browser_name)
            failures = _SESSION_FAILURES.get(browser_name, [])
            if failures:
                bs_status = "failed"
                bs_reason = "; ".join(failures)[:250]
            else:
                bs_status = "passed"
                bs_reason = f"All E2E tests passed on {browser_name} ({bs_os} {bs_os_ver})"[:250]
            try:
                drv.execute_script(
                    "browserstack_executor: "
                    + json.dumps({"action": "setSessionStatus", "arguments": {"status": bs_status, "reason": bs_reason}})
                )
            except Exception:
                pass
        drv.quit()


@pytest.fixture
def driver(request: pytest.FixtureRequest, browser_name: str, session_driver):
    yield session_driver
    for phase in ("rep_setup", "rep_call"):
        rep = getattr(request.node, phase, None)
        if rep is not None and rep.failed:
            short_reason = ""
            if hasattr(rep, "longreprtext") and rep.longreprtext:
                lines = [ln.strip() for ln in rep.longreprtext.splitlines() if ln.strip()]
                short_reason = lines[-1] if lines else ""
            _SESSION_FAILURES.setdefault(browser_name, []).append(
                f"{request.node.name}: {short_reason}"[:180]
            )
    rep = getattr(request.node, "rep_call", None)
    if rep is not None and rep.failed:
        E2E_ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
        safe_name = request.node.name.replace("/", "_").replace(":", "_").replace("[", "_").replace("]", "")
        try:
            session_driver.save_screenshot(str(E2E_ARTIFACTS_DIR / f"{safe_name}.png"))
            (E2E_ARTIFACTS_DIR / f"{safe_name}.html").write_text(session_driver.page_source, encoding="utf-8")
        except Exception:
            pass


def wait_for_testid(drv: Any, testid: str, timeout: float | None = None):
    effective_timeout = timeout if timeout is not None else get_e2e_wait_timeout(20.0)
    return WebDriverWait(drv, effective_timeout).until(
        EC.visibility_of_element_located((By.CSS_SELECTOR, f'[data-testid="{testid}"]'))
    )


def send_chat_prompt(drv: Any, prompt: str, timeout: float | None = None) -> None:
    effective_timeout = timeout if timeout is not None else get_e2e_wait_timeout(25.0)
    prior_count = len(drv.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]'))
    chat_input = WebDriverWait(drv, effective_timeout).until(
        EC.element_to_be_clickable((By.CSS_SELECTOR, '[data-testid="chat-input"]'))
    )
    chat_input.clear()
    chat_input.send_keys(prompt)
    chat_input.send_keys(Keys.RETURN)

    def _done(d: Any) -> bool:
        msgs = d.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')
        if len(msgs) <= prior_count:
            return False
        inp = d.find_element(By.CSS_SELECTOR, '[data-testid="chat-input"]')
        if inp.get_attribute("disabled") is not None:
            return False
        return bool(msgs[-1].text.strip())

    WebDriverWait(drv, effective_timeout, ignored_exceptions=(StaleElementReferenceException,)).until(_done)
