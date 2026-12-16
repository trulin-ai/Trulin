"""Chunked ingestion for the 294-page GSA Commercial Supplier Agreement PDF."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Set

from pypdf import PdfReader, PdfWriter

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from scripts.ingest_microsoft_llm_v1 import (  # noqa: E402
    CHECKPOINT_PATH,
    CLAIMS_PINNED_PATH,
    CORPUS_ROOT,
    CORPUS_VERSION,
    LLM_ORG_ID,
    LLM_ORG_NAME,
    LLM_WORKSPACE_ID,
    MANIFEST_PATH,
    OUT_DIR,
    ensure_llm_org_and_doc,
    norm_ws,
    slugify_doc_id,
    validate_candidate,
)

GSA_REL_PATH = "Contracts/mcaps-MSFT-GSA-Commercial-Supplier-Agreement-Terms.pdf"
GSA_CHECKPOINT_PATH = OUT_DIR / "gsa_checkpoint.json"


def _build_chunk_pdf_bytes(reader: PdfReader, start_idx: int, end_idx: int) -> tuple[bytes, str]:
    writer = PdfWriter()
    texts: List[str] = []
    for p_idx in range(start_idx, end_idx):
        page = reader.pages[p_idx]
        writer.add_page(page)
        texts.append(page.extract_text() or "")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue(), "\n".join(texts)


async def run_gsa_chunked(
    chunk_size: int = 15,
    chunk_timeout: float = 180.0,
    max_retries: int = 2,
    resume: bool = True,
    max_chunks: int | None = None,
) -> None:
    from sqlalchemy import text
    from app.db.database import AsyncSessionLocal
    from app.extraction.unified_pipeline import UnifiedExtractionPipeline, UnifiedPipelineOptions

    fpath = CORPUS_ROOT / GSA_REL_PATH
    if not fpath.exists():
        raise FileNotFoundError(f"GSA PDF not found: {fpath}")

    raw_bytes = fpath.read_bytes()
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    doc_id = slugify_doc_id(GSA_REL_PATH)
    source_id = uuid.uuid5(uuid.NAMESPACE_URL, f"trulin-llm-v1:{GSA_REL_PATH}")

    reader = PdfReader(str(fpath))
    total_pages = len(reader.pages)
    ranges = [(s, min(s + chunk_size, total_pages)) for s in range(0, total_pages, chunk_size)]
    if max_chunks is not None:
        ranges = ranges[:max_chunks]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    gsa_ckpt: Dict[str, Any] = {"completed_chunks": {}, "failed_chunks": {}}
    if resume and GSA_CHECKPOINT_PATH.exists():
        gsa_ckpt = json.loads(GSA_CHECKPOINT_PATH.read_text(encoding="utf-8"))

    async with AsyncSessionLocal() as db_session:
        doc_ver_id = await ensure_llm_org_and_doc(
            db_session, source_id, doc_id, fpath.stem, fpath.name, sha256[:64]
        )
        await db_session.commit()

    total_extracted = total_span_ok = total_valid = total_quarantined = 0

    for idx, (start_idx, end_idx) in enumerate(ranges, 1):
        chunk_key = f"pages_{start_idx + 1}_{end_idx}"
        if resume and chunk_key in gsa_ckpt.get("completed_chunks", {}):
            prev = gsa_ckpt["completed_chunks"][chunk_key]
            total_extracted += prev.get("extracted", 0)
            total_span_ok += prev.get("span_valid", 0)
            print(f"[{idx}/{len(ranges)}] RESUME_SKIP {chunk_key}", flush=True)
            continue

        chunk_bytes, chunk_text = _build_chunk_pdf_bytes(reader, start_idx, end_idx)
        norm_source = norm_ws(chunk_text)
        last_err: str | None = None

        for attempt in range(1, max_retries + 2):
            try:
                print(f"[{idx}/{len(ranges)}] EXTRACTING {chunk_key} (attempt {attempt}) ...", flush=True)
                async with AsyncSessionLocal() as db_session:
                    opts = UnifiedPipelineOptions(
                        organization_id=LLM_ORG_ID,
                        source_id=source_id,
                        document_type="policy",
                        doc_title=fpath.stem,
                        external_id=doc_id,
                        persist_to_db=True,
                        document_version_id=doc_ver_id,
                    )
                    res = await asyncio.wait_for(
                        UnifiedExtractionPipeline.execute(
                            filename=f"{fpath.stem}_{chunk_key}.pdf",
                            raw_bytes=chunk_bytes,
                            options=opts,
                            db_session=db_session,
                        ),
                        timeout=chunk_timeout,
                    )
                    await db_session.commit()

                seen_spans: Set[str] = set()
                c_valid = c_quar = c_span_ok = 0
                for cand in res.candidates:
                    ok, reasons = validate_candidate(cand, norm_source)
                    if "invalid_evidence_span" not in reasons:
                        c_span_ok += 1
                    sk = norm_ws(cand.claim_text or "")
                    if sk in seen_spans:
                        ok = False
                    seen_spans.add(sk)
                    if ok:
                        c_valid += 1
                    else:
                        c_quar += 1

                total_extracted += len(res.candidates)
                total_span_ok += c_span_ok
                total_valid += c_valid
                total_quarantined += c_quar
                gsa_ckpt["completed_chunks"][chunk_key] = {
                    "extracted": len(res.candidates),
                    "span_valid": c_span_ok,
                    "valid": c_valid,
                    "quarantined": c_quar,
                }
                gsa_ckpt.get("failed_chunks", {}).pop(chunk_key, None)
                last_err = None
                break
            except Exception as e:
                last_err = f"{type(e).__name__}: {e}"
                print(f"  [WARN] {chunk_key} attempt {attempt} failed: {last_err}", flush=True)
                if attempt <= max_retries:
                    await asyncio.sleep(2 ** attempt)

        if last_err is not None:
            gsa_ckpt.setdefault("failed_chunks", {})[chunk_key] = last_err
        GSA_CHECKPOINT_PATH.write_text(json.dumps(gsa_ckpt, indent=2), encoding="utf-8")

    # Sync PostgreSQL GSA claims into claims_pinned.json & manifest.json
    async with AsyncSessionLocal() as db_session:
        db_rows = (
            await db_session.execute(
                text(
                    "SELECT id::text, claim_text, status::text "
                    "FROM claims WHERE organization_id = :oid AND document_version_id = :dvid"
                ),
                {"oid": LLM_ORG_ID, "dvid": doc_ver_id},
            )
        ).fetchall()

    pinned_claims: List[Dict[str, Any]] = []
    if CLAIMS_PINNED_PATH.exists():
        pinned_claims = json.loads(CLAIMS_PINNED_PATH.read_text(encoding="utf-8"))
    pinned_claims = [c for c in pinned_claims if c.get("document_id") != doc_id]

    for cid_uuid, ctext, st in db_rows:
        ext_key = f"cl_{hashlib.sha256(f'{doc_id}:{ctext}'.encode('utf-8')).hexdigest()[:10]}"
        pinned_claims.append({
            "claim_id": cid_uuid,
            "extraction_key": ext_key,
            "document_id": doc_id,
            "document_version_id": str(doc_ver_id),
            "document_title": fpath.stem,
            "category": fpath.parent.name,
            "claim_text": ctext,
            "modality": "UNSPECIFIED",
            "status": "VERIFIED" if str(st).lower() == "verified" else "REVIEW",
            "db_status": str(st).lower(),
            "synthesis_eligible": str(st).lower() == "verified",
            "review_required": str(st).lower() != "verified",
            "document_version": CORPUS_VERSION,
        })
    CLAIMS_PINNED_PATH.write_text(json.dumps(pinned_claims, indent=2), encoding="utf-8")

    doc_entry = {
        "document_id": doc_id,
        "title": fpath.stem,
        "relative_path": GSA_REL_PATH,
        "category": fpath.parent.name,
        "sha256": f"sha256:{sha256}",
        "page_count": total_pages,
        "paragraph_count": None,
        "ingestion_mode": "gsa_chunked_llm_validated",
        "status": "PERSISTED",
        "claims_extracted": total_extracted,
        "claims_valid": total_valid,
        "claims_quarantined": total_quarantined,
        "claims_persisted": len(db_rows),
        "error": None,
        "document_version_id": str(doc_ver_id),
        "span_valid_count": total_span_ok,
    }

    if CHECKPOINT_PATH.exists():
        ckpt = json.loads(CHECKPOINT_PATH.read_text(encoding="utf-8"))
        ckpt.setdefault("completed", {})[GSA_REL_PATH] = doc_entry
        CHECKPOINT_PATH.write_text(json.dumps(ckpt, indent=2), encoding="utf-8")

    if MANIFEST_PATH.exists():
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        docs = [d for d in manifest.get("documents", []) if d.get("relative_path") != GSA_REL_PATH]
        docs.append(doc_entry)
        manifest["documents"] = docs
        manifest["total_documents"] = len(docs)
        manifest["total_pinned_claims"] = len(pinned_claims)
        manifest["generated_at"] = datetime.now(timezone.utc).isoformat()
        MANIFEST_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    print(
        f"\nDone GSA Chunked Track: chunks={len(ranges)}, persisted={len(db_rows)} claims, "
        f"span_valid={total_span_ok}/{total_extracted}, total_pinned={len(pinned_claims)}",
        flush=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Chunked ingestion for 294-page GSA PDF.")
    parser.add_argument("--chunk-size", type=int, default=15, help="Pages per chunk")
    parser.add_argument("--chunk-timeout", type=float, default=180.0, help="Timeout per chunk in seconds")
    parser.add_argument("--max-retries", type=int, default=2, help="Retries per chunk")
    parser.add_argument("--no-resume", action="store_true", help="Ignore existing gsa_checkpoint.json")
    parser.add_argument("--max-chunks", type=int, default=None, help="Optional cap on number of chunks")
    args = parser.parse_args()
    asyncio.run(
        run_gsa_chunked(
            chunk_size=args.chunk_size,
            chunk_timeout=args.chunk_timeout,
            max_retries=args.max_retries,
            resume=not args.no_resume,
            max_chunks=args.max_chunks,
        )
    )


if __name__ == "__main__":
    main()
