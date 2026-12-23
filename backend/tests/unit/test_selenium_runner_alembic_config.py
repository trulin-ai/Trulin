"""Regression checks for the isolated Selenium runner's Alembic paths."""

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


def test_runner_resolves_backend_alembic_config_from_repository_root() -> None:
    repository_root = Path(__file__).resolve().parents[3]
    host_backend = repository_root / "backend"
    backend_dir = host_backend if (host_backend / "alembic.ini").is_file() else Path(__file__).resolve().parents[2]
    config_path = backend_dir / "alembic.ini"
    migration_dir = backend_dir / "alembic"
    runner_path = repository_root / "scripts" / "run_selenium_isolated.ps1"

    assert not (repository_root / "alembic.ini").exists()
    assert config_path.is_file()
    assert migration_dir.is_dir()

    script_directory = ScriptDirectory.from_config(Config(str(config_path)))
    assert Path(script_directory.dir).resolve() == migration_dir.resolve()
    assert script_directory.get_heads()

    runner = runner_path.read_text(encoding="utf-8")
    assert '$alembicPaths = Resolve-AlembicPaths -Root $repoRoot' in runner
    assert '"-m", "alembic", "-c", $alembicConfig, "upgrade", "head"' in runner
    assert '"-m", "alembic", "-c", $alembicConfig, "current"' in runner
    assert "-WorkingDirectory $backendDir" in runner
