"""Durable, resumable background worker for asynchronous document ingestion."""

from __future__ import annotations

import asyncio
import io
import logging
import os
import time
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.database import AsyncSessionLocal
from app.db.enums import IngestionJobStatus, RecordStatus, SourceFamily, SourceIntent
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.ingestion_job import IngestionJob

logger = logging.getLogger(__name__)

STORAGE_UPLOADS_DIR = Path(__file__).resolve().parents[2] / "storage" / "uploads"

ACTIVE_INFLIGHT_STATUSES = (
    IngestionJobStatus.PARSING.value,
    IngestionJobStatus.EXTRACTING.value,
    IngestionJobStatus.VALIDATING.value,
    IngestionJobStatus.EMBEDDING.value,
    IngestionJobStatus.PERSISTING.value,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _load_persisted_bytes(document_id: uuid.UUID, digest: str) -> bytes:
    from app.services.upload_storage import LocalUploads
    return LocalUploads(STORAGE_UPLOADS_DIR).load(document_id, digest)


async def _own_job(connection, job_id):
    # Transaction-scoped locks disappear on disconnect, even on process death.
    return await connection.scalar(
        text("select pg_try_advisory_xact_lock(hashtextextended(:job, 0))"),
        {"job": "ingest:" + str(job_id)},
    )


from app.services.document_lifecycle import lock_document as _lock_document
from app.services.document_lifecycle import lock_source as _lock_source
from app.services.document_lifecycle import locked_get as _locked_get


class _DocumentPurgedOrSuperseded(Exception):
    """Internal control-flow signal when a document is deleted or version superseded mid-flight."""


async def _authorized(
    db,
    job,
    doc,
    *,
    publishing=False,
    locked_org=None,
    locked_source=None,
    locked_version=None,
):
    from app.core.permissions import Permission, has_permission
    from app.core.workspace_scope import visible_workspaces
    from app.db.enums import OrganizationStatus
    from app.db.models.organization import Organization
    from app.db.models.user import User
    from app.db.models.folder import Folder
    from app.db.models.data_source import DataSource

    if not all((job.created_by_user_id, job.workspace_id, job.document_version_id, doc.source_id)):
        return False

    async def current(model, key):
        stmt = select(model).where(model.id == key).execution_options(populate_existing=True)
        return await db.scalar(stmt.with_for_update() if publishing else stmt)

    org = locked_org if locked_org is not None else await current(Organization, job.organization_id)
    source = locked_source if locked_source is not None else await current(DataSource, doc.source_id)
    user = await current(User, job.created_by_user_id)
    folder = await current(Folder, job.workspace_id)
    version = locked_version if locked_version is not None else await current(DocumentVersion, job.document_version_id)
    return bool(
        org and org.status == OrganizationStatus.ACTIVE
        and user and user.organization_id == org.id and user.status == RecordStatus.ACTIVE
        and has_permission(user.role, Permission.SOURCES_MANAGE)
        and folder and folder.organization_id == org.id and folder.id == doc.folder_id
        and folder.workspace_id in visible_workspaces(org.governance_config, user.id)
        and source and source.organization_id == org.id and source.status == RecordStatus.ACTIVE
        and source.workspace_id == folder.workspace_id
        and doc.organization_id == org.id and doc.status in (RecordStatus.PROCESSING, RecordStatus.ACTIVE)
        and version and version.document_id == doc.id and version.is_current
        and version.content_hash == job.content_hash == doc.content_hash
    )


def _is_protected_pdf(filename: str, raw_bytes: bytes) -> bool:
    """Detect password-protected or encrypted PDFs so they can be quarantined safely."""
    if not filename.lower().endswith(".pdf"):
        return False
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(raw_bytes))
        if reader.is_encrypted:
            return True
    except Exception as exc:
        msg = str(exc).lower()
        if "encrypt" in msg or "password" in msg or "crypt" in msg:
            return True
    return False


