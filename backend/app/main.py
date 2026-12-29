from contextlib import asynccontextmanager
import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.api.v1.router import api_v1_router
from app.core.config import settings
from app.core.perf_middleware import SelectiveGZipMiddleware, db_metrics_var
from app.db.database import AsyncSessionLocal
from app.llm.factory import validate_provider


from app.ingestion.scheduler import scheduler
from app.workers.ingestion_worker import global_ingestion_worker


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Fail startup immediately if permit keyring or operator UUIDs are invalid outside dev
    settings.get_permit_keyring()
    settings.get_platform_operator_user_ids()
    # In production, Alembic migrations are the sole schema path.
    validate_provider(settings.llm_provider)
    if not settings.is_dev_env() and settings.enable_dev_identities:
        raise RuntimeError("Development identities cannot be enabled in production.")
    # IA-04: Automatically transition abandoned IN_PROGRESS MCP executions to
    # RECONCILIATION_REQUIRED on application startup (never blindly re-execute).
    try:
        from app.mcp.server import recover_abandoned_executions
        async with AsyncSessionLocal() as recovery_session:
            recovered = await recover_abandoned_executions(recovery_session, stale_after_seconds=300)
            if recovered:
                await recovery_session.commit()
                logging.getLogger("trulin.lifecycle").warning(
                    "Recovered %d abandoned MCP execution record(s) into RECONCILIATION_REQUIRED.",
                    recovered,
                )
    except Exception as rec_exc:
        logging.getLogger("trulin.lifecycle").warning(
            "Startup MCP recovery sweep skipped or failed: %s", rec_exc
        )
    scheduler.start()
    global_ingestion_worker.start()

    import asyncio

    async def _periodic_mcp_recovery_loop():
        from app.mcp.server import recover_abandoned_executions
        interval_sec = 60
        while True:
            try:
                await asyncio.sleep(interval_sec)
                async with AsyncSessionLocal() as sweep_session:
                    recovered_n = await recover_abandoned_executions(
                        sweep_session, stale_after_seconds=300
                    )
                    if recovered_n:
                        await sweep_session.commit()
                        logging.getLogger("trulin.lifecycle").warning(
                            "Periodic MCP recovery transitioned %d stale execution(s) to RECONCILIATION_REQUIRED.",
                            recovered_n,
                        )
            except asyncio.CancelledError:
                break
            except Exception as sweep_exc:
                logging.getLogger("trulin.lifecycle").warning(
                    "Periodic MCP recovery sweep error: %s", sweep_exc
                )

    recovery_task = asyncio.create_task(_periodic_mcp_recovery_loop())
    try:
        yield
    finally:
        recovery_task.cancel()
        try:
            await recovery_task
        except asyncio.CancelledError:
            pass
        await global_ingestion_worker.stop()
        scheduler.stop()


app = FastAPI(
    title=settings.app_name,
    description="Context Trust Layer - AI Agent Context Provenance, Validity, and Trust Engine",
    version="1.0.0",
    lifespan=lifespan,
)

# Enable selective GZip compression for non-streaming JSON responses >= 1 KB
app.add_middleware(SelectiveGZipMiddleware, minimum_size=1024, compresslevel=5)

# Enable CORS strictly from configured origins (no wildcard '*' with credentials)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.get_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_access_logger = logging.getLogger("trulin.access")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


@app.middleware("http")
async def request_id_and_access_log_middleware(request: Request, call_next):
    inbound_id = (request.headers.get("X-Request-ID") or "").strip()
    request_id = inbound_id if _REQUEST_ID_RE.match(inbound_id) else str(uuid.uuid4())
    request.state.request_id = request_id

    db_stats = {"active": True, "db_ms": 0.0, "db_err_ms": 0.0, "queries": 0, "db_errors": 0}
    metrics_token = db_metrics_var.set(db_stats)
    t0 = time.perf_counter()
    try:
        response = await call_next(request)
    finally:
        # Mark inactive before resetting so copied ContextVars (e.g. background tasks)
        # cannot mutate a completed request's timing aggregates.
        db_stats["active"] = False
        resp_start_ms = (time.perf_counter() - t0) * 1000.0
        db_metrics_var.reset(metrics_token)
    latency_ms = round(resp_start_ms, 2)
    db_hdr_ms = round(float(db_stats.get("db_ms", 0.0)), 2)
    response.headers["X-Request-ID"] = request_id
    # Privacy-safe RFC Server-Timing: aggregate durations up to response start only.
    # Excludes SQL, parameters, tenant/resource IDs, failed-query indicators, and post-header stream time.
    response.headers["Server-Timing"] = f"db_hdr;dur={db_hdr_ms:.2f}, resp_start;dur={latency_ms:.2f}"

    if request.url.path not in ("/health", "/ready"):
        _access_logger.info(
            json.dumps({
                "ts": datetime.now(timezone.utc).isoformat(),
                "level": "INFO",
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "latency_ms": latency_ms,
                "resp_start_ms": latency_ms,
                "timing_boundary": "response_start",
                "db_hdr_ms": db_hdr_ms,
                "db_queries_hdr": int(db_stats.get("queries", 0)),
                "db_errors_hdr": int(db_stats.get("db_errors", 0)),
            })
        )
    return response


@app.get("/")
async def root():
    return {
        "application": settings.app_name,
        "status": "running",
    }


@app.get("/health")
async def health():
    db_ok = False
    db_err = None
    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(text("SELECT 1"))
            db_ok = result.scalar() == 1
    except Exception as e:
        db_err = str(e)

    return {
        "status": "healthy" if db_ok else "degraded",
        "database": db_ok,
        "database_error": db_err,
        "database_configured": bool(settings.database_url and "localhost" not in settings.database_url),
        "app_env": settings.app_env,
    }


@app.get("/ready")
async def ready():
    """Readiness probe: verifies database connectivity and exposes privacy-safe pool stats."""
    from sqlalchemy.pool import NullPool
    from app.db.database import engine

    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(text("SELECT 1"))
            if result.scalar() != 1:
                raise RuntimeError("Database check failed")
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable.",
        )

    pool = engine.sync_engine.pool
    if isinstance(pool, NullPool):
        pool_stats = {"type": "NullPool"}
    else:
        pool_stats = {
            "type": type(pool).__name__,
            "pool_size": pool.size(),
            "checked_in": pool.checkedin(),
            "checked_out": pool.checkedout(),
            "overflow": pool.overflow(),
        }
    return {
        "status": "ready",
        "database": True,
        "app_env": settings.app_env,
        "pool": pool_stats,
    }


# Include API v1 router
app.include_router(api_v1_router)
