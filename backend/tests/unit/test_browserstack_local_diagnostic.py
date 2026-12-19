from __future__ import annotations

import json
import subprocess
import sys

import pytest

from tests.e2e.browserstack_local_diagnostic import (
    _PipeCollector,
    _build_sdk_commands,
    _classify_start_result,
    _json_status_from_text,
    _redact_text,
    _sdk_has_unbounded_communicate,
    _validate_sdk_commands,
    run_diagnostic,
)


def test_installed_sdk_generates_cached_binary_start_and_scoped_stop_commands(tmp_path, monkeypatch) -> None:
    browserstack_local = pytest.importorskip("browserstack.local")
    binary = tmp_path / "BrowserStackLocal.exe"
    binary.write_bytes(b"synthetic executable placeholder")
    secret = "synthetic-access-key-do-not-print"
    tunnel_id = "trulin-diag-unit-123"
    allowlist = "localhost,43127,0"
    logfile = tmp_path / "native.log"
    calls = []

    def version_check(command, **kwargs):
        calls.append((command, kwargs))
        return b"BrowserStack Local version 9.0\n"

    monkeypatch.setattr(browserstack_local.subprocess, "check_output", version_check)
    local, start_command, stop_command = _build_sdk_commands(
        browserstack_local.Local,
        binary_path=binary,
        key=secret,
        tunnel_identifier=tunnel_id,
        allowlist=allowlist,
        native_log_path=logfile,
    )

    _validate_sdk_commands(
        start_command,
        stop_command,
        binary_path=binary,
        key=secret,
        tunnel_identifier=tunnel_id,
        allowlist=allowlist,
    )
    assert len(calls) == 1
    assert calls[0][0] == [str(binary.resolve()), "--version"]
    assert calls[0][1]["timeout"] == 10
    assert start_command[start_command.index("-only") + 1] == allowlist
    assert start_command[start_command.index("-localIdentifier") + 1] == tunnel_id
    assert stop_command[2] == "stop"
    assert "onlyCommand" not in local.options
    assert _sdk_has_unbounded_communicate(browserstack_local.Local) is True
    assert secret not in _redact_text("key=" + secret, (secret,))


def test_native_status_parser_accepts_json_with_native_diagnostic_prefix() -> None:
    status = _json_status_from_text('debug: launch complete\n{"state":"connected","pid":1234}\n')
    assert status == {"state": "connected", "pid": 1234}


@pytest.mark.parametrize(
    ("status", "timed_out", "launcher_exit_code", "expected"),
    [
        (None, True, None, "native_tunnel_start_timeout"),
        ({"state": "connected", "pid": 7}, True, None, "native_launcher_timeout_after_connected_handshake"),
        (None, False, 0, "native_response_invalid"),
        ({"state": "error"}, False, 0, "tunnel_connection_failed"),
        ({"state": "connected", "pid": 7}, False, 1, "native_launcher_exit_nonzero"),
        ({"state": "connected", "pid": 7}, False, 0, None),
    ],
)
def test_native_start_failure_classification(status, timed_out, launcher_exit_code, expected) -> None:
    assert _classify_start_result(status, timed_out=timed_out, launcher_exit_code=launcher_exit_code) == expected


def test_native_output_redaction_removes_keys_and_token_assignments() -> None:
    text = "-k synthetic-key --key=other-key api_key:third-key token bearer-value"
    safe = _redact_text(text, ())
    for sensitive in ("synthetic-key", "other-key", "third-key", "bearer-value"):
        assert sensitive not in safe


def test_pipe_collector_drains_bounded_child_output_without_communicate() -> None:
    process = subprocess.Popen(
        [sys.executable, "-c", "print('{\\\"state\\\":\\\"connected\\\",\\\"pid\\\":123}')"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    assert process.stdout is not None and process.stderr is not None
    stdout = _PipeCollector(process.stdout)
    stderr = _PipeCollector(process.stderr)
    assert process.wait(timeout=5) == 0
    stdout.join(2)
    stderr.join(2)
    assert '"state":"connected"' in stdout.text()
    assert stdout.eof_observed and stderr.eof_observed


def test_missing_access_key_is_blocked_and_writes_a_credential_free_report(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("BROWSERSTACK_ACCESS_KEY", raising=False)
    monkeypatch.delenv("BROWSERSTACK_USERNAME", raising=False)

    outcome, exit_code = run_diagnostic(
        binary_path=tmp_path / "missing.exe",
        output_dir=tmp_path / "artifacts",
        signature_status="Valid",
        signature_subject="CN=BrowserStack Inc.",
    )

    report_path = tmp_path / "artifacts" / "run-report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert (outcome, exit_code) == ("BLOCKED", 2)
    assert report["failure_class"] == "credentials_missing"
    assert report["native_start"]["attempted"] is False
    report_text = report_path.read_text(encoding="utf-8")
    assert "synthetic-access-key" not in report_text
    assert '"access_key":' not in report_text


def test_runner_cleanup_exit_reflects_browserstack_stop_failure() -> None:
    from pathlib import Path

    runner_path = Path(__file__).resolve().parents[3] / "scripts" / "run_selenium_isolated.ps1"
    source = runner_path.read_text(encoding="utf-8")
    stop_failure_branch = source.split("BrowserStack Local stop helper did not confirm tunnel cleanup", 1)[1].split("\n      }", 1)[0]
    assert "$cleanupExit = if ($localStop.ExitCode -ne 0)" in stop_failure_branch
    assert "if ($cleanupExit -eq 0) { $cleanupExit = 1 }" in source
