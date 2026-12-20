"""Bounded subprocess entry point for starting/stopping BrowserStack Local.

Uses the SDK's `onlyCommand=True` command builder plus bounded pipe draining
so `BrowserStackLocal.exe` starts reliably on Windows (avoiding the unbounded
`Popen.communicate()` hang in `browserstack-local` 1.2.x and `logfile=NUL` quirks).
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

MAX_CAPTURE_BYTES = 512 * 1024
PROCESS_SETTLE_SECONDS = 3.0


def _configuration() -> tuple[str, str, str, str]:
    key = (os.getenv("BROWSERSTACK_ACCESS_KEY") or "").strip()
    local_id = (os.getenv("TRULIN_BROWSERSTACK_LOCAL_IDENTIFIER") or "").strip()
    only = (os.getenv("BROWSERSTACK_LOCAL_ONLY") or "").strip()
    logfile = (os.getenv("BROWSERSTACK_LOCAL_LOG_PATH") or "").strip()
    if not all((key, local_id, only)):
        raise RuntimeError("BrowserStack Local requires invocation-scoped configuration.")
    return key, local_id, only, logfile


def _load_local_types() -> tuple[Any, Any]:
    from browserstack.local import Local
    from browserstack.local_binary import LocalBinary
    import browserstack.local_binary as local_binary_module

    original_urlopen = local_binary_module.urlopen

    def bounded_urlopen(request: Any, *args: Any, **kwargs: Any) -> Any:
        kwargs.setdefault("timeout", 25)
        return original_urlopen(request, *args, **kwargs)

    local_binary_module.urlopen = bounded_urlopen
    socket.setdefaulttimeout(25)
    return Local, LocalBinary


def _json_status_from_text(text: str) -> dict[str, Any] | None:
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


class _PipeCollector:
    """Drain a native pipe without blocking on inherited daemon handles."""

    def __init__(self, stream: Any) -> None:
        self.stream = stream
        self.data = bytearray()
        self.truncated = False
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._drain, name="bslocal-pipe", daemon=True)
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
            return bytes(self.data).decode("utf-8", errors="replace")

    def join(self, timeout: float) -> None:
        self.thread.join(timeout)


def _cached_binary() -> Path | None:
    binary = Path.home() / ".browserstack" / ("BrowserStackLocal.exe" if os.name == "nt" else "BrowserStackLocal")
    return binary if binary.is_file() else None


def _redact_text(text: str, key: str) -> str:
    import re

    out = text or ""
    if key:
        out = out.replace(key, "[REDACTED]")
    out = re.sub(
        r"(?i)(?<![\w-])(-k|--key|access[_ -]?key|api[_ -]?key|password|authorization|bearer|token|username)"
        r"(?![\w-])\s*([:=]|\s)\s*[^\s,;\"'}]+",
        r"\1\2[REDACTED]",
        out,
    )
    return out


def _write_failure_diag(key: str, payload: dict[str, Any], native_log: Path) -> None:
    ev_dir = (os.getenv("BROWSERSTACK_EVIDENCE_DIR") or "").strip()
    if not ev_dir:
        return
    try:
        out_dir = Path(ev_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "local-start-diagnostic.json").write_text(
            json.dumps(payload, indent=2) + "\n", encoding="utf-8"
        )
        if native_log.is_file() and native_log.stat().st_size <= 512 * 1024:
            raw = native_log.read_text(encoding="utf-8", errors="replace")
            (out_dir / "local-start-native.log").write_text(_redact_text(raw, key), encoding="utf-8")
    except OSError:
        pass


def _temp_log_path(local_id: str) -> Path:
    import re
    import tempfile

    safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", local_id)[:80]
    ev_dir = (os.getenv("BROWSERSTACK_EVIDENCE_DIR") or "").strip()
    base_dir = Path(ev_dir) if ev_dir else Path(tempfile.gettempdir())
    base_dir.mkdir(parents=True, exist_ok=True)
    return base_dir / f"trulin-bslocal-{safe_id}.log"


def _run(action: str) -> dict[str, Any]:
    key, local_id, only, logfile = _configuration()
    Local, _LocalBinary = _load_local_types()
    binary = _cached_binary()

    # Always give BrowserStackLocal.exe a real writable file path (never NUL / /dev/null),
    # matching the verified passing diagnostic path.
    use_logfile = bool(logfile) and logfile.upper() not in {"NUL", "DEVNULL", "/DEV/NULL"}
    effective_log = Path(logfile) if use_logfile else _temp_log_path(local_id)
    kwargs: dict[str, Any] = {
        "key": key,
        "localIdentifier": local_id,
        "only": only,
        "logfile": str(effective_log),
        "verbose": "1",
    }
    if binary is not None:
        kwargs["binarypath"] = str(binary)

    local = Local(**kwargs)

    if action == "start":
        total_deadline = time.monotonic() + 65.0
        # Ensure the log file is created and writable before launching the daemon.
        effective_log.parent.mkdir(parents=True, exist_ok=True)
        effective_log.touch(exist_ok=True)

        if binary is not None:
            # Verify the cached binary directly with a Windows-safe timeout instead of
            # browserstack-local's hardcoded 10s `--version` check (which times out under load).
            import re

            resolved_binary = binary.resolve()
            version_timeout = min(25.0, max(5.0, total_deadline - time.monotonic() - 15.0))
            ver_proc = subprocess.run(
                [str(resolved_binary), "--version"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=version_timeout,
                check=True,
            )
            if not re.match(_LocalBinary.VERSION_REGEX, ver_proc.stdout or ""):
                raise RuntimeError("Cached BrowserStackLocal binary failed version verification.")
            local.binary_path = str(resolved_binary)
            local.local_logfile_path = str(effective_log)
            local.options.pop("binarypath", None)
            local.options.pop("logfile", None)
            local.options.pop("onlyCommand", None)
            local.options.pop("source", None)
        else:
            # Download/resolve binary via SDK without entering unbounded communicate().
            local.start(onlyCommand=True)
            local.options.pop("onlyCommand", None)
        start_command = local._generate_cmd()

        proc = subprocess.Popen(
            start_command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            close_fds=True,
        )
        assert proc.stdout is not None and proc.stderr is not None
        out_col = _PipeCollector(proc.stdout)
        err_col = _PipeCollector(proc.stderr)

        deadline = total_deadline
        status: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            status = _json_status_from_text(out_col.text()) or _json_status_from_text(err_col.text()) or status
            if proc.poll() is not None:
                out_col.join(0.5)
                err_col.join(0.5)
                status = _json_status_from_text(out_col.text()) or _json_status_from_text(err_col.text()) or status
                break
            if status and status.get("state") == "connected":
                try:
                    proc.wait(timeout=min(PROCESS_SETTLE_SECONDS, max(0.1, deadline - time.monotonic())))
                except subprocess.TimeoutExpired:
                    # Daemon connected; proceed without blocking on inherited handles.
                    pass
                break
            time.sleep(0.1)

        if not status or status.get("state") != "connected":
            try:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=3)
            except Exception:
                pass
            out_col.join(0.5)
            err_col.join(0.5)
            state = status.get("state") if status else "no_status"
            _write_failure_diag(
                key,
                {
                    "phase": "start_wait",
                    "state": state,
                    "launcher_exit_code": proc.returncode,
                    "status_raw_redacted": _redact_text(json.dumps(status), key) if status else None,
                    "stdout_tail": _redact_text(out_col.text(), key)[-1500:],
                    "stderr_tail": _redact_text(err_col.text(), key)[-1500:],
                    "only": only,
                    "local_identifier_len": len(local_id),
                    "log_file": str(effective_log),
                },
                effective_log,
            )
            raise RuntimeError(f"BrowserStack Local failed to connect (state={state}).")

        return {
            "ok": True,
            "state": "connected",
            "pid": status.get("pid"),
            "launcher_exit_code": proc.returncode,
        }

    if binary is None:
        return {"ok": True, "state": "not_present"}
    local.binary_path = str(binary)
    local.local_logfile_path = str(effective_log)
    local.options.pop("binarypath", None)
    local.options.pop("logfile", None)
    local.options.pop("source", None)
    stop_command = local._generate_stop_cmd()
    proc = subprocess.Popen(
        stop_command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        close_fds=True,
    )
    assert proc.stdout is not None and proc.stderr is not None
    out_col = _PipeCollector(proc.stdout)
    err_col = _PipeCollector(proc.stderr)
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3)
        raise TimeoutError("BrowserStack Local stop timed out.") from None
    out_col.join(0.5)
    err_col.join(0.5)
    if not use_logfile:
        try:
            # Preserve redacted native log copy in evidence dir before unlinking temp log.
            ev_dir = (os.getenv("BROWSERSTACK_EVIDENCE_DIR") or "").strip()
            if ev_dir and effective_log.is_file() and effective_log.stat().st_size <= 512 * 1024:
                out_dir = Path(ev_dir)
                out_dir.mkdir(parents=True, exist_ok=True)
                raw = effective_log.read_text(encoding="utf-8", errors="replace")
                (out_dir / "local-start-native.log").write_text(_redact_text(raw, key), encoding="utf-8")
            effective_log.unlink(missing_ok=True)
        except OSError:
            pass
    if proc.returncode:
        combined = (out_col.text() + " " + err_col.text()).lower()
        if "no running" in combined or "not running" in combined or "could not find" in combined:
            return {"ok": True, "state": "already_stopped"}
        raise RuntimeError(f"BrowserStack Local stop returned exit {proc.returncode}.")
    return {"ok": True, "state": "stopped"}


def main() -> int:
    action = sys.argv[1] if len(sys.argv) == 2 else ""
    if action not in {"start", "stop"}:
        print(json.dumps({"ok": False, "error_type": "InvalidAction"}))
        return 2
    try:
        result = _run(action)
        print(json.dumps(result, separators=(",", ":")), flush=True)
        return 0
    except Exception as exc:
        import traceback

        key = (os.getenv("BROWSERSTACK_ACCESS_KEY") or "").strip()
        ev_dir = (os.getenv("BROWSERSTACK_EVIDENCE_DIR") or "").strip()
        if ev_dir:
            try:
                out_dir = Path(ev_dir)
                out_dir.mkdir(parents=True, exist_ok=True)
                diag_path = out_dir / f"local-{action}-diagnostic.json"
                if not diag_path.exists():
                    diag_path.write_text(
                        json.dumps(
                            {
                                "phase": f"main_except_{action}",
                                "error_type": type(exc).__name__,
                                "error_message": _redact_text(str(exc), key)[:800],
                                "traceback_tail": _redact_text(traceback.format_exc(), key)[-1500:],
                            },
                            indent=2,
                        )
                        + "\n",
                        encoding="utf-8",
                    )
            except OSError:
                pass
        print(json.dumps({"ok": False, "error_type": type(exc).__name__}), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
