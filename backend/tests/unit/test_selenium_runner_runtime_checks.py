"""Non-Docker failure-path tests for the isolated Selenium infrastructure checks."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.selenium_runtime_checks import (
    validate_effective_database_target,
    validate_effective_compose_config,
    validate_published_mapping,
    validate_runtime_port_bindings,
    wait_for_tcp_endpoint,
)
from app.core.config import Settings


def _valid_target(**overrides):
    values = {
        "database_url": "postgresql+asyncpg://trulin_test:synthetic-only@127.0.0.1:52524/trulin_test_fresh_261219174356",
        "app_env": "test",
        "expected_host": "127.0.0.1",
        "expected_port": 52524,
        "expected_database": "trulin_test_fresh_261219174356",
        "postgres_server": "127.0.0.1",
        "postgres_port": 52524,
        "postgres_db": "trulin_test_fresh_261219174356",
        "postgres_user": "trulin_test",
        "postgres_password": "synthetic-only",
        "environment_user": "trulin_test",
        "environment_password": "synthetic-only",
    }
    values.update(overrides)
    return values


def test_compose_mapping_must_be_loopback_and_match_the_invocation_port() -> None:
    assert validate_published_mapping("127.0.0.1:52524\n", 52524) == ("127.0.0.1", 52524)
    with pytest.raises(ValueError, match="exactly one"):
        validate_published_mapping("", 52524)
    with pytest.raises(ValueError, match="127.0.0.1"):
        validate_published_mapping("0.0.0.0:52524", 52524)
    with pytest.raises(ValueError, match="different from the invocation"):
        validate_published_mapping("127.0.0.1:5432", 52524)


def _effective_compose(*, internal=False, ports=None):
    return {
        "services": {
            "postgres": {
                "networks": {"testnet": None},
                "ports": ports if ports is not None else [
                    {"host_ip": "127.0.0.1", "published": "52524", "target": 5432, "protocol": "tcp"}
                ],
            }
        },
        "networks": {"testnet": {"internal": internal, "external": False}},
    }


def test_effective_compose_config_requires_invocation_loopback_mapping_and_network() -> None:
    import json

    assert "127.0.0.1:52524->5432/tcp" in validate_effective_compose_config(json.dumps(_effective_compose()), 52524)
    with pytest.raises(ValueError, match="internal-only"):
        validate_effective_compose_config(json.dumps(_effective_compose(internal=True)), 52524)
    with pytest.raises(ValueError, match="not attached"):
        config = _effective_compose()
        config["services"]["postgres"]["networks"] = {"default": None}
        validate_effective_compose_config(json.dumps(config), 52524)
    for bad_ports in (
        [],
        [{"host_ip": "0.0.0.0", "published": "52524", "target": 5432, "protocol": "tcp"}],
        [{"host_ip": "127.0.0.1", "published": "5432", "target": 5432, "protocol": "tcp"}],
        [
            {"host_ip": "127.0.0.1", "published": "52524", "target": 5432, "protocol": "tcp"},
            {"host_ip": "127.0.0.1", "published": "52525", "target": 5432, "protocol": "tcp"},
        ],
    ):
        with pytest.raises(ValueError):
            validate_effective_compose_config(json.dumps(_effective_compose(ports=bad_ports)), 52524)


def test_structured_docker_bindings_reject_missing_wildcard_extra_and_conflicting_publications() -> None:
    import json

    valid = {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "52524"}]}
    assert "127.0.0.1:52524->5432/tcp" in validate_runtime_port_bindings(json.dumps(valid), 52524)
    for invalid in (
        {},
        {"5432/tcp": None},
        {"5432/tcp": [{"HostIp": "0.0.0.0", "HostPort": "52524"}]},
        {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5432"}]},
        {"5432/tcp": valid["5432/tcp"], "5433/tcp": [{"HostIp": "127.0.0.1", "HostPort": "52525"}]},
        {"5432/tcp": valid["5432/tcp"] * 2},
    ):
        with pytest.raises(ValueError):
            validate_runtime_port_bindings(json.dumps(invalid), 52524)


def test_database_target_rejects_incorrect_port_identity_and_environment() -> None:
    validate_effective_database_target(**_valid_target())
    for values in (
        _valid_target(expected_port=5432),
        _valid_target(expected_database="context_trust"),
        _valid_target(database_url="postgresql+asyncpg://trulin_test:synthetic-only@127.0.0.1:52524/context_trust"),
        _valid_target(database_url="postgresql+asyncpg://trulin_test:synthetic-only@192.0.2.15:52524/trulin_test_fresh_261219174356"),
        _valid_target(app_env="development"),
        _valid_target(postgres_db="context_trust"),
    ):
        with pytest.raises(ValueError):
            validate_effective_database_target(**values)


def test_environment_values_override_conflicting_dotenv_database_settings(tmp_path, monkeypatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "APP_ENV=development\n"
        "DATABASE_URL=postgresql+asyncpg://dotenv_user:dotenv_password@192.0.2.15:5432/production\n"
        "POSTGRES_SERVER=192.0.2.15\nPOSTGRES_PORT=5432\nPOSTGRES_DB=production\n",
        encoding="utf-8",
    )
    for key, value in {
        "APP_ENV": "test",
        "DATABASE_URL": "postgresql+asyncpg://trulin_test:synthetic-only@127.0.0.1:52524/trulin_test_fresh_261219174356",
        "POSTGRES_SERVER": "127.0.0.1",
        "POSTGRES_PORT": "52524",
        "POSTGRES_DB": "trulin_test_fresh_261219174356",
        "POSTGRES_USER": "trulin_test",
        "POSTGRES_PASSWORD": "synthetic-only",
    }.items():
        monkeypatch.setenv(key, value)

    settings = Settings(_env_file=env_file)
    validate_effective_database_target(
        database_url=settings.database_url or "",
        app_env=settings.app_env,
        expected_host="127.0.0.1",
        expected_port=52524,
        expected_database="trulin_test_fresh_261219174356",
        postgres_server=settings.postgres_server,
        postgres_port=settings.postgres_port,
        postgres_db=settings.postgres_db,
        postgres_user=settings.postgres_user,
        postgres_password=settings.postgres_password,
        environment_user=os.environ["POSTGRES_USER"],
        environment_password=os.environ["POSTGRES_PASSWORD"],
    )


def test_native_child_inherits_invocation_database_environment() -> None:
    env = {key: os.environ[key] for key in ("PATH", "SystemRoot", "WINDIR", "TEMP", "TMP") if key in os.environ}
    env.update(
        APP_ENV="test",
        TRULIN_DISPOSABLE_DB="trulin_test_fresh_261219174356",
        DATABASE_URL="synthetic-marker",
    )
    check = subprocess.run(
        [sys.executable, "-c", "import os; assert os.environ['APP_ENV']=='test'; assert os.environ['TRULIN_DISPOSABLE_DB'].startswith('trulin_test_fresh_'); assert os.environ['DATABASE_URL']=='synthetic-marker'"],
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert check.returncode == 0, check.stderr


def test_database_readiness_timeout_is_bounded() -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        unused_port = listener.getsockname()[1]
    with pytest.raises(TimeoutError, match="did not become ready"):
        wait_for_tcp_endpoint("127.0.0.1", unused_port, timeout_seconds=0.15)


def _resolve_backend_dir(repository_root: Path) -> Path:
    host_backend = repository_root / "backend"
    if (host_backend / "tests" / "e2e").is_dir():
        return host_backend
    return Path(__file__).resolve().parents[2]


def test_runner_makes_startup_migration_and_cleanup_failures_visible() -> None:
    repository_root = Path(__file__).resolve().parents[3]
    backend_dir = _resolve_backend_dir(repository_root)
    runner = (repository_root / "scripts" / "run_selenium_isolated.ps1").read_text(encoding="utf-8")
    assert '"config", "--format", "json"' in runner
    assert "internal: false" in runner
    assert "NetworkSettings.Ports" in runner
    assert '"validate-stdin"' in runner and '"inspect-bindings"' in runner
    assert "Write-SanitizedPortDiagnostics" in runner
    assert runner.index('"config", "--format", "json"') < runner.index('"up", "-d"')
    assert "selenium_runtime_checks.py" in runner
    assert '"verify-database"' in runner
    assert '$start.UseShellExecute = $false' in runner
    assert '$env:DATABASE_URL =' in runner and '$env:PYTHONPATH = Join-Path $repoRoot "backend"' in runner
    assert "CHECKPOINT=SELENIUM_AUTHENTICATED_UI_READY" in (backend_dir / "tests" / "e2e" / "conftest.py").read_text(encoding="utf-8")
    assert '"upgrade", "head"' in runner and "Invoke-CheckedNative" in runner
    assert '"current"' in runner and "MIGRATION_HEAD_VERIFIED" in runner
    assert "Wait-HttpReady -Uri \"http://127.0.0.1:${apiPort}/ready\"" in runner
    assert "Wait-HttpReady -Uri \"http://127.0.0.1:${frontendPort}/\"" in runner
    assert "$primaryError = Protect-Text -Text $_.Exception.Message" in runner
    assert "Secondary cleanup/report error" in runner
    assert "-LocalPassEvidence" in runner and "Test-LocalNinePassEvidence" in runner
    assert '$report.mode -ne "Local"' in runner
    assert "Local JUnit evidence is not a complete all-pass nine-scenario result" in runner
    assert "complete current application, migration, configuration, dependency, fixture, and test inventory" in runner


def test_selenium_fixture_authenticates_seeded_password_and_verifies_active_browser_session() -> None:
    repository_root = Path(__file__).resolve().parents[3]
    backend_dir = _resolve_backend_dir(repository_root)
    fixture = (backend_dir / "tests" / "e2e" / "conftest.py").read_text(encoding="utf-8")
    assert 'hashed_password=get_password_hash(test_password)' in fixture
    assert '"/v1/auth/login"' in fixture
    assert 'state["token"] = login["access_token"]' in fixture
    assert "create_access_token" not in fixture
    assert "_verify_authenticated_ui(drv, e2e_seeded_corpus, browser_name)" in fixture
    assert "Authenticated application shell with AI Copilot, Documents, and active seeded workspace" in fixture
    assert "_failure_diagnostic" in fixture and "failed_api_requests" in fixture


def test_selenium_scenario_selectors_match_current_documents_and_export_controls() -> None:
    repository_root = Path(__file__).resolve().parents[3]
    backend_dir = _resolve_backend_dir(repository_root)
    tests = (backend_dir / "tests" / "e2e" / "test_smoke_e2e.py").read_text(encoding="utf-8")
    app = (repository_root / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    reader = (repository_root / "frontend" / "src" / "components" / "DocumentReader.jsx").read_text(encoding="utf-8")
    assert '_GLOBAL_DOCUMENTS_BUTTON' in tests and 'global-top-bar' in app
    assert '_GLOBAL_COPILOT_BUTTON' in tests and 'global-top-bar' in app
    assert "Export Plain Text" in tests and "Export Plain Text" in reader
    assert "document-download" not in tests and "parsed=true" not in tests


def test_selenium_click_targets_use_the_visible_global_header_navigation() -> None:
    repository_root = Path(__file__).resolve().parents[3]
    backend_dir = _resolve_backend_dir(repository_root)
    tests = (backend_dir / "tests" / "e2e" / "test_smoke_e2e.py").read_text(encoding="utf-8")
    assert 'header[contains(@class, "global-top-bar")]//nav//button[normalize-space(.)="AI Copilot"]' in tests
    assert 'header[contains(@class, "global-top-bar")]//nav//button[normalize-space(.)="Documents"]' in tests


def test_selenium_runner_has_local_greeting_diagnostic_and_complete_source_fingerprint_gate() -> None:
    repository_root = Path(__file__).resolve().parents[3]
    runner = (repository_root / "scripts" / "run_selenium_isolated.ps1").read_text(encoding="utf-8")
    assert "[switch]$GreetingDiagnostic" in runner
    assert "$Mode -ne \"Local\"" in runner
    assert '"backend\\app", "backend\\alembic", "backend\\tests", "backend\\scripts"' in runner
    assert '"frontend\\src", "frontend\\e2e", "config", "docs"' in runner
    assert "$report.source_fingerprint_sha256 -ne $currentFingerprint.Digest" in runner
