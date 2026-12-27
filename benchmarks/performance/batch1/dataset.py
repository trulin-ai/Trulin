"""Deterministic synthetic dataset generator for Performance Batch 1 benchmarks.

Safety: refuses to run unless TRULIN_DISPOSABLE_DB starts with 'trulin_test_' AND
matches PostgreSQL's live SELECT current_database().
"""

from __future__ import annotations

import hashlib
import os
import random
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text


async def seed_dataset(seed: int = 20261226) -> dict[str, Any]:
    from app.core.security import create_access_token
    from app.db.database import AsyncSessionLocal, engine
    from app.db.enums import ClaimStatus, ConflictStatus, OrganizationStatus, RecordStatus, UserRole
    from app.db.models.claim import Claim
    from app.db.models.claim_conflict import ClaimConflict
    from app.db.models.claim_evidence import ClaimEvidence
    from app.db.models.claim_trust_score import ClaimTrustScore
    from app.db.models.claim_validity import ClaimValidity
    from app.db.models.data_source import DataSource
    from app.db.models.decision_evaluation import DecisionEvaluation
    from app.db.models.document import Document
    from app.db.models.document_version import DocumentVersion
    from app.db.models.folder import Folder
    from app.db.models.organization import Organization
    from app.db.models.user import User

    rng = random.Random(seed)
    expected_db = os.environ.get("TRULIN_DISPOSABLE_DB", "")
    if not expected_db.startswith("trulin_test_"):
        raise RuntimeError(f"Refusing non-disposable DB: {expected_db!r}")

    async with AsyncSessionLocal() as db:
        actual_db = (await db.execute(text("SELECT current_database()"))).scalar_one()
        if actual_db != expected_db:
            raise RuntimeError(f"DB identity mismatch: expected={expected_db}, actual={actual_db}")
        pg_version = (await db.execute(text("SELECT version()"))).scalar_one()

        org_id = uuid.uuid4()
        uid = uuid.uuid4()
        ws_a = "ws_bench_alpha"
        ws_b = "ws_bench_beta"
        sid = f"bench-sid-{uuid.uuid4().hex[:8]}"

        org = Organization(
            id=org_id,
            name="Benchmark Synthetic Org",
            slug=f"bench-org-{seed}-{uuid.uuid4().hex[:6]}",
            status=OrganizationStatus.ACTIVE,
            governance_config={
                "workspaces": [
                    {"id": ws_a, "name": "Bench Alpha", "member_ids": [str(uid)]},
                    {"id": ws_b, "name": "Bench Beta", "member_ids": [str(uid)]},
                ]
            },
        )
        db.add(org)
        await db.flush()

        user = User(
            id=uid,
            organization_id=org_id,
            name="Bench Admin",
            email=f"bench-{seed}-{uuid.uuid4().hex[:6]}@example.com",
            role=UserRole.ADMIN,
            status=RecordStatus.ACTIVE,
            is_verified=True,
            active_session_id=sid,
        )
        db.add(user)
        await db.flush()

        root_folder = Folder(
            id=uuid.uuid4(),
            organization_id=org_id,
            workspace_id=ws_a,
            name="Inbox",
            depth=0,
            is_system=True,
            folder_type="inbox",
            created_by=uid,
        )
        db.add(root_folder)
        await db.flush()

        folders = [root_folder]
        for i in range(9):
            parent = folders[i // 3]
            f = Folder(
                id=uuid.uuid4(),
                organization_id=org_id,
                workspace_id=ws_a,
                parent_id=parent.id,
                name=f"Policy Folder {i + 1}",
                depth=parent.depth + 1,
                is_system=False,
                folder_type="custom",
                created_by=uid,
            )
            db.add(f)
            await db.flush()
            folders.append(f)

        sources: list[DataSource] = []
        for i in range(10):
            s = DataSource(
                id=uuid.uuid4(),
                organization_id=org_id,
                workspace_id=ws_a,
                owner_id=uid,
                name=f"Synthetic Source {i + 1}",
                source_type="github",
                external_id=f"bench://source/{i + 1}",
            )
            db.add(s)
            sources.append(s)
        await db.flush()

        docs: list[Document] = []
        versions: list[DocumentVersion] = []
        for i in range(30):
            d = Document(
                id=uuid.uuid4(),
                organization_id=org_id,
                source_id=sources[i % len(sources)].id,
                folder_id=folders[i % len(folders)].id,
                owner_id=uid,
                title=f"Synthetic Policy Document {i + 1}",
                external_id=f"bench://doc/{i + 1}",
                status=RecordStatus.ACTIVE,
            )
            db.add(d)
            docs.append(d)
        await db.flush()

        for i, d in enumerate(docs):
            v = DocumentVersion(
                id=uuid.uuid4(),
                document_id=d.id,
                version_number=1,
                is_current=True,
                content_hash=hashlib.sha256(f"doc-{seed}-{i}".encode()).hexdigest(),
            )
            db.add(v)
            versions.append(v)
        await db.flush()

        emb = [round(rng.uniform(-0.2, 0.2), 4) for _ in range(1536)]
        claims: list[Claim] = []
        now = datetime.now(timezone.utc)
        for i in range(200):
            c = Claim(
                id=uuid.uuid4(),
                organization_id=org_id,
                document_version_id=versions[i % len(versions)].id,
                claim_text=f"Synthetic rule {i + 1}: employees must complete approval review within {(i % 30) + 1} days.",
                claim_type="obligation" if i % 2 == 0 else "permission",
                status=ClaimStatus.ACTIVE if i % 5 != 0 else ClaimStatus.CANDIDATE,
                embedding=emb,
                embedding_model="synthetic-bench",
                embedding_dim=1536,
            )
            db.add(c)
            claims.append(c)
        await db.flush()

        for i, c in enumerate(claims):
            doc = docs[i % len(docs)]
            db.add(ClaimEvidence(id=uuid.uuid4(), claim_id=c.id, document_id=doc.id, evidence_type="exact_quote", page_number=(i % 8) + 1, text_span=f"Within {(i % 30) + 1} business days."))
            db.add(ClaimEvidence(id=uuid.uuid4(), claim_id=c.id, document_id=doc.id, evidence_type="context", page_number=(i % 8) + 1, text_span=f"Section {(i % 5) + 1} governance clause."))
            db.add(ClaimTrustScore(id=uuid.uuid4(), claim_id=c.id, source_score=0.9, freshness_score=0.88, evidence_score=0.91, consistency_score=0.85, authority_score=0.9, overall_score=0.89))
            db.add(ClaimValidity(id=uuid.uuid4(), claim_id=c.id, is_current=True, valid_from=now, validity_status="valid"))

        for i in range(15):
            db.add(ClaimConflict(
                id=uuid.uuid4(),
                claim_a_id=claims[i * 2].id,
                claim_b_id=claims[i * 2 + 1].id,
                conflict_type="numeric_mismatch",
                severity="high" if i % 2 == 0 else "medium",
                confidence=0.91,
                resolution_status=ConflictStatus.HUMAN_REVIEW_REQUIRED,
            ))

        verdicts = ["ALLOW", "BLOCK", "REVIEW", "CLARIFY"]
        risks = ["LOW", "MEDIUM", "HIGH"]
        for i in range(60):
            db.add(DecisionEvaluation(
                id=uuid.uuid4(),
                audit_id=f"AUD-BENCH-{seed}-{i:04d}",
                organization_id=org_id,
                actor_id=str(uid),
                actor_role="admin",
                decision_prompt=f"Evaluate synthetic policy rule #{i + 1} for workspace transfer.",
                verdict=verdicts[i % len(verdicts)],
                risk_level=risks[i % len(risks)],
                reasons=[f"Synthetic governance rule {i + 1} applied"],
                context_items=[{"claim_id": str(claims[i % len(claims)].id), "score": 0.89}],
                audit_token=f"tok-bench-{hashlib.sha256(f'aud-{i}'.encode()).hexdigest()[:24]}",
                execution_ms=10 + (i % 40),
            ))

        await db.commit()

        tok = create_access_token(
            subject=str(uid),
            claims={"email": user.email, "role": "admin", "org_id": str(org_id), "name": user.name, "session_id": sid},
        )
        emb_bytes = (
            await db.execute(
                text("SELECT COALESCE(SUM(pg_column_size(embedding)), 0) FROM claims WHERE organization_id = :oid"),
                {"oid": org_id},
            )
        ).scalar_one()

    return {
        "seed": seed,
        "database": actual_db,
        "pg_version": pg_version,
        "org_id": str(org_id),
        "user_id": str(uid),
        "workspace_id": ws_a,
        "doc_id": str(docs[0].id),
        "token": tok,
        "dataset_counts": {
            "organizations": 1,
            "workspaces": 2,
            "folders": len(folders),
            "sources": len(sources),
            "documents": len(docs),
            "claims": len(claims),
            "claim_evidence": len(claims) * 2,
            "conflicts_human_review_required": 15,
            "decision_evaluations": 60,
            "total_embedding_jsonb_bytes": int(emb_bytes),
        },
        "pool_class": type(engine.sync_engine.pool).__name__,
    }
