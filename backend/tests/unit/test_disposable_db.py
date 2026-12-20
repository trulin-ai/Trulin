import pytest
from sqlalchemy.engine import URL

from .disposable_db import require_disposable_db, validate_target


@pytest.mark.parametrize("name", ["trulin_test_local_123456", "trulin_test_ci_654321"])
def test_explicit_target(name):
    env = dict(APP_ENV="test", LLM_PROVIDER="mock", TRULIN_DISPOSABLE_DB=name, POSTGRES_DB=name)
    for host in ("postgres", "localhost", "127.0.0.1"):
        url = URL.create("postgresql+asyncpg", username="trulin_test", host=host, port=5432, database=name)
        assert validate_target(url, env, "test", "mock") == name
    for override in (dict(APP_ENV="production"), dict(LLM_PROVIDER="live"),
                     dict(TRULIN_DISPOSABLE_DB=""), dict(POSTGRES_DB="unapproved")):
        url = URL.create("postgresql+asyncpg", username="trulin_test", host="postgres", port=5432, database=name)
        with pytest.raises(RuntimeError):
            validate_target(url, env | override, "test", "mock")
    url = URL.create("postgresql+asyncpg", username="trulin_test", host="postgres", port=5432, database=name)
    for db in ("trulin_test", "production", "trulin_test_prod_123456", "trulin_test_v31", "other"):
        with pytest.raises(RuntimeError):
            validate_target(url.set(database=db), env | dict(POSTGRES_DB=db, TRULIN_DISPOSABLE_DB=db),
                            "test", "mock")
    for target in (url.set(host="remote.invalid"), url.set(host="0.0.0.0"),
                   url.set(username="other"), url.set(port=6543),
                   url.set(query={"host": "other"})):
        with pytest.raises(RuntimeError):
            validate_target(target, env, "test", "mock")


async def test_actual_identity():
    await require_disposable_db()


async def test_connected_identity_mismatch(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    from . import disposable_db

    fake = MagicMock()
    fake.url = disposable_db.engine.url
    result = MagicMock()
    result.one.return_value = ("unexpected_database", "trulin_test")
    fake.connect.return_value.__aenter__.return_value.execute = AsyncMock(return_value=result)
    monkeypatch.setattr(disposable_db, "engine", fake)
    with pytest.raises(RuntimeError, match="identity mismatch"):
        await require_disposable_db()
