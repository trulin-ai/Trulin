"""
Reconcile claim statuses and embeddings between PostgreSQL and `claims_pinned.json`.

Detects:
  - DB verified vs pinned candidate
  - Pinned verified vs DB candidate
  - Missing embeddings on verified claims
  - Claim ID mismatches / duplicates

With `--sync`, updates `claims_pinned.json` to match PostgreSQL's authoritative status.

Usage:
  python backend/scripts/reconcile_claim_status.py --claims-pinned evaluation/corpus/microsoft_llm_v1/claims_pinned.json --organization-id e7a10000-0000-4000-8000-000000000010 [--sync]
"""

import argparse
import asyncio
import json
import sys
import uuid
from collections import Counter
from pathlib import Path
from typing import Dict

from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.database import AsyncSessionLocal


async def reconcile(claims_pinned_path: Path, org_id: uuid.UUID, sync: bool) -> int:
    pinned = json.loads(claims_pinned_path.read_text(encoding="utf-8"))
    id_counts = Counter(c["claim_id"] for c in pinned)
    dup_ids = [cid for cid, cnt in id_counts.items() if cnt > 1]

    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT id::text, status::text, (embedding IS NOT NULL) AS has_emb "
                    "FROM claims WHERE organization_id = :oid"
                ),
                {"oid": org_id},
            )
        ).fetchall()

    db_map: Dict[str, tuple[str, bool]] = {r[0]: (r[1], bool(r[2])) for r in rows}

    db_verified_pinned_cand = []
    pinned_verified_db_cand = []
    missing_in_db = []
    missing_emb_on_verified = []

    for c in pinned:
        cid = c["claim_id"]
        p_st = str(c.get("db_status") or c.get("status") or "").lower()
        if cid not in db_map:
            missing_in_db.append(cid)
            continue
        db_st, has_emb = db_map[cid]
        if db_st == "verified" and not has_emb:
            missing_emb_on_verified.append(cid)
        if db_st == "verified" and p_st != "verified":
            db_verified_pinned_cand.append(cid)
            if sync:
                c["db_status"] = "verified"
                c["status"] = "VERIFIED"
                c["synthesis_eligible"] = True
        elif p_st == "verified" and db_st != "verified":
            pinned_verified_db_cand.append(cid)
            if sync:
                c["db_status"] = db_st
                c["status"] = db_st.upper()
                c["synthesis_eligible"] = False

    if sync and (db_verified_pinned_cand or pinned_verified_db_cand):
        claims_pinned_path.write_text(json.dumps(pinned, indent=2), encoding="utf-8")

    print("=== Claim Status Reconciliation ===")
    print(f"Pinned claims: {len(pinned)} | DB claims: {len(db_map)}")
    print(f"Duplicate claim IDs in pinned: {len(dup_ids)}")
    print(f"Missing in DB: {len(missing_in_db)}")
    print(f"DB verified vs pinned non-verified: {len(db_verified_pinned_cand)}")
    print(f"Pinned verified vs DB non-verified: {len(pinned_verified_db_cand)}")
    print(f"Verified DB claims missing embedding: {len(missing_emb_on_verified)}")
    if sync:
        print("[SYNC] Updated claims_pinned.json to match PostgreSQL.")

    has_issues = bool(dup_ids or missing_in_db or missing_emb_on_verified or (not sync and (db_verified_pinned_cand or pinned_verified_db_cand)))
    return 1 if has_issues else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Reconcile PostgreSQL claims with claims_pinned.json.")
    parser.add_argument("--claims-pinned", type=str, required=True)
    parser.add_argument("--organization-id", type=str, required=True)
    parser.add_argument("--sync", action="store_true", help="Sync claims_pinned.json statuses to match PostgreSQL.")
    args = parser.parse_args()
    code = asyncio.run(reconcile(Path(args.claims_pinned), uuid.UUID(args.organization_id), args.sync))
    sys.exit(code)


if __name__ == "__main__":
    main()
