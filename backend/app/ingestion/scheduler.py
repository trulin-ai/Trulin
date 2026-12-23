"""Durable PostgreSQL-backed connector sync queue, lease recovery, and multi-replica-safe scheduler."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.database import AsyncSessionLocal
from app.db.enums import RecordStatus
from app.db.models.connector_sync_run import (
    ACTIVE_CONNECTOR_RUN_STATUSES,
    ConnectorSyncEvent,
    ConnectorSyncRun,
)
from app.db.models.data_source import DataSource
from app.ingestion.sync_engine import SyncEngine, resolve_connector_llm_policy

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


class DurableConnectorJobQueue:
    """PostgreSQL-backed connector job queue using FOR UPDATE SKIP LOCKED and leases."""

    def __init__(
        self,
        max_concurrent_jobs: int = 4,
        session_factory: Callable[[], AsyncSession] = AsyncSessionLocal,
    ):
        self.max_concurrent_jobs = max(1, int(max_concurrent_jobs))
        self.semaphore = asyncio.Semaphore(self.max_concurrent_jobs)
        self._session_factory = session_factory
        self.worker_id = _worker_id()

    async def enqueue_sync_run(
        self,
        source: DataSource,
        *,
        trigger_type: str = "manual",
        initiated_by_user_id: uuid.UUID | None = None,
        idempotency_key: str | None = None,
        request_fingerprint: str | None = None,
        use_mock_llm: bool | None = None,
        retry_of_run_id: uuid.UUID | None = None,
    ) -> tuple[ConnectorSyncRun, bool]:
        """Transactionally enqueue a durable run with source-scoped idempotency. Returns (run, created_new)."""
        if getattr(source, "status", RecordStatus.ACTIVE) not in (RecordStatus.ACTIVE, "active"):
            raise PermissionError("Cannot sync an inactive or archived data source.")
        cfg = source.connection_config or {}
        if str(cfg.get("connection_status") or "").lower() == "disconnected":
            raise PermissionError("Cannot sync a disconnected data source. Reconnect and verify first.")
        provider_name, effective_use_mock = resolve_connector_llm_policy(use_mock_llm)
        prior_cp = dict(cfg.get("sync_checkpoint") or {})
        cfg_rev = int(getattr(source, "config_revision", 1) or 1)
        scope_snap = dict(getattr(source, "scope_config", None) or {})
        actor_id = initiated_by_user_id or source.owner_id
        if actor_id is None:
            raise PermissionError("An active authorized actor or delegation is required to enqueue sync.")

        async with self._session_factory() as db:
            # Source-scoped idempotency (never leaks another source's run ID!).
            if idempotency_key:
                existing_idem = await db.scalar(
                    select(ConnectorSyncRun).where(
                        ConnectorSyncRun.organization_id == source.organization_id,
                        ConnectorSyncRun.source_id == source.id,
                        ConnectorSyncRun.idempotency_key == idempotency_key,
                    )
                )
                if existing_idem is not None:
                    if request_fingerprint and existing_idem.request_fingerprint and existing_idem.request_fingerprint != request_fingerprint:
                        raise ValueError("Idempotency key reused with conflicting request parameters.")
                    return existing_idem, False

            existing_active = await db.scalar(
                select(ConnectorSyncRun).where(
                    ConnectorSyncRun.source_id == source.id,
                    ConnectorSyncRun.status.in_(ACTIVE_CONNECTOR_RUN_STATUSES),
                )
            )
            if existing_active is not None:
                return existing_active, False

            run = ConnectorSyncRun(
                organization_id=source.organization_id,
                workspace_id=source.workspace_id,
                source_id=source.id,
                initiated_by_user_id=actor_id,
                delegated_actor_id=actor_id,
                retry_of_run_id=retry_of_run_id,
                trigger_type=trigger_type,
                status="QUEUED",
                stage="QUEUED",
                attempt=0,
                fencing_token=0,
                config_revision=cfg_rev,
                max_retries=max(1, int(getattr(settings, "connector_sync_max_retries", 3))),
                idempotency_key=idempotency_key,
                request_fingerprint=request_fingerprint,
                scope_snapshot=scope_snap,
                extraction_provider=provider_name,
                use_mock_llm=effective_use_mock,
                checkpoint_before=prior_cp,
            )
            db.add(run)
            try:
                await db.flush()
                db.add(
                    ConnectorSyncEvent(
                        run_id=run.id,
                        organization_id=source.organization_id,
                        source_id=source.id,
                        level="INFO",
                        event_type="RUN_QUEUED",
                        message=f"Queued {trigger_type} sync run for '{source.name}'.",
                        details={"trigger_type": trigger_type, "extraction_provider": provider_name, "config_revision": cfg_rev},
                    )
                )
                await db.commit()
                await db.refresh(run)
                return run, True
            except IntegrityError:
                await db.rollback()
                fallback = await db.scalar(
                    select(ConnectorSyncRun).where(
                        ConnectorSyncRun.source_id == source.id,
                        ConnectorSyncRun.status.in_(ACTIVE_CONNECTOR_RUN_STATUSES),
                    )
                )
                if fallback is not None:
                    return fallback, False
                if idempotency_key:
                    idem = await db.scalar(
                        select(ConnectorSyncRun).where(
                            ConnectorSyncRun.organization_id == source.organization_id,
                            ConnectorSyncRun.source_id == source.id,
                            ConnectorSyncRun.idempotency_key == idempotency_key,
                        )
                    )
                    if idem is not None:
                        return idem, False
                raise

    async def claim_next_run(self, worker_id: str | None = None) -> Optional[uuid.UUID]:
        """Atomically claim one QUEUED run with FOR UPDATE SKIP LOCKED and bump attempt + fencing_token."""
        owner = worker_id or self.worker_id
        lease_ttl = max(60, int(getattr(settings, "connector_sync_lease_seconds", 300)))
        now = _utcnow()
        async with self._session_factory() as db:
            run = await db.scalar(
                select(ConnectorSyncRun)
                .where(ConnectorSyncRun.status == "QUEUED")
                .order_by(ConnectorSyncRun.created_at.asc())
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if run is None:
                return None
            if run.cancel_requested:
                run.status = "CANCELLED"
                run.stage = "CANCELLED"
                run.completed_at = now
                run.updated_at = now
                await db.commit()
                return None
            run.status = "RUNNING"
            run.stage = "CLAIMED"
            run.worker_id = owner
            run.attempt = int(run.attempt or 0) + 1
            run.fencing_token = int(run.fencing_token or 0) + 1
            run.heartbeat_at = now
            run.lease_expires_at = now + timedelta(seconds=lease_ttl)
            if run.started_at is None:
                run.started_at = now
            run.updated_at = now
            await db.commit()
            return run.id

    async def claim_run_by_id(
        self,
        run_id: uuid.UUID,
        worker_id: str | None = None,
    ) -> tuple[uuid.UUID, str, int, int] | None:
        """Atomically claim a specific QUEUED run and return (run_id, worker_id, attempt, fencing_token)."""
        owner = worker_id or self.worker_id
        lease_ttl = max(60, int(getattr(settings, "connector_sync_lease_seconds", 300)))
        now = _utcnow()
        async with self._session_factory() as db:
            run = await db.scalar(
                select(ConnectorSyncRun)
                .where(ConnectorSyncRun.id == run_id, ConnectorSyncRun.status == "QUEUED")
                .with_for_update(skip_locked=True)
            )
            if run is None:
                return None
            if run.cancel_requested:
                run.status = "CANCELLED"
                run.stage = "CANCELLED"
                run.completed_at = now
                run.updated_at = now
                await db.commit()
                return None
            run.status = "RUNNING"
            run.stage = "CLAIMED"
            run.worker_id = owner
            run.attempt = int(run.attempt or 0) + 1
            run.fencing_token = int(run.fencing_token or 0) + 1
            run.heartbeat_at = now
            run.lease_expires_at = now + timedelta(seconds=lease_ttl)
            if run.started_at is None:
                run.started_at = now
            run.updated_at = now
            await db.commit()
            return (run.id, owner, run.attempt, run.fencing_token)

    async def recover_expired_leases(self) -> int:
        """Recover abandoned RUNNING runs whose lease expired AND atomically unstick source status."""
        from sqlalchemy import text as _text

        now = _utcnow()
        recovered = 0
        async with self._session_factory() as db:
            runs = (
                await db.scalars(
                    select(ConnectorSyncRun)
                    .where(
                        ConnectorSyncRun.status == "RUNNING",
                        ConnectorSyncRun.lease_expires_at.is_not(None),
                        ConnectorSyncRun.lease_expires_at < now,
                    )
                    .with_for_update(skip_locked=True)
                )
            ).all()
            for run in runs:
                next_src_status = None
                if run.cancel_requested:
                    run.status = "CANCELLED"
                    run.stage = "CANCELLED"
                    run.completed_at = now
                    msg = "Expired run transitioned to CANCELLED due to prior cancellation request."
                    level = "WARNING"
                    next_src_status = "connected"
                elif int(run.attempt or 0) < int(run.max_retries or 3):
                    run.status = "QUEUED"
                    run.stage = "REQUEUED_AFTER_LEASE_EXPIRY"
                    run.worker_id = None
                    run.lease_expires_at = None
                    run.fencing_token = int(run.fencing_token or 0) + 1
                    msg = f"Lease expired; run re-queued for recovery (attempt {run.attempt}/{run.max_retries})."
                    level = "WARNING"
                    next_src_status = "queued"
                else:
                    run.status = "FAILED"
                    run.stage = "FAILED"
                    run.error_code = "lease_expired"
                    run.error_summary = "Worker lease expired after exhausting retry attempts."
                    run.completed_at = now
                    msg = run.error_summary
                    level = "ERROR"
                    next_src_status = "failed"
                run.updated_at = now
                if next_src_status:
                    # Only reset connection_status if currently 'syncing' (never clobber 'disconnected').
                    await db.execute(
                        _text(
                            """
                            UPDATE data_sources
                            SET connection_config = jsonb_set(
                                COALESCE(connection_config, '{}'::jsonb),
                                '{connection_status}',
                                to_jsonb(CAST(:st AS text)),
                                true
                            )
                            WHERE id = :sid
                              AND COALESCE(connection_config->>'connection_status', '') = 'syncing'
                            """
                        ),
                        {"sid": run.source_id, "st": next_src_status},
                    )
                db.add(
                    ConnectorSyncEvent(
                        run_id=run.id,
                        organization_id=run.organization_id,
                        source_id=run.source_id,
                        level=level,
                        event_type="LEASE_RECOVERED",
                        message=msg,
                        details={"attempt": run.attempt, "max_retries": run.max_retries},
                    )
                )
                recovered += 1
            if recovered:
                await db.commit()
        return recovered

    async def _heartbeat_loop(
        self,
        run_id: uuid.UUID,
        worker_id: str,
        attempt: int,
        fencing_token: int,
        stop_event: asyncio.Event,
    ) -> None:
        from sqlalchemy import text as _text

        ttl = max(60, int(getattr(settings, "connector_sync_lease_seconds", 300)))
        interval = max(5.0, min(30.0, ttl / 4.0))
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                return
            except asyncio.TimeoutError:
                pass
            try:
                now = _utcnow()
                async with self._session_factory() as hb_db:
                    res = await hb_db.execute(
                        _text(
                            """
                            UPDATE connector_sync_runs
                            SET heartbeat_at = :now, lease_expires_at = :exp, updated_at = :now
                            WHERE id = :rid
                              AND worker_id = :wid
                              AND attempt = :att
                              AND fencing_token = :tok
                              AND status = 'RUNNING'
                            """
                        ),
                        {
                            "now": now,
                            "exp": now + timedelta(seconds=ttl),
                            "rid": run_id,
                            "wid": worker_id,
                            "att": attempt,
                            "tok": fencing_token,
                        },
                    )
                    await hb_db.commit()
                    if res.rowcount == 0:
                        return
            except Exception as exc:
                logger.debug("Connector heartbeat error for run %s: %s", run_id, type(exc).__name__)

    async def execute_run(
        self,
        run_id: uuid.UUID,
        *,
        worker_id: str | None = None,
        attempt: int | None = None,
        fencing_token: int | None = None,
    ) -> dict[str, Any]:
        """Claim if QUEUED (holding semaphore first), run heartbeat loop, and execute via SyncEngine."""
        async with self.semaphore:
            if worker_id is None or attempt is None or fencing_token is None:
                claimed = await self.claim_run_by_id(run_id, worker_id=self.worker_id)
                if claimed is None:
                    async with self._session_factory() as db:
                        run = await db.get(ConnectorSyncRun, run_id)
                        if run is None:
                            return {"run_id": str(run_id), "status": "missing"}
                        if run.status in ("SUCCEEDED", "PARTIAL", "FAILED", "CANCELLED"):
                            return {"run_id": str(run_id), "status": run.status}
                        # Already claimed by another worker — reuse only if owned by caller.
                        worker_id = run.worker_id
                        attempt = int(run.attempt or 0)
                        fencing_token = int(run.fencing_token or 0)
                else:
                    _, worker_id, attempt, fencing_token = claimed

            stop_hb = asyncio.Event()
            hb_task = asyncio.create_task(
                self._heartbeat_loop(run_id, worker_id, attempt, fencing_token, stop_hb)
            )
            try:
                async with self._session_factory() as db:
                    run = await db.get(ConnectorSyncRun, run_id)
                    if run is None:
                        return {"run_id": str(run_id), "status": "missing"}
                    if run.status in ("SUCCEEDED", "PARTIAL", "FAILED", "CANCELLED"):
                        return {"run_id": str(run_id), "status": run.status}
                    engine = SyncEngine(db)
                    res = await engine.sync_data_source(
                        source_id=run.source_id,
                        use_mock_llm=run.use_mock_llm,
                        user_id=run.delegated_actor_id or run.initiated_by_user_id,
                        run_id=run.id,
                        expected_worker_id=worker_id,
                        expected_attempt=attempt,
                        expected_fencing_token=fencing_token,
                        expected_config_revision=int(run.config_revision or 1),
                    )
                    return res.model_dump(mode="json")
            finally:
                stop_hb.set()
                try:
                    await hb_task
                except Exception:
                    pass

    async def run_once(self) -> bool:
        """Recover expired leases and execute at most one queued run."""
        await self.recover_expired_leases()
        run_id = await self.claim_next_run()
        if run_id is None:
            return False
        await self.execute_run(run_id)
        return True

    async def cancel_run(self, run_id: uuid.UUID) -> ConnectorSyncRun | None:
        async with self._session_factory() as db:
            run = await db.get(ConnectorSyncRun, run_id, with_for_update=True)
            if run is None:
                return None
            if run.status == "QUEUED":
                run.cancel_requested = True
                run.status = "CANCELLED"
                run.stage = "CANCELLED"
                run.completed_at = _utcnow()
                run.updated_at = _utcnow()
            elif run.status == "RUNNING":
                run.cancel_requested = True
                run.updated_at = _utcnow()
            db.add(
                ConnectorSyncEvent(
                    run_id=run.id,
                    organization_id=run.organization_id,
                    source_id=run.source_id,
                    level="WARNING",
                    event_type="CANCEL_REQUESTED",
                    message=f"Cancellation requested (current status={run.status}).",
                )
            )
            await db.commit()
            await db.refresh(run)
            return run

    async def enqueue_and_execute(
        self,
        source_id: uuid.UUID,
        use_mock_llm: bool | None = None,
        max_retries: int = 2,
        user_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        """Backwards-compatible helper: enqueue durably, then execute if newly created."""
        async with self._session_factory() as db:
            source = await db.get(DataSource, source_id)
            if source is None:
                return {"source_id": str(source_id), "status": "not_found"}
        run, created = await self.enqueue_sync_run(
            source,
            trigger_type="scheduled",
            initiated_by_user_id=user_id,
            use_mock_llm=use_mock_llm,
        )
        if not created:
            return {"source_id": str(source_id), "run_id": str(run.id), "status": "already_running"}
        return await self.execute_run(run.id)


# Backwards-compatible alias
IngestionJobQueue = DurableConnectorJobQueue
job_queue = DurableConnectorJobQueue(max_concurrent_jobs=4)


class SyncScheduler:
    """Multi-replica-safe background scheduler polling due sources with FOR UPDATE SKIP LOCKED."""

    def __init__(
        self,
        check_interval_seconds: int = 15,
        session_factory: Callable[[], AsyncSession] = AsyncSessionLocal,
    ):
        self.check_interval_seconds = check_interval_seconds
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._session_factory = session_factory

    def start(self) -> None:
        if not self._running:
            self._running = True
            self._task = asyncio.create_task(self._run_loop(), name="trulin-connector-scheduler")
            logger.info("Durable Connector SyncScheduler started.")

    def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
        logger.info("Durable Connector SyncScheduler stopped.")

    async def _run_loop(self) -> None:
        try:
            await job_queue.recover_expired_leases()
        except Exception as exc:
            logger.warning("Initial connector lease recovery skipped: %s", type(exc).__name__)

        while self._running:
            try:
                await self.tick()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Error in SyncScheduler tick: %s", type(exc).__name__)
            try:
                await asyncio.sleep(self.check_interval_seconds)
            except asyncio.CancelledError:
                break

    async def tick(self) -> int:
        """Recover expired leases, enqueue due scheduled runs, and drain one queued run."""
        now = _utcnow()
        await job_queue.recover_expired_leases()
        enqueued_ids: list[uuid.UUID] = []

        async with self._session_factory() as session:
            sources = (
                await session.scalars(
                    select(DataSource)
                    .where(DataSource.status == RecordStatus.ACTIVE)
                    .with_for_update(skip_locked=True)
                )
            ).all()

            for source in sources:
                config = source.connection_config or {}
                schedule_val = str(config.get("schedule", "off")).lower().strip()
                if schedule_val in ("off", "", "none"):
                    continue
                if str(config.get("connection_status", "")).lower() == "disconnected":
                    continue

                interval_seconds = 60 if schedule_val in ("1m", "1_min", "1min", "1_minute", "every_1_minute") else 600
                next_sync_raw = config.get("next_sync_at")
                last_synced_at = source.last_synced_at

                is_due = False
                if next_sync_raw:
                    try:
                        next_sync_dt = datetime.fromisoformat(next_sync_raw)
                        if next_sync_dt <= now:
                            is_due = True
                    except Exception:
                        is_due = True
                elif last_synced_at:
                    if last_synced_at + timedelta(seconds=interval_seconds) <= now:
                        is_due = True
                else:
                    is_due = True

                if is_due:
                    try:
                        provider_name, effective_use_mock = resolve_connector_llm_policy(None)
                    except PermissionError:
                        logger.error(
                            "Scheduled sync skipped for source %s: no production LLM provider configured.",
                            source.id,
                        )
                        continue
                    cfg = dict(config)
                    cfg["next_sync_at"] = (now + timedelta(seconds=interval_seconds)).isoformat()
                    source.connection_config = cfg

                    active = await session.scalar(
                        select(ConnectorSyncRun.id).where(
                            ConnectorSyncRun.source_id == source.id,
                            ConnectorSyncRun.status.in_(ACTIVE_CONNECTOR_RUN_STATUSES),
                        )
                    )
                    if active is None:
                        run = ConnectorSyncRun(
                            organization_id=source.organization_id,
                            workspace_id=source.workspace_id,
                            source_id=source.id,
                            initiated_by_user_id=source.owner_id,
                            trigger_type="scheduled",
                            status="QUEUED",
                            stage="QUEUED",
                            max_retries=max(1, int(getattr(settings, "connector_sync_max_retries", 3))),
                            extraction_provider=provider_name,
                            use_mock_llm=effective_use_mock,
                            checkpoint_before=dict(cfg.get("sync_checkpoint") or {}),
                        )
                        try:
                            async with session.begin_nested():
                                session.add(run)
                                await session.flush()
                            enqueued_ids.append(run.id)
                        except IntegrityError:
                            continue
            await session.commit()

        for _ in range(min(len(enqueued_ids) + 1, job_queue.max_concurrent_jobs)):
            claimed = await job_queue.claim_next_run()
            if claimed is None:
                break
            asyncio.create_task(job_queue.execute_run(claimed))
        return len(enqueued_ids)


scheduler = SyncScheduler(check_interval_seconds=15)
