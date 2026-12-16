"""
Idempotent Claim Embedding Backfill for `Trulin Evaluation LLM v2 Taxonomy` (`microsoft_llm_v2_taxonomy`).

- Isolated to Org `e7a10000-0000-4000-8000-000000000020` (never touches v1 or baseline).
- Backfills ONLY synthesis-eligible claims (`status IN ('verified', 'active')`) with `embedding IS NULL`.
- Fails immediately if `last_embedding_source == "hash_fallback"` or provider is unavailable.
- Auto-detects expected vector dimension from preflight probe if `--expected-dim` is 0.

Usage:
  python backend/scripts/backfill_claim_embeddings_v2_taxonomy.py [--batch-size 16] [--expected-dim 0]
"""

import argparse
import asyncio
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.database import AsyncSessionLocal
from app.llm.factory import get_llm_provider

DEFAULT_ORG_ID = uuid.UUID("e7a10000-0000-4000-8000-000000000020")
CHECKPOINT_PATH = REPO_ROOT / "evaluation" / "corpus" / "microsoft_llm_v2_taxonomy" / "embedding_checkpoint.json"
REPORT_PATH = REPO_ROOT / "evaluation" / "reports" / "llm_v2_taxonomy_embedding_backfill_report.json"


def is_valid_vector(vec: Any, expected_dim: int) -> bool:
    if not isinstance(vec, list) or len(vec) != expected_dim:
        return False
    return any(float(x) != 0.0 for x in vec)


