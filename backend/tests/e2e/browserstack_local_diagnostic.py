"""Standalone, bounded BrowserStack Local diagnostic.

This diagnostic does not provision Trulin, Docker, PostgreSQL, or a remote
browser. It starts one synthetic HTTP endpoint bound to 127.0.0.1 and permits
the invocation-owned BrowserStack Local tunnel to reach only that endpoint.
"""

from __future__ import annotations

import argparse
import ast
import importlib.metadata
import inspect
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import textwrap
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


START_TIMEOUT_SECONDS = 75
STOP_TIMEOUT_SECONDS = 20
PROCESS_SETTLE_SECONDS = 2
PID_EXIT_TIMEOUT_SECONDS = 5
MAX_CAPTURE_BYTES = 512 * 1024
MAX_NATIVE_LOG_BYTES = 2 * 1024 * 1024
VERSION_PATTERN = re.compile(r"^BrowserStack Local version (\d+\.\d+)(?:\.\d+)?", re.MULTILINE)


def _redact_text(value: str, secrets_to_redact: tuple[str, ...]) -> str:
    """Remove known credentials and common credential assignments."""
    result = value
    for secret in sorted((item for item in secrets_to_redact if item), key=len, reverse=True):
        result = result.replace(secret, "[REDACTED]")
    result = re.sub(
        r"(?i)(?<![\w-])(-k|--key|access[_ -]?key|api[_ -]?key|password|authorization|bearer|token|username)"
        r"(?![\w-])\s*([:=]|\s)\s*[^\s,;\"'}]+",
        r"\1\2[REDACTED]",
        result,
    )
    return result


def _json_status_from_text(text: str) -> dict[str, Any] | None:
    """Find a JSON status object even when verbose output surrounds it."""
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _end = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and isinstance(value.get("state"), str):
            return value
    return None


def _classify_start_result(
    status: dict[str, Any] | None,
    *,
    timed_out: bool,
    launcher_exit_code: int | None,
) -> str | None:
    if timed_out:
        return "native_launcher_timeout_after_connected_handshake" if status and status.get("state") == "connected" else "native_tunnel_start_timeout"
    if not status:
        return "native_response_invalid"
    if status.get("state") != "connected":
        return "tunnel_connection_failed"
    if launcher_exit_code != 0:
        return "native_launcher_exit_nonzero"
    return None


def _status_from_collectors(*collectors: "_PipeCollector") -> dict[str, Any] | None:
    for collector in collectors:
        value = _json_status_from_text(collector.text())
        if value is not None:
            return value
    return None


def _sanitize_structure(value: Any, secrets_to_redact: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        return _redact_text(value, secrets_to_redact)
    if isinstance(value, list):
        return [_sanitize_structure(item, secrets_to_redact) for item in value]
    if isinstance(value, dict):
        return {str(key): _sanitize_structure(item, secrets_to_redact) for key, item in value.items()}
    return value


class _PipeCollector:
    """Drain a native pipe without waiting for inherited daemon pipe handles."""

    def __init__(self, stream: Any) -> None:
        self.stream = stream
        self.data = bytearray()
        self.truncated = False
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._drain, name="bslocal-output", daemon=True)
        self.thread.start()

    def _drain(self) -> None:
        try:
            while True:
                chunk = self.stream.read(8192)
                if not chunk:
                    return
                with self.lock:
                    if not self.truncated and len(self.data) + len(chunk) <= MAX_CAPTURE_BYTES:
                        self.data.extend(chunk)
                    else:
                        self.data.clear()
                        self.truncated = True
        except (OSError, ValueError):
            return

    def text(self) -> str:
        with self.lock:
            if self.truncated:
                return ""
            data = bytes(self.data)
        return data.decode("utf-8", errors="replace")

    def join(self, timeout: float) -> None:
        self.thread.join(timeout)

    @property
    def eof_observed(self) -> bool:
        return not self.thread.is_alive()


class _LoopbackHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler contract
        expected = getattr(self.server, "diagnostic_path")
        if self.path != expected:
            self.send_error(404)
            return
        payload = b"trulin-browserstack-local-diagnostic-ok\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, _format: str, *_args: Any) -> None:
        return


