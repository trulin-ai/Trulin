from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings
from app.core.perf_middleware import attach_db_timing_listeners
from sqlalchemy.pool import NullPool

connect_args = {}
_db_url = settings.database_url or ""
if "ssl=" not in _db_url and (
    settings.is_dev_env()
    or "127.0.0.1" in _db_url
    or "localhost" in _db_url
    or "@postgres:" in _db_url
):
    connect_args["ssl"] = False

# Keep NullPool in test mode (avoids cross-loop asyncpg pool issues in pytest);
# use persistent pooling in dev/staging/production for fast response times.
if (settings.app_env or "").strip().lower() == "test":
    engine = create_async_engine(
        settings.database_url,
        echo=False,
        pool_pre_ping=True,
        poolclass=NullPool,
        connect_args=connect_args,
    )
else:
    pooled_connect_args = dict(connect_args)
    pooled_connect_args.setdefault("timeout", 10)
    engine = create_async_engine(
        settings.database_url,
        echo=False,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
        pool_timeout=10,
        pool_recycle=1800,
        connect_args=pooled_connect_args,
    )


attach_db_timing_listeners(engine.sync_engine)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session