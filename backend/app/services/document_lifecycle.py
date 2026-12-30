"""Shared document lifecycle locking and guarded canonical artifact publication.

Global lock ordering invariant (to prevent deadlocks across API routes, worker, connectors, chat publication, and purge):
  0. Organization row lock (FOR UPDATE for org/workspace/user/write mutations; FOR SHARE for chat publication)
  1. Source advisory lock(s) in ascending UUID string order: "source:<source_id>"
     (exclusive via lock_source for mutations; shared via lock_sources_shared for chat publication)
  2. Optional identity creation advisory lock: "doc-id:<org_id>:<source_id>:<identity_key>"
  3. Document advisory lock(s) in ascending UUID string order: "doc:<document_id>"
     (exclusive via lock_documents for mutations; shared via lock_documents_shared for chat publication)
  4. Row locks (populate_existing=True):
       users -> data_sources -> folders -> documents -> document_versions -> claims -> claim_evidence
       -> claim_validity -> ingestion_jobs -> document_storage_cleanups

Do NOT hold advisory or row locks across slow parsing, LLM extraction, wording refinement, or network I/O.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Optional

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion

logger = logging.getLogger(__name__)


def source_lock_key(source_id: uuid.UUID) -> str:
    """Return the canonical advisory lock identity for a data source."""
    return f"source:{source_id}"


async def lock_source(db: AsyncSession, source_id: uuid.UUID) -> None:
    """Acquire the transaction-scoped PostgreSQL advisory lock for a data source.

    Always acquire source:<id> BEFORE doc-id:... and doc:<id> locks.
    """
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:src_key, 0))"),
        {"src_key": source_lock_key(source_id)},
    )


async def lock_source_shared(db: AsyncSession, source_id: uuid.UUID) -> None:
    """Acquire a shared transaction-scoped advisory lock for a data source (read/publication boundary)."""
    await db.execute(
        text("SELECT pg_advisory_xact_lock_shared(hashtextextended(:src_key, 0))"),
        {"src_key": source_lock_key(source_id)},
    )


async def lock_sources_shared(db: AsyncSession, source_ids: list[uuid.UUID]) -> None:
    """Acquire shared per-source advisory locks in deterministic ascending UUID order."""
    unique_sorted = sorted({uuid.UUID(str(s)) for s in source_ids}, key=str)
    for src_id in unique_sorted:
        await lock_source_shared(db, src_id)


def document_lock_key(document_id: uuid.UUID) -> str:
    """Return the canonical advisory lock identity for a document."""
    return f"doc:{document_id}"


async def lock_document(db: AsyncSession, document_id: uuid.UUID) -> None:
    """Acquire the transaction-scoped PostgreSQL advisory lock for a single document."""
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:doc_key, 0))"),
        {"doc_key": document_lock_key(document_id)},
    )


async def lock_document_shared(db: AsyncSession, document_id: uuid.UUID) -> None:
    """Acquire a shared transaction-scoped advisory lock for a document (read/publication boundary)."""
    await db.execute(
        text("SELECT pg_advisory_xact_lock_shared(hashtextextended(:doc_key, 0))"),
        {"doc_key": document_lock_key(document_id)},
    )


async def lock_documents(db: AsyncSession, document_ids: list[uuid.UUID]) -> None:
    """Acquire per-document advisory locks in deterministic ascending order to prevent deadlocks."""
    unique_sorted = sorted({uuid.UUID(str(d)) for d in document_ids}, key=str)
    for doc_id in unique_sorted:
        await lock_document(db, doc_id)


async def lock_documents_shared(db: AsyncSession, document_ids: list[uuid.UUID]) -> None:
    """Acquire shared per-document advisory locks in deterministic ascending order."""
    unique_sorted = sorted({uuid.UUID(str(d)) for d in document_ids}, key=str)
    for doc_id in unique_sorted:
        await lock_document_shared(db, doc_id)


async def lock_document_identity(
    db: AsyncSession,
    organization_id: uuid.UUID,
    source_id: uuid.UUID,
    identity_key: str,
) -> None:
    """Serialize brand-new document creation sharing the same (org, source, identity) tuple."""
    key = f"doc-id:{organization_id}:{source_id}:{identity_key}"
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:doc_id_key, 0))"),
        {"doc_id_key": key},
    )


async def locked_get(db: AsyncSession, model: Any, key: Any) -> Any:
    """Reload a row fresh from PostgreSQL with FOR UPDATE and populate_existing=True."""
    stmt = (
        select(model)
        .where(model.id == key)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return await db.scalar(stmt)


async def current_document_version(
    db: AsyncSession,
    document_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Optional[DocumentVersion]:
    """Load the authoritative current DocumentVersion fresh from PostgreSQL."""
    stmt = (
        select(DocumentVersion)
        .where(
            DocumentVersion.document_id == document_id,
            DocumentVersion.is_current.is_(True),
        )
        .order_by(DocumentVersion.version_number.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return await db.scalar(stmt)


async def publish_canonical_artifact_guarded(
    db: AsyncSession,
    *,
    document_id: uuid.UUID,
    canonical_doc: Any,
    expected_version_number: int,
    expected_version_id: Optional[uuid.UUID] = None,
    expected_content_hash: Optional[str] = None,
    promote_if_current: bool = True,
    allow_historical_if_superseded: bool = False,
    store: Any = None,
) -> dict[str, Any]:
    """Publish a canonical artifact strictly under the shared doc:<id> lock after fresh state recheck.

    Never promotes latest_canonical.json unless the document still exists AND the target version is
    still authoritative current with a matching content hash.
    """
    from app.ingestion.document_engine import storage as canonical_storage

    target_store = store or canonical_storage.default_canonical_store
    await lock_document(db, document_id)

    doc_row = await locked_get(db, Document, document_id)
    if doc_row is None:
        return {"published": False, "updated_latest": False, "reason": "document_deleted"}

    ver_row: Optional[DocumentVersion] = None
    if expected_version_id is not None:
        ver_row = await locked_get(db, DocumentVersion, expected_version_id)
        if ver_row is not None and ver_row.document_id != doc_row.id:
            ver_row = None
    else:
        stmt = (
            select(DocumentVersion)
            .where(
                DocumentVersion.document_id == doc_row.id,
                DocumentVersion.version_number == int(expected_version_number),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        ver_row = await db.scalar(stmt)

    cur_ver = await current_document_version(db, doc_row.id, for_update=True)
    hash_ok = True
    if expected_content_hash:
        hash_ok = (
            ver_row is not None
            and ver_row.content_hash == expected_content_hash
            and doc_row.content_hash == expected_content_hash
        )
    is_still_current = bool(
        ver_row is not None
        and cur_ver is not None
        and ver_row.id == cur_ver.id
        and ver_row.is_current
        and hash_ok
    )

    if not is_still_current and not allow_historical_if_superseded:
        return {
            "published": False,
            "updated_latest": False,
            "reason": "superseded",
            "current_version_number": int(cur_ver.version_number) if cur_ver is not None else None,
            "current_content_hash": (cur_ver.content_hash if cur_ver is not None else None) or doc_row.content_hash,
        }

    if canonical_doc is not None and expected_content_hash:
        canonical_doc.metadata.content_hash = expected_content_hash

    update_latest = bool(promote_if_current and is_still_current)
    target_store.save(
        canonical_doc,
        str(doc_row.id),
        version=int(expected_version_number),
        update_latest=update_latest,
    )
    return {
        "published": True,
        "updated_latest": update_latest,
        "reason": "published_current" if update_latest else "published_historical",
        "current_version_number": int(cur_ver.version_number) if cur_ver is not None else None,
        "current_content_hash": (cur_ver.content_hash if cur_ver is not None else None) or doc_row.content_hash,
    }
