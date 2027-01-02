"""PQ5 local foundation hardening regression tests (TR-010, TR-011, TR-013)."""

from __future__ import annotations

import ast
import pathlib
import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.db import init_db


_BACKEND_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _read_lines(path: pathlib.Path) -> list[str]:
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def test_tr013_f7a1b5c4d326_decoupled_from_live_orm_metadata():
    mig_path = _BACKEND_ROOT / "alembic" / "versions" / "f7a1b5c4d326_add_missing_core_tables.py"
    source = mig_path.read_text(encoding="utf-8")
    tree = ast.parse(source)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("app"), f"Forbidden live app import: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.startswith("app"), f"Forbidden live app import: from {mod}"
        elif isinstance(node, ast.Attribute):
            assert node.attr not in {"metadata", "create_all", "drop_all"}, (
                f"Forbidden live ORM metadata attribute usage: .{node.attr}"
            )
        elif isinstance(node, ast.Name):
            assert node.id != "Base", "Forbidden live ORM Base reference"

    assert 'revision: str = "f7a1b5c4d326"' in source
    assert 'down_revision: Union[str, Sequence[str], None] = "e6f0a4b3c215"' in source


@pytest.mark.asyncio
async def test_tr011_init_db_schema_fails_closed_by_default_and_in_production():
    from app.core import config as config_mod

    # Default call in dev/test fails closed without explicit opt-in
    with patch.object(config_mod, "settings", SimpleNamespace(is_dev_env=lambda: True)):
        with pytest.raises(RuntimeError, match="TR-011"):
            await init_db.init_db_schema()

    # Production fails closed even if opt-in flag is passed
    with patch.object(config_mod, "settings", SimpleNamespace(is_dev_env=lambda: False)):
        with pytest.raises(RuntimeError, match="TR-011"):
            await init_db.init_db_schema(allow_legacy_dev_init=True)


def test_tr011_start_sh_has_no_silent_migration_fallback():
    start_sh = (_BACKEND_ROOT / "start.sh").read_text(encoding="utf-8")
    assert "init_db_schema" not in start_sh
    assert "|| true" not in start_sh
    assert "verify_alembic_at_head" in start_sh
    assert "Refusing to start" in start_sh
    assert "\r\n" not in start_sh, "start.sh should retain LF line endings"


def test_tr010_requirements_and_constraints_separation_and_pinning():
    prod_reqs = _read_lines(_BACKEND_ROOT / "requirements.txt")
    test_reqs = _read_lines(_BACKEND_ROOT / "requirements-test.txt")
    prod_pins = _read_lines(_BACKEND_ROOT / "constraints-prod.txt")
    test_pins = _read_lines(_BACKEND_ROOT / "constraints-test.txt")

    def _pkg_name(spec: str) -> str:
        s = re.split(r"[<>=!~;\[]", spec, maxsplit=1)[0].strip()
        return re.sub(r"[-_.]+", "-", s).lower()

    prod_req_names = {_pkg_name(r) for r in prod_reqs if not r.startswith("-r ")}
    assert "pytest" not in prod_req_names
    assert "pytest-asyncio" not in prod_req_names
    assert "selenium" not in prod_req_names
    assert "browserstack-local" not in prod_req_names

    assert "-r requirements.txt" in test_reqs
    test_req_names = {_pkg_name(r) for r in test_reqs if not r.startswith("-r ")}
    assert {"pytest", "pytest-asyncio"}.issubset(test_req_names)

    pin_re = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*==[^=\s]+$")
    assert all(pin_re.match(p) for p in prod_pins), "All prod constraints must use exact == pins"
    assert all(pin_re.match(p) for p in test_pins), "All test constraints must use exact == pins"

    prod_pin_names = {_pkg_name(p) for p in prod_pins}
    test_pin_names = {_pkg_name(p) for p in test_pins}
    assert prod_pin_names.isdisjoint(test_pin_names), (
        f"Overlapping pins between prod and test constraints: {prod_pin_names & test_pin_names}"
    )
    assert len(prod_pins) >= 70

    def _parse_hash_lock(lock_path: pathlib.Path) -> dict[str, tuple[str, int]]:
        text = lock_path.read_text(encoding="utf-8")
        # Join backslash-continued lines
        logical = re.sub(r"\\\r?\n\s*", " ", text)
        parsed: dict[str, tuple[str, int]] = {}
        for raw in logical.splitlines():
            s = raw.strip()
            if not s or s.startswith("#"):
                continue
            m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\]+)\s+(.*)$", s)
            assert m, f"Malformed lock entry in {lock_path.name}: {s[:80]}"
            name, ver, rest = m.group(1), m.group(2), m.group(3)
            hashes = re.findall(r"--hash=sha256:([0-9a-f]{64})", rest)
            assert hashes, f"Missing sha256 hash for {name}=={ver} in {lock_path.name}"
            parsed[_pkg_name(name)] = (ver, len(hashes))
        return parsed

    prod_lock = _parse_hash_lock(_BACKEND_ROOT / "requirements-prod.lock")
    test_lock = _parse_hash_lock(_BACKEND_ROOT / "requirements-test.lock")
    assert set(prod_lock) == prod_pin_names
    assert set(test_lock) == test_pin_names
    assert set(prod_lock).isdisjoint(set(test_lock))
    for pin in prod_pins:
        n, v = pin.split("==", 1)
        assert prod_lock[_pkg_name(n)][0] == v
    for pin in test_pins:
        n, v = pin.split("==", 1)
        assert test_lock[_pkg_name(n)][0] == v
    for forbidden_test_pkg in ("pytest", "pytest-asyncio", "selenium", "iniconfig", "pluggy", "trio"):
        assert forbidden_test_pkg not in prod_lock
