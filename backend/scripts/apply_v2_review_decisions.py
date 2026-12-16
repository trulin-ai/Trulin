"""
Apply explicitly reviewed claim decisions to `microsoft_llm_v2_taxonomy`.

Updates PostgreSQL (`claims.status = 'verified'` or `'rejected'`) for
`e7a10000-0000-4000-8000-000000000020` and syncs
`evaluation/corpus/microsoft_llm_v2_taxonomy/claims_pinned.json`.

Usage:
  python backend/scripts/apply_v2_review_decisions.py --decisions evaluation/corpus/microsoft_llm_v2_taxonomy/priority_review_decisions.json [--dry-run]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.database import AsyncSessionLocal  # noqa: E402

V2_ORG_ID = uuid.UUID("e7a10000-0000-4000-8000-000000000020")
V2_PINNED_PATH = REPO_ROOT / "evaluation" / "corpus" / "microsoft_llm_v2_taxonomy" / "claims_pinned.json"


async def apply_decisions(decisions_path: Path, dry_run: bool) -> int:
    payload = json.loads(decisions_path.read_text(encoding="utf-8"))
    items: List[Dict[str, Any]] = payload.get("decisions", [])
    pinned: List[Dict[str, Any]] = json.loads(V2_PINNED_PATH.read_text(encoding="utf-8"))
    pinned_map: Dict[str, Dict[str, Any]] = {c["claim_id"]: c for c in pinned}

    to_approve: List[Dict[str, Any]] = []
    to_reject: List[Dict[str, Any]] = []
    errors: List[str] = []

    for idx, item in enumerate(items):
        cid = str(item.get("claim_id") or "").strip()
        dec = str(item.get("decision") or "").strip().upper()
        rev = str(item.get("reviewer") or "").strip()
        rsn = str(item.get("reason") or "").strip()

        if cid not in pinned_map:
            errors.append(f"Item {idx}: unknown v2 claim_id {cid}")
            continue
        if dec not in ("APPROVED", "REJECTED", "DEFERRED"):
            errors.append(f"Item {idx} ({cid}): invalid decision {dec}")
            continue
        if dec in ("APPROVED", "REJECTED") and (not rev or not rsn):
            errors.append(f"Item {idx} ({cid}): {dec} requires reviewer and reason")
            continue
        if dec == "APPROVED":
            to_approve.append(item)
        elif dec == "REJECTED":
            to_reject.append(item)

    if errors:
        print("[FAIL] Validation errors:")
        for e in errors[:20]:
            print(" ", e)
        return 1

    print(f"[PLAN] APPROVED={len(to_approve)}, REJECTED={len(to_reject)}")
    if dry_run:
        return 0

    now_iso = datetime.now(timezone.utc).isoformat()
    approve_ids = [item["claim_id"] for item in to_approve]
    reject_ids = [item["claim_id"] for item in to_reject]

    async with AsyncSessionLocal() as session:
        if approve_ids:
            await session.execute(
                text(
                    "UPDATE claims SET status = 'verified', updated_at = NOW() "
                    "WHERE organization_id = :oid AND id::text = ANY(:ids)"
                ),
                {"oid": V2_ORG_ID, "ids": approve_ids},
            )
        if reject_ids:
            await session.execute(
                text(
                    "UPDATE claims SET status = 'rejected', updated_at = NOW() "
                    "WHERE organization_id = :oid AND id::text = ANY(:ids)"
                ),
                {"oid": V2_ORG_ID, "ids": reject_ids},
            )
        await session.commit()

        rows = (
            await session.execute(
                text("SELECT id::text, status::text FROM claims WHERE organization_id = :oid"),
                {"oid": V2_ORG_ID},
            )
        ).fetchall()
    db_status_map = {r[0]: str(r[1]).lower() for r in rows}

    item_by_id = {item["claim_id"]: item for item in items}
    for c in pinned:
        cid = c["claim_id"]
        if cid in item_by_id:
            dec = item_by_id[cid]["decision"].upper()
            if dec == "APPROVED":
                c["status"] = "APPROVED"
                c["db_status"] = "verified"
                c["synthesis_eligible"] = True
                c["review_required"] = False
                c["reviewed_by"] = item_by_id[cid]["reviewer"]
                c["review_decision_reason"] = item_by_id[cid]["reason"]
                c["reviewed_at"] = now_iso
            elif dec == "REJECTED":
                c["status"] = "REJECTED"
                c["db_status"] = "rejected"
                c["synthesis_eligible"] = False
                c["review_required"] = False
                c["reviewed_by"] = item_by_id[cid]["reviewer"]
                c["review_decision_reason"] = item_by_id[cid]["reason"]
                c["reviewed_at"] = now_iso

    V2_PINNED_PATH.write_text(json.dumps(pinned, indent=2), encoding="utf-8")

    mismatches = [
        c["claim_id"]
        for c in pinned
        if c["claim_id"] in db_status_map and str(c.get("db_status") or "").lower() != db_status_map[c["claim_id"]]
    ]
    if mismatches:
        print(f"[FAIL] DB/JSON status mismatches: {len(mismatches)}")
        return 1

    print(f"[OK] Applied APPROVED={len(approve_ids)}, REJECTED={len(reject_ids)}; DB/JSON mismatches=0")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Apply reviewed decisions to microsoft_llm_v2_taxonomy.")
    parser.add_argument("--decisions", type=str, required=True, help="Path to decisions JSON")
    parser.add_argument("--dry-run", action="store_true", help="Validate without modifying DB/JSON")
    args = parser.parse_args()
    sys.exit(asyncio.run(apply_decisions(Path(args.decisions), args.dry_run)))


if __name__ == "__main__":
    main()
