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
import re
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Generator
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit

import pytest
import httpx
from selenium import webdriver
from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.edge.options import Options as EdgeOptions
from selenium.webdriver.firefox.options import Options as FirefoxOptions
from selenium.webdriver.remote.client_config import ClientConfig
from selenium.webdriver.safari.options import Options as SafariOptions
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from sqlalchemy import delete

from app.core.security import get_password_hash
from app.core.config import settings
from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus, ConflictStatus, RecordStatus, UserRole
from app.db.models.claim import Claim
from app.db.models.claim_conflict import ClaimConflict
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.claim_trust_score import ClaimTrustScore
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User
from app.llm.mock_provider import MockLLMProvider
from tests.e2e.browserstack_diagnostics import record_active_session, record_stage


REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIR = REPO_ROOT / "frontend"
E2E_ARTIFACTS_DIR = Path(os.getenv("TRULIN_E2E_ARTIFACTS_DIR", str(Path(__file__).resolve().parent / "artifacts")))
_SESSION_FAILURES: dict[str, list[str]] = {}
_SESSION_STARTED_AT: dict[str, float] = {}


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


def _build_selenium_login_payload(email: str, password: str) -> dict[str, str]:
    """Construct the JSON body accepted by UserLoginRequest."""
    return {"email": email, "password": password, "device_id": "selenium-e2e"}


def _build_selenium_email(uid: str) -> str:
    """Use a syntactically valid example address for the synthetic test identity."""
    return f"e2e_{uid}@example.com"


def _summarize_auth_validation_errors(response: httpx.Response) -> list[dict[str, Any]]:
    """Return field locations and error types only; never echo submitted input or context."""
    try:
        detail = response.json().get("detail", [])
    except Exception:
        return []
    if not isinstance(detail, list):
        return []
    summary: list[dict[str, Any]] = []
    for error in detail[:10]:
        if not isinstance(error, dict):
            continue
        raw_location = error.get("loc", [])
        location = []
        if isinstance(raw_location, (list, tuple)):
            for item in raw_location[:8]:
                safe_item = str(item)
                location.append(safe_item if re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", safe_item) else "[redacted]")
        raw_type = str(error.get("type", "unknown"))
        error_type = raw_type if re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", raw_type) else "unknown"
        summary.append({"loc": location, "type": error_type})
    return summary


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
        if len(parts) >= 3 and parts[0].lower() in ("chrome", "firefox", "edge", "safari"):
            targets[parts[0].lower()] = (parts[1], parts[2])
    return targets


def _parse_browserstack_target_configs() -> dict[str, dict[str, Any]]:
    raw = (os.getenv("BROWSERSTACK_TARGET_CONFIG_JSON") or "").strip()
    if not raw:
        return {}
    try:
        values = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("BROWSERSTACK_TARGET_CONFIG_JSON is not valid JSON.") from exc
    if not isinstance(values, list):
        raise RuntimeError("BROWSERSTACK_TARGET_CONFIG_JSON must contain a target list.")
    configs: dict[str, dict[str, Any]] = {}
    for item in values:
        if not isinstance(item, dict) or not item.get("id") or not item.get("browser"):
            raise RuntimeError("BrowserStack target configuration requires id and browser fields.")
        configs[str(item["id"])] = item
    return configs


def _terminate_process_tree(process: subprocess.Popen[str]) -> None:
    """Stop only the invocation-owned helper process and its descendants."""
    try:
        import psutil

        root = psutil.Process(process.pid)
        children = root.children(recursive=True)
        for child in children:
            try:
                child.kill()
            except psutil.Error:
                pass
        try:
            root.kill()
        except psutil.Error:
            pass
        psutil.wait_procs([root, *children], timeout=5)
    except Exception:
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=8,
                    check=False,
                )
            except Exception:
                pass
        else:
            try:
                process.kill()
            except Exception:
                pass
    try:
        process.wait(timeout=5)
    except Exception:
        pass


def _run_browserstack_local_helper(action: str, timeout_seconds: int) -> dict[str, Any]:
    """Run the BrowserStack Local SDK in a bounded child process."""
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    process = subprocess.Popen(
        [sys.executable, "-m", "tests.e2e.browserstack_local_process", action],
        cwd=str(BACKEND_DIR),
        env=os.environ.copy(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=creationflags,
        start_new_session=(os.name != "nt"),
    )
    try:
        stdout, _stderr = process.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        _terminate_process_tree(process)
        raise TimeoutError(f"BrowserStack Local {action} exceeded {timeout_seconds} seconds.") from None
    try:
        result = json.loads((stdout or "{}").strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        raise RuntimeError(f"BrowserStack Local {action} helper returned no structured status (exit {process.returncode}).") from None
    if process.returncode != 0 or result.get("ok") is not True:
        raise RuntimeError(f"BrowserStack Local {action} failed ({result.get('error_type', 'helper_error')}).")
    return result


def _resolve_os_for_browser(browser_name: str) -> tuple[str, str]:
    target_config = _parse_browserstack_target_configs().get(browser_name)
    if target_config:
        return str(target_config.get("os", "Windows")), str(target_config.get("os_version", "11"))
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
        help="Comma-separated browsers to run: chrome, firefox, edge, safari, or 'all'.",
    )


@pytest.fixture(scope="session", autouse=True)
def require_disposable_e2e_database() -> None:
    """Refuse E2E fixtures unless the configured database is explicitly disposable."""
    disposable_name = (os.getenv("TRULIN_DISPOSABLE_DB") or "").strip()
    if not disposable_name or not re.fullmatch(
        r"trulin_test_(?:cp|local|ci|fresh)_[0-9]{6,12}", disposable_name
    ):
        pytest.fail(
            "Selenium E2E requires TRULIN_DISPOSABLE_DB matching "
            "trulin_test_(cp|local|ci|fresh)_<6-12 digits>.",
            pytrace=False,
        )
    if (settings.app_env or "").strip().lower() != "test":
        pytest.fail("Selenium E2E requires APP_ENV=test.", pytrace=False)

    parsed = urlparse(settings.database_url or "")
    db_name = parsed.path.lstrip("/")
    if db_name != disposable_name:
        pytest.fail(
            "Selenium E2E database URL does not name TRULIN_DISPOSABLE_DB.",
            pytrace=False,
        )
    if (parsed.hostname or "").lower() not in {"localhost", "127.0.0.1", "postgres"}:
        pytest.fail("Selenium E2E database must be a local disposable PostgreSQL service.", pytrace=False)


def _resolve_browsers(config: pytest.Config) -> list[str]:
    raw = config.getoption("--browser") or os.getenv("E2E_BROWSERS")
    configured_targets = _parse_browserstack_target_configs()
    if configured_targets:
        if not raw:
            return list(configured_targets.keys())
        configured = [item.strip() for item in raw.split(",") if item.strip()]
        if all(item in configured_targets for item in configured):
            return configured
    if not raw:
        targets = _parse_browserstack_targets()
        if targets:
            return list(targets.keys())
        raw = "chrome"
    raw = raw.strip().lower()
    if raw == "all":
        return ["chrome", "firefox", "edge"]
    return [b.strip() for b in raw.split(",") if b.strip() in ("chrome", "firefox", "edge", "safari")] or ["chrome"]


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
    configured_url = (os.getenv("TRULIN_E2E_API_URL") or "").strip().rstrip("/")
    if configured_url:
        _wait_http_ready(f"{configured_url}/ready", timeout_s=60.0)
        yield configured_url
        return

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
    configured_url = (os.getenv("TRULIN_E2E_FRONTEND_URL") or "").strip().rstrip("/")
    if configured_url:
        _wait_http_ready(configured_url, timeout_s=60.0)
        yield configured_url
        return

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
def e2e_seeded_corpus(e2e_backend_url: str) -> Generator[dict[str, Any], None, None]:
    uid = uuid.uuid4().hex[:8]
    workspace_id = f"ws_e2e_{uid}"
    test_password = "e2e-selenium-password"
    provider = MockLLMProvider()
    state: dict[str, Any] = {}

    async def _seed() -> None:
        async with AsyncSessionLocal() as session:
            org = Organization(
                name=f"E2E Smoke Org {uid}",
                slug=f"e2e-smoke-{uid}",
                setup_completed=True,
                governance_config={"workspaces": [{
                    "id": workspace_id,
                    "name": f"E2E Smoke Workspace {uid}",
                    "domain": "governance",
                    "description": "Synthetic Selenium test workspace",
                }]},
            )
            session.add(org)
            await session.flush()

            user = User(
                organization_id=org.id,
                email=_build_selenium_email(uid),
                name="E2E Smoke Tester",
                hashed_password=get_password_hash(test_password),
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
                workspace_id=workspace_id,
            )
            session.add(ds)
            await session.flush()

            folder = Folder(
                organization_id=org.id,
                workspace_id=workspace_id,
                name="E2E Smoke Documents",
                folder_type="governance",
                created_by=user.id,
            )
            session.add(folder)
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
                    folder_id=folder.id,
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

            state["org_id"] = str(org.id)
            state["org_name"] = org.name
            state["org_slug"] = org.slug
            state["user_id"] = str(user.id)
            state["user_email"] = user.email
            state["user_name"] = user.name
            state["user_role"] = user.role.value
            state["workspace_id"] = workspace_id
            state["doc_id"] = str(doc_gcp.id)
            state["doc_title"] = doc_title
            state["claim_text"] = claim_text

        # Use the same password-login path exercised by the successful Playwright setup.
        async with httpx.AsyncClient(base_url=e2e_backend_url, timeout=15.0) as client:
            response = await client.post(
                "/v1/auth/login",
                json=_build_selenium_login_payload(state["user_email"], test_password),
            )
            if response.status_code != 200:
                validation_errors = _summarize_auth_validation_errors(response) if response.status_code == 422 else []
                raise RuntimeError(
                    f"Synthetic Selenium user password authentication failed (HTTP {response.status_code}; "
                    f"validation_errors={json.dumps(validation_errors, separators=(',', ':'))})."
                )
            login = response.json()
            if str((login.get("user") or {}).get("id")) != state["user_id"]:
                raise RuntimeError("Password login returned an unexpected synthetic Selenium identity.")
            state["token"] = login["access_token"]

    async def _cleanup() -> None:
        if "org_id" not in state:
            return
        async with AsyncSessionLocal() as session:
            await session.execute(delete(Organization).where(Organization.id == uuid.UUID(state["org_id"])))
            await session.commit()

    asyncio.run(_seed())
    print("CHECKPOINT=FIXTURES_SEEDED", flush=True)
    try:
        yield state
    finally:
        asyncio.run(_cleanup())


@pytest.fixture(scope="session")
def download_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("e2e_downloads")


def _build_browser_options(browser_name: str, headed: bool, download_dir: Path, is_remote: bool = False):
    if browser_name == "safari":
        return SafariOptions()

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
        if not is_remote:
            opts.set_capability("goog:loggingPrefs", {"browser": "ALL", "performance": "ALL"})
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
    if not is_remote:
        opts.set_capability("goog:loggingPrefs", {"browser": "ALL", "performance": "ALL"})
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

    local_id = (os.getenv("TRULIN_BROWSERSTACK_LOCAL_IDENTIFIER") or f"trulin-{uuid.uuid4().hex[:8]}").strip()
    local_only = (os.getenv("BROWSERSTACK_LOCAL_ONLY") or "").strip()
    if not local_only:
        pytest.exit("BrowserStack Local requires BROWSERSTACK_LOCAL_ONLY to restrict tunnel access.", returncode=2)
    evidence_dir = Path(os.getenv("BROWSERSTACK_EVIDENCE_DIR", str(E2E_ARTIFACTS_DIR / "browserstack")))
    evidence_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("BROWSERSTACK_LOCAL_LOG_PATH", str(evidence_dir / "browserstack-local.log"))
    record_stage("local_tunnel_start_started")
    try:
        _run_browserstack_local_helper("start", timeout_seconds=75)
    except TimeoutError:
        record_stage("local_tunnel_start_timed_out", error_type="TimeoutError")
        pytest.exit("BrowserStack Local startup exceeded 75 seconds.", returncode=2)
    except Exception as exc:
        record_stage("local_tunnel_start_failed", error_type=type(exc).__name__)
        pytest.exit(f"BrowserStack Local startup failed ({type(exc).__name__}).", returncode=2)
    session.config._bs_local_identifier = local_id  # type: ignore[attr-defined]
    os.environ["BROWSERSTACK_LOCAL_IDENTIFIER"] = local_id
    record_stage("local_tunnel_start_completed")
    print(f"CHECKPOINT=BROWSERSTACK_LOCAL_CONNECTED identifier={local_id}", flush=True)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    local_id = getattr(session.config, "_bs_local_identifier", None)
    if local_id:
        record_stage("local_tunnel_stop_started")
        try:
            _run_browserstack_local_helper("stop", timeout_seconds=20)
            record_stage("local_tunnel_stop_completed")
            print("CHECKPOINT=BROWSERSTACK_LOCAL_STOPPED", flush=True)
        except Exception as exc:
            session.exitstatus = pytest.ExitCode.INTERNAL_ERROR
            record_stage("local_tunnel_stop_failed", error_type=type(exc).__name__)
            print(f"BROWSERSTACK_LOCAL_STOP_FAILED type={type(exc).__name__}", flush=True)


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

    local_id = (os.getenv("TRULIN_BROWSERSTACK_LOCAL_IDENTIFIER") or f"trulin-{uuid.uuid4().hex[:8]}").strip()
    local_only = (os.getenv("BROWSERSTACK_LOCAL_ONLY") or "").strip()
    if not local_only:
        pytest.exit("BrowserStack Local requires BROWSERSTACK_LOCAL_ONLY to restrict tunnel access.", returncode=2)
    record_stage("local_tunnel_start_started")
    try:
        _run_browserstack_local_helper("start", timeout_seconds=75)
    except TimeoutError:
        record_stage("local_tunnel_start_timed_out", error_type="TimeoutError")
        pytest.fail("BrowserStack Local startup exceeded 75 seconds.", pytrace=False)
    except Exception as exc:
        record_stage("local_tunnel_start_failed", error_type=type(exc).__name__)
        pytest.fail(f"BrowserStack Local startup failed ({type(exc).__name__}).", pytrace=False)
    try:
        yield local_id
    finally:
        record_stage("local_tunnel_stop_started")
        try:
            _run_browserstack_local_helper("stop", timeout_seconds=20)
            record_stage("local_tunnel_stop_completed")
        except Exception as exc:
            record_stage("local_tunnel_stop_failed", error_type=type(exc).__name__)
            pytest.fail(f"BrowserStack Local cleanup failed ({type(exc).__name__}).", pytrace=False)


def _create_webdriver(
    browser_name: str,
    headed: bool,
    download_dir: Path,
    local_id: str | None = None,
    test_name: str | None = None,
):
    target_config = _parse_browserstack_target_configs().get(browser_name)
    actual_browser_name = str(target_config.get("browser", browser_name)).lower() if target_config else browser_name
    browser_option_name = "safari" if actual_browser_name in {"iphone", "ipad"} else ("chrome" if actual_browser_name == "samsung" else actual_browser_name)
    remote_url = os.getenv("SELENIUM_REMOTE_URL")
    bs_user = os.getenv("BROWSERSTACK_USERNAME")
    bs_key = os.getenv("BROWSERSTACK_ACCESS_KEY")
    is_remote = bool(remote_url or (bs_user and bs_key))

    opts = _build_browser_options(browser_option_name, headed, download_dir, is_remote=is_remote)

    if not remote_url and bs_user and bs_key:
        remote_url = "https://hub-cloud.browserstack.com/wd/hub"
        bs_os, bs_os_ver = _resolve_os_for_browser(browser_name)
        safe_os = f"{bs_os}-{bs_os_ver}".replace(" ", "").lower()
        default_build = f"trulin-{_git_short_sha()}-{actual_browser_name}-{safe_os}"
        run_prefix = re.sub(r"[^A-Za-z0-9-]+", "-", os.getenv("BROWSERSTACK_SESSION_PREFIX", "")).strip("-")
        session_prefix = f"{run_prefix}-" if run_prefix else "trulin-"
        bstack_opts: dict[str, Any] = {
            "projectName": os.getenv("BROWSERSTACK_PROJECT", "Trulin E2E"),
            "buildName": os.getenv("BROWSERSTACK_BUILD") or default_build,
            "sessionName": f"{session_prefix}{actual_browser_name}-{target_config.get('id') if target_config else safe_os}",
        }
        target_version = target_config.get("browser_version") if target_config else os.getenv("BROWSERSTACK_BROWSER_VERSION", "latest")
        if target_version:
            bstack_opts["browserVersion"] = target_version
        if target_config and target_config.get("real_mobile"):
            bstack_opts["deviceName"] = str(target_config["device"])
            bstack_opts["osVersion"] = bs_os_ver
            bstack_opts["realMobile"] = True
        else:
            bstack_opts["os"] = bs_os
            bstack_opts["osVersion"] = bs_os_ver
        if local_id:
            bstack_opts["local"] = True
            bstack_opts["localIdentifier"] = local_id
        opts.set_capability("bstack:options", bstack_opts)
        if target_config:
            remote_browser_name = "safari" if actual_browser_name in {"iphone", "ipad"} else ("chrome" if actual_browser_name == "samsung" else actual_browser_name)
            opts.set_capability("browserName", remote_browser_name)

    if remote_url:
        parsed_remote = urlsplit(remote_url)
        is_browserstack_remote = parsed_remote.hostname in {"hub-cloud.browserstack.com", "hub.browserstack.com"}
        username = bs_user if is_browserstack_remote else None
        password = bs_key if is_browserstack_remote else None
        if parsed_remote.username or parsed_remote.password:
            username = parsed_remote.username or username
            password = parsed_remote.password or password
            remote_url = urlunsplit((parsed_remote.scheme, parsed_remote.hostname + (f":{parsed_remote.port}" if parsed_remote.port else ""), parsed_remote.path, parsed_remote.query, parsed_remote.fragment))
        record_stage("remote_webdriver_create_started", test_name=test_name, browser=browser_name)
        try:
            drv = webdriver.Remote(
                command_executor=remote_url,
                options=opts,
                client_config=ClientConfig(
                    remote_server_addr=remote_url,
                    timeout=60,
                    username=username,
                    password=password,
                ),
            )
        except Exception as exc:
            record_stage("remote_webdriver_create_failed", test_name=test_name, browser=browser_name, error_type=type(exc).__name__)
            raise
        drv._trulin_build_name = bstack_opts.get("buildName")
        drv._trulin_session_name = bstack_opts.get("sessionName")
        record_stage("remote_webdriver_create_completed", test_name=test_name, browser=browser_name)
        return drv
    if actual_browser_name == "firefox":
        return webdriver.Firefox(options=opts)
    if actual_browser_name == "edge":
        return webdriver.Edge(options=opts)
    if actual_browser_name == "safari":
        return webdriver.Safari(options=opts)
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
    _SESSION_STARTED_AT[browser_name] = time.monotonic()
    browser_e2e_item = next(
        (
            item for item in getattr(request.session, "items", [])
            if item.get_closest_marker("e2e")
            and getattr(getattr(item, "callspec", None), "params", {}).get("browser_name") == browser_name
        ),
        None,
    )
    first_e2e_item = browser_e2e_item or next(
        (item for item in getattr(request.session, "items", []) if item.get_closest_marker("e2e")),
        None,
    )
    test_name = first_e2e_item.nodeid if first_e2e_item else f"selenium-authenticated-fixture-setup[{browser_name}]"
    setup_failed: str | None = None
    drv = _create_webdriver(
        browser_name,
        headed,
        download_dir,
        local_id=browserstack_local_id,
        test_name=test_name,
    )
    try:
        drv._trulin_test_name = test_name
        drv._trulin_browser_name = browser_name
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
        is_browserstack = bool(
            not os.getenv("SELENIUM_REMOTE_URL")
            and os.getenv("BROWSERSTACK_USERNAME")
            and os.getenv("BROWSERSTACK_ACCESS_KEY")
        )
        if is_browserstack:
            caps = drv.capabilities or {}
            bstack = caps.get("bstack:options") or {}
            target_config = _parse_browserstack_target_configs().get(browser_name)
            actual_browser_name = str(target_config.get("browser", browser_name)).lower() if target_config else browser_name
            bs_os, bs_os_ver = _resolve_os_for_browser(browser_name)
            record_active_session(
                {
                    "session_id": drv.session_id,
                    "build_name": getattr(drv, "_trulin_build_name", None) or bstack.get("buildName") or os.getenv("BROWSERSTACK_BUILD"),
                    "session_name": getattr(drv, "_trulin_session_name", None) or bstack.get("sessionName"),
                    "browser": caps.get("browserName", actual_browser_name),
                    "browser_version": caps.get("browserVersion"),
                    "os": bstack.get("os") or bs_os,
                    "os_version": bstack.get("osVersion") or bs_os_ver,
                    "local_tunnel": bool(browserstack_local_id),
                }
            )
        drv.set_page_load_timeout(45)
        drv.set_script_timeout(30)
        record_stage("browser_navigation_started", test_name=test_name, browser=browser_name)
        drv.get(e2e_frontend_url)
        record_stage("browser_navigation_completed", test_name=test_name, browser=browser_name)
        record_stage("auth_storage_injection_started", test_name=test_name, browser=browser_name)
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
        record_stage("auth_storage_injection_completed", test_name=test_name, browser=browser_name)
        record_stage("browser_navigation_started", test_name=test_name, browser=browser_name)
        drv.get(e2e_frontend_url)
        record_stage("browser_navigation_completed", test_name=test_name, browser=browser_name)
        record_stage("authenticated_ui_check_started", test_name=test_name, browser=browser_name)
        _verify_authenticated_ui(drv, e2e_seeded_corpus, browser_name)
        record_stage("authenticated_ui_ready", test_name=test_name, browser=browser_name)
        print(f"CHECKPOINT=SELENIUM_AUTHENTICATED_UI_READY browser={browser_name} user_id={e2e_seeded_corpus['user_id']} workspace_id={e2e_seeded_corpus['workspace_id']}", flush=True)
    except Exception as exc:
        setup_failed = f"{test_name}: fixture setup failed ({type(exc).__name__})"
        raise
    else:
        yield drv
    finally:
        is_browserstack = bool(
            not os.getenv("SELENIUM_REMOTE_URL")
            and os.getenv("BROWSERSTACK_USERNAME")
            and os.getenv("BROWSERSTACK_ACCESS_KEY")
        )
        failures = _SESSION_FAILURES.get(browser_name, [])
        all_failures = ([setup_failed] if setup_failed else []) + list(failures)
        target_config = _parse_browserstack_target_configs().get(browser_name)
        actual_browser_name = str(target_config.get("browser", browser_name)).lower() if target_config else browser_name
        if is_browserstack:
            bs_os, bs_os_ver = _resolve_os_for_browser(browser_name)
            if all_failures:
                bs_status = "failed"
                bs_reason = "; ".join(all_failures)[:250]
            else:
                bs_status = "passed"
                bs_reason = f"All E2E tests passed on {actual_browser_name} ({bs_os} {bs_os_ver})"[:250]
            try:
                record_stage("session_status_update_started", test_name=getattr(drv, "_trulin_test_name", None), browser=browser_name)
                drv.execute_script(
                    "browserstack_executor: "
                    + json.dumps({"action": "setSessionStatus", "arguments": {"status": bs_status, "reason": bs_reason}})
                )
                record_stage("session_status_update_completed", test_name=getattr(drv, "_trulin_test_name", None), browser=browser_name)
            except Exception:
                pass
            try:
                caps = drv.capabilities or {}
                bstack = caps.get("bstack:options") or {}
                session_id = drv.session_id
                evidence_dir = Path(os.getenv("BROWSERSTACK_EVIDENCE_DIR", str(E2E_ARTIFACTS_DIR / "browserstack")))
                evidence_dir.mkdir(parents=True, exist_ok=True)
                record = {
                    "session_id": session_id,
                    "session_url": (
                        f"https://automate.browserstack.com/dashboard/v2/sessions/{session_id}"
                        if session_id else None
                    ),
                    "build_name": bstack.get("buildName") or os.getenv("BROWSERSTACK_BUILD") or f"trulin-{_git_short_sha()}-{actual_browser_name}",
                    "browser": caps.get("browserName", actual_browser_name),
                    "browser_version": caps.get("browserVersion"),
                    "os": bstack.get("os") or bs_os,
                    "os_version": bstack.get("osVersion") or bs_os_ver,
                    "local_tunnel": bool(browserstack_local_id),
                    "result": "failed" if all_failures else "passed",
                    "failed_tests": [entry.split(":", 1)[0] for entry in all_failures],
                    "duration_seconds": round(time.monotonic() - _SESSION_STARTED_AT.get(browser_name, time.monotonic()), 3),
                }
                (evidence_dir / f"selenium-{browser_name}-{session_id or uuid.uuid4().hex}.json").write_text(
                    json.dumps(record, indent=2), encoding="utf-8"
                )
            except Exception:
                # Evidence collection must not replace the browser test result.
                pass
        record_stage("remote_webdriver_quit_started", test_name=getattr(drv, "_trulin_test_name", None), browser=browser_name)
        try:
            drv.quit()
        except Exception as exc:
            record_stage("remote_webdriver_quit_failed", test_name=getattr(drv, "_trulin_test_name", None), browser=browser_name, error_type=type(exc).__name__)
            raise
        else:
            record_stage("remote_webdriver_quit_completed", test_name=getattr(drv, "_trulin_test_name", None), browser=browser_name)


@pytest.fixture
def driver(request: pytest.FixtureRequest, browser_name: str, session_driver):
    session_driver._trulin_test_name = request.node.nodeid
    session_driver._trulin_browser_name = browser_name
    session_driver._trulin_expected_state = "Scenario starting"
    session_driver._trulin_failed_selector = "None"
    for log_type in ("browser", "performance"):
        try:
            session_driver.get_log(log_type)
        except Exception:
            pass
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
    selector = f'[data-testid="{testid}"]'
    return wait_for_condition(
        drv,
        EC.visibility_of_element_located((By.CSS_SELECTOR, selector)),
        timeout=effective_timeout,
        expected_state=f"Visible {testid} UI element",
        failed_selector=selector,
    )


def _sanitize_diagnostic_text(value: Any, limit: int = 3000) -> str:
    text = str(value or "")
    text = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~-]+", "Bearer [redacted]", text)
    text = re.sub(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b", "[JWT redacted]", text)
    text = re.sub(
        r"(?i)(access[_-]?token|refresh[_-]?token|token|password|secret|api[_-]?key|authorization)(\s*[=:]\s*['\"]?)[^&\s,'\"}]+",
        r"\1\2[redacted]",
        text,
    )
    text = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email redacted]", text)
    return text[:limit]


