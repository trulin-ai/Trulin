"""Collect, filter, PII-mask, and deduplicate real-user pilot questions into a restricted labeling queue."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

DEFAULT_OUT = REPO_ROOT / "evaluation" / "pilot_questions" / "pilot_questions_queue.jsonl"

GREETING_OR_FILLER = {
    "hi", "hello", "hey", "thanks", "thank you", "thx", "yes", "no", "ok", "okay", "sure", "bye", "test",
}
SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9]{16,}|bearer\s+[A-Za-z0-9._\-]{16,}|"
    r"(?:password|api_key|apikey|secret|token)\s*[:=]\s*\S+|"
    r"-----BEGIN\s+(?:RSA\s+)?PRIVATE\s+KEY-----)",
    re.IGNORECASE,
)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s.-])?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}\b")
EMP_ID_RE = re.compile(r"\b(?:emp|employee|staff)[-_# ]?\d{4,10}\b", re.IGNORECASE)
ACCOUNT_RE = re.compile(r"\b\d{8,19}\b")


def _normalize_question(q: str) -> str:
    return " ".join((q or "").strip().lower().split())


def _question_id(q: str) -> str:
    return "pq_" + hashlib.sha256(_normalize_question(q).encode("utf-8")).hexdigest()[:12]


def contains_secret(text: str) -> bool:
    return bool(SECRET_RE.search(text or ""))


def mask_pii(text: str) -> str:
    masked = EMAIL_RE.sub("[EMAIL]", text or "")
    masked = PHONE_RE.sub("[PHONE]", masked)
    masked = EMP_ID_RE.sub("[EMP_ID]", masked)
    masked = ACCOUNT_RE.sub("[ACCOUNT_NUM]", masked)
    return masked


def is_noise_message(text: str) -> bool:
    norm = re.sub(r"[!.,?]+$", "", _normalize_question(text))
    if not norm or norm in GREETING_OR_FILLER:
        return True
    words = norm.split()
    if len(words) < 3 and "?" not in (text or ""):
        return True
    return False


async def collect_from_db(org_id: str | None, limit: int) -> List[Dict[str, Any]]:
    from sqlalchemy import text
    from app.db.database import AsyncSessionLocal

    sql = (
        "SELECT m.id::text, m.session_id::text, m.content, s.organization_id::text, s.workspace_id, m.created_at "
        "FROM chat_messages m "
        "JOIN chat_sessions s ON s.id = m.session_id "
        "WHERE m.role = 'user' "
    )
    params: Dict[str, Any] = {"lim": limit}
    if org_id:
        sql += "AND s.organization_id::text = :oid "
        params["oid"] = org_id
    sql += "ORDER BY m.created_at DESC LIMIT :lim"

    items: List[Dict[str, Any]] = []
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(text(sql), params)).fetchall()
        for msg_id, sess_id, content, oid, ws_id, created_at in rows:
            raw_q = str(content or "").strip()
            if not raw_q or is_noise_message(raw_q) or contains_secret(raw_q):
                continue

            # Fetch paired assistant response in the same session
            resp_row = (
                await db.execute(
                    text(
                        "SELECT id::text, metadata_json FROM chat_messages "
                        "WHERE session_id::text = :sid AND role = 'assistant' AND created_at >= :ts "
                        "ORDER BY created_at ASC LIMIT 1"
                    ),
                    {"sid": sess_id, "ts": created_at},
                )
            ).fetchone()

            resp_id: Optional[str] = None
            agent_status: Optional[str] = None
            agent_decision: Optional[str] = None
            cited_claim_ids: List[str] = []
            user_feedback: Optional[str] = None

            if resp_row:
                resp_id = resp_row[0]
                meta = resp_row[1] if isinstance(resp_row[1], dict) else {}
                agent_status = meta.get("answer_status")
                agent_decision = meta.get("decision")
                cited_claim_ids = [
                    str(c.get("claim_id"))
                    for c in (meta.get("citations") or [])
                    if isinstance(c, dict) and c.get("claim_id")
                ]
                user_feedback = meta.get("user_feedback")

            items.append(
                {
                    "question": mask_pii(raw_q),
                    "organization_id": oid,
                    "workspace_id": ws_id or "default",
                    "source": "chat_logs",
                    "captured_at": created_at.isoformat() if created_at else datetime.now(timezone.utc).isoformat(),
                    "response_id": resp_id,
                    "agent_status": agent_status,
                    "agent_decision": agent_decision,
                    "cited_claim_ids": cited_claim_ids,
                    "user_feedback": user_feedback,
                }
            )
    return items


def write_queue(items: List[Dict[str, Any]], out_path: Path, rebuild: bool = False) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    existing: Dict[str, Dict[str, Any]] = {}
    if not rebuild and out_path.exists():
        for line in out_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            existing[obj["question_id"]] = obj

    added = 0
    for item in items:
        raw_q = (item.get("question") or "").strip()
        if not raw_q or is_noise_message(raw_q) or contains_secret(raw_q):
            continue
        q = mask_pii(raw_q)
        qid = _question_id(q)
        if qid in existing:
            continue
        existing[qid] = {
            "question_id": qid,
            "question": q,
            "organization_id": item.get("organization_id"),
            "workspace_id": item.get("workspace_id", "default"),
            "source": item.get("source", "manual"),
            "captured_at": item.get("captured_at") or datetime.now(timezone.utc).isoformat(),
            "response_id": item.get("response_id"),
            "agent_status": item.get("agent_status"),
            "agent_decision": item.get("agent_decision"),
            "cited_claim_ids": item.get("cited_claim_ids") or [],
            "user_feedback": item.get("user_feedback"),
            "label_status": "PENDING_SME_LABEL",
            "expected_status": None,
            "expected_claim_ids": [],
            "reviewer_notes": "",
        }
        added += 1

    with out_path.open("w", encoding="utf-8") as f:
        for obj in existing.values():
            f.write(json.dumps(obj) + "\n")
    try:
        os.chmod(out_path, 0o600)
    except OSError:
        pass
    return added


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect, filter, and PII-mask real pilot user questions.")
    parser.add_argument("--org-id", type=str, default=None, help="Filter by organization UUID")
    parser.add_argument("--limit", type=int, default=500, help="Max chat messages to inspect")
    parser.add_argument("--source-jsonl", type=str, default=None, help="Optional JSONL file with {'question': ...}")
    parser.add_argument("--out", type=str, default=str(DEFAULT_OUT), help="Output queue JSONL path")
    parser.add_argument("--rebuild", action="store_true", help="Rebuild queue from scratch applying latest filters/PII controls")
    args = parser.parse_args()

    items: List[Dict[str, Any]] = []
    if args.source_jsonl:
        for line in Path(args.source_jsonl).read_text(encoding="utf-8").splitlines():
            if line.strip():
                items.append(json.loads(line))
    else:
        items = asyncio.run(collect_from_db(args.org_id, args.limit))

    added = write_queue(items, Path(args.out), rebuild=args.rebuild)
    print(f"Collected {len(items)} filtered questions -> wrote {added} unique items to {args.out}")


if __name__ == "__main__":
    main()
