import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, selectinload

from app.db.enums import ClaimStatus
from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.claim_trust_score import ClaimTrustScore
from app.db.models.claim_validity import ClaimValidity
from app.db.repositories.base import BaseRepository


def claim_folder_scope(organization_id, folder_ids, *, current_only=False):
    """Scope both the primary version and every linked evidence document."""
    from app.db.models.document import Document
    from app.db.models.document_version import DocumentVersion

    documents = select(Document.id).where(
        Document.organization_id == organization_id, Document.folder_id.in_(folder_ids)
    )
    if current_only:
        from app.db.enums import RecordStatus
        documents = documents.where(Document.status == RecordStatus.ACTIVE)
    versions = select(DocumentVersion.id).where(DocumentVersion.document_id.in_(documents))
    if current_only:
        versions = versions.where(DocumentVersion.is_current.is_(True))
    return (
        (Claim.organization_id == organization_id)
        & Claim.document_version_id.in_(versions)
        & ~Claim.evidence.any(~ClaimEvidence.document_id.in_(documents))
    )


def scoped_claim_ids(organization_id, folder_ids):
    return select(Claim.id).where(claim_folder_scope(organization_id, folder_ids)).correlate(None)


def conflict_scope(ids):
    from app.db.models.claim_conflict import ClaimConflict

    return (
        ClaimConflict.claim_a_id.in_(ids)
        & ClaimConflict.claim_b_id.in_(ids)
        & (ClaimConflict.resolved_claim_id.is_(None) | ClaimConflict.resolved_claim_id.in_(ids))
    )


class ClaimRepository(BaseRepository[Claim]):
    def __init__(self, session: AsyncSession):
        super().__init__(Claim, session)

    async def get_with_details(
        self,
        claim_id: uuid.UUID,
        *,
        scope_filter=None,
        include_embedding: bool = False,
    ) -> Claim | None:
        opts = [
            selectinload(Claim.evidence),
            selectinload(Claim.validity_records),
            selectinload(Claim.trust_scores),
        ]
        if not include_embedding:
            opts.append(defer(Claim.embedding))
        stmt = (
            select(Claim)
            .where(Claim.id == claim_id)
            .options(*opts)
        )
        if scope_filter is not None:
            stmt = stmt.where(scope_filter)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_by_version(
        self,
        document_version_id: uuid.UUID,
        *,
        include_embedding: bool = False,
    ) -> Sequence[Claim]:
        opts = [
            selectinload(Claim.evidence),
            selectinload(Claim.validity_records),
            selectinload(Claim.trust_scores),
        ]
        if not include_embedding:
            opts.append(defer(Claim.embedding))
        stmt = (
            select(Claim)
            .where(Claim.document_version_id == document_version_id)
            .options(*opts)
        )
        result = await self.session.execute(stmt)
        return result.scalars().all()

    async def list_by_organization(
        self,
        organization_id: uuid.UUID,
        status: ClaimStatus | None = None,
        canonical_only: bool = False,
        limit: int = 50,
        offset: int = 0,
        scope_filter=None,
        include_embedding: bool = False,
        cursor: tuple[datetime, uuid.UUID] | None = None,
    ) -> Sequence[Claim]:
        stmt = select(Claim).where(Claim.organization_id == organization_id)
        if scope_filter is not None:
            stmt = stmt.where(scope_filter)
        if status:
            stmt = stmt.where(Claim.status == status)
        if canonical_only:
            stmt = stmt.where(Claim.claim_type != "derived_summary")
        if cursor is not None:
            cursor_ts, cursor_id = cursor
            stmt = stmt.where(
                or_(
                    Claim.created_at < cursor_ts,
                    and_(Claim.created_at == cursor_ts, Claim.id > cursor_id),
                )
            )
        opts = [
            selectinload(Claim.evidence),
            selectinload(Claim.validity_records),
            selectinload(Claim.trust_scores),
        ]
        if not include_embedding:
            opts.append(defer(Claim.embedding))
        stmt = stmt.order_by(Claim.created_at.desc(), Claim.id.asc())
        if cursor is None and offset:
            stmt = stmt.offset(offset)
        stmt = stmt.limit(limit).options(*opts)
        result = await self.session.execute(stmt)
        return result.scalars().all()

    async def supersede_claims_for_document(
        self,
        document_id: uuid.UUID,
        new_version_id: uuid.UUID | None = None,
    ) -> int:
        """
        Transitions active/verified/candidate claims from superseded versions of a document
        to ClaimStatus.SUPERSEDED, and sets is_current=False and valid_until=now on ClaimValidity.
        Preserves complete historical audit trail without hard deletion.
        """
        from datetime import datetime, timezone
        from sqlalchemy import update
        from app.db.models.document_version import DocumentVersion

        # 1. Find claim IDs from older versions
        query = (
            select(Claim.id)
            .join(DocumentVersion, Claim.document_version_id == DocumentVersion.id)
            .where(
                DocumentVersion.document_id == document_id,
                Claim.status.in_([ClaimStatus.VERIFIED, ClaimStatus.ACTIVE, ClaimStatus.CANDIDATE]),
            )
        )
        if new_version_id:
            query = query.where(Claim.document_version_id != new_version_id)

        res = await self.session.execute(query)
        claim_ids = [row[0] for row in res.all()]

        now = datetime.now(timezone.utc)

        if claim_ids:
            # 2. Update active/verified/candidate claims to SUPERSEDED
            await self.session.execute(
                update(Claim)
                .where(Claim.id.in_(claim_ids))
                .values(status=ClaimStatus.SUPERSEDED, updated_at=now)
            )

        # 3. Deactivate ClaimValidity rows across ALL claims from older versions
        # (including REJECTED/OUTDATED/CONFLICTED so no superseded version keeps is_current=True).
        all_old_claims_q = (
            select(Claim.id)
            .join(DocumentVersion, Claim.document_version_id == DocumentVersion.id)
            .where(DocumentVersion.document_id == document_id)
        )
        if new_version_id:
            all_old_claims_q = all_old_claims_q.where(Claim.document_version_id != new_version_id)

        await self.session.execute(
            update(ClaimValidity)
            .where(
                ClaimValidity.claim_id.in_(all_old_claims_q),
                ClaimValidity.is_current.is_(True),
            )
            .values(is_current=False, valid_until=now)
        )

        await self.session.flush()
        return len(claim_ids)

    @staticmethod
    def compute_claim_hash(
        document_id: str,
        version: str,
        subject: str,
        predicate: str,
        value: object,
        conditions: object = None,
    ) -> str:
        """
        Computes deterministic SHA-256 claim hash across document, version, and SPO+C.
        """
        import hashlib
        import json
        cond_str = json.dumps(conditions or [], sort_keys=True, default=str)
        raw = f"{document_id}:{version}:{subject}:{predicate}:{value}:{cond_str}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()