def _sdk_has_unbounded_communicate(local_class: type[Any]) -> bool:
    """Inspect the installed SDK method without recording source or secrets."""
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(local_class.start)))
    except (OSError, TypeError, SyntaxError):
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "communicate":
            if not node.args and not node.keywords:
                return True
    return False


def _build_sdk_commands(
    local_class: type[Any],
    *,
    binary_path: Path,
    key: str,
    tunnel_identifier: str,
    allowlist: str,
    native_log_path: Path,
) -> tuple[Any, list[str], list[str]]:
    """Let the installed SDK validate the cached binary and generate its argv."""
    local = local_class(
        key=key,
        binarypath=str(binary_path),
        localIdentifier=tunnel_identifier,
        only=allowlist,
        logfile=str(native_log_path),
        verbose="1",
    )
    # onlyCommand performs the SDK's binarypath/version validation and returns
    # before its unbounded Popen.communicate() path. It never downloads a binary.
    local.start(onlyCommand=True)
    local.options.pop("onlyCommand", None)
    start_command = local._generate_cmd()
    stop_command = local._generate_stop_cmd()
    return local, start_command, stop_command


def _validate_sdk_commands(
    start_command: list[str],
    stop_command: list[str],
    *,
    binary_path: Path,
    key: str,
    tunnel_identifier: str,
    allowlist: str,
) -> None:
    if not start_command or Path(start_command[0]).resolve() != binary_path.resolve():
        raise RuntimeError("SDK generated a command for an unexpected Local binary.")
    if start_command[1:3] != ["-d", "start"] or stop_command[1:3] != ["-d", "stop"]:
        raise RuntimeError("SDK generated an unexpected Local start/stop command.")
    if start_command.count("-k") != 1 or start_command[start_command.index("-k") + 1] != key:
        raise RuntimeError("SDK generated an unexpected authentication argument.")
    if start_command.count("-only") != 1 or start_command[start_command.index("-only") + 1] != allowlist:
        raise RuntimeError("SDK Local allowlist does not match the loopback endpoint.")
    if start_command.count("-localIdentifier") != 1 or start_command[start_command.index("-localIdentifier") + 1] != tunnel_identifier:
        raise RuntimeError("SDK did not preserve the invocation's unique tunnel identifier.")
    if stop_command.count("-localIdentifier") != 1 or stop_command[stop_command.index("-localIdentifier") + 1] != tunnel_identifier:
        raise RuntimeError("SDK stop command is not scoped to the invocation tunnel.")
    if "-verbose" not in start_command or start_command[start_command.index("-verbose") + 1] != "1":
        raise RuntimeError("SDK command omitted bounded setup diagnostics.")


def _spawn_native(command: list[str]) -> tuple[subprocess.Popen[bytes], _PipeCollector, _PipeCollector]:
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        close_fds=True,
    )
    assert process.stdout is not None and process.stderr is not None
    return process, _PipeCollector(process.stdout), _PipeCollector(process.stderr)


def _wait_native_start(
    process: subprocess.Popen[bytes],
    stdout: _PipeCollector,
    stderr: _PipeCollector,
    timeout_seconds: float,
) -> tuple[dict[str, Any] | None, bool, bool]:
    """Return (status, timed_out, pipe_eof_after_launcher_exit)."""
    deadline = time.monotonic() + timeout_seconds
    status: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        status = _status_from_collectors(stdout, stderr) or status
        if process.poll() is not None:
            stdout.join(0.5)
            stderr.join(0.5)
            status = _status_from_collectors(stdout, stderr) or status
            return status, False, stdout.eof_observed and stderr.eof_observed
        if status and status.get("state") != "connected":
            try:
                process.wait(timeout=min(PROCESS_SETTLE_SECONDS, max(0.01, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                return status, True, False
            stdout.join(0.5)
            stderr.join(0.5)
            return _status_from_collectors(stdout, stderr) or status, False, stdout.eof_observed and stderr.eof_observed
        time.sleep(0.1)
    return _status_from_collectors(stdout, stderr) or status, True, False


def _write_capture(path: Path, collector: _PipeCollector, secrets_to_redact: tuple[str, ...]) -> None:
    if collector.truncated:
        path.write_text("[native output omitted: capture exceeded bounded in-memory limit]\n", encoding="utf-8")
        return
    path.write_text(_redact_text(collector.text(), secrets_to_redact), encoding="utf-8")


def _copy_sanitized_native_log(path: Path, output_path: Path, secrets_to_redact: tuple[str, ...]) -> dict[str, Any]:
    if not path.exists():
        output_path.write_text("[native log file was not created]\n", encoding="utf-8")
        return {"created": False, "bytes": 0, "truncated": False}
    size = path.stat().st_size
    if size > MAX_NATIVE_LOG_BYTES:
        output_path.write_text("[native log omitted: file exceeded bounded capture limit]\n", encoding="utf-8")
        return {"created": True, "bytes": size, "truncated": True}
    raw_text = path.read_text(encoding="utf-8", errors="replace")
    output_path.write_text(_redact_text(raw_text, secrets_to_redact), encoding="utf-8")
    return {"created": True, "bytes": size, "truncated": False}


def _pid_exists(pid: Any) -> bool | None:
    try:
        parsed = int(pid)
        if parsed <= 0:
            return False
        import psutil

        return psutil.pid_exists(parsed)
    except (TypeError, ValueError, ImportError):
        return None


def _invocation_process_exists(binary_path: Path, tunnel_identifier: str) -> bool | None:
    """Look for this unique Local identifier without exposing process arguments."""
    try:
        import psutil
    except ImportError:
        return None
    expected_name = binary_path.name.casefold()
    unknown = False
    for process in psutil.process_iter(attrs=["name"]):
        try:
            process_name = str(process.info.get("name") or "").casefold()
            if process_name != expected_name:
                continue
            command = process.cmdline()
            if tunnel_identifier in command:
                return True
        except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
            unknown = True
    return None if unknown else False


def _write_report(output_dir: Path, report: dict[str, Any]) -> None:
    path = output_dir / "run-report.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def run_diagnostic(
    *,
    binary_path: Path,
    output_dir: Path,
    signature_status: str,
    signature_subject: str,
) -> tuple[str, int]:
    output_dir.mkdir(parents=True, exist_ok=True)
    username = (os.getenv("BROWSERSTACK_USERNAME") or "").strip()
    key = (os.getenv("BROWSERSTACK_ACCESS_KEY") or "").strip()
    secrets_to_redact = tuple(item for item in (username, key) if item)
    started = time.monotonic()
    run_id = output_dir.name
    tunnel_identifier = f"trulin-diag-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"
    report: dict[str, Any] = {
        "schema_version": 1,
        "diagnostic_id": run_id,
        "tunnel_identifier": tunnel_identifier,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "outcome": "FAIL",
        "failure_class": None,
        "primary_failure_class": None,
        "binary": {
            "path": str(binary_path),
            "authenticode_status": signature_status,
            "authenticode_subject": signature_subject,
            "version": None,
            "sha256": None,
            "size_bytes": None,
        },
        "sdk": {"package": "browserstack-local", "version": None, "command_arguments_validated": False},
        "sdk_wrapper": {
            "start_uses_unbounded_communicate": None,
            "native_stdout_eof_after_launcher_exit": None,
            "native_output_pipes_closed_after_stop": None,
        },
        "endpoint": {"host": "127.0.0.1", "port": None, "loopback_http_verified": False},
        "allowlist": None,
        "native_start": {"attempted": False, "launcher_exit_code": None, "status": None, "connected": False, "pid": None, "pipe_eof_observed": None},
        "native_stop": {"attempted": False, "exit_code": None, "connected_process_stopped": None},
        "cleanup": {"exit_code": 0, "status": "not_started", "http_server_stopped": None, "temporary_native_log_removed": None},
        "timeouts_seconds": {"binary_version": 10, "native_start": START_TIMEOUT_SECONDS, "native_stop": STOP_TIMEOUT_SECONDS},
        "durations_seconds": {},
        "artifacts": {
            "native_process_output": "native-process-output.txt",
            "native_diagnostics": "native-diagnostics.log",
        },
    }
    failure_class: str | None = None
    local_server: ThreadingHTTPServer | None = None
    server_thread: threading.Thread | None = None
    local: Any = None
    start_command: list[str] | None = None
    stop_command: list[str] | None = None
    start_process: subprocess.Popen[bytes] | None = None
    start_stdout: _PipeCollector | None = None
    start_stderr: _PipeCollector | None = None
    stop_stdout: _PipeCollector | None = None
    stop_stderr: _PipeCollector | None = None
    local_pid: Any = None
    native_started = False

    with tempfile.TemporaryDirectory(prefix="trulin-bslocal-") as temp_name:
        temp_dir = Path(temp_name)
        native_log_path = temp_dir / "browserstack-local-native.log"
        try:
            if not key:
                failure_class = "credentials_missing"
                raise RuntimeError("BROWSERSTACK_ACCESS_KEY is not present in the process environment.")
            if not binary_path.is_file():
                failure_class = "binary_missing"
                raise RuntimeError("Cached BrowserStack Local executable is missing; the diagnostic will not download it.")
            if signature_status.lower() != "valid" or "browserstack" not in signature_subject.lower():
                failure_class = "binary_signature_invalid"
                raise RuntimeError("BrowserStack Local Authenticode signature is not valid for BrowserStack Inc.")

            import hashlib

            digest = hashlib.sha256()
            with binary_path.open("rb") as binary_stream:
                for block in iter(lambda: binary_stream.read(1024 * 1024), b""):
                    digest.update(block)
            report["binary"]["sha256"] = digest.hexdigest()
            report["binary"]["size_bytes"] = binary_path.stat().st_size

            try:
                version_result = subprocess.run(
                    [str(binary_path), "--version"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=10,
                    check=False,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
            except subprocess.TimeoutExpired:
                failure_class = "binary_version_timeout"
                raise RuntimeError("Cached BrowserStack Local --version exceeded 10 seconds.") from None
            except OSError as exc:
                failure_class = "binary_version_failed"
                raise RuntimeError(f"Cached BrowserStack Local --version failed ({type(exc).__name__}).") from None
            version_output = _redact_text(version_result.stdout or "", secrets_to_redact)
            version_match = VERSION_PATTERN.search(version_output)
            if version_result.returncode != 0 or not version_match:
                failure_class = "binary_version_invalid"
                raise RuntimeError("Cached binary did not return a recognized BrowserStack Local version.")
            report["binary"]["version"] = version_match.group(0)

            try:
                from browserstack.local import Local
            except Exception as exc:
                failure_class = "sdk_import_failed"
                raise RuntimeError(f"BrowserStack Local SDK import failed ({type(exc).__name__}).") from None
            try:
                report["sdk"]["version"] = importlib.metadata.version("browserstack-local")
            except importlib.metadata.PackageNotFoundError:
                report["sdk"]["version"] = "unknown"
            report["sdk_wrapper"]["start_uses_unbounded_communicate"] = _sdk_has_unbounded_communicate(Local)

            token = secrets.token_hex(8)
            endpoint_path = f"/trulin-browserstack-local-diagnostic/{token}"
            try:
                local_server = ThreadingHTTPServer(("127.0.0.1", 0), _LoopbackHandler)
            except OSError as exc:
                failure_class = "local_endpoint_start_failed"
                raise RuntimeError(f"Synthetic loopback endpoint could not start ({type(exc).__name__}).") from None
            local_server.daemon_threads = True
            local_server.diagnostic_path = endpoint_path  # type: ignore[attr-defined]
            port = int(local_server.server_address[1])
            report["endpoint"]["port"] = port
            server_thread = threading.Thread(target=local_server.serve_forever, name="trulin-bslocal-http", daemon=True)
            server_thread.start()
            local_url = f"http://127.0.0.1:{port}{endpoint_path}"
            try:
                with urllib.request.urlopen(local_url, timeout=3) as response:
                    local_body = response.read(128)
                    report["endpoint"]["loopback_http_verified"] = response.status == 200 and local_body == b"trulin-browserstack-local-diagnostic-ok\n"
            except (OSError, urllib.error.URLError, TimeoutError):
                failure_class = "local_endpoint_loopback_check_failed"
                raise RuntimeError("Synthetic loopback HTTP endpoint did not return its exact health payload.") from None
            if not report["endpoint"]["loopback_http_verified"]:
                failure_class = "local_endpoint_loopback_check_failed"
                raise RuntimeError("Synthetic loopback HTTP endpoint returned an unexpected response.")

            allowlist = f"localhost,{port},0"
            report["allowlist"] = allowlist
            try:
                local, start_command, stop_command = _build_sdk_commands(
                    Local,
                    binary_path=binary_path,
                    key=key,
                    tunnel_identifier=tunnel_identifier,
                    allowlist=allowlist,
                    native_log_path=native_log_path,
                )
                _validate_sdk_commands(
                    start_command,
                    stop_command,
                    binary_path=binary_path,
                    key=key,
                    tunnel_identifier=tunnel_identifier,
                    allowlist=allowlist,
                )
            except Exception as exc:
                failure_class = "sdk_argument_handling_failed"
                raise RuntimeError(f"Installed SDK could not generate the bounded invocation command ({type(exc).__name__}).") from None
            report["sdk"]["command_arguments_validated"] = True
            native_started = True
            report["native_start"]["attempted"] = True
            start_time = time.monotonic()
            try:
                start_process, start_stdout, start_stderr = _spawn_native(start_command)
            except OSError as exc:
                failure_class = "native_process_start_failed"
                raise RuntimeError(f"BrowserStack Local native process could not start ({type(exc).__name__}).") from None

            status, timed_out, pipe_eof = _wait_native_start(
                start_process,
                start_stdout,
                start_stderr,
                START_TIMEOUT_SECONDS,
            )
            report["durations_seconds"]["native_start"] = round(time.monotonic() - start_time, 3)
            report["native_start"]["launcher_exit_code"] = start_process.poll()
            report["native_start"]["status"] = _sanitize_structure(status, secrets_to_redact)
            report["native_start"]["pipe_eof_observed"] = pipe_eof
            if status and status.get("state") == "connected":
                report["native_start"]["connected"] = True
                local_pid = status.get("pid")
                report["native_start"]["pid"] = local_pid
            failure_class = _classify_start_result(
                status,
                timed_out=timed_out,
                launcher_exit_code=start_process.returncode,
            )
            if failure_class == "native_launcher_timeout_after_connected_handshake":
                raise RuntimeError("BrowserStack Local reported connected but its launcher did not finish within the 75-second bound.")
            if failure_class == "native_tunnel_start_timeout":
                raise RuntimeError("BrowserStack Local native start did not finish within its 75-second bound.")
            if failure_class == "native_response_invalid":
                raise RuntimeError("Native BrowserStack Local output contained no parseable state response.")
            if failure_class == "tunnel_connection_failed":
                raise RuntimeError("BrowserStack Local returned a non-connected state.")
            if failure_class == "native_launcher_exit_nonzero":
                raise RuntimeError(f"BrowserStack Local returned connected but its launcher exited {start_process.returncode}.")
            if not pipe_eof:
                report["sdk_wrapper"]["native_stdout_eof_after_launcher_exit"] = False
                report["sdk_wrapper"]["diagnosis"] = "native launcher exited while one or more output pipes remained open"
            else:
                report["sdk_wrapper"]["native_stdout_eof_after_launcher_exit"] = True
                report["sdk_wrapper"]["diagnosis"] = "native launcher exited and output pipes reached EOF"
            if local_pid is not None:
                report["native_start"]["pid_alive_before_stop"] = _pid_exists(local_pid)
            report["native_start"]["invocation_process_found"] = _invocation_process_exists(binary_path, tunnel_identifier)

        except Exception as exc:
            if failure_class is None:
                failure_class = "diagnostic_internal_error"
            report["primary_failure_class"] = failure_class
            report["primary_error"] = _redact_text(str(exc), secrets_to_redact)
        finally:
            if start_process is not None and start_process.poll() is None:
                try:
                    start_process.terminate()
                    start_process.wait(timeout=3)
                    report["native_start"]["launcher_terminated_for_cleanup"] = True
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        start_process.kill()
                        start_process.wait(timeout=3)
                        report["native_start"]["launcher_killed_for_cleanup"] = True
                    except (OSError, subprocess.TimeoutExpired):
                        report["cleanup"]["exit_code"] = 1
                        report["cleanup"]["status"] = "native_launcher_cleanup_unconfirmed"

            if native_started and local is not None and stop_command is not None:
                report["native_stop"]["attempted"] = True
                report["cleanup"]["status"] = "stop_requested"
                stop_started = time.monotonic()
                try:
                    stop_process, stop_stdout, stop_stderr = _spawn_native(stop_command)
                    try:
                        stop_process.wait(timeout=STOP_TIMEOUT_SECONDS)
                    except subprocess.TimeoutExpired:
                        stop_process.terminate()
                        try:
                            stop_process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            stop_process.kill()
                            stop_process.wait(timeout=3)
                        raise TimeoutError("BrowserStack Local stop command exceeded 20 seconds.") from None
                    stop_stdout.join(1)
                    stop_stderr.join(1)
                    report["native_stop"]["exit_code"] = stop_process.returncode
                    if stop_process.returncode != 0:
                        raise RuntimeError(f"BrowserStack Local stop returned exit {stop_process.returncode}.")
                    deadline = time.monotonic() + PID_EXIT_TIMEOUT_SECONDS
                    while time.monotonic() < deadline:
                        pid_alive = _pid_exists(local_pid) if local_pid is not None else False
                        invocation_alive = _invocation_process_exists(binary_path, tunnel_identifier)
                        if pid_alive is False and invocation_alive is False:
                            break
                        time.sleep(0.1)
                    pid_alive = _pid_exists(local_pid) if local_pid is not None else False
                    invocation_alive = _invocation_process_exists(binary_path, tunnel_identifier)
                    report["native_stop"]["reported_pid_stopped"] = pid_alive is False
                    report["native_stop"]["invocation_process_stopped"] = invocation_alive is False
                    report["native_stop"]["connected_process_stopped"] = pid_alive is False and invocation_alive is False
                    if not report["native_stop"]["connected_process_stopped"]:
                        raise RuntimeError("BrowserStack Local stop exited successfully but the invocation process shutdown could not be confirmed.")
                    report["cleanup"]["status"] = "tunnel_shutdown_confirmed"
                except Exception as exc:
                    report["cleanup"]["exit_code"] = 1
                    report["cleanup"]["status"] = "tunnel_shutdown_unconfirmed"
                    report["cleanup"]["error"] = _redact_text(str(exc), secrets_to_redact)
                    if failure_class is None:
                        failure_class = "tunnel_shutdown_failed"
                finally:
                    report["durations_seconds"]["native_stop"] = round(time.monotonic() - stop_started, 3)

            if start_stdout is not None:
                start_stdout.join(2)
                if not start_stdout.truncated:
                    _write_capture(output_dir / "native-start-stdout.log", start_stdout, secrets_to_redact)
            if start_stderr is not None:
                start_stderr.join(2)
                if not start_stderr.truncated:
                    _write_capture(output_dir / "native-start-stderr.log", start_stderr, secrets_to_redact)
            if start_stdout is not None and start_stderr is not None and report["native_start"]["connected"]:
                report["sdk_wrapper"]["native_output_pipes_closed_after_stop"] = (
                    start_stdout.eof_observed and start_stderr.eof_observed
                )
            if stop_stdout is not None:
                stop_stdout.join(0.25)
                if not stop_stdout.truncated:
                    _write_capture(output_dir / "native-stop-stdout.log", stop_stdout, secrets_to_redact)
            if stop_stderr is not None:
                stop_stderr.join(0.25)
                if not stop_stderr.truncated:
                    _write_capture(output_dir / "native-stop-stderr.log", stop_stderr, secrets_to_redact)
            if not any(
                collector is not None and collector.truncated
                for collector in (start_stdout, start_stderr, stop_stdout, stop_stderr)
            ):
                combined = []
                for label, collector in (
                    ("START STDOUT", start_stdout),
                    ("START STDERR", start_stderr),
                    ("STOP STDOUT", stop_stdout),
                    ("STOP STDERR", stop_stderr),
                ):
                    if collector is not None:
                        combined.append(f"--- {label} ---\n{collector.text()}")
                (output_dir / "native-process-output.txt").write_text(
                    _redact_text("\n".join(combined), secrets_to_redact), encoding="utf-8"
                )
            else:
                (output_dir / "native-process-output.txt").write_text(
                    "[native process output omitted: bounded capture limit exceeded]\n", encoding="utf-8"
                )
            native_log_info = _copy_sanitized_native_log(
                native_log_path,
                output_dir / "native-diagnostics.log",
                secrets_to_redact,
            )
            report["native_diagnostics"] = native_log_info
            try:
                native_log_path.unlink(missing_ok=True)
                report["cleanup"]["temporary_native_log_removed"] = not native_log_path.exists()
            except OSError:
                report["cleanup"]["temporary_native_log_removed"] = False
                report["cleanup"]["exit_code"] = 1
                report["cleanup"]["status"] = "temporary_native_log_cleanup_failed"

            if local_server is not None:
                try:
                    local_server.shutdown()
                    local_server.server_close()
                    if server_thread is not None:
                        server_thread.join(timeout=3)
                    stopped = server_thread is None or not server_thread.is_alive()
                    report["cleanup"]["http_server_stopped"] = stopped
                    if not stopped:
                        report["cleanup"]["exit_code"] = 1
                        report["cleanup"]["status"] = "loopback_server_cleanup_unconfirmed"
                except OSError:
                    report["cleanup"]["http_server_stopped"] = False
                    report["cleanup"]["exit_code"] = 1
                    report["cleanup"]["status"] = "loopback_server_cleanup_failed"

    if report["cleanup"]["exit_code"] != 0 and failure_class is None:
        failure_class = "cleanup_failed"
    report["failure_class"] = failure_class
    report["duration_seconds"] = round(time.monotonic() - started, 3)
    report["finished_utc"] = datetime.now(timezone.utc).isoformat()
    connected = bool(report["native_start"]["connected"])
    stopped = bool(report["native_stop"].get("connected_process_stopped"))
    cleanup_ok = report["cleanup"]["exit_code"] == 0 and report["cleanup"].get("http_server_stopped") is not False
    if connected and stopped and cleanup_ok and failure_class is None:
        report["outcome"] = "PASS"
        report["failure_class"] = None
    elif failure_class == "credentials_missing" or failure_class in {"binary_missing", "sdk_import_failed"}:
        report["outcome"] = "BLOCKED"
    else:
        report["outcome"] = "FAIL"
    if report["primary_failure_class"] is None and failure_class is not None:
        report["primary_failure_class"] = failure_class
    try:
        _write_report(output_dir, report)
    except OSError:
        print("BROWSERSTACK_LOCAL_DIAGNOSTIC=FAIL report_write_failed", flush=True)
        return "FAIL", 1
    print(
        "BROWSERSTACK_LOCAL_DIAGNOSTIC="
        f"{report['outcome']} failure_class={report['failure_class'] or 'none'} "
        f"tunnel_connected={str(connected).lower()} shutdown_confirmed={str(stopped).lower()} "
        f"cleanup_exit_code={report['cleanup']['exit_code']} report={output_dir / 'run-report.json'}",
        flush=True,
    )
    return str(report["outcome"]), 0 if report["outcome"] == "PASS" else (2 if report["outcome"] == "BLOCKED" else 1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary-path", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--signature-status", required=True)
    parser.add_argument("--signature-subject", required=True)
    args = parser.parse_args(argv)
    try:
        _outcome, exit_code = run_diagnostic(
            binary_path=Path(args.binary_path),
            output_dir=Path(args.output_dir),
            signature_status=args.signature_status,
            signature_subject=args.signature_subject,
        )
        return exit_code
    except Exception as exc:
        print(f"BROWSERSTACK_LOCAL_DIAGNOSTIC=FAIL failure_class=diagnostic_internal_error error_type={type(exc).__name__}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
