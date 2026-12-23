import uuid
from datetime import datetime

from typing import Any
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.enums import RecordStatus, SourceFamily, SourceIntent


class DataSource(Base):
    __tablename__ = "data_sources"

    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_data_sources_org_id",
        ),
        UniqueConstraint(
            "organization_id",
            "source_type",
            "external_id",
            name="uq_data_source_external",
        ),
        CheckConstraint(
            "authority_level BETWEEN 0 AND 100",
            name="chk_authority_level",
        ),
        Index(
            "idx_data_sources_organization",
            "organization_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            ondelete="CASCADE",
            name="fk_data_sources_organization",
        ),
        nullable=False,
    )

    name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    source_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    workspace_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    source_family: Mapped[SourceFamily] = mapped_column(
        Enum(
            SourceFamily,
            name="source_family",
            native_enum=False,
            length=50,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
        default=SourceFamily.DOCUMENT,
        server_default=text("'document'"),
    )

    source_intent: Mapped[SourceIntent] = mapped_column(
        Enum(
            SourceIntent,
            name="source_intent",
            native_enum=False,
            length=50,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
        default=SourceIntent.GOVERNANCE_POLICY,
        server_default=text("'governance_policy'"),
    )

    external_id: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    authority_level: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=50,
        server_default=text("50"),
    )

    domain: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        default="General",
        server_default=text("'General'"),
    )

    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "users.id",
            ondelete="SET NULL",
            name="fk_data_sources_owner",
        ),
        nullable=True,
    )

    connection_config: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB,
        nullable=True,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    scope_config: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB,
        nullable=True,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    capabilities: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB,
        nullable=True,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    config_revision: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )

    credential_binding: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB,
        nullable=True,
    )

    health_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="unverified",
        server_default=text("'unverified'"),
    )

    health_verified_revision: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    status: Mapped[RecordStatus] = mapped_column(
        Enum(
            RecordStatus,
            name="record_status",
            native_enum=True,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
        default=RecordStatus.ACTIVE,
        server_default=text("'active'"),
    )

    last_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )

    # Relationships
    organization = relationship(
        "Organization",
        back_populates="data_sources",
    )

    documents = relationship(
        "Document",
        back_populates="source",
        cascade="all, delete-orphan",
    )