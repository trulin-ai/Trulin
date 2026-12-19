#!/usr/bin/env bash
set -euo pipefail

APP_ENV_LOWER="$(echo "${APP_ENV:-}" | tr '[:upper:]' '[:lower:]')"
IS_DEV=false
if [ "${APP_ENV_LOWER}" = "development" ] || [ "${APP_ENV_LOWER}" = "local" ] || [ "${APP_ENV_LOWER}" = "test" ]; then
    IS_DEV=true
fi

if [ "${IS_DEV}" = "true" ]; then
    echo "==> [DEV] Running database migrations with Alembic..."
    alembic upgrade head || exit 1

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
