"""Document storage/canonical integrity diagnostics, durable cleanup intent processing, and legacy orphan scanning."""

from __future__ import annotations

import logging
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models.document import Document
from app.db.models.document_storage_cleanup import DocumentStorageCleanup
from app.ingestion.document_engine.storage import CANONICAL_ARTIFACTS_DIR, CanonicalDocumentStore
from app.services.document_lifecycle import lock_document, locked_get
from app.services.upload_storage import LocalUploads
from app.workers.ingestion_worker import STORAGE_UPLOADS_DIR

logger = logging.getLogger(__name__)

_ALLOWED_STORAGE_SCOPES = frozenset({"uploads", "canonical"})
_BACKOFF_BASE_SECONDS = 30
_BACKOFF_MAX_SECONDS = 3600


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _compute_backoff_seconds(attempt_count: int) -> int:
    """Bounded exponential retry backoff (30s..3600s) preventing head-of-line starvation."""
    exp = min(max(int(attempt_count) - 1, 0), 7)
    return min(_BACKOFF_MAX_SECONDS, _BACKOFF_BASE_SECONDS * (2 ** exp))


def _safe_child_dir(base_dir: Path, document_id: uuid.UUID) -> Path:
    base_resolved = base_dir.resolve()
    target = (base_dir / str(uuid.UUID(str(document_id)))).resolve()
    if target == base_resolved or not target.is_relative_to(base_resolved):
        raise ValueError(f"Storage path escapes configured root for document {document_id}")
    return target


def _scope_root(scope: str, uploads_dir: Path, canonical_dir: Path) -> Path:
    if scope == "uploads":
        return uploads_dir
    if scope == "canonical":
        return canonical_dir
    raise ValueError(f"Unsupported storage cleanup scope: {scope!r}")


def _remove_scope_dir(base_dir: Path, document_id: uuid.UUID, label: str) -> tuple[bool, str | None]:
    """Remove a single validated document directory without suppressing errors.

    Returns (removed_or_absent, error_message_or_none).
    """
    try:
        target = _safe_child_dir(base_dir, document_id)
        if not target.exists():
            return False, None
        if not target.is_dir():
            return False, f"{label}: expected directory but found non-directory path"
        shutil.rmtree(target)
        return True, None
    except Exception as exc:
        err = f"{label}: {type(exc).__name__}: {exc}"[:500]
        logger.error("Failed to remove document %s directory for %s: %s", label, document_id, exc)
        return False, err


