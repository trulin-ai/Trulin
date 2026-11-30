"""
Prepare the isolated Microsoft evaluation corpus:
1. Scans B:\\Trulin\\research\\validation_50\\raw_documents\\Microsoft (all 40 files).
2. Computes SHA-256 hashes, page/paragraph counts, and pinned document IDs/versions.
3. Optionally creates/uses the dedicated 'Trulin Evaluation' organization & workspace in PostgreSQL
   and persists extracted claims via UnifiedExtractionPipeline.
4. Exports:
   - evaluation/corpus/microsoft/manifest.json
   - evaluation/corpus/microsoft/claims_pinned.json

Usage:
  python backend/scripts/prepare_microsoft_evaluation_corpus.py [--persist-db] [--limit N]
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import docx
try:
    import fitz
except ImportError:
    fitz = None
from pypdf import PdfReader

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.extraction.unified_pipeline import UnifiedExtractionPipeline, UnifiedPipelineOptions

CORPUS_ROOT = REPO_ROOT / "research" / "validation_50" / "raw_documents" / "Microsoft"
EVAL_CORPUS_DIR = REPO_ROOT / "evaluation" / "corpus" / "microsoft"
MANIFEST_PATH = EVAL_CORPUS_DIR / "manifest.json"
CLAIMS_PINNED_PATH = EVAL_CORPUS_DIR / "claims_pinned.json"

EVAL_ORG_ID = uuid.UUID("e7a10000-0000-4000-8000-000000000001")
EVAL_ORG_NAME = "Trulin Evaluation"
EVAL_WORKSPACE_ID = "microsoft_evaluation"
CORPUS_VERSION = "2026-11-30"


def slugify_doc_id(rel_path: str) -> str:
    stem = Path(rel_path).stem.lower()
    slug = re.sub(r"[^a-z0-9]+", "_", stem).strip("_")
    short_hash = hashlib.sha256(rel_path.encode("utf-8")).hexdigest()[:6]
    return f"doc_{slug[:42]}_{short_hash}"


def inspect_file_metadata(full_path: Path) -> Dict[str, Any]:
    raw_bytes = full_path.read_bytes()
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    ext = full_path.suffix.lower()
    page_count: Optional[int] = None
    paragraph_count: Optional[int] = None
    is_protected_placeholder = False

    if ext == ".pdf":
        try:
            if fitz is not None:
                doc = fitz.open(full_path)
                page_count = len(doc)
                if page_count == 1:
                    txt = doc[0].get_text("text") or ""
                    if "This PDF file is protected" in txt or "This PDF Document has been protected" in txt:
                        is_protected_placeholder = True
            else:
                reader = PdfReader(str(full_path))
                page_count = len(reader.pages)
                if page_count == 1:
                    txt = reader.pages[0].extract_text() or ""
                    if "This PDF file is protected" in txt or "This PDF Document has been protected" in txt:
                        is_protected_placeholder = True
        except Exception:
            page_count = 0
    elif ext == ".docx":
        try:
            d = docx.Document(full_path)
            paragraph_count = len([p for p in d.paragraphs if p.text.strip()])
        except Exception:
            paragraph_count = 0

    return {
        "raw_bytes": raw_bytes,
        "source_hash": f"sha256:{sha256}",
        "size_bytes": len(raw_bytes),
        "page_count": page_count,
        "paragraph_count": paragraph_count,
        "is_protected_placeholder": is_protected_placeholder,
    }


async def ensure_eval_organization() -> None:
    from sqlalchemy import text
    from app.db.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        res = await session.execute(
            text("SELECT id FROM organizations WHERE id = :oid"),
            {"oid": EVAL_ORG_ID},
        )
        if not res.fetchone():
            await session.execute(
                text(
                    "INSERT INTO organizations (id, name, slug, created_at, updated_at) "
                    "VALUES (:oid, :name, :slug, NOW(), NOW()) ON CONFLICT DO NOTHING"
                ),
                {"oid": EVAL_ORG_ID, "name": EVAL_ORG_NAME, "slug": "trulin-evaluation"},
            )
            await session.commit()


async def ensure_document_version(
    session: Any,
    organization_id: uuid.UUID,
    source_id: uuid.UUID,
    doc_id: str,
    title: str,
    filename: str,
    source_hash: str,
    workspace_id: str,
) -> uuid.UUID:
    from app.db.models.data_source import DataSource
    from app.db.models.document import Document
    from app.db.models.document_version import DocumentVersion

    ds = await session.get(DataSource, source_id)
    if not ds:
        ds = DataSource(
            id=source_id,
            organization_id=organization_id,
            source_type="upload",
            external_id=doc_id,
            name=f"Eval: {filename[:100]}",
        )
        session.add(ds)
        await session.flush()

    raw_hash = source_hash.removeprefix("sha256:")[:64]

    doc_uuid = uuid.uuid5(uuid.NAMESPACE_URL, f"trulin-eval-doc:{doc_id}")
    doc = await session.get(Document, doc_uuid)
    if not doc:
        doc = Document(
            id=doc_uuid,
            organization_id=organization_id,
            source_id=source_id,
            external_id=doc_id,
            title=title[:250],
            document_type="policy",
            content_hash=raw_hash,
        )
        session.add(doc)
        await session.flush()

    ver_uuid = uuid.uuid5(uuid.NAMESPACE_URL, f"trulin-eval-ver:{doc_id}:{CORPUS_VERSION}")
    ver = await session.get(DocumentVersion, ver_uuid)
    if not ver:
        ver = DocumentVersion(
            id=ver_uuid,
            document_id=doc_uuid,
            version_number=1,
            content_hash=raw_hash,
        )
        session.add(ver)
        await session.flush()

    await session.commit()
    return ver_uuid


async def process_corpus(
    persist_db: bool = False,
    limit: Optional[int] = None,
    max_pages: int = 60,
    deterministic_only: bool = False,
) -> None:
    EVAL_CORPUS_DIR.mkdir(parents=True, exist_ok=True)

    # Fast-fail Ollama if deterministic_only or local server is not running
    ollama_offline = deterministic_only
    if not ollama_offline:
        try:
            import httpx
            with httpx.Client(timeout=0.5) as hc:
                hc.get("http://localhost:11434/api/tags")
        except Exception:
            ollama_offline = True

    if ollama_offline:
        from app.llm.ollama_provider import OllamaProvider
        async def _fast_empty_extract(self, *args, **kwargs):
            return {"claims": []}
        async def _fast_empty_chat(self, *args, **kwargs):
            raise RuntimeError("Ollama disabled (--deterministic-only)")
        OllamaProvider.extract_claims = _fast_empty_extract  # type: ignore[method-assign]
        OllamaProvider._chat = _fast_empty_chat  # type: ignore[method-assign]
        print("[INFO] Using deterministic extractors directly (--deterministic-only).", flush=True)

    if persist_db:
        try:
            await ensure_eval_organization()
            print(f"[DB] Ensured test organization '{EVAL_ORG_NAME}' ({EVAL_ORG_ID})")
        except Exception as e:
            print(f"[WARN] Could not ensure DB organization ({e}); continuing with persist_db=False")
            persist_db = False

    all_files = sorted([p for p in CORPUS_ROOT.rglob("*") if p.is_file()])
    if limit:
        all_files = all_files[:limit]

    manifest_docs: List[Dict[str, Any]] = []
    pinned_claims: List[Dict[str, Any]] = []
    now_iso = datetime.now(timezone.utc).isoformat()

    for idx, fpath in enumerate(all_files, 1):
        rel_path = str(fpath.relative_to(CORPUS_ROOT)).replace("\\", "/")
        category = fpath.parent.name
        doc_id = slugify_doc_id(rel_path)
        meta = inspect_file_metadata(fpath)

        print(f"[{idx}/{len(all_files)}] Processing {rel_path} ...", flush=True)

        doc_entry: Dict[str, Any] = {
            "document_id": doc_id,
            "title": fpath.stem,
            "filename": fpath.name,
            "relative_path": rel_path,
            "category": category,
            "version": CORPUS_VERSION,
            "source_hash": meta["source_hash"],
            "size_bytes": meta["size_bytes"],
            "page_count": meta["page_count"],
            "paragraph_count": meta["paragraph_count"],
            "is_protected_placeholder": meta["is_protected_placeholder"],
            "ingested_at": now_iso,
            "persisted_to_db": False,
            "extraction_status": "PENDING",
            "claims_extracted": 0,
            "claims_approved": 0,
            "claims_review": 0,
            "claims_rejected": 0,
        }

        if meta["is_protected_placeholder"]:
            doc_entry["extraction_status"] = "QUARANTINED_PROTECTED_PDF"
            manifest_docs.append(doc_entry)
            continue

        if max_pages and (meta["page_count"] or 0) > max_pages:
            doc_entry["extraction_status"] = f"SKIPPED_LARGE_PDF ({meta['page_count']} pages > {max_pages})"
            manifest_docs.append(doc_entry)
            continue

        try:
            source_id = uuid.uuid5(uuid.NAMESPACE_URL, f"trulin-eval:{rel_path}")
            doc_version_id = None
            db_session = None
            if persist_db:
                from app.db.database import AsyncSessionLocal
                async with AsyncSessionLocal() as db_session:
                    doc_version_id = await ensure_document_version(
                        db_session,
                        EVAL_ORG_ID,
                        source_id,
                        doc_id,
                        fpath.stem,
                        fpath.name,
                        meta["source_hash"],
                        EVAL_WORKSPACE_ID,
                    )
                    opts = UnifiedPipelineOptions(
                        organization_id=EVAL_ORG_ID,
                        source_id=source_id,
                        document_type="policy",
                        doc_title=fpath.stem,
                        external_id=doc_id,
                        persist_to_db=True,
                        document_version_id=doc_version_id,
                    )
                    res = await UnifiedExtractionPipeline.execute(
                        filename=fpath.name,
                        raw_bytes=meta["raw_bytes"],
                        options=opts,
                        db_session=db_session,
                    )
                    await db_session.commit()
            else:
                opts = UnifiedPipelineOptions(
                    organization_id=EVAL_ORG_ID,
                    source_id=source_id,
                    document_type="policy",
                    doc_title=fpath.stem,
                    external_id=doc_id,
                    persist_to_db=False,
                )
                res = await UnifiedExtractionPipeline.execute(
                    filename=fpath.name,
                    raw_bytes=meta["raw_bytes"],
                    options=opts,
                )
            eval_map = {e.candidate_id: e for e in res.evaluations}
            approved = review = rejected = 0

            for cand in res.candidates:
                ev = eval_map.get(cand.candidate_id)
                decision = ev.lifecycle_decision.value if ev else "UNKNOWN"
                dec_upper = str(decision).upper()
                if dec_upper == "APPROVE":
                    approved += 1
                    status = "VERIFIED"
                elif dec_upper == "REVIEW":
                    review += 1
                    status = "REVIEW"
                else:
                    rejected += 1
                    status = "REJECTED"

                cid = f"cl_{hashlib.sha256(f'{doc_id}:{cand.claim_text}'.encode('utf-8')).hexdigest()[:10]}"
                pinned_claims.append({
                    "claim_id": cid,
                    "candidate_id": str(cand.candidate_id),
                    "document_id": doc_id,
                    "document_title": fpath.stem,
                    "category": category,
                    "page": getattr(cand, "page_number", None) or getattr(cand, "page", None),
                    "section": getattr(cand, "section_heading", None),
                    "claim_text": cand.claim_text,
                    "content_role": str(cand.content_role.value if hasattr(cand.content_role, "value") else cand.content_role),
                    "predicate": getattr(cand, "predicate", None),
                    "modality": getattr(cand, "modality", None),
                    "claim_type": getattr(cand, "claim_type", None),
                    "status": status,
                    "lifecycle_decision": decision,
                    "document_version": CORPUS_VERSION,
                })

            doc_entry["persisted_to_db"] = persist_db
            doc_entry["extraction_status"] = "OK"
            doc_entry["claims_extracted"] = len(res.candidates)
            doc_entry["claims_approved"] = approved
            doc_entry["claims_review"] = review
            doc_entry["claims_rejected"] = rejected
        except Exception as e:
            doc_entry["extraction_status"] = f"ERROR: {type(e).__name__}: {e}"

        manifest_docs.append(doc_entry)

    manifest_payload = {
        "corpus_name": "Microsoft Validation Corpus",
        "organization_id": str(EVAL_ORG_ID),
        "organization_name": EVAL_ORG_NAME,
        "workspace_id": EVAL_WORKSPACE_ID,
        "corpus_version": CORPUS_VERSION,
        "generated_at": now_iso,
        "total_documents": len(manifest_docs),
        "total_pinned_claims": len(pinned_claims),
        "documents": manifest_docs,
    }

    MANIFEST_PATH.write_text(json.dumps(manifest_payload, indent=2), encoding="utf-8")
    CLAIMS_PINNED_PATH.write_text(json.dumps(pinned_claims, indent=2), encoding="utf-8")
    print(f"\nDone. Manifest: {MANIFEST_PATH} ({len(manifest_docs)} docs)")
    print(f"Pinned claims: {CLAIMS_PINNED_PATH} ({len(pinned_claims)} claims)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare Microsoft evaluation corpus manifest and pinned claims.")
    parser.add_argument("--persist-db", action="store_true", help="Persist documents/claims into Trulin Evaluation org in DB.")
    parser.add_argument("--limit", type=int, default=None, help="Optional limit on number of files to process.")
    parser.add_argument("--max-pages", type=int, default=60, help="Skip PDFs larger than N pages (0 = no limit).")
    parser.add_argument("--deterministic-only", action="store_true", help="Skip Ollama LLM calls and use deterministic extractors.")
    args = parser.parse_args()
    asyncio.run(process_corpus(
        persist_db=args.persist_db,
        limit=args.limit,
        max_pages=args.max_pages,
        deterministic_only=args.deterministic_only,
    ))


if __name__ == "__main__":
    main()
