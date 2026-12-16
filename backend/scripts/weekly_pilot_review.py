"""Weekly internal-pilot review report generator and SME-labeled golden-split exporter."""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

DEFAULT_QUEUE = REPO_ROOT / "evaluation" / "pilot_questions" / "pilot_questions_queue.jsonl"
DEFAULT_REPORT_DIR = REPO_ROOT / "evaluation" / "reports"
NEGATIVE_FEEDBACK = {"incorrect", "incomplete", "wrong_source", "should_have_abstained", "should_have_answered"}


async def _fetch_claim_backlog(org_id: str | None) -> int:
    from sqlalchemy import text
    from app.db.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        if org_id:
            res = await db.execute(
                text("SELECT COUNT(*) FROM claims WHERE status = 'candidate' AND organization_id::text = :oid"),
                {"oid": org_id},
            )
        else:
            res = await db.execute(text("SELECT COUNT(*) FROM claims WHERE status = 'candidate'"))
        return int(res.scalar() or 0)


def load_queue(queue_path: Path) -> List[Dict[str, Any]]:
    if not queue_path.exists():
        return []
    items: List[Dict[str, Any]] = []
    for line in queue_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            items.append(json.loads(line))
    return items


def build_weekly_review(
    items: List[Dict[str, Any]],
    claim_backlog: int = 0,
    sample_pct: float = 0.15,
    seed: int = 42,
) -> Dict[str, Any]:
    negative_fb = [i for i in items if (i.get("user_feedback") or "").lower() in NEGATIVE_FEEDBACK]
    partial_or_low = [i for i in items if (i.get("agent_status") or "").upper() in {"PARTIAL", "PARTIALLY_GROUNDED"}]
    conflicts = [i for i in items if (i.get("agent_status") or "").upper() == "DISPUTED"]
    abstentions = [i for i in items if (i.get("agent_status") or "").upper() == "ABSTAINED"]
    errors = [i for i in items if (i.get("agent_status") or "").upper() in {"ERROR_TIMEOUT", "ERROR_PROVIDER"}]
    answered = [i for i in items if (i.get("agent_status") or "").upper() in {"ANSWERED", "VERIFIED"}]
    labeled = [i for i in items if (i.get("label_status") or "").upper() == "LABELED"]

    rng = random.Random(seed)
    sample_n = max(1, int(round(len(answered) * sample_pct))) if answered else 0
    answered_sample = rng.sample(answered, min(sample_n, len(answered))) if answered else []

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_queue_items": len(items),
        "labeled_items": len(labeled),
        "pending_sme_label": len(items) - len(labeled),
        "claim_review_backlog": claim_backlog,
        "counts": {
            "negative_feedback": len(negative_fb),
            "partial_or_low_confidence": len(partial_or_low),
            "conflicts_disputed": len(conflicts),
            "abstentions": len(abstentions),
            "timeouts_and_provider_errors": len(errors),
            "answered_total": len(answered),
            "answered_random_sample": len(answered_sample),
        },
        "review_buckets": {
            "negative_feedback": negative_fb,
            "partial_or_low_confidence": partial_or_low,
            "conflicts_disputed": conflicts,
            "abstentions": abstentions,
            "timeouts_and_provider_errors": errors,
            "answered_random_sample": answered_sample,
        },
    }


def export_labeled_golden_split(
    items: List[Dict[str, Any]],
    out_file: Path,
    org_id: str = "e7a10000-0000-4000-8000-000000000010",
    workspace_id: str = "microsoft_llm_v1",
) -> int:
    labeled = [i for i in items if (i.get("label_status") or "").upper() == "LABELED" and i.get("expected_status")]
    out_file.parent.mkdir(parents=True, exist_ok=True)
    with out_file.open("w", encoding="utf-8") as f:
        for item in labeled:
            case = {
                "case_id": item["question_id"],
                "corpus_version": workspace_id,
                "organization_id": item.get("organization_id") or org_id,
                "workspace_id": item.get("workspace_id") or workspace_id,
                "category": "Pilot real-user",
                "question": item["question"],
                "expected_status": item["expected_status"],
                "expected_intent": "LOOKUP",
                "expected_decision": "NOT_ESTABLISHED" if item["expected_status"] == "ABSTAINED" else None,
                "expected_claim_ids": item.get("expected_claim_ids") or [],
                "must_cite_claim_ids": [],
                "must_not_cite_claim_ids": [],
                "required_facts": item.get("required_facts") or [],
                "forbidden_facts": item.get("forbidden_facts") or [],
                "expected_conditions": item.get("expected_conditions") or [],
                "expected_conflict_state": "NONE",
            }
            f.write(json.dumps(case) + "\n")
    return len(labeled)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate weekly pilot review report and export SME-labeled split.")
    parser.add_argument("--queue", type=str, default=str(DEFAULT_QUEUE), help="Path to pilot_questions_queue.jsonl")
    parser.add_argument("--org-id", type=str, default="e7a10000-0000-4000-8000-000000000010", help="Org UUID for backlog query")
    parser.add_argument("--report-prefix", type=str, default="weekly_pilot_review_", help="Output report prefix")
    parser.add_argument("--export-golden", type=str, default=None, help="Optional output .jsonl path for LABELED items")
    args = parser.parse_args()

    items = load_queue(Path(args.queue))
    backlog = asyncio.run(_fetch_claim_backlog(args.org_id))
    report = build_weekly_review(items, claim_backlog=backlog)

    DEFAULT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    json_path = DEFAULT_REPORT_DIR / f"{args.report_prefix}report.json"
    md_path = DEFAULT_REPORT_DIR / f"{args.report_prefix}report.md"
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    c = report["counts"]
    md_lines = [
        "# Weekly Internal Pilot Review",
        f"- **Generated at:** `{report['generated_at']}`",
        f"- **Total queue items:** {report['total_queue_items']} (Labeled: {report['labeled_items']}, Pending SME: {report['pending_sme_label']})",
        f"- **Claim review backlog (`candidate`):** {report['claim_review_backlog']}",
        "",
        "## Review Buckets",
        f"- **Negative feedback:** {c['negative_feedback']}",
        f"- **Partial / low confidence:** {c['partial_or_low_confidence']}",
        f"- **Conflicts (`DISPUTED`):** {c['conflicts_disputed']}",
        f"- **Abstentions:** {c['abstentions']}",
        f"- **Timeouts / provider errors:** {c['timeouts_and_provider_errors']}",
        f"- **Answered (15% random sample):** {c['answered_random_sample']} / {c['answered_total']}",
    ]
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    print(f"Wrote {json_path} and {md_path} (queue={len(items)}, backlog={backlog})")

    if args.export_golden:
        exported = export_labeled_golden_split(items, Path(args.export_golden), org_id=args.org_id)
        print(f"Exported {exported} SME-labeled cases to {args.export_golden}")


if __name__ == "__main__":
    main()
