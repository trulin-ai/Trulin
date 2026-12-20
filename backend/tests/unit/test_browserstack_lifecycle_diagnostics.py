from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from tests.e2e.browserstack_diagnostics import record_active_session, record_stage


def test_stage_records_are_flushed_with_allowlisted_nonsecret_fields(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("BROWSERSTACK_EVIDENCE_DIR", str(tmp_path))

    record_stage(
        "remote_webdriver_create_started",
        test_name="tests/e2e/test_smoke_e2e.py::test_greeting[chrome]",
        browser="chrome",
        error_type="TimeoutException",
    )

    files = list(tmp_path.glob("stage-checkpoints-*.jsonl"))
    assert len(files) == 1
    record = json.loads(files[0].read_text(encoding="utf-8").splitlines()[0])
    assert record["stage"] == "remote_webdriver_create_started"
    assert record["test_name"].endswith("test_greeting[chrome]")
    assert record["browser"] == "chrome"
    assert record["error_type"] == "TimeoutException"
    assert "access_key" not in files[0].read_text(encoding="utf-8").lower()


def test_stage_recorder_rejects_free_form_event_names(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("BROWSERSTACK_EVIDENCE_DIR", str(tmp_path))

    with pytest.raises(ValueError, match="Unknown BrowserStack diagnostic stage"):
        record_stage("authorization=secret-value")

    assert list(tmp_path.iterdir()) == []


def test_active_session_record_is_atomic_and_contains_only_session_metadata(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("BROWSERSTACK_EVIDENCE_DIR", str(tmp_path))

    record_active_session(
        {
            "session_id": "0123456789abcdef0123456789abcdef",
            "session_url": "https://untrusted.invalid/?token=must-not-persist",
            "build_name": "trulin-selenium-run-123",
            "session_name": "trulin-selenium-run-123-chrome-win11-chrome",
            "browser": "Chrome",
            "browser_version": "160.0",
            "os": "Windows",
            "os_version": "11",
            "local_tunnel": True,
            "access_key": "must-not-persist",
        }
    )

    files = list(tmp_path.glob("active-session-*.json"))
    assert len(files) == 1
    record = json.loads(files[0].read_text(encoding="utf-8"))
    assert record["session_url"].endswith(record["session_id"])
    assert record["local_tunnel"] is True
    assert "token" not in files[0].read_text(encoding="utf-8").lower()
    assert "access_key" not in files[0].read_text(encoding="utf-8").lower()
    assert not list(tmp_path.glob("*.tmp"))


def test_active_session_record_rejects_invalid_session_ids(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("BROWSERSTACK_EVIDENCE_DIR", str(tmp_path))

    record_active_session({"session_id": "https://invalid.example/session"})

    assert list(tmp_path.iterdir()) == []


def test_remote_webdriver_uses_bounded_client_config_without_credential_url(monkeypatch, tmp_path) -> None:
    from tests.e2e import conftest as e2e

    captured = {}
    monkeypatch.setenv("BROWSERSTACK_USERNAME", "synthetic-browserstack-user")
    monkeypatch.setenv("BROWSERSTACK_ACCESS_KEY", "synthetic-browserstack-key")
    monkeypatch.setenv("BROWSERSTACK_EVIDENCE_DIR", str(tmp_path))
    monkeypatch.setenv("BROWSERSTACK_BUILD", "trulin-selenium-unit-123")
    monkeypatch.setenv("BROWSERSTACK_SESSION_PREFIX", "trulin-selenium-unit-123")
    monkeypatch.setenv(
        "BROWSERSTACK_TARGET_CONFIG_JSON",
        json.dumps([{
            "id": "win11-chrome",
            "browser": "chrome",
            "os": "Windows",
            "os_version": "11",
            "browser_version": "160.0",
        }]),
    )

    def fake_remote(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(e2e.webdriver, "Remote", fake_remote)

    e2e._create_webdriver("win11-chrome", False, tmp_path, local_id="trulin-unit-local", test_name="greeting")

    assert captured["command_executor"] == "https://hub-cloud.browserstack.com/wd/hub"
    assert "synthetic-browserstack-user" not in captured["command_executor"]
    assert "synthetic-browserstack-key" not in captured["command_executor"]
    config = captured["client_config"]
    assert config.timeout == 60
    assert config.username == "synthetic-browserstack-user"
    assert config.password == "synthetic-browserstack-key"
    caps = captured["options"].to_capabilities()
    assert caps["bstack:options"]["buildName"] == "trulin-selenium-unit-123"
    assert caps["bstack:options"]["sessionName"].startswith("trulin-selenium-unit-123-")