async def create_cleanup_intent(
    db: AsyncSession,
    *,
    document_id: uuid.UUID,
    organization_id: uuid.UUID,
    storage_scopes: Sequence[str] = ("uploads", "canonical"),
) -> DocumentStorageCleanup:
    """Create or reuse a durable pending cleanup intent inside the purge DB transaction."""
    doc_uuid = uuid.UUID(str(document_id))
    org_uuid = uuid.UUID(str(organization_id))
    scopes = [s for s in storage_scopes if s in _ALLOWED_STORAGE_SCOPES]
    if not scopes:
        raise ValueError("At least one valid storage cleanup scope is required.")

    existing = await db.scalar(
        select(DocumentStorageCleanup)
        .where(DocumentStorageCleanup.document_id == doc_uuid)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if existing is not None:
        existing.status = "pending"
        existing.storage_scopes = sorted(set(existing.storage_scopes or []) | set(scopes))
        existing.updated_at = _utcnow()
        await db.flush()
        return existing

    now = _utcnow()
    intent = DocumentStorageCleanup(
        id=uuid.uuid4(),
        document_id=doc_uuid,
        organization_id=org_uuid,
        storage_scopes=list(dict.fromkeys(scopes)),
        status="pending",
        attempt_count=0,
        last_error=None,
        created_at=now,
        next_attempt_at=now,
        updated_at=now,
    )
    db.add(intent)
    await db.flush()
    return intent


async def process_pending_cleanup_intent(
    db: AsyncSession,
    intent_id: uuid.UUID,
    *,
    uploads_dir: Path = STORAGE_UPLOADS_DIR,
    canonical_dir: Path = CANONICAL_ARTIFACTS_DIR,
    now: datetime | None = None,
    force: bool = True,
) -> dict[str, Any]:
    """Process one durable cleanup intent atomically under doc:<id> lock.

    Idempotent: if the files were already deleted before a prior crash interrupted completion
    recording, this sees the directories absent and marks the intent completed.
    When force=False (automatic recovery), respects persistent next_attempt_at backoff.
    """
    effective_now = now or _utcnow()
    peek_doc_id = await db.scalar(
        select(DocumentStorageCleanup.document_id).where(DocumentStorageCleanup.id == intent_id)
    )
    if peek_doc_id is None:
        return {"intent_id": str(intent_id), "cleanup_status": "missing", "cleanup_errors": [], "removed": []}

    await lock_document(db, peek_doc_id)
    intent = await locked_get(db, DocumentStorageCleanup, intent_id)
    if intent is None:
        await db.rollback()
        return {"intent_id": str(intent_id), "cleanup_status": "missing", "cleanup_errors": [], "removed": []}

    if intent.status == "completed":
        out = {
            "intent_id": str(intent.id),
            "document_id": str(intent.document_id),
            "cleanup_status": "complete",
            "cleanup_errors": [],
            "removed": [],
            "attempt_count": int(intent.attempt_count),
        }
        await db.rollback()
        return out

    if not force and intent.next_attempt_at is not None and intent.next_attempt_at > effective_now:
        out = {
            "intent_id": str(intent.id),
            "document_id": str(intent.document_id),
            "cleanup_status": "deferred_backoff",
            "cleanup_errors": [],
            "removed": [],
            "attempt_count": int(intent.attempt_count),
            "next_attempt_at": intent.next_attempt_at.isoformat(),
        }
        await db.rollback()
        return out

    intent_id_val = str(intent.id)
    doc_id_val = str(intent.document_id)
    doc_uuid = intent.document_id
    attempt_val = int(intent.attempt_count or 0) + 1
    intent.attempt_count = attempt_val
    intent.last_attempt_at = effective_now
    intent.updated_at = effective_now

    # Fail closed if the document record exists in DB (never delete live document files).
    doc_exists = await db.scalar(select(Document.id).where(Document.id == doc_uuid))
    if doc_exists is not None:
        err = f"Refusing cleanup: document {doc_id_val} still exists in database."
        intent.status = "pending"
        intent.last_error = err
        intent.next_attempt_at = effective_now + timedelta(seconds=_compute_backoff_seconds(attempt_val))
        next_iso = intent.next_attempt_at.isoformat()
        await db.commit()
        return {
            "intent_id": intent_id_val,
            "document_id": doc_id_val,
            "cleanup_status": "pending_cleanup",
            "cleanup_errors": [err],
            "removed": [],
            "attempt_count": attempt_val,
            "next_attempt_at": next_iso,
        }

    scopes = list(intent.storage_scopes or ["uploads", "canonical"])
    removed: list[str] = []
    cleanup_errors: list[str] = []
    for scope in scopes:
        if scope not in _ALLOWED_STORAGE_SCOPES:
            cleanup_errors.append(f"invalid_scope: {scope}")
            continue
        did_remove, err = _remove_scope_dir(
            _scope_root(scope, uploads_dir, canonical_dir),
            doc_uuid,
            scope,
        )
        if did_remove:
            removed.append(scope)
        if err:
            cleanup_errors.append(err)

    if cleanup_errors:
        intent.status = "pending"
        intent.last_error = "; ".join(cleanup_errors)[:1000]
        intent.next_attempt_at = effective_now + timedelta(seconds=_compute_backoff_seconds(attempt_val))
        next_iso = intent.next_attempt_at.isoformat()
        await db.commit()
        return {
            "intent_id": intent_id_val,
            "document_id": doc_id_val,
            "cleanup_status": "pending_cleanup",
            "cleanup_errors": cleanup_errors,
            "removed": removed,
            "attempt_count": attempt_val,
            "next_attempt_at": next_iso,
        }

    intent.status = "completed"
    intent.last_error = None
    intent.completed_at = effective_now
    intent.next_attempt_at = effective_now
    intent.updated_at = effective_now
    await db.commit()
    return {
        "intent_id": intent_id_val,
        "document_id": doc_id_val,
        "cleanup_status": "complete",
        "cleanup_errors": [],
        "removed": removed,
        "attempt_count": attempt_val,
    }


async def list_pending_document_cleanups(
    db: AsyncSession,
    *,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Read-only listing of pending durable cleanup obligations (no document ID required)."""
    bounded = max(1, min(int(limit), 500))
    rows = (
        await db.execute(
            select(DocumentStorageCleanup)
            .where(DocumentStorageCleanup.status == "pending")
            .order_by(DocumentStorageCleanup.created_at.asc())
            .limit(bounded)
        )
    ).scalars().all()
    return [
        {
            "intent_id": str(r.id),
            "document_id": str(r.document_id),
            "organization_id": str(r.organization_id),
            "storage_scopes": list(r.storage_scopes or []),
            "status": r.status,
            "attempt_count": int(r.attempt_count),
            "last_error": r.last_error,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "last_attempt_at": r.last_attempt_at.isoformat() if r.last_attempt_at else None,
            "next_attempt_at": r.next_attempt_at.isoformat() if r.next_attempt_at else None,
        }
        for r in rows
    ]


async def recover_pending_document_cleanups(
    session_factory: Callable[[], AsyncSession],
    *,
    limit: int = 50,
    uploads_dir: Path = STORAGE_UPLOADS_DIR,
    canonical_dir: Path = CANONICAL_ARTIFACTS_DIR,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Fairly discover and process eligible pending cleanup obligations without knowing document IDs.

    Orders strictly by (next_attempt_at ASC, created_at ASC, id ASC) and filters next_attempt_at <= now,
    so persistently failing intents enter exponential backoff and never starve later eligible intents.
    """
    effective_now = now or _utcnow()
    bounded = max(1, min(int(limit), 200))
    async with session_factory() as db:
        candidate_ids = list(
            (
                await db.execute(
                    select(DocumentStorageCleanup.id)
                    .where(
                        DocumentStorageCleanup.status == "pending",
                        DocumentStorageCleanup.next_attempt_at <= effective_now,
                    )
                    .order_by(
                        DocumentStorageCleanup.next_attempt_at.asc(),
                        DocumentStorageCleanup.created_at.asc(),
                        DocumentStorageCleanup.id.asc(),
                    )
                    .limit(bounded)
                )
            ).scalars().all()
        )

    results: list[dict[str, Any]] = []
    completed = 0
    still_pending = 0
    deferred = 0
    for cid in candidate_ids:
        async with session_factory() as db:
            res = await process_pending_cleanup_intent(
                db,
                cid,
                uploads_dir=uploads_dir,
                canonical_dir=canonical_dir,
                now=effective_now,
                force=False,
            )
            results.append(res)
            status_val = res.get("cleanup_status")
            if status_val == "complete":
                completed += 1
            elif status_val == "pending_cleanup":
                still_pending += 1
            elif status_val == "deferred_backoff":
                deferred += 1

    return {
        "discovered": len(candidate_ids),
        "completed": completed,
        "pending_cleanup": still_pending,
        "deferred_backoff": deferred,
        "results": results,
    }


async def scan_legacy_orphan_directories(
    db: AsyncSession,
    *,
    uploads_dir: Path = STORAGE_UPLOADS_DIR,
    canonical_dir: Path = CANONICAL_ARTIFACTS_DIR,
) -> dict[str, Any]:
    """Read-only inventory of pre-fix orphan UUID dirs absent from BOTH documents and cleanup intents.

    Never deletes unidentified files automatically.
    """
    uuid_dirs: dict[str, list[str]] = {}
    for base_dir, label in ((uploads_dir, "uploads"), (canonical_dir, "canonical")):
        if not base_dir.exists() or not base_dir.is_dir():
            continue
        for child in base_dir.iterdir():
            if not child.is_dir():
                continue
            try:
                norm_id = str(uuid.UUID(child.name))
            except ValueError:
                continue
            uuid_dirs.setdefault(norm_id, []).append(label)

    if not uuid_dirs:
        return {"legacy_orphans": [], "count": 0}

    candidate_uuids = [uuid.UUID(k) for k in uuid_dirs]
    live_docs = {
        str(r)
        for r in (
            await db.execute(select(Document.id).where(Document.id.in_(candidate_uuids)))
        ).scalars().all()
    }
    tracked_intents = {
        str(r)
        for r in (
            await db.execute(
                select(DocumentStorageCleanup.document_id).where(
                    DocumentStorageCleanup.document_id.in_(candidate_uuids)
                )
            )
        ).scalars().all()
    }
    orphans = [
        {"document_id": k, "scopes": sorted(v)}
        for k, v in sorted(uuid_dirs.items())
        if k not in live_docs and k not in tracked_intents
    ]
    return {"legacy_orphans": orphans, "count": len(orphans)}


async def diagnose_document_integrity(
    db: AsyncSession,
    document_id: uuid.UUID,
    *,
    uploads_dir: Path = STORAGE_UPLOADS_DIR,
    canonical_dir: Path = CANONICAL_ARTIFACTS_DIR,
) -> dict[str, Any]:
    """Read-only inventory comparing DB document/version rows against uploads and canonical artifacts."""
    doc_uuid = uuid.UUID(str(document_id))
    stmt = (
        select(Document)
        .where(Document.id == doc_uuid)
        .options(selectinload(Document.versions))
    )
    doc = (await db.execute(stmt)).scalar_one_or_none()
    intent = await db.scalar(
        select(DocumentStorageCleanup).where(DocumentStorageCleanup.document_id == doc_uuid)
    )

    upload_dir = _safe_child_dir(uploads_dir, doc_uuid)
    canon_dir = _safe_child_dir(canonical_dir, doc_uuid)
    upload_dir_exists = upload_dir.exists()
    canon_dir_exists = canon_dir.exists()

    if doc is None:
        orphaned = upload_dir_exists or canon_dir_exists
        return {
            "document_id": str(doc_uuid),
            "db_exists": False,
            "status": "orphaned_storage" if orphaned else "absent",
            "orphan_upload_dir": upload_dir_exists,
            "orphan_canonical_dir": canon_dir_exists,
            "cleanup_intent_status": intent.status if intent is not None else None,
            "cleanup_intent_id": str(intent.id) if intent is not None else None,
            "missing_uploads": [],
            "hash_mismatches": [],
            "canonical_versions": [],
            "latest_matches_current": None,
            "recommended_action": "retry_document_storage_cleanup" if orphaned else "none",
        }

    uploads = LocalUploads(uploads_dir)
    store = CanonicalDocumentStore(canonical_dir)
    missing_uploads: list[dict[str, Any]] = []
    hash_mismatches: list[dict[str, Any]] = []
    current_version = None

    for ver in sorted(doc.versions or [], key=lambda v: v.version_number):
        if getattr(ver, "is_current", False):
            current_version = ver
        digest = ver.content_hash
        if not digest:
            missing_uploads.append({"version_number": ver.version_number, "reason": "missing_content_hash"})
            continue
        try:
            uploads.load(doc_uuid, digest)
        except FileNotFoundError:
            missing_uploads.append({"version_number": ver.version_number, "content_hash": digest, "reason": "file_missing"})
        except ValueError as exc:
            hash_mismatches.append({"version_number": ver.version_number, "content_hash": digest, "reason": str(exc)})

    canon_versions = store.list_versions(str(doc_uuid))
    working_copies = store.list_working_copies(str(doc_uuid))
    db_versions_by_num = {int(v.version_number): v for v in (doc.versions or [])}
    ambiguous_canonical_artifacts: list[dict[str, Any]] = []
    for cver in canon_versions:
        db_v = db_versions_by_num.get(int(cver))
        if db_v is None:
            ambiguous_canonical_artifacts.append({"version_number": cver, "reason": "no_matching_db_version"})
            continue
        loaded = store.load(str(doc_uuid), version=cver)
        if loaded is None:
            ambiguous_canonical_artifacts.append({"version_number": cver, "reason": "unreadable_artifact"})
        elif db_v.content_hash and loaded.metadata.content_hash and loaded.metadata.content_hash != db_v.content_hash:
            ambiguous_canonical_artifacts.append({
                "version_number": cver,
                "reason": "content_hash_mismatch",
                "expected_hash": db_v.content_hash,
                "artifact_hash": loaded.metadata.content_hash,
            })

    latest_doc = store.load(str(doc_uuid))
    latest_matches_current = None
    if current_version is not None:
        expected_hash = current_version.content_hash or doc.content_hash
        if latest_doc is None:
            latest_matches_current = False
        elif expected_hash and latest_doc.metadata.content_hash:
            latest_matches_current = (
                str(latest_doc.document_id) == str(doc_uuid)
                and latest_doc.metadata.content_hash == expected_hash
            )
        else:
            latest_matches_current = str(latest_doc.document_id) == str(doc_uuid)

    healthy = (
        not missing_uploads
        and not hash_mismatches
        and not ambiguous_canonical_artifacts
        and (latest_matches_current is not False)
    )
    return {
        "document_id": str(doc_uuid),
        "db_exists": True,
        "status": "healthy" if healthy else "needs_review",
        "orphan_upload_dir": False,
        "orphan_canonical_dir": False,
        "current_version_number": current_version.version_number if current_version else None,
        "missing_uploads": missing_uploads,
        "hash_mismatches": hash_mismatches,
        "canonical_versions": canon_versions,
        "working_copies": working_copies,
        "ambiguous_canonical_artifacts": ambiguous_canonical_artifacts,
        "latest_matches_current": latest_matches_current,
        "recommended_action": "none" if healthy else "rebuild_from_verified_original_or_record_loss",
    }


async def retry_document_storage_cleanup(
    db: AsyncSession,
    document_id: uuid.UUID,
    *,
    uploads_dir: Path = STORAGE_UPLOADS_DIR,
    canonical_dir: Path = CANONICAL_ARTIFACTS_DIR,
) -> dict[str, Any]:
    """Fail-closed retry removing orphaned storage directories ONLY when document is absent in DB."""
    doc_uuid = uuid.UUID(str(document_id))
    await lock_document(db, doc_uuid)
    existing = (
        await db.execute(select(Document.id).where(Document.id == doc_uuid))
    ).scalar_one_or_none()
    if existing is not None:
        raise ValueError(f"Refusing cleanup retry: document {doc_uuid} still exists in database.")

    intent = await db.scalar(
        select(DocumentStorageCleanup)
        .where(DocumentStorageCleanup.document_id == doc_uuid)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if intent is not None:
        now = _utcnow()
        intent.attempt_count = int(intent.attempt_count or 0) + 1
        intent.last_attempt_at = now
        intent.updated_at = now

    cleanup_errors: list[str] = []
    removed: list[str] = []
    for base_dir, label in ((uploads_dir, "uploads"), (canonical_dir, "canonical")):
        did_remove, err = _remove_scope_dir(base_dir, doc_uuid, label)
        if did_remove:
            removed.append(label)
        if err:
            cleanup_errors.append(err)

    if intent is not None:
        if cleanup_errors:
            intent.status = "pending"
            intent.last_error = "; ".join(cleanup_errors)[:1000]
        else:
            intent.status = "completed"
            intent.last_error = None
            intent.completed_at = _utcnow()
        await db.commit()

    return {
        "document_id": str(doc_uuid),
        "removed": removed,
        "cleanup_status": "pending_cleanup" if cleanup_errors else "complete",
        "cleanup_errors": cleanup_errors,
        "intent_id": str(intent.id) if intent is not None else None,
    }
