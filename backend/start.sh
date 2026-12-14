#!/usr/bin/env bash
set -euo pipefail

APP_ENV_LOWER="$(echo "${APP_ENV:-}" | tr '[:upper:]' '[:lower:]')"
IS_DEV=false
if [ "${APP_ENV_LOWER}" = "development" ] || [ "${APP_ENV_LOWER}" = "local" ] || [ "${APP_ENV_LOWER}" = "test" ]; then
    IS_DEV=true
fi

if [ "${IS_DEV}" = "true" ]; then
    echo "==> [DEV] Running database migrations with Alembic..."
    alembic upgrade head || {
        echo "Notice: Alembic migrations skipped or pre-existing schema detected. Ensuring head is stamped..."
        alembic stamp head 2>/dev/null || true
    }

    echo "==> [DEV] Ensuring DB schema is initialized..."
    python -c "import asyncio; from app.db.init_db import init_db_schema; asyncio.run(init_db_schema())" || echo "Notice: Schema init handled by application."

    echo "==> [DEV] Ensuring demo knowledge is seeded..."
    python seed_demo_knowledge.py || echo "Notice: Demo knowledge already seeded."

    echo "==> Launching FastAPI application on port ${PORT:-8000}..."
    echo "Running in DEVELOPMENT mode with hot-reload..."
    exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --reload
else
    if [ "${SKIP_MIGRATIONS_ON_START:-false}" != "true" ]; then
        echo "==> [PROD] Running strict Alembic migrations..."
        alembic upgrade head
    fi

    echo "==> Launching FastAPI application on port ${PORT:-8000}..."
    echo "Running in PRODUCTION mode (env=${APP_ENV:-unset}, workers=${WEB_CONCURRENCY:-1})..."
    exec uvicorn app.main:app \
        --host 0.0.0.0 \
        --port "${PORT:-8000}" \
        --workers "${WEB_CONCURRENCY:-1}" \
        --proxy-headers \
        --forwarded-allow-ips="*"
fi