class IngestionWorker:
    """DB-backed durable ingestion worker with checkpointing, bounded retries, and restart recovery."""

    def __init__(
        self,
        session_factory: Callable[[], AsyncSession] = AsyncSessionLocal,
        max_concurrent_jobs: int = 3,
    ):
        self.session_factory = session_factory
        self.max_concurrent_jobs = max(1, int(max_concurrent_jobs))
        self._task: Optional[asyncio.Task] = None
        self._active_tasks: set[asyncio.Task] = set()
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(), name="trulin-ingestion-worker")
        logger.info("Durable IngestionWorker started.")

    async def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        for t in list(self._active_tasks):
            t.cancel()
        if self._active_tasks:
            await asyncio.gather(*self._active_tasks, return_exceptions=True)
            self._active_tasks.clear()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("Durable IngestionWorker stopped.")

    def notify(self) -> None:
        """Wake worker immediately when a new job is enqueued."""
        self._wake_event.set()

    async def recover_interrupted_jobs(self) -> int:
        """Re-queue any jobs interrupted mid-flight so they resume from their last checkpoint."""
        async with self.session_factory() as db:
            res = await db.execute(
                select(IngestionJob)
                .where(IngestionJob.status.in_(ACTIVE_INFLIGHT_STATUSES),
                       IngestionJob.updated_at < _utcnow() - timedelta(minutes=5))
                .order_by(IngestionJob.created_at.asc())
                .with_for_update(skip_locked=True)
            )
            jobs = [job for job in res.scalars().all() if await _own_job(db, job.id)]
            for job in jobs:
                job.status = IngestionJobStatus.QUEUED.value
                job.stage = IngestionJobStatus.QUEUED.value
                job.updated_at = _utcnow()
            if jobs:
                await db.commit()
                logger.info("Recovered %d interrupted ingestion job(s) to QUEUED.", len(jobs))
            return len(jobs)

    async def recover_pending_cleanups(self) -> int:
        """Process a bounded batch of durable post-purge storage cleanup intents."""
        from app.services.document_integrity import recover_pending_document_cleanups
        summary = await recover_pending_document_cleanups(self.session_factory, limit=50)
        if summary["discovered"]:
            logger.info(
                "Recovered document storage cleanups: discovered=%d completed=%d pending=%d",
                summary["discovered"],
                summary["completed"],
                summary["pending_cleanup"],
            )
        return int(summary["completed"])

    async def _run_loop(self) -> None:
        try:
            await self.recover_interrupted_jobs()
        except Exception as exc:
            logger.warning("Failed to recover interrupted ingestion jobs on startup: %s", exc)
        try:
            await self.recover_pending_cleanups()
        except Exception as exc:
            logger.warning("Failed to recover pending document storage cleanups on startup: %s", exc)

        self._semaphore = asyncio.Semaphore(self.max_concurrent_jobs)
        poll_interval = float(getattr(settings, "ingestion_worker_poll_interval_seconds", 1.0))
        last_recovery = time.monotonic()
        while not self._stop_event.is_set():
            try:
                if time.monotonic() - last_recovery > 60:
                    await self.recover_interrupted_jobs()
                    await self.recover_pending_cleanups()
                    last_recovery = time.monotonic()
                # Reap completed tasks
                done_tasks = {t for t in self._active_tasks if t.done()}
                self._active_tasks -= done_tasks

                if len(self._active_tasks) < self.max_concurrent_jobs:
                    job_id = await self._claim_next_job()
                    if job_id is not None:
                        task = asyncio.create_task(self._run_job_with_semaphore(job_id))
                        self._active_tasks.add(task)
                        continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("IngestionWorker loop error: %s", exc, exc_info=True)

            self._wake_event.clear()
            try:
                await asyncio.wait_for(self._wake_event.wait(), timeout=poll_interval)
            except asyncio.TimeoutError:
                pass

    async def _run_job_with_semaphore(self, job_id: uuid.UUID) -> None:
        assert self._semaphore is not None
        async with self._semaphore:
            await self.process_job(job_id)

    async def _claim_next_job(self) -> Optional[uuid.UUID]:
        """Atomically claim the next QUEUED job and transition it to PARSING."""
        async with self.session_factory() as db:
            stmt = (
                select(IngestionJob)
                .where(IngestionJob.status == IngestionJobStatus.QUEUED.value)
                .order_by(IngestionJob.created_at.asc())
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            res = await db.execute(stmt)
            job = res.scalar_one_or_none()
            if job is None:
                return None
            job_id = job.id
            job.status = IngestionJobStatus.PARSING.value
            job.stage = IngestionJobStatus.PARSING.value
            job.progress_percent = max(job.progress_percent, 5)
            if job.started_at is None:
                job.started_at = _utcnow()
            job.updated_at = _utcnow()
            await db.commit()
            return job_id

    async def run_once(self) -> bool:
        """Claim and process the next QUEUED job if one exists. Returns True if a job was processed."""
        job_id = await self._claim_next_job()
        if job_id is not None:
            await self.process_job(job_id)
            return True
        return False

    async def process_job(self, job_id: uuid.UUID) -> None:
        """Execute a single ingestion job with stage updates, chunk checkpointing, and failure handling."""
        async with self.session_factory() as owner:
            if await _own_job(owner, job_id):
                await self._process_owned(job_id, owner)

    async def _process_owned(self, job_id, owner):
        stage_timings_ms: Dict[str, float] = {}
        stage_started = time.perf_counter()

        async with self.session_factory() as db:
            job = await db.get(IngestionJob, job_id)
            if job is None or job.status in (
                IngestionJobStatus.FAILED.value,
                IngestionJobStatus.READY.value,
                IngestionJobStatus.CANCELLED.value,
                IngestionJobStatus.QUARANTINED.value,
            ):
                return

            doc_id_ref = job.document_id
            version_id_ref = job.document_version_id
            job_content_hash = job.content_hash

            if job.started_at is None:
                job.started_at = _utcnow()

            doc = await db.get(Document, doc_id_ref)
            if doc is None:
                job.status = IngestionJobStatus.FAILED.value
                job.stage = IngestionJobStatus.FAILED.value
                job.error = "Parent document record no longer exists."
                job.completed_at = _utcnow()
                job.updated_at = _utcnow()
                await db.commit()
                return

            if doc.organization_id != job.organization_id:
                job.status = IngestionJobStatus.FAILED.value
                job.stage = IngestionJobStatus.FAILED.value
                job.error = "Tenant boundary mismatch between ingestion job and document."
                job.completed_at = _utcnow()
                job.updated_at = _utcnow()
                await db.commit()
                return

            if doc.folder_id is not None and job.workspace_id is not None:
                from app.db.models.folder import Folder
                folder = await db.get(Folder, doc.folder_id)
                if folder is None or folder.organization_id != job.organization_id or doc.folder_id != job.workspace_id:
                    job.status = IngestionJobStatus.FAILED.value
                    job.stage = IngestionJobStatus.FAILED.value
                    job.error = "Workspace boundary mismatch between ingestion job and document folder."
                    job.completed_at = _utcnow()
                    job.updated_at = _utcnow()
                    await db.commit()
                    return

            try:
                version_rec = await db.get(DocumentVersion, version_id_ref) if version_id_ref else None
                if version_rec is None or version_rec.document_id != doc.id:
                    raise PermissionError("Job document version is missing or mismatched.")
                if not version_rec.is_current or doc.content_hash != job_content_hash:
                    await _lock_document(db, doc_id_ref)
                    job = await _locked_get(db, IngestionJob, job_id)
                    if job is not None and job.status in ACTIVE_INFLIGHT_STATUSES:
                        job.status = IngestionJobStatus.CANCELLED.value
                        job.stage = IngestionJobStatus.CANCELLED.value
                        job.error = "Superseded by a newer document version."
                        job.completed_at = _utcnow()
                        job.updated_at = _utcnow()
                        await db.commit()
                    else:
                        await db.rollback()
                    return

                if not await _authorized(db, job, doc):
                    raise PermissionError("Job authority or version is no longer valid.")
                raw_bytes = _load_persisted_bytes(job.document_id, job.content_hash)
                if _is_protected_pdf(job.filename, raw_bytes):
                    await _lock_document(db, doc_id_ref)
                    job = await _locked_get(db, IngestionJob, job_id)
                    doc = await _locked_get(db, Document, doc_id_ref)
                    version_rec = await _locked_get(db, DocumentVersion, version_id_ref)
                    if job is None or doc is None or job.status not in ACTIVE_INFLIGHT_STATUSES:
                        await db.rollback()
                        return
                    job.status = IngestionJobStatus.QUARANTINED.value
                    job.stage = IngestionJobStatus.QUARANTINED.value
                    job.progress_percent = 100
                    job.error = "Document is password-protected or encrypted and has been quarantined."
                    job.completed_at = _utcnow()
                    job.updated_at = _utcnow()
                    if version_rec is not None and version_rec.is_current and doc.content_hash == job_content_hash:
                        doc.status = RecordStatus.FAILED
                    await db.commit()
                    return

                from app.extraction.unified_pipeline import UnifiedExtractionPipeline, UnifiedPipelineOptions
                from app.ingestion.universal_file_parser import UniversalFileParser
                from app.llm.factory import get_llm_provider
                from app.services.conflict_service import ConflictService
                from app.services.trust_service import TrustService

                # Stage: PARSING — strictly version-isolated; never read or write shared Document.content_uri here.
                job.status = IngestionJobStatus.PARSING.value
                job.stage = IngestionJobStatus.PARSING.value
                job.progress_percent = max(job.progress_percent, 10)
                job.updated_at = _utcnow()
                await db.commit()

                version_rec = await db.get(DocumentVersion, version_id_ref)
                if version_rec is None or version_rec.document_id != doc_id_ref:
                    raise _DocumentPurgedOrSuperseded("Document version removed before parsing.")
                parsed_content = version_rec.content_uri
                if not parsed_content or parsed_content.startswith("[Queued for background ingestion:"):
                    parsed_content = UniversalFileParser.parse_file(
                        filename=job.filename,
                        raw_bytes=raw_bytes,
                        doc_title=doc.title,
                    )

                # Persist parsed text ONLY to the job's immutable DocumentVersion under document lock.
                await _lock_document(db, doc_id_ref)
                locked_doc = await _locked_get(db, Document, doc_id_ref)
                locked_ver = await _locked_get(db, DocumentVersion, version_id_ref)
                locked_job = await _locked_get(db, IngestionJob, job_id)
                if (
                    locked_doc is None
                    or locked_ver is None
                    or locked_job is None
                    or locked_job.status not in ACTIVE_INFLIGHT_STATUSES
                ):
                    await db.rollback()
                    return
                if (
                    not locked_ver.content_uri
                    or locked_ver.content_uri.startswith("[Queued for background ingestion:")
                ):
                    locked_ver.content_uri = parsed_content
                else:
                    parsed_content = locked_ver.content_uri
                doc = locked_doc
                version_rec = locked_ver
                job = locked_job
                canon_version = int(version_rec.version_number)
                await db.commit()

                # Build CanonicalDocument in memory only; persist strictly at final locked publication.
                canon_doc = None
                from app.ingestion.document_engine import default_processor_registry
                import app.ingestion.document_engine.processors  # noqa: F401

                if default_processor_registry.get_processor(job.filename, raw_bytes) is not None:
                    canon_doc = default_processor_registry.process(
                        raw_bytes=raw_bytes,
                        filename=job.filename,
                        title=doc.title,
                        document_id=str(doc.id),
                    )
                    canon_doc.metadata.content_hash = job_content_hash

                resolved_intent = SourceIntent.GOVERNANCE_POLICY
                if job.source_intent:
                    try:
                        resolved_intent = SourceIntent(job.source_intent.lower().strip())
                    except ValueError:
                        pass
                elif str(job.document_type).lower().strip() not in (
                    "policy", "standard", "handbook", "guidelines", "guideline", "manual", "terms", "compliance", "sop", "governance"
                ):
                    resolved_intent = SourceIntent.OPERATIONAL_DATA

                resolved_family = SourceFamily.DOCUMENT
                if job.source_family:
                    try:
                        resolved_family = SourceFamily(job.source_family.lower().strip())
                    except ValueError:
                        pass

                checkpoint_snapshot = dict(job.checkpoint_data or {})

                async def _on_stage(stage_name: str, info: Dict[str, Any]) -> None:
                    nonlocal stage_started
                    now_perf = time.perf_counter()
                    stage_timings_ms[job.stage] = round((now_perf - stage_started) * 1000.0, 2)
                    stage_started = now_perf

                    job.status = stage_name
                    job.stage = stage_name
                    if stage_name == IngestionJobStatus.PARSING.value:
                        job.progress_percent = max(job.progress_percent, 15)
                    elif stage_name == IngestionJobStatus.EXTRACTING.value:
                        job.units_total = int(info.get("units_total", job.units_total))
                        job.progress_percent = max(job.progress_percent, 20)
                    elif stage_name == IngestionJobStatus.VALIDATING.value:
                        job.claims_extracted = int(info.get("claims_extracted", job.claims_extracted))
                        job.progress_percent = max(job.progress_percent, 70)
                    elif stage_name == IngestionJobStatus.PERSISTING.value:
                        job.claims_extracted = int(info.get("claims_extracted", job.claims_extracted))
                        job.claims_quarantined = int(info.get("claims_quarantined", job.claims_quarantined))
                        job.progress_percent = max(job.progress_percent, 90)
                    job.updated_at = _utcnow()
                    await db.commit()

                async def _on_chunk_progress(cp_update: Dict[str, Any]) -> None:
                    job.chunks_total = int(cp_update.get("chunks_total", job.chunks_total))
                    job.chunks_completed = int(cp_update.get("chunks_completed", job.chunks_completed))
                    job.units_total = int(cp_update.get("units_total", job.units_total))
                    job.units_completed = int(cp_update.get("units_completed", job.units_completed))
                    job.claims_extracted = int(cp_update.get("claims_extracted", job.claims_extracted))
                    total_c = max(job.chunks_total, 1)
                    job.progress_percent = min(68, 20 + int((job.chunks_completed / total_c) * 48))
                    merged_cp = dict(job.checkpoint_data or {})
                    merged_cp.update(cp_update)
                    job.checkpoint_data = merged_cp
                    job.updated_at = _utcnow()
                    await db.commit()

                pipeline_opts = UnifiedPipelineOptions(
                    organization_id=job.organization_id,
                    source_id=doc.source_id,
                    document_type=job.document_type,
                    source_intent=resolved_intent,
                    source_family=resolved_family,
                    doc_title=doc.title,
                    external_id=doc.external_id,
                    persist_to_db=True,
                    document_version_id=job.document_version_id,
                    parsed_content=parsed_content,
                )

                unified_res = await UnifiedExtractionPipeline.execute(
                    filename=job.filename,
                    raw_bytes=raw_bytes,
                    options=pipeline_opts,
                    db_session=db,
                    on_stage=_on_stage,
                    on_chunk_progress=_on_chunk_progress,
                    resume_checkpoint=checkpoint_snapshot,
                )

                # Stage: EMBEDDING
                job.status = IngestionJobStatus.EMBEDDING.value
                job.stage = IngestionJobStatus.EMBEDDING.value
                job.progress_percent = max(job.progress_percent, 82)
                job.updated_at = _utcnow()
                await db.commit()

                if job.document_version_id:
                    target_prov = job.provider or ("mock" if job.use_mock else None)
                    llm_instance = get_llm_provider(target_prov)
                    conflict_service = ConflictService(db, llm_provider=llm_instance)
                    trust_service = TrustService(db)
                    try:
                        await asyncio.wait_for(
                            conflict_service.run_conflict_detection_for_version(job.document_version_id),
                            timeout=25.0,
                        )
                    except asyncio.TimeoutError as exc:
                        raise RuntimeError("Conflict detection timed out; refusing to mark document READY.") from exc
                    try:
                        await asyncio.wait_for(
                            trust_service.calculate_for_version(job.document_version_id),
                            timeout=60.0,
                        )
                    except asyncio.TimeoutError as exc:
                        raise RuntimeError("Trust scoring timed out; refusing to mark document READY.") from exc

                    # Generate and persist embeddings for eligible (VERIFIED / ACTIVE) claims
                    try:
                        from app.db.models.claim import Claim, ClaimStatus
                        from app.db.enums import ClaimStatus as EnumClaimStatus
                        emb_stmt = select(Claim).where(
                            Claim.document_version_id == job.document_version_id,
                            Claim.status.in_([EnumClaimStatus.VERIFIED, EnumClaimStatus.ACTIVE]),
                            Claim.embedding.is_(None),
                        )
                        missing_emb_claims = (await db.execute(emb_stmt)).scalars().all()
                        if missing_emb_claims:
                            emb_llm = llm_instance
                            # If extraction used ollama/other, prefer configured embedding provider
                            if str(getattr(emb_llm, "last_embedding_source", "")) == "hash_fallback":
                                emb_llm = get_llm_provider()
                            emb_model_name = str(
                                getattr(emb_llm, "emb_model", None)
                                or getattr(settings, "openrouter_embedding_model", None)
                                or getattr(settings, "ollama_embedding_model", "text-embedding-3-small")
                            )[:120]
                            for i in range(0, len(missing_emb_claims), 16):
                                batch = missing_emb_claims[i : i + 16]
                                embs = await asyncio.wait_for(
                                    emb_llm.get_embeddings([c.claim_text for c in batch]),
                                    timeout=30.0,
                                )
                                emb_src = getattr(emb_llm, "last_embedding_source", "unknown")
                                if emb_src == "hash_fallback":
                                    logger.warning("Skipping claim embedding persistence for job %s: hash_fallback detected", job.id)
                                    break
                                for c_obj, emb_vec in zip(batch, embs):
                                    if emb_vec:
                                        c_obj.embedding = emb_vec
                                        c_obj.embedding_model = emb_model_name
                                        c_obj.embedding_dim = len(emb_vec)
                            await db.commit()
                    except Exception as emb_err:
                        logger.warning("Claim embedding backfill skipped for job %s: %s", job.id, emb_err)

                if not unified_res.evidence_result.units or not unified_res.evaluations:
                    raise ValueError("Incomplete evidence or validation.")
                await owner.execute(text("SELECT 1"))
                # Final atomic critical section — strictly acyclic global lock order matching
                # workspace_membership / DELETE /v1/sources / DocumentRepository:
                #   Organization (FOR UPDATE) -> source:<id> -> DataSource (FOR UPDATE)
                #   -> doc:<id> -> Document -> DocumentVersion -> IngestionJob.
                from app.db.models.data_source import DataSource
                from app.db.models.organization import Organization

                locked_org = None
                locked_source = None
                doc = None
                version_rec = None
                job = None
                for _attempt in range(2):
                    peek_org_id = await db.scalar(
                        select(IngestionJob.organization_id).where(IngestionJob.id == job_id)
                    )
                    peek_source_id = await db.scalar(
                        select(Document.source_id).where(Document.id == doc_id_ref)
                    )
                    if peek_org_id is None or peek_source_id is None:
                        await db.rollback()
                        return
                    locked_org = await _locked_get(db, Organization, peek_org_id)
                    await _lock_source(db, peek_source_id)
                    locked_source = await _locked_get(db, DataSource, peek_source_id)
                    await _lock_document(db, doc_id_ref)
                    doc = await _locked_get(db, Document, doc_id_ref)
                    version_rec = await _locked_get(db, DocumentVersion, version_id_ref)
                    job = await _locked_get(db, IngestionJob, job_id)
                    if doc is None or job is None or version_rec is None:
                        await db.rollback()
                        return
                    if doc.source_id == peek_source_id and job.organization_id == peek_org_id:
                        break
                    # Source or org changed between peek and lock acquisition; retry with new order.
                    await db.rollback()
                else:
                    await db.rollback()
                    raise RuntimeError("Document source identity changed repeatedly during publication.")

                if (
                    version_rec.document_id != doc.id
                    or job.status not in ACTIVE_INFLIGHT_STATUSES
                ):
                    await db.rollback()
                    return

                from app.ingestion.document_engine.storage import default_canonical_store

                # If superseded by a newer version while in flight, keep version artifact ONLY (never touch latest/doc).
                if not version_rec.is_current or doc.content_hash != job_content_hash:
                    if canon_doc is not None:
                        default_canonical_store.save(
                            canon_doc,
                            str(doc.id),
                            version=canon_version,
                            update_latest=False,
                        )
                    job.status = IngestionJobStatus.CANCELLED.value
                    job.stage = IngestionJobStatus.CANCELLED.value
                    job.error = "Superseded by a newer document version."
                    job.completed_at = _utcnow()
                    job.updated_at = _utcnow()
                    await db.commit()
                    logger.info(
                        "Ingestion job %s CANCELLED as superseded (doc=%s, version=%s).",
                        job.id,
                        doc.id,
                        canon_version,
                    )
                    return

                if not await _authorized(
                    db,
                    job,
                    doc,
                    publishing=True,
                    locked_org=locked_org,
                    locked_source=locked_source,
                    locked_version=version_rec,
                ):
                    raise PermissionError("Job authority or version changed.")

                # Persist versioned + latest canonical artifacts strictly under final lock.
                # Write failures propagate so the job is NOT falsely marked READY.
                if canon_doc is not None:
                    default_canonical_store.save(
                        canon_doc,
                        str(doc.id),
                        version=canon_version,
                        update_latest=True,
                    )

                doc.content_uri = parsed_content
                doc.status = RecordStatus.ACTIVE
                stage_timings_ms[job.stage] = round((time.perf_counter() - stage_started) * 1000.0, 2)

                final_cp = dict(job.checkpoint_data or {})
                final_cp["stage_timings_ms"] = stage_timings_ms
                # Clear bulky serialized claim cache once persisted cleanly
                final_cp.pop("completed_chunk_claims", None)
                job.checkpoint_data = final_cp

                job.units_total = len(unified_res.evidence_result.units)
                job.units_completed = job.units_total
                job.claims_extracted = len(unified_res.candidates)
                job.claims_quarantined = sum(
                    1 for e in unified_res.evaluations
                    if str(e.lifecycle_decision.value).lower() == "reject"
                )
                job.status = IngestionJobStatus.READY.value
                job.stage = IngestionJobStatus.READY.value
                job.progress_percent = 100
                job.error = None
                job.completed_at = _utcnow()
                job.updated_at = _utcnow()
                await db.commit()

                logger.info(
                    "Ingestion job %s READY (doc=%s, claims=%d, quarantined=%d, timings=%s)",
                    job.id,
                    job.document_id,
                    job.claims_extracted,
                    job.claims_quarantined,
                    stage_timings_ms,
                )
            except _DocumentPurgedOrSuperseded:
                await db.rollback()
                return
            except Exception as exc:
                await db.rollback()
                await _lock_document(db, doc_id_ref)
                job = await _locked_get(db, IngestionJob, job_id)
                doc_rec = await _locked_get(db, Document, doc_id_ref)
                if job is None or doc_rec is None or job.status not in ACTIVE_INFLIGHT_STATUSES:
                    await db.rollback()
                    return
                ver_rec = await _locked_get(db, DocumentVersion, version_id_ref) if version_id_ref else None
                is_superseded = (
                    ver_rec is None
                    or not ver_rec.is_current
                    or doc_rec.content_hash != job_content_hash
                )
                if is_superseded:
                    job.status = IngestionJobStatus.CANCELLED.value
                    job.stage = IngestionJobStatus.CANCELLED.value
                    job.error = "Superseded by a newer document version."
                    job.completed_at = _utcnow()
                    job.updated_at = _utcnow()
                    await db.commit()
                    return

                job.retry_count += 1
                err_msg = type(exc).__name__
                if str(exc).startswith(("Trust scoring timed out", "Conflict detection timed out")):
                    err_msg = str(exc)
                if job.retry_count < job.max_retries and not isinstance(exc, (PermissionError, ValueError)):
                    job.status = IngestionJobStatus.QUEUED.value
                    job.stage = IngestionJobStatus.QUEUED.value
                    job.error = f"Retry {job.retry_count}/{job.max_retries}: {err_msg}"
                    job.updated_at = _utcnow()
                    logger.warning("Ingestion job %s failed transiently; re-queued (%d/%d): %s", job.id, job.retry_count, job.max_retries, err_msg)
                else:
                    job.status = IngestionJobStatus.FAILED.value
                    job.stage = IngestionJobStatus.FAILED.value
                    job.error = err_msg
                    job.completed_at = _utcnow()
                    job.updated_at = _utcnow()
                    if (
                        doc_rec.status == RecordStatus.PROCESSING
                        and doc_rec.content_hash == job_content_hash
                        and not isinstance(exc, PermissionError)
                    ):
                        doc_rec.status = RecordStatus.FAILED
                    logger.error("Ingestion job %s dead-lettered as FAILED after %d retries: %s", job.id, job.retry_count, err_msg)
                await db.commit()


global_ingestion_worker = IngestionWorker()