async def run_backfill(org_id: uuid.UUID, batch_size: int, expected_dim: int, max_retries: int, force: bool = False) -> int:
    CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)

    provider = get_llm_provider()
    provider_name = type(provider).__name__
    emb_model = getattr(provider, "emb_model", getattr(provider, "embedding_model", "unknown"))

    probe_vec = await provider.get_embedding("preflight embedding provider check")
    probe_source = getattr(provider, "last_embedding_source", "unknown")
    resolved_dim = expected_dim if expected_dim > 0 else len(probe_vec)
    print(
        f"[PREFLIGHT] provider={provider_name}, model={emb_model}, "
        f"dim={len(probe_vec)} (expected={resolved_dim}), source={probe_source}",
        flush=True,
    )
    if probe_source == "hash_fallback" or not is_valid_vector(probe_vec, resolved_dim):
        print(
            f"[FAIL] Production embedding provider unavailable or returned {probe_source} "
            f"(expected non-zero {resolved_dim}-dim provider_embedding).",
            flush=True,
        )
        return 1

    checkpoint: Dict[str, str] = {}
    if CHECKPOINT_PATH.exists():
        checkpoint = json.loads(CHECKPOINT_PATH.read_text(encoding="utf-8"))

    async with AsyncSessionLocal() as db:
        where_extra = "" if force else "AND embedding IS NULL "
        rows = (
            await db.execute(
                text(
                    f"SELECT id::text, claim_text FROM claims "
                    f"WHERE organization_id = :oid AND status::text IN ('verified', 'active') {where_extra}"
                    f"ORDER BY id"
                ),
                {"oid": org_id},
            )
        ).fetchall()

        print(f"Found {len(rows)} verified/active claims missing embeddings in org {org_id}.", flush=True)

        embedded_count = 0
        failed_count = 0

        for start in range(0, len(rows), batch_size):
            batch = rows[start : start + batch_size]
            batch_ids = [r[0] for r in batch]
            batch_texts = [r[1] for r in batch]
            for cid in batch_ids:
                checkpoint[cid] = "EMBEDDING"

            vectors: List[List[float]] = []
            last_err = None
            for attempt in range(1, max_retries + 2):
                try:
                    vectors = await provider.get_embeddings(batch_texts)
                    src = getattr(provider, "last_embedding_source", "unknown")
                    if src == "hash_fallback":
                        raise RuntimeError("Provider fell back to hash_fallback during batch")
                    if len(vectors) != len(batch):
                        raise RuntimeError(f"Expected {len(batch)} vectors, got {len(vectors)}")
                    for v in vectors:
                        if not is_valid_vector(v, resolved_dim):
                            raise RuntimeError(f"Invalid or zero vector (expected dim {resolved_dim})")
                    last_err = None
                    break
                except Exception as e:
                    last_err = str(e)
                    if attempt <= max_retries:
                        await asyncio.sleep(2 ** attempt)

            if last_err is not None:
                for cid in batch_ids:
                    checkpoint[cid] = "FAILED"
                    failed_count += 1
                print(f"  [ERROR] Batch {start}..{start+len(batch)} failed: {last_err}", flush=True)
                CHECKPOINT_PATH.write_text(json.dumps(checkpoint, indent=2), encoding="utf-8")
                continue

            for cid, vec in zip(batch_ids, vectors):
                await db.execute(
                    text(
                        "UPDATE claims SET embedding = CAST(:emb AS jsonb), "
                        "embedding_model = :model, embedding_dim = :dim "
                        "WHERE id = :cid AND organization_id = :oid"
                    ),
                    {
                        "emb": json.dumps(vec),
                        "model": emb_model,
                        "dim": len(vec),
                        "cid": uuid.UUID(cid),
                        "oid": org_id,
                    },
                )
                checkpoint[cid] = "EMBEDDED"
                embedded_count += 1

            await db.commit()
            CHECKPOINT_PATH.write_text(json.dumps(checkpoint, indent=2), encoding="utf-8")
            print(f"  [BATCH] Persisted {embedded_count}/{len(rows)} embeddings.", flush=True)

        verify_row = (
            await db.execute(
                text(
                    "SELECT "
                    "  COUNT(*) AS total_eligible, "
                    "  COUNT(*) FILTER (WHERE embedding IS NOT NULL) AS embedded, "
                    "  COUNT(*) FILTER (WHERE embedding IS NULL) AS missing "
                    "FROM claims "
                    "WHERE organization_id = :oid AND status::text IN ('verified', 'active')"
                ),
                {"oid": org_id},
            )
        ).fetchone()

        dim_rows = (
            await db.execute(
                text(
                    "SELECT embedding_model, embedding_dim, COUNT(*) "
                    "FROM claims WHERE organization_id = :oid AND status::text IN ('verified', 'active') AND embedding IS NOT NULL "
                    "GROUP BY embedding_model, embedding_dim"
                ),
                {"oid": org_id},
            )
        ).fetchall()

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "corpus_version": "microsoft_llm_v2_taxonomy",
        "organization_id": str(org_id),
        "provider": provider_name,
        "embedding_model": emb_model,
        "embedding_source": probe_source,
        "expected_dim": resolved_dim,
        "newly_embedded": embedded_count,
        "failed": failed_count,
        "verification": {
            "total_eligible": verify_row[0],
            "embedded": verify_row[1],
            "missing": verify_row[2],
            "model_dim_breakdown": [
                {"model": r[0], "dim": r[1], "count": r[2]} for r in dim_rows
            ],
        },
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("\n[VERIFICATION]", json.dumps(report["verification"], indent=2), flush=True)
    return 0 if verify_row[2] == 0 and failed_count == 0 else 2


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill production embeddings for microsoft_llm_v2_taxonomy.")
    parser.add_argument("--org-id", type=str, default=str(DEFAULT_ORG_ID), help="Organization UUID")
    parser.add_argument("--batch-size", type=int, default=16, help="Batch size")
    parser.add_argument("--expected-dim", type=int, default=0, help="Expected vector dimension (0 = auto-detect from preflight)")
    parser.add_argument("--max-retries", type=int, default=2, help="Retries per batch")
    parser.add_argument("--force", action="store_true", help="Re-embed all eligible claims")
    args = parser.parse_args()
    code = asyncio.run(run_backfill(uuid.UUID(args.org_id), args.batch_size, args.expected_dim, args.max_retries, force=args.force))
    sys.exit(code)


if __name__ == "__main__":
    main()
