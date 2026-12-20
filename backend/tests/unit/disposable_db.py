"""Guard destructive integration fixtures before opening a connection."""
import os
import re

from sqlalchemy import text

from app.core.config import settings
from app.db.database import engine


def validate_target(url, env, app_env, provider):
    name = env.get("TRULIN_DISPOSABLE_DB", "")
    if not (
        env.get("APP_ENV") == app_env == "test"
        and env.get("LLM_PROVIDER") == provider == "mock"
        and re.fullmatch(r"trulin_test_(?:cp|local|ci|fresh)_[0-9]{6,12}", name)
        and env.get("POSTGRES_DB") == url.database == name
        # Compose-network tests use the postgres service alias. GitHub-hosted
        # runner jobs use the published service port through loopback instead.
        and url.host in {"postgres", "localhost", "127.0.0.1"}
        and url.port == 5432 and url.username == "trulin_test"
        and not url.query
    ):
        raise RuntimeError("Explicit disposable Compose database with mock provider required")
    return name


async def require_disposable_db():
    expected = validate_target(engine.url, os.environ, settings.app_env, settings.llm_provider)
    async with engine.connect() as connection:
        actual = (await connection.execute(text("SELECT current_database(), current_user"))).one()
        if tuple(actual) != (expected, "trulin_test"):
            raise RuntimeError("Connected database identity mismatch")
