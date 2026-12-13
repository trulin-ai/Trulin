import asyncio
import math
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from typing import Dict, Tuple

from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.mcp import McpRateLimitWindow


class RateLimitExceeded(Exception):
    def __init__(self, retry_after_seconds: int, limit_rpm: int):
        self.retry_after_seconds = max(1, int(retry_after_seconds))
        self.limit_rpm = limit_rpm
        super().__init__(f"Rate limit exceeded ({limit_rpm} req/min). Retry after {self.retry_after_seconds}s.")


class RateLimiter(ABC):
    """Abstract rate-limiter interface so Postgres can be swapped for Redis later."""

    @abstractmethod
    async def check_and_increment(
        self,
        db: AsyncSession,
        token_id: str,
        limit_rpm: int,
    ) -> Tuple[int, int]:
        """Increments counter for current window. Raises RateLimitExceeded if over limit."""


class PostgresRateLimiter(RateLimiter):
    """Fixed-window (60s) rate limiter backed by mcp_rate_limit_windows in PostgreSQL."""

    _last_purge_ts: float = 0.0

    async def check_and_increment(
        self,
        db: AsyncSession,
        token_id: str,
        limit_rpm: int,
    ) -> Tuple[int, int]:
        if limit_rpm <= 0:
            return 0, 0

        now = datetime.now(timezone.utc)
        window_start = now.replace(second=0, microsecond=0)
        next_window = window_start + timedelta(minutes=1)
        retry_after = max(1, math.ceil((next_window - now).total_seconds()))

        stmt = text(
            """
            INSERT INTO mcp_rate_limit_windows (token_id, window_start, count)
            VALUES (:token_id, :window_start, 1)
            ON CONFLICT (token_id, window_start)
            DO UPDATE SET count = mcp_rate_limit_windows.count + 1
            RETURNING count
            """
        )
        res = await db.execute(stmt, {"token_id": token_id, "window_start": window_start})
        current_count = int(res.scalar_one())
        await db.commit()

        # Periodically purge windows older than 5 minutes (best-effort)
        now_epoch = now.timestamp()
        if now_epoch - self._last_purge_ts > 60.0:
            self._last_purge_ts = now_epoch
            cutoff = window_start - timedelta(minutes=5)
            try:
                await db.execute(
                    delete(McpRateLimitWindow).where(McpRateLimitWindow.window_start < cutoff)
                )
                await db.commit()
            except Exception:
                await db.rollback()

        if current_count > limit_rpm:
            raise RateLimitExceeded(retry_after_seconds=retry_after, limit_rpm=limit_rpm)

        return current_count, retry_after


class SSEConnectionTracker:
    """Tracks active concurrent SSE connections per token_id."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._active: Dict[str, int] = {}

    async def acquire(self, token_id: str, max_connections: int) -> bool:
        async with self._lock:
            current = self._active.get(token_id, 0)
            if current >= max(1, max_connections):
                return False
            self._active[token_id] = current + 1
            return True

    async def release(self, token_id: str) -> None:
        async with self._lock:
            current = self._active.get(token_id, 0)
            if current <= 1:
                self._active.pop(token_id, None)
            else:
                self._active[token_id] = current - 1

    async def active_count(self, token_id: str) -> int:
        async with self._lock:
            return self._active.get(token_id, 0)


mcp_rate_limiter: RateLimiter = PostgresRateLimiter()
sse_connection_tracker = SSEConnectionTracker()
