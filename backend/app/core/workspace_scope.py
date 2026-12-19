"""Workspace visibility after authenticating an active organization membership."""
from collections import Counter
from uuid import UUID
import re


def _valid_members(value: object) -> bool:
    if not isinstance(value, list):
        return False
    try:
        return all(isinstance(item, str) and str(UUID(item)) == item for item in value)
    except ValueError:
        return False


def visible_workspaces(config: object, user_id: UUID) -> dict[str, dict]:
    entries = config.get("workspaces") if isinstance(config, dict) else None
    if not isinstance(entries, list):
        return {}
    candidates = [
        w for w in entries if isinstance(w, dict) and isinstance(w.get("id"), str)
        and re.fullmatch(r"[A-Za-z0-9_-]+", w["id"]) and w["id"] not in ("all", "global")
    ]
    counts = Counter(w["id"] for w in candidates)
    visible = {}
    for workspace in candidates:
        key = workspace["id"]
        if counts[key] != 1:
            continue
        # Existing tenant-wide workspaces omit member_ids. An explicit list narrows access.
        if "member_ids" in workspace:
            members = workspace["member_ids"]
            if not _valid_members(members) or str(user_id) not in members:
                continue
        visible[key] = workspace
    return visible
