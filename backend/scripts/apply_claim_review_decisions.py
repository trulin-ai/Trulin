"""
Apply explicitly reviewed claim decisions from `evaluation/review/claim_review_queue.csv`.

Guardrails:
  - Processes ONLY rows with explicit `decision` in {APPROVED, REJECTED, NEEDS_CLARIFICATION, DEFERRED}.
  - Never auto-promotes based on `span_valid` or `is_operative_heuristic`.
  - Requires `reviewer` and `reason` for every `APPROVED` or `REJECTED` row.
  - Rejects unknown or duplicate claim IDs.
  - Updates PostgreSQL (`verified` / `rejected`), syncs `claims_pinned.json`,
    backfills `nomic-embed-text` embeddings ONLY for newly approved claims,
    and verifies zero DB/JSON mismatches or missing embeddings.

Usage:
  python backend/scripts/apply_claim_review_decisions.py [--dry-run]
"""

import argparse
import asyncio
import csv
import json
import sys
import uuid
from collections import Counter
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

DEFAULT_ORG_ID = uuid.UUID("e7a10000-0000-4000-8000-000000000010")
QUEUE_CSV = REPO_ROOT / "evaluation" / "review" / "claim_review_queue.csv"
PINNED_PATH = REPO_ROOT / "evaluation" / "corpus" / "microsoft_llm_v1" / "claims_pinned.json"
BATCH_REPORT_PATH = REPO_ROOT / "evaluation" / "reports" / "batch_review_report.json"

ALLOWED_DECISIONS = {"PENDING", "PENDING_REVIEW", "IN_REVIEW", "APPROVED", "REJECTED", "NEEDS_CLARIFICATION", "DEFERRED"}


