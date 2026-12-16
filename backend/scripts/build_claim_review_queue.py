"""
Build a prioritized claim-review queue for unreviewed `candidate` claims in `microsoft_llm_v1`.

Prioritizes by:
  1. Referenced by dev or held-out golden cases (highest priority)
  2. Valid source evidence span (exact substring in source document)
  3. Operative rule / condition / exception / authority modality

Outputs:
  - evaluation/review/claim_review_queue.json
  - evaluation/review/claim_review_queue.csv
"""

import csv
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

import docx
from pypdf import PdfReader

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CORPUS_ROOT = REPO_ROOT / "research" / "validation_50" / "raw_documents" / "Microsoft"
PINNED_PATH = REPO_ROOT / "evaluation" / "corpus" / "microsoft_llm_v1" / "claims_pinned.json"
MANIFEST_PATH = REPO_ROOT / "evaluation" / "corpus" / "microsoft_llm_v1" / "manifest.json"
DEV_DIR = REPO_ROOT / "evaluation" / "golden" / "llm_v1"
HELDOUT_DIR = REPO_ROOT / "evaluation" / "golden" / "llm_v1_heldout"
OUT_JSON = REPO_ROOT / "evaluation" / "review" / "claim_review_queue.json"
OUT_CSV = REPO_ROOT / "evaluation" / "review" / "claim_review_queue.csv"


def norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower()).strip()


def load_source_texts() -> Dict[str, str]:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    texts: Dict[str, str] = {}
    for d in manifest.get("documents", []):
        fpath = CORPUS_ROOT / d["relative_path"]
        if not fpath.exists():
            continue
        if fpath.suffix.lower() == ".pdf":
            reader = PdfReader(str(fpath))
            txt = "\n".join(p.extract_text() or "" for p in reader.pages)
        elif fpath.suffix.lower() == ".docx":
            doc = docx.Document(fpath)
            txt = "\n".join(p.text.strip() for p in doc.paragraphs if p.text.strip())
        else:
            txt = ""
        texts[d["document_id"]] = norm_ws(txt)
    return texts


def collect_golden_refs(folder: Path) -> Set[str]:
    refs: Set[str] = set()
    for gf in folder.glob("*.jsonl"):
        for ln in gf.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            o = json.loads(ln)
            for k in ("expected_claim_ids", "must_cite_claim_ids"):
                refs.update(o.get(k) or [])
    return refs


def main() -> None:
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    claims = json.loads(PINNED_PATH.read_text(encoding="utf-8"))
    dev_refs = collect_golden_refs(DEV_DIR)
    heldout_refs = collect_golden_refs(HELDOUT_DIR)
    source_texts = load_source_texts()

    queue: List[Dict[str, Any]] = []
    for c in claims:
        if str(c.get("db_status") or c.get("status") or "").lower() != "candidate":
            continue
        cid = c["claim_id"]
        ctext = c.get("claim_text") or ""
        src_txt = source_texts.get(c["document_id"], "")
        norm_c = norm_ws(ctext)
        span_valid = bool(norm_c and (norm_c in src_txt or (len(norm_c) > 40 and norm_c[:40] in src_txt)))
        in_dev = cid in dev_refs
        in_heldout = cid in heldout_refs
        is_operative = bool(re.search(r"\b(?:must|shall|may|can|cannot|prohibited|responsible|required)\b", ctext.lower()))
        priority_score = (100 if (in_dev or in_heldout) else 0) + (20 if span_valid else 0) + (10 if is_operative else 0)

        queue.append({
            "claim_id": cid,
            "priority_score": priority_score,
            "golden_impact": "DEV_AND_HELDOUT" if (in_dev and in_heldout) else ("DEV" if in_dev else ("HELDOUT" if in_heldout else "NONE")),
            "document_title": c.get("document_title"),
            "category": c.get("category"),
            "claim_text": ctext,
            "modality": c.get("modality", "UNSPECIFIED"),
            "span_valid": span_valid,
            "is_operative_heuristic": is_operative,
            "decision": "PENDING",
            "reviewer": "",
            "reason": "",
            "reviewed_at": "",
        })

    queue.sort(key=lambda x: (-x["priority_score"], x["document_title"] or ""))
    OUT_JSON.write_text(json.dumps(queue, indent=2), encoding="utf-8")
    with OUT_CSV.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(queue[0].keys()) if queue else ["claim_id"])
        writer.writeheader()
        writer.writerows(queue)
    print(f"Built claim review queue: {len(queue)} candidate claims -> {OUT_CSV}")


if __name__ == "__main__":
    main()
