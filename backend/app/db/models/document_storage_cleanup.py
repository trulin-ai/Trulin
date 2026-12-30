"""Durable outbox model for physical storage cleanup obligations surviving document purge."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class DocumentStorageCleanup(Base):
    """Tracks pending physical storage removal created atomically inside permanent purge transactions.

    Intentionally has NO foreign key cascade to documents or organizations so cleanup obligations
    survive hard deletes and process crashes between commit and filesystem removal.
    Stores only IDs and allowlisted scope names (no document content or credentials).
    """

    __tablename__ = "document_storage_cleanups"

    __table_args__ = (
        UniqueConstraint("document_id", name="uq_doc_storage_cleanups_document_id"),
        Index("idx_doc_storage_cleanups_status_created", "status", "created_at"),
        Index("idx_doc_storage_cleanups_status_next_attempt", "status", "next_attempt_at", "created_at"),
        Index("idx_doc_storage_cleanups_org", "organization_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    storage_scopes: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: ["uploads", "canonical"],
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        server_default=text("'pending'"),
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