def _safe_diagnostic_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        safe_query = []
        for key, item in parse_qsl(parsed.query, keep_blank_values=True):
            if re.search(r"token|secret|password|auth|code|session|key", key, re.I):
                item = "[redacted]"
            safe_query.append((key, item))
        host = parsed.hostname or ""
        if parsed.port:
            host += f":{parsed.port}"
        return urlunsplit((parsed.scheme, host, parsed.path, urlencode(safe_query), ""))
    except Exception:
        return "[unavailable]"


def _collect_browser_failure_logs(drv: Any) -> tuple[list[str], list[dict[str, Any]]]:
    console_errors: list[str] = []
    failed_api: list[dict[str, Any]] = []
    request_urls: dict[str, str] = {}
    try:
        entries = drv.get_log("browser")
    except Exception:
        entries = []
    for item in entries[-40:]:
        if str(item.get("level", "")).upper() in {"SEVERE", "ERROR"}:
            console_errors.append(_sanitize_diagnostic_text(item.get("message", ""), 1000))
    try:
        performance_entries = drv.get_log("performance")
    except Exception:
        performance_entries = []
    for item in performance_entries:
        try:
            event = json.loads(item.get("message", "{}")).get("message", {})
            method = event.get("method")
            params = event.get("params") or {}
            if method == "Network.requestWillBeSent":
                request = params.get("request") or {}
                request_id = params.get("requestId")
                url = str(request.get("url", ""))
                if request_id and "/v1/" in url:
                    request_urls[request_id] = _safe_diagnostic_url(url)
            elif method == "Network.responseReceived":
                response = params.get("response") or {}
                url = str(response.get("url", ""))
                status = int(response.get("status", 0) or 0)
                if "/v1/" in url and status >= 400:
                    failed_api.append({"status": status, "url": _safe_diagnostic_url(url)})
            elif method == "Network.loadingFailed":
                request_id = params.get("requestId")
                url = request_urls.get(request_id)
                if url:
                    failed_api.append({
                        "status": "network_failed",
                        "url": url,
                        "reason": _sanitize_diagnostic_text(params.get("errorText", "unknown"), 200),
                    })
        except Exception:
            continue
    return console_errors[-25:], failed_api[-50:]


