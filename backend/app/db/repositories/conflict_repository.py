import uuid
from collections.abc import Sequence

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, selectinload

from app.db.enums import ConflictStatus
from app.db.models.claim import Claim
from app.db.models.claim_conflict import ClaimConflict
from app.db.repositories.base import BaseRepository


class ConflictRepository(BaseRepository[ClaimConflict]):
    def __init__(self, session: AsyncSession):
        super().__init__(ClaimConflict, session)

    async def list_by_claim(
        self,
        claim_id: uuid.UUID,
    ) -> Sequence[ClaimConflict]:
        stmt = (
            select(ClaimConflict)
            .where(
                or_(
                    ClaimConflict.claim_a_id == claim_id,
                    ClaimConflict.claim_b_id == claim_id,
                )
            )
            .order_by(ClaimConflict.created_at.desc(), ClaimConflict.id)
            .options(
                selectinload(ClaimConflict.claim_a).defer(Claim.embedding),
                selectinload(ClaimConflict.claim_b).defer(Claim.embedding),
            )
        )
        result = await self.session.execute(stmt)
        return result.scalars().all()

    async def list_pending_review(
        self,
        organization_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
        visible_ids=None,
    ) -> Sequence[ClaimConflict]:
        base_stmt = (
            select(ClaimConflict)
            .where(
                ClaimConflict.resolution_status
                == ConflictStatus.HUMAN_REVIEW_REQUIRED
            )
        )
        if visible_ids is not None:
            from app.db.repositories.claim_repository import conflict_scope
            base_stmt = base_stmt.where(conflict_scope(visible_ids))
        if organization_id:
            base_stmt = base_stmt.join(ClaimConflict.claim_a).where(
                Claim.organization_id == organization_id
            )
        base_stmt = (
            base_stmt
            .order_by(ClaimConflict.created_at.desc(), ClaimConflict.id)
            .options(
                selectinload(ClaimConflict.claim_a).defer(Claim.embedding).selectinload(Claim.validity_records),
                selectinload(ClaimConflict.claim_a).defer(Claim.embedding).selectinload(Claim.trust_scores),
                selectinload(ClaimConflict.claim_a).defer(Claim.embedding).selectinload(Claim.evidence),
                selectinload(ClaimConflict.claim_b).defer(Claim.embedding).selectinload(Claim.validity_records),
                selectinload(ClaimConflict.claim_b).defer(Claim.embedding).selectinload(Claim.trust_scores),
                selectinload(ClaimConflict.claim_b).defer(Claim.embedding).selectinload(Claim.evidence),
            )
        )

        # Fetch in bounded ordered SQL batches until enough deduplicated pairs are collected
        # (preserves exact deduplication semantics while avoiding unbounded full-table loads).
        target = offset + limit
        batch_size = max(limit * 2, 100)
        sql_offset = 0
        seen_pairs: set[tuple[str, str]] = set()
        deduped: list[ClaimConflict] = []

        while len(deduped) < target:
            res = await self.session.execute(base_stmt.offset(sql_offset).limit(batch_size))
            batch = res.scalars().all()
            if not batch:
                break
            sql_offset += len(batch)
            for c in batch:
                if not c.claim_a or not c.claim_b:
                    continue
                ta = " ".join(c.claim_a.claim_text.strip().lower().split())
                tb = " ".join(c.claim_b.claim_text.strip().lower().split())
                pair_key = (min(ta, tb), max(ta, tb))
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                deduped.append(c)
                if len(deduped) >= target:
                    break
            if len(batch) < batch_size:
                break

        return deduped[offset : offset + limit]
