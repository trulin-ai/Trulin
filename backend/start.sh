#!/usr/bin/env bash
set -euo pipefail

APP_ENV_LOWER="$(echo "${APP_ENV:-}" | tr '[:upper:]' '[:lower:]')"
IS_DEV=false
if [ "${APP_ENV_LOWER}" = "development" ] || [ "${APP_ENV_LOWER}" = "local" ] || [ "${APP_ENV_LOWER}" = "test" ]; then
    IS_DEV=true
fi

verify_alembic_at_head() {
    python - <<'PY'
import asyncio
import sys
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings


async def main() -> None:
    cfg = Config("alembic.ini")
    script = ScriptDirectory.from_config(cfg)
    heads = set(script.get_heads())
    if len(heads) != 1:
        print(f"FATAL: Expected exactly 1 Alembic head, found {sorted(heads)}", file=sys.stderr)
        sys.exit(1)
    expected_head = next(iter(heads))

    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            current_revs = set(await conn.run_sync(lambda sc: MigrationContext.configure(sc).get_current_heads()))
    except Exception as exc:
        print(f"FATAL: Failed to verify database migration revision: {type(exc).__name__}", file=sys.stderr)
        sys.exit(1)
    finally:
        await engine.dispose()

    if current_revs != {expected_head}:
        print(
            f"FATAL: Database schema revision mismatch. Expected head '{expected_head}', "
            f"found {sorted(current_revs) or ['<uninitialized>']}. Refusing to start.",
            file=sys.stderr,
        )
        sys.exit(1)
    print(f"==> Verified database schema is at Alembic head: {expected_head}")


asyncio.run(main())
PY
}

if [ "${IS_DEV}" = "true" ]; then
    echo "==> [DEV] Running database migrations with Alembic..."
    if ! alembic upgrade head; then
        echo "FATAL: [DEV] Alembic migration failed. Refusing to fall back or start with an unmigrated schema." >&2
        exit 1
    fi

    echo "==> [DEV] Ensuring demo knowledge is seeded..."
    python seed_demo_knowledge.py || echo "Notice: Demo knowledge already seeded."

    echo "==> Launching FastAPI application on port ${PORT:-8000}..."
    echo "Running in DEVELOPMENT mode with hot-reload..."
    exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --reload
else
    SKIP_MIG_LOWER="$(echo "${SKIP_MIGRATIONS_ON_START:-false}" | tr '[:upper:]' '[:lower:]')"
    case "${SKIP_MIG_LOWER}" in
        false|"")
            echo "==> [PROD] Running strict Alembic migrations..."
            if ! alembic upgrade head; then
                echo "FATAL: [PROD] Alembic migration failed. Refusing to start application." >&2
                exit 1
            fi
            ;;
        true)
            echo "==> [PROD] SKIP_MIGRATIONS_ON_START=true; verifying database is already at Alembic head..."
            verify_alembic_at_head
            ;;
        *)
            echo "FATAL: [PROD] Invalid SKIP_MIGRATIONS_ON_START value '${SKIP_MIGRATIONS_ON_START}'. Expected 'true' or 'false'." >&2
            exit 1
            ;;
    esac

    echo "==> Launching FastAPI application on port ${PORT:-8000}..."
    echo "Running in PRODUCTION mode (env=${APP_ENV:-unset}, workers=${WEB_CONCURRENCY:-1})..."
    exec uvicorn app.main:app \
        --host 0.0.0.0 \
        --port "${PORT:-8000}" \
        --workers "${WEB_CONCURRENCY:-1}" \
        --proxy-headers \
        --forwarded-allow-ips="*"
fi