def _failure_diagnostic(drv: Any, expected_state: str, failed_selector: str) -> dict[str, Any]:
    try:
        current_url = _safe_diagnostic_url(drv.current_url)
    except Exception:
        current_url = "[unavailable]"
    try:
        title = _sanitize_diagnostic_text(drv.title, 300)
    except Exception:
        title = "[unavailable]"
    try:
        visible_text = _sanitize_diagnostic_text(
            drv.execute_script("return document.body ? document.body.innerText : ''"), 4000
        )
    except Exception:
        visible_text = "[unavailable]"
    console_errors, failed_api = _collect_browser_failure_logs(drv)
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(getattr(drv, "_trulin_test_name", "unknown-test")))[:140]
    artifact_dir = Path(os.getenv("TRULIN_E2E_ARTIFACTS_DIR", str(E2E_ARTIFACTS_DIR)))
    artifact_dir.mkdir(parents=True, exist_ok=True)
    screenshot = artifact_dir / f"{name}_timeout.png"
    try:
        drv.save_screenshot(str(screenshot))
        screenshot_path = str(screenshot)
    except Exception:
        screenshot_path = "[capture failed]"
    diagnostic = {
        "test_name": str(getattr(drv, "_trulin_test_name", "unknown-test")),
        "expected_ui_state": expected_state,
        "failed_selector": failed_selector,
        "current_page_url": current_url,
        "page_title": title,
        "sanitized_visible_page_text": visible_text,
        "screenshot": screenshot_path,
        "browser_console_errors": console_errors,
        "failed_api_requests": failed_api,
    }
    (artifact_dir / f"{name}_timeout.json").write_text(json.dumps(diagnostic, indent=2), encoding="utf-8")
    return diagnostic


