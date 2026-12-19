"""Bounded subprocess entry point for starting/stopping BrowserStack Local."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any


def _configuration() -> tuple[str, str, str, str]:
    key = (os.getenv("BROWSERSTACK_ACCESS_KEY") or "").strip()
    local_id = (os.getenv("TRULIN_BROWSERSTACK_LOCAL_IDENTIFIER") or "").strip()
    only = (os.getenv("BROWSERSTACK_LOCAL_ONLY") or "").strip()
    logfile = (os.getenv("BROWSERSTACK_LOCAL_LOG_PATH") or "").strip()
    if not all((key, local_id, only, logfile)):
        raise RuntimeError("BrowserStack Local requires invocation-scoped configuration.")
    return key, local_id, only, logfile


def _load_local_types() -> tuple[Any, Any]:
    from browserstack.local import Local
    from browserstack.local_binary import LocalBinary

    # browserstack-local 1.2 uses urllib without a timeout when downloading its
    # binary. Give its socket reads a finite bound before calling the SDK.
    import browserstack.local_binary as local_binary_module

    original_urlopen = local_binary_module.urlopen

    def bounded_urlopen(request: Any, *args: Any, **kwargs: Any) -> Any:
        kwargs.setdefault("timeout", 25)
        return original_urlopen(request, *args, **kwargs)

    local_binary_module.urlopen = bounded_urlopen
    socket.setdefaulttimeout(25)
    return Local, LocalBinary


def _run(action: str) -> dict[str, Any]:
    key, local_id, only, logfile = _configuration()
    Local, LocalBinary = _load_local_types()
    local = Local(key=key, localIdentifier=local_id, only=only, logfile=logfile)

    if action == "start":
        local.start()
        return {"ok": True, "state": "connected", "pid": getattr(local, "pid", None)}

    binary = Path.home() / ".browserstack" / ("BrowserStackLocal.exe" if os.name == "nt" else "BrowserStackLocal")
    if not binary.is_file():
        return {"ok": True, "state": "not_present"}
    local.binary_path = str(binary)
    local.local_logfile_path = logfile
    local.options.pop("logfile", None)
    command = local._generate_stop_cmd()
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        stdout, stderr = process.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate(timeout=3)
        raise TimeoutError("BrowserStack Local stop timed out.") from None
    if process.returncode:
        # The binary response may contain configuration details; retain only exit status.
        raise RuntimeError(f"BrowserStack Local stop returned exit {process.returncode}.")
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
        print(json.dumps({"ok": False, "error_type": type(exc).__name__}), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