async def apply_decisions(org_id: uuid.UUID, dry_run: bool) -> int:
    rows = list(csv.DictReader(QUEUE_CSV.open("r", encoding="utf-8")))
    pinned = json.loads(PINNED_PATH.read_text(encoding="utf-8"))
    pinned_map: Dict[str, Dict[str, Any]] = {c["claim_id"]: c for c in pinned}

    # Validate uniqueness & decision fields
    seen_ids: set[str] = set()
    to_approve: List[Dict[str, str]] = []
    to_reject: List[Dict[str, str]] = []
    needs_clarification: List[str] = []
    deferred: List[str] = []
    errors: List[str] = []

    for idx, r in enumerate(rows, 2):
        cid = (r.get("claim_id") or "").strip()
        if cid in seen_ids:
            errors.append(f"Row {idx}: duplicate claim_id {cid}")
            continue
        seen_ids.add(cid)
        if cid not in pinned_map:
            errors.append(f"Row {idx}: unknown claim_id {cid}")
            continue

        dec = (r.get("decision") or "PENDING").strip().upper()
        if dec not in ALLOWED_DECISIONS:
            errors.append(f"Row {idx} ({cid}): invalid decision '{dec}'")
            continue

        if dec in ("APPROVED", "REJECTED"):
            rev = (r.get("reviewer") or "").strip()
            rsn = (r.get("reason") or "").strip()
            if not rev or not rsn:
                errors.append(f"Row {idx} ({cid}): {dec} requires non-empty reviewer and reason")
                continue
            if dec == "APPROVED":
                to_approve.append(r)
            else:
                to_reject.append(r)
        elif dec == "NEEDS_CLARIFICATION":
            needs_clarification.append(cid)
        elif dec == "DEFERRED":
            deferred.append(cid)

    if errors:
        print("[FAIL] Validation errors in claim_review_queue.csv:")
        for e in errors[:20]:
            print(" ", e)
        return 1

    print(
        f"[PLAN] APPROVED={len(to_approve)}, REJECTED={len(to_reject)}, "
        f"NEEDS_CLARIFICATION={len(needs_clarification)}, DEFERRED={len(deferred)}"
    )
    if dry_run:
        return 0

    newly_embedded = 0
    async with AsyncSessionLocal() as db:
        # 1. Update PostgreSQL statuses
        for r in to_approve:
            cid = r["claim_id"].strip()
            await db.execute(
                text("UPDATE claims SET status = 'verified' WHERE id = :cid AND organization_id = :oid"),
                {"cid": uuid.UUID(cid), "oid": org_id},
            )
            cmeta = pinned_map[cid]
            cmeta["db_status"] = "verified"
            cmeta["status"] = "VERIFIED"
            cmeta["synthesis_eligible"] = True
            cmeta["review_status"] = "APPROVED"
            cmeta["reviewer"] = r["reviewer"].strip()
            cmeta["review_reason"] = r["reason"].strip()
            cmeta["reviewed_at"] = r.get("reviewed_at") or datetime.now(timezone.utc).isoformat()

        for r in to_reject:
            cid = r["claim_id"].strip()
            await db.execute(
                text("UPDATE claims SET status = 'rejected' WHERE id = :cid AND organization_id = :oid"),
                {"cid": uuid.UUID(cid), "oid": org_id},
            )
            cmeta = pinned_map[cid]
            cmeta["db_status"] = "rejected"
            cmeta["status"] = "REJECTED"
            cmeta["synthesis_eligible"] = False
            cmeta["review_status"] = "REJECTED"
            cmeta["reviewer"] = r["reviewer"].strip()
            cmeta["review_reason"] = r["reason"].strip()
            cmeta["reviewed_at"] = r.get("reviewed_at") or datetime.now(timezone.utc).isoformat()

        await db.commit()

        # 2. Backfill embeddings ONLY for newly approved claims missing embeddings
        if to_approve:
            approved_uuids = [uuid.UUID(r["claim_id"].strip()) for r in to_approve]
            missing_rows = (
                await db.execute(
                    text(
                        "SELECT id::text, claim_text FROM claims "
                        "WHERE organization_id = :oid AND status = 'verified' "
                        "AND embedding IS NULL AND id = ANY(:ids)"
                    ),
                    {"oid": org_id, "ids": approved_uuids},
                )
            ).fetchall()

            if missing_rows:
                provider = get_llm_provider()
                emb_model = getattr(provider, "emb_model", getattr(provider, "embedding_model", "nomic-embed-text"))
                vectors = await provider.get_embeddings([mr[1] for mr in missing_rows])
                src = getattr(provider, "last_embedding_source", "unknown")
                if src == "hash_fallback":
                    raise RuntimeError("Embedding provider fell back to hash_fallback; aborting backfill.")
                for (mcid, _), vec in zip(missing_rows, vectors):
                    if not vec or not any(float(x) != 0.0 for x in vec):
                        raise RuntimeError(f"Invalid embedding vector for {mcid}")
                    await db.execute(
                        text(
                            "UPDATE claims SET embedding = CAST(:emb AS jsonb), "
                            "embedding_model = :model, embedding_dim = :dim "
                            "WHERE id = :cid AND organization_id = :oid"
                        ),
                        {"emb": json.dumps(vec), "model": emb_model, "dim": len(vec), "cid": uuid.UUID(mcid), "oid": org_id},
                    )
                    newly_embedded += 1
                await db.commit()

        # 3. Verify zero DB/JSON mismatches and zero missing embeddings on verified claims
        db_rows = (
            await db.execute(
                text("SELECT id::text, status::text, (embedding IS NOT NULL) FROM claims WHERE organization_id = :oid"),
                {"oid": org_id},
            )
        ).fetchall()

    PINNED_PATH.write_text(json.dumps(pinned, indent=2), encoding="utf-8")

    db_map = {r[0]: (r[1], bool(r[2])) for r in db_rows}
    mismatches = 0
    missing_emb = 0
    for c in pinned:
        cid = c["claim_id"]
        db_st, has_emb = db_map.get(cid, ("MISSING", False))
        p_st = str(c.get("db_status") or "").lower()
        if db_st != p_st:
            mismatches += 1
        if db_st == "verified" and not has_emb:
            missing_emb += 1

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "approved": len(to_approve),
        "rejected": len(to_reject),
        "needs_clarification": len(needs_clarification),
        "deferred": len(deferred),
        "newly_embedded": newly_embedded,
        "db_json_mismatches": mismatches,
        "verified_missing_embeddings": missing_emb,
        "db_status_counts": dict(Counter(r[1] for r in db_rows)),
    }
    BATCH_REPORT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("[REPORT]", json.dumps(report, indent=2))
    return 0 if (mismatches == 0 and missing_emb == 0) else 2


def main() -> None:
    parser = argparse.ArgumentParser(description="Apply explicit claim review decisions.")
    parser.add_argument("--org-id", type=str, default=str(DEFAULT_ORG_ID))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    sys.exit(asyncio.run(apply_decisions(uuid.UUID(args.org_id), args.dry_run)))


if __name__ == "__main__":
    main()