def wait_for_condition(
    drv: Any,
    condition: Any,
    *,
    timeout: float,
    expected_state: str,
    failed_selector: str,
    ignored_exceptions: tuple[type[Exception], ...] = (),
):
    drv._trulin_expected_state = expected_state
    drv._trulin_failed_selector = failed_selector
    try:
        return WebDriverWait(drv, timeout, ignored_exceptions=ignored_exceptions).until(
            condition,
            message=f"test={getattr(drv, '_trulin_test_name', 'unknown-test')} expected={expected_state} selector={failed_selector}",
        )
    except TimeoutException as exc:
        diagnostic = _failure_diagnostic(drv, expected_state, failed_selector)
        summary = json.dumps(diagnostic, ensure_ascii=False, separators=(",", ":"))
        raise TimeoutException(f"{exc.msg}\nTRULIN_TIMEOUT_DIAGNOSTIC={summary}", exc.screen, exc.stacktrace) from exc


def _verify_authenticated_ui(drv: Any, corpus: dict[str, Any], browser_name: str) -> None:
    drv.set_script_timeout(15)
    try:
        api_result = drv.execute_async_script(
            """
            const done = arguments[arguments.length - 1];
            fetch('/v1/auth/me', {headers: {Authorization: 'Bearer ' + localStorage.getItem('ctl_token')}})
              .then(async response => ({status: response.status, body: await response.json().catch(() => ({}))}))
              .then(done).catch(error => done({status: 0, body: {detail: String(error)}}));
            """
        )
    except Exception as exc:
        diagnostic = _failure_diagnostic(
            drv,
            "Browser API verifies seeded user and organization via /v1/auth/me",
            "GET /v1/auth/me (authorization header redacted)",
        )
        diagnostic["auth_api_error_type"] = type(exc).__name__
        name = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(getattr(drv, "_trulin_test_name", "fixture-auth")))[:140]
        artifact_dir = Path(os.getenv("TRULIN_E2E_ARTIFACTS_DIR", str(E2E_ARTIFACTS_DIR)))
        (artifact_dir / f"{name}_timeout.json").write_text(json.dumps(diagnostic, indent=2), encoding="utf-8")
        raise AssertionError("Authenticated Selenium fixture /auth/me request did not complete: " + json.dumps(diagnostic, ensure_ascii=False)) from None
    body = api_result.get("body") or {}
    if (
        api_result.get("status") != 200
        or str(body.get("id")) != str(corpus["user_id"])
        or str(body.get("organization_id")) != str(corpus["org_id"])
    ):
        diagnostic = _failure_diagnostic(
            drv,
            "Browser API verifies seeded user and organization via /v1/auth/me",
            "GET /v1/auth/me (authorization header redacted)",
        )
        diagnostic["auth_api_status"] = api_result.get("status")
        diagnostic["auth_api_detail"] = _sanitize_diagnostic_text(body.get("detail", "identity mismatch"), 300)
        name = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(getattr(drv, "_trulin_test_name", "fixture-auth")))[:140]
        artifact_dir = Path(os.getenv("TRULIN_E2E_ARTIFACTS_DIR", str(E2E_ARTIFACTS_DIR)))
        (artifact_dir / f"{name}_timeout.json").write_text(json.dumps(diagnostic, indent=2), encoding="utf-8")
        raise AssertionError("Authenticated Selenium fixture failed API identity verification: " + json.dumps(diagnostic, ensure_ascii=False))

    def _authenticated_shell(browser: Any) -> bool:
        return bool(browser.execute_script(
            """
            const ai = document.querySelector('button[title="AI Copilot"]');
            const docs = document.querySelector('button[title="Documents"]');
            const workspace = document.querySelector('button[title^="Active Workspace:"]');
            return Boolean(ai && docs && workspace && !workspace.title.endsWith('Create Workspace'));
            """
        ))

    try:
        wait_for_condition(
            drv,
            _authenticated_shell,
            timeout=get_e2e_wait_timeout(20.0),
            expected_state="Authenticated application shell with AI Copilot, Documents, and active seeded workspace",
            failed_selector='button[title="AI Copilot"], button[title="Documents"], button[title^="Active Workspace:"]',
        )
    except TimeoutException as exc:
        raise AssertionError(f"Authenticated browser UI readiness failed in {browser_name}: {exc}") from exc


