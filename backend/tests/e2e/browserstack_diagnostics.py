"""Secret-safe, durable BrowserStack lifecycle diagnostics for Selenium E2E."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


_STAGES = frozenset(
    {
        "local_tunnel_start_started",
        "local_tunnel_start_completed",
        "local_tunnel_start_failed",
        "local_tunnel_start_timed_out",
        "local_tunnel_stop_started",
        "local_tunnel_stop_completed",
        "local_tunnel_stop_failed",
        "remote_webdriver_create_started",
        "remote_webdriver_create_completed",
        "remote_webdriver_create_failed",
        "browser_navigation_started",
        "browser_navigation_completed",
        "auth_storage_injection_started",
        "auth_storage_injection_completed",
        "authenticated_ui_check_started",
        "authenticated_ui_ready",
        "chat_prompt_submit_started",
        "chat_assistant_response_ready",
        "session_status_update_started",
        "session_status_update_completed",
        "remote_webdriver_quit_started",
        "remote_webdriver_quit_completed",
        "remote_webdriver_quit_failed",
    }
)


def _evidence_dir() -> Path | None:
    raw = (os.getenv("BROWSERSTACK_EVIDENCE_DIR") or "").strip()
    return Path(raw) if raw else None


def _safe_label(value: Any, *, limit: int = 180) -> str | None:
    if value is None:
        return None
    return re.sub(r"[^A-Za-z0-9_.:/\[\]-]+", "_", str(value))[:limit]


def record_stage(stage: str, *, test_name: str | None = None, browser: str | None = None,
                 error_type: str | None = None) -> None:
    """Append and flush an allowlisted lifecycle event; never records free-form text."""
    if stage not in _STAGES:
        raise ValueError("Unknown BrowserStack diagnostic stage.")
    directory = _evidence_dir()
    if directory is None:
        return
    directory.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "stage": stage,
        "test_name": _safe_label(test_name),
        "browser": _safe_label(browser, limit=40),
        "error_type": _safe_label(error_type, limit=80),
    }
    path = directory / f"stage-checkpoints-{os.getpid()}.jsonl"
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(record, separators=(",", ":")) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    summary = f"CHECKPOINT=BROWSERSTACK_STAGE stage={stage}"
    if record["test_name"]:
        summary += f" test={record['test_name']}"
    if record["browser"]:
        summary += f" browser={record['browser']}"
    if record["error_type"]:
        summary += f" error_type={record['error_type']}"
    print(summary, flush=True)


def record_active_session(record: dict[str, Any]) -> None:
    """Persist the returned remote session id before navigation or test execution."""
    directory = _evidence_dir()
    if directory is None:
        return
    session_id = _safe_label(record.get("session_id"), limit=128)
    if not session_id or not re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
        return
    safe_record = {
        "session_id": session_id,
        "session_url": f"https://automate.browserstack.com/dashboard/v2/sessions/{session_id}",
        "build_name": _safe_label(record.get("build_name"), limit=200),
        "session_name": _safe_label(record.get("session_name"), limit=200),
        "browser": _safe_label(record.get("browser"), limit=80),
        "browser_version": _safe_label(record.get("browser_version"), limit=80),
        "os": _safe_label(record.get("os"), limit=80),
        "os_version": _safe_label(record.get("os_version"), limit=80),
        "local_tunnel": bool(record.get("local_tunnel")),
    }
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"active-session-{os.getpid()}.json"
    handle, temp_name = tempfile.mkstemp(prefix="active-session-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(safe_record, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