def send_chat_prompt(drv: Any, prompt: str, timeout: float | None = None) -> None:
    effective_timeout = timeout if timeout is not None else get_e2e_wait_timeout(25.0)
    prior_count = len(drv.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]'))
    selector = '[data-testid="chat-input"]'
    record_stage(
        "chat_prompt_submit_started",
        test_name=getattr(drv, "_trulin_test_name", None),
        browser=str(getattr(drv, "_trulin_browser_name", "")) or None,
    )
    for attempt in range(2):
        chat_input = wait_for_condition(
            drv,
            EC.element_to_be_clickable((By.CSS_SELECTOR, selector)),
            timeout=effective_timeout,
            expected_state="AI Copilot chat input is visible and enabled",
            failed_selector=selector,
            ignored_exceptions=(StaleElementReferenceException,),
        )
        try:
            chat_input.clear()
            chat_input.send_keys(prompt)
            chat_input.send_keys(Keys.RETURN)
            break
        except StaleElementReferenceException:
            if attempt == 1:
                raise

    def _done(d: Any) -> bool:
        msgs = d.find_elements(By.CSS_SELECTOR, '[data-testid="assistant-message"]')
        if len(msgs) <= prior_count:
            return False
        inp = d.find_element(By.CSS_SELECTOR, '[data-testid="chat-input"]')
        if inp.get_attribute("disabled") is not None:
            return False
        return bool(msgs[-1].text.strip())

    wait_for_condition(
        drv,
        _done,
        timeout=effective_timeout,
        expected_state="Assistant response appears and chat input becomes enabled",
        failed_selector='[data-testid="assistant-message"] and enabled [data-testid="chat-input"]',
        ignored_exceptions=(StaleElementReferenceException,),
    )
    record_stage(
        "chat_assistant_response_ready",
        test_name=getattr(drv, "_trulin_test_name", None),
        browser=str(getattr(drv, "_trulin_browser_name", "")) or None,
    )
