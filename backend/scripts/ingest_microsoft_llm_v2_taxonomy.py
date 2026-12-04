"""
Isolated Controlled LLM + Taxonomy V2 Ingestion for `microsoft_llm_v2_taxonomy`.

Features:
- Separate isolated organization ('Trulin Evaluation LLM v2 Taxonomy', e7a10000-0000-4000-8000-000000000020)
  so both the deterministic baseline and `microsoft_llm_v1` are never overwritten.
- Explicitly enables `settings.enable_extraction_taxonomy_v2 = True` for this corpus run only.
- Fixes v1 status mapping (`verified`/`active` -> `APPROVED`, `review`/`candidate` -> `REVIEW`, etc.).
- Preserves actual DB/extracted modality and full taxonomy-v2 metadata (`predicate`, `raw_verb`,
  `evidence_text_span`, `review_reason`, `is_ambiguous`, `normalization_history`, `structured_values`).
- Uses normalized `(evidence_text_span, subject, predicate, modality, object)` + 120-char evidence
  fingerprint for duplicate detection.

Usage:
  python backend/scripts/ingest_microsoft_llm_v2_taxonomy.py [--resume] [--batch priority] [--doc-timeout 180] [--max-retries 2]
"""

import argparse
import asyncio
import hashlib
import json
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import docx
from pypdf import PdfReader

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings
from app.extraction.unified_pipeline import UnifiedExtractionPipeline, UnifiedPipelineOptions

CORPUS_ROOT = REPO_ROOT / "research" / "validation_50" / "raw_documents" / "Microsoft"
OUT_DIR = REPO_ROOT / "evaluation" / "corpus" / "microsoft_llm_v2_taxonomy"
MANIFEST_PATH = OUT_DIR / "manifest.json"
CLAIMS_PINNED_PATH = OUT_DIR / "claims_pinned.json"
CHECKPOINT_PATH = OUT_DIR / "checkpoint.json"
EXTRACTION_REPORT_PATH = REPO_ROOT / "evaluation" / "reports" / "extraction_report_llm_v2_taxonomy.json"

LLM_ORG_ID = uuid.UUID("e7a10000-0000-4000-8000-000000000020")
LLM_ORG_NAME = "Trulin Evaluation LLM v2 Taxonomy"
LLM_ORG_SLUG = "trulin-evaluation-llm-v2-taxonomy"
LLM_WORKSPACE_ID = "microsoft_llm_v2_taxonomy"
CORPUS_VERSION = "microsoft_llm_v2_taxonomy"
BASE_CORPUS_VERSION = "microsoft_llm_v1"

PRIORITY_DOCS = [
    "Technical documentation/Microsoft Entra security operations guide - Microsoft Entra _ Microsoft Learn.pdf",
    "Refund and return policies/Microsoft subscription refund policy _ Microsoft Support.pdf",
    "Difficult PDFs/Supplier Security and Privacy Assurance Program - Microsoft Service Assurance _ Microsoft Learn.pdf",
    "Difficult PDFs/MicrosoftProductandServicesDPA(WW)(English)(May2026)(CR).docx",
    "Contracts/Enterprise Agreement.pdf",
    "Contracts/Microsoft Customer Agreement.pdf",
    "Hr Policies/SupplierComm Refresh July 2024 WebVersion.pdf",
    "Invoices or forms/Understand your invoice for your Microsoft MOSA billing account _ Microsoft Learn.pdf",
]

BATCH2_DOCS = [
    "Technical documentation/Microsoft Entra deployment plans - Microsoft Entra _ Microsoft Learn.pdf",
    "Technical documentation/Microsoft Entra operations reference guide - Microsoft Entra _ Microsoft Learn.pdf",
    "Technical documentation/Protect APIs by using Azure Application Gateway and Azure API Management - Azure Architecture Center _ Microsoft Learn.pdf",
    "Technical documentation/Security Copilot in Microsoft Entra _ Microsoft Learn.pdf",
    "Technical documentation/What is Microsoft Entra_ - Microsoft Entra _ Microsoft Learn.pdf",
    "Refund and return policies/Can't get a refund on apps and games from Microsoft Store _ Microsoft Support.pdf",
    "Refund and return policies/Cancel a Microsoft 365 subscription _ Microsoft Support.pdf",
    "Refund and return policies/Check the status of your Microsoft Store return or refund _ Microsoft Support.pdf",
    "Refund and return policies/Get a refund for apps and games purchased from Microsoft Store _ Microsoft Support.pdf",
    "Refund and return policies/Get an exchange or refund on devices bought from Microsoft _ Microsoft Support.pdf",
    "Refund and return policies/How to get a refund on a Microsoft subscription _ Microsoft Support.pdf",
    "Invoices or forms/Download Azure billing invoice - Microsoft Cost Management _ Microsoft Learn.pdf",
    "Invoices or forms/Microsoft volume licensing invoices _ Microsoft Learn.pdf",
    "Invoices or forms/Understand IRS tax forms issued by Microsoft - Marketplace publisher _ Microsoft Learn.pdf",
    "Invoices or forms/View or download your invoice in the Microsoft 365 admin center _ Microsoft Learn.pdf",
    "Invoices or forms/View your Microsoft Store order history _ Microsoft Support.pdf",
]

BATCH3_DOCS = [
    "Contracts/Agreement_for_leasing_or_renting_certain_Microsoft_Software_Products.pdf",
    "Contracts/Checklist Microsoft Customer Agreement Billing Migration - Microsoft Cost Management _ Microsoft Learn.pdf",
    "Contracts/Enterprise Subscription Enrollment (Indirect).pdf",
    "Contracts/Microsoft Business and Services Agreement.pdf",
    "Contracts/Microsoft Partner Agreement (Direct).docx",
    "Contracts/Microsoft Partner Agreement (Indirect).docx",
    "Contracts/Migrate EA to Microsoft Customer Agreement APIs - Azure - Microsoft Cost Management _ Microsoft Learn.pdf",
    "Contracts/Modern-Work-Plan-Comparison-SMB.pdf",
    "Contracts/Set up billing for Microsoft Customer Agreement - Azure - Microsoft Cost Management _ Microsoft Learn.pdf",
    "Contracts/Software Licensing Terms - English _ Microsoft Learn.pdf",
    "Contracts/Transfer Azure product billing ownership to a Microsoft Customer Agreement - Microsoft Cost Management _ Microsoft Learn.pdf",
    "Hr Policies/How-Microsoft-is-reinventing-HR-with-Microsoft-Copilot.pdf",
    "Hr Policies/Privacy in Microsoft Cloud Services.pdf",
]

BATCH_MAP = {
    "priority": PRIORITY_DOCS,
    "batch2": BATCH2_DOCS,
    "batch3": BATCH3_DOCS,
    "all": PRIORITY_DOCS + BATCH2_DOCS + BATCH3_DOCS,
}

VALID_MODALITIES = {
    "MUST", "MUST_NOT", "CANNOT", "CAN", "MAY", "SHOULD", "IS",
    "OBLIGATION", "PROHIBITION", "PERMISSION", "POLICY_FACT", "REQUIRED",
    "PROHIBITED", "PERMITTED", "RECOMMENDED", "UNSPECIFIED",
}

STATUS_MAP = {
    "verified": "APPROVED",
    "active": "APPROVED",
    "review": "REVIEW",
    "candidate": "REVIEW",
    "rejected": "REJECTED",
    "quarantined": "QUARANTINED",
}


def slugify_doc_id(rel_path: str) -> str:
    stem = Path(rel_path).stem.lower()
    slug = re.sub(r"[^a-z0-9]+", "_", stem).strip("_")
    short_hash = hashlib.sha256(rel_path.encode("utf-8")).hexdigest()[:6]
    return f"doc_{slug[:42]}_{short_hash}"


def extract_raw_text(full_path: Path) -> Tuple[str, Optional[int], Optional[int]]:
    ext = full_path.suffix.lower()
    if ext == ".pdf":
        reader = PdfReader(str(full_path))
        pages = [p.extract_text() or "" for p in reader.pages]
        return "\n".join(pages), len(reader.pages), None
    if ext == ".docx":
        d = docx.Document(full_path)
        paras = [p.text.strip() for p in d.paragraphs if p.text.strip()]
        return "\n".join(paras), None, len(paras)
    return "", None, None


def norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower()).strip()


def norm_alnum(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def v2_duplicate_fingerprint(cand: Any) -> Tuple[str, str, str, str, str]:
    span = getattr(cand, "evidence_text_span", None) or getattr(cand, "claim_text", None) or ""
    return (
        norm_alnum(span),
        norm_alnum(getattr(cand, "subject", "") or ""),
        (getattr(cand, "predicate", "") or "").strip().lower(),
        str(getattr(cand, "modality", "UNSPECIFIED") or "UNSPECIFIED").strip().upper(),
        norm_alnum(str(getattr(cand, "object", "") or "")),
    )


def validate_candidate(cand: Any, norm_source: str) -> Tuple[bool, List[str]]:
    reasons: List[str] = []
    ctext = (getattr(cand, "claim_text", None) or "").strip()
    if len(ctext) < 15:
        reasons.append("claim_text_too_short")
    if re.search(r"^(page \d+|\d+\s*$)", ctext.lower()):
        reasons.append("page_footer_fragment")

    span = (getattr(cand, "evidence_text_span", None) or getattr(cand, "evidence_text", None) or ctext).strip()
    norm_span = norm_ws(span)
    span_valid = False
    if norm_span and (norm_span in norm_source or (len(norm_span) > 40 and norm_span[:40] in norm_source)):
        span_valid = True
    if not span_valid:
        reasons.append("invalid_evidence_span")

    raw_mod = getattr(cand, "modality", None)
    mod_val = raw_mod.value if hasattr(raw_mod, "value") else raw_mod
    mod = str(mod_val or "UNSPECIFIED").upper()
    if mod not in VALID_MODALITIES:
        reasons.append(f"unrecognized_modality:{mod}")

    return len(reasons) == 0, reasons


async def ensure_llm_v2_org_and_doc(
    session: Any,
    source_id: uuid.UUID,
    doc_id: str,
    title: str,
    filename: str,
    raw_hash: str,
) -> uuid.UUID:
    from sqlalchemy import text
    from app.db.models.data_source import DataSource
    from app.db.models.document import Document
    from app.db.models.document_version import DocumentVersion

    res = await session.execute(text("SELECT id FROM organizations WHERE id = :oid"), {"oid": LLM_ORG_ID})
    if not res.fetchone():
        await session.execute(
            text(
                "INSERT INTO organizations (id, name, slug, created_at, updated_at) "
                "VALUES (:oid, :name, :slug, NOW(), NOW()) ON CONFLICT DO NOTHING"
            ),
            {"oid": LLM_ORG_ID, "name": LLM_ORG_NAME, "slug": LLM_ORG_SLUG},
        )
        await session.flush()

    ds = await session.get(DataSource, source_id)
    if not ds:
        ds = DataSource(
            id=source_id,
            organization_id=LLM_ORG_ID,
            source_type="upload",
            external_id=f"llm_v2_tax:{doc_id}",
            name=f"LLMv2Tax: {filename[:100]}",
        )
        session.add(ds)
        await session.flush()

    doc_uuid = uuid.uuid5(uuid.NAMESPACE_URL, f"trulin-llm-v2-tax-doc:{doc_id}")
    doc = await session.get(Document, doc_uuid)
    if not doc:
        doc = Document(
            id=doc_uuid,
            organization_id=LLM_ORG_ID,
            source_id=source_id,
            external_id=f"llm_v2_tax:{doc_id}",
            title=title[:250],
            document_type="policy",
            content_hash=raw_hash,
        )
        session.add(doc)
        await session.flush()

    ver_uuid = uuid.uuid5(uuid.NAMESPACE_URL, f"trulin-llm-v2-tax-ver:{doc_id}:{CORPUS_VERSION}")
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


async def run_ingestion(resume: bool, doc_timeout: float, max_retries: int, batch: str = "priority") -> None:
    from sqlalchemy import text
    from app.db.database import AsyncSessionLocal

    # Enable taxonomy v2 ONLY inside this isolated corpus ingestion run
    settings.enable_extraction_taxonomy_v2 = True

    target_docs = BATCH_MAP[batch]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    EXTRACTION_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)

    checkpoint: Dict[str, Any] = {"completed": {}, "failed": {}}
    if resume and CHECKPOINT_PATH.exists():
        checkpoint = json.loads(CHECKPOINT_PATH.read_text(encoding="utf-8"))

    existing_claims: List[Dict[str, Any]] = []
    if resume and CLAIMS_PINNED_PATH.exists():
        existing_claims = json.loads(CLAIMS_PINNED_PATH.read_text(encoding="utf-8"))

    manifest_docs_by_path: Dict[str, Dict[str, Any]] = dict(checkpoint.get("completed", {})) if resume else {}
    pinned_claims: List[Dict[str, Any]] = list(existing_claims)
    total_valid = total_quarantined = total_span_valid = total_extracted = 0

    for idx, rel_path in enumerate(target_docs, 1):
        fpath = CORPUS_ROOT / rel_path
        doc_id = slugify_doc_id(rel_path)

        if resume and rel_path in checkpoint.get("completed", {}):
            print(f"[{idx}/{len(target_docs)}] RESUME_SKIP {rel_path} (already PERSISTED)", flush=True)
            manifest_docs_by_path[rel_path] = checkpoint["completed"][rel_path]
            continue

        raw_bytes = fpath.read_bytes()
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        raw_text, page_count, para_count = extract_raw_text(fpath)
        norm_source = norm_ws(raw_text)

        doc_entry: Dict[str, Any] = {
            "document_id": doc_id,
            "title": fpath.stem,
            "relative_path": rel_path,
            "category": fpath.parent.name,
            "sha256": f"sha256:{sha256}",
            "page_count": page_count,
            "paragraph_count": para_count,
            "ingestion_mode": "llm_taxonomy_v2",
            "status": "PENDING",
            "claims_extracted": 0,
            "claims_valid": 0,
            "claims_quarantined": 0,
            "claims_persisted": 0,
            "error": None,
        }

        last_err: Optional[str] = None
        for attempt in range(1, max_retries + 2):
            doc_entry["status"] = "EXTRACTING"
            print(f"[{idx}/{len(target_docs)}] EXTRACTING (attempt {attempt}) {rel_path} ...", flush=True)
            try:
                source_id = uuid.uuid5(uuid.NAMESPACE_URL, f"trulin-llm-v2-tax:{rel_path}")
                async with AsyncSessionLocal() as db_session:
                    doc_ver_id = await ensure_llm_v2_org_and_doc(
                        db_session, source_id, doc_id, fpath.stem, fpath.name, sha256[:64]
                    )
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
                            filename=fpath.name,
                            raw_bytes=raw_bytes,
                            options=opts,
                            db_session=db_session,
                        ),
                        timeout=doc_timeout,
                    )
                    doc_entry["status"] = "EXTRACTED"

                    # Validate candidates & deduplicate by v2 normalized fingerprint
                    seen_fps: Set[Tuple[str, str, str, str, str]] = set()
                    cand_by_text: Dict[str, Any] = {}
                    valid_count = quarantined_count = span_ok_count = 0
                    for cand in res.candidates:
                        cand_by_text[(cand.claim_text or "").strip()] = cand
                        is_valid, reasons = validate_candidate(cand, norm_source)
                        if "invalid_evidence_span" not in reasons:
                            span_ok_count += 1
                        fp = v2_duplicate_fingerprint(cand)
                        if fp in seen_fps:
                            is_valid = False
                            reasons.append("duplicate_fingerprint")
                        seen_fps.add(fp)
                        if is_valid:
                            valid_count += 1
                        else:
                            quarantined_count += 1

                    await db_session.commit()

                    # Fetch persisted claim metadata from PostgreSQL
                    db_rows = (
                        await db_session.execute(
                            text(
                                "SELECT c.id::text, c.claim_text, c.status::text, "
                                "       c.subject, c.predicate, c.object, c.claim_type, ce.text_span "
                                "FROM claims c "
                                "LEFT JOIN claim_evidence ce ON ce.claim_id = c.id "
                                "WHERE c.organization_id = :oid AND c.document_version_id = :dvid"
                            ),
                            {"oid": LLM_ORG_ID, "dvid": doc_ver_id},
                        )
                    ).fetchall()

                    doc_entry["status"] = "PERSISTED"
                    doc_entry["document_version_id"] = str(doc_ver_id)
                    doc_entry["claims_extracted"] = len(res.candidates)
                    doc_entry["claims_valid"] = valid_count
                    doc_entry["claims_quarantined"] = quarantined_count
                    doc_entry["claims_persisted"] = len(db_rows)
                    doc_entry["span_valid_count"] = span_ok_count

                    total_extracted += len(res.candidates)
                    total_valid += valid_count
                    total_quarantined += quarantined_count
                    total_span_valid += span_ok_count

                    cand_by_spo = {
                        (
                            (getattr(co, "subject", "") or "").strip().lower(),
                            (getattr(co, "predicate", "") or "").strip().lower(),
                            str(getattr(co, "object", "") or "").strip().lower(),
                        ): co
                        for co in res.candidates
                    }

                    pinned_claims = [c for c in pinned_claims if c["document_id"] != doc_id]
                    for cid_uuid, ctext, st, subj, pred, obj, ctype, ev_span in db_rows:
                        st_lower = str(st or "").lower()
                        cand_obj = cand_by_text.get((ctext or "").strip()) or cand_by_spo.get((
                            (subj or "").strip().lower(),
                            (pred or "").strip().lower(),
                            str(obj or "").strip().lower(),
                        ))
                        raw_mod = getattr(cand_obj, "modality", None) if cand_obj else None
                        mod_val = raw_mod.value if hasattr(raw_mod, "value") else raw_mod
                        actual_mod = str(mod_val or "UNSPECIFIED").strip() or "UNSPECIFIED"
                        svals_dict = dict(getattr(cand_obj, "structured_values", None) or {}) if cand_obj else {}
                        raw_verb = svals_dict.get("raw_verb")
                        ev_text = ev_span or (getattr(cand_obj, "evidence_text_span", None) if cand_obj else None) or ctext
                        ev_fp_120 = norm_alnum(ev_text)[:120]
                        mapped_status = STATUS_MAP.get(st_lower, st_lower.upper())
                        synthesis_eligible = st_lower in ("verified", "active")
                        ext_key = f"cl_{hashlib.sha256(f'{doc_id}:{ctext}'.encode('utf-8')).hexdigest()[:10]}"
                        pinned_claims.append({
                            "claim_id": cid_uuid,
                            "extraction_key": ext_key,
                            "document_id": doc_id,
                            "document_version_id": str(doc_ver_id),
                            "document_title": fpath.stem,
                            "category": fpath.parent.name,
                            "claim_text": ctext,
                            "subject": subj or (getattr(cand_obj, "subject", None) if cand_obj else None),
                            "predicate": pred or (getattr(cand_obj, "predicate", None) if cand_obj else None),
                            "raw_verb": raw_verb,
                            "object": obj or (getattr(cand_obj, "object", None) if cand_obj else None),
                            "modality": actual_mod,
                            "evidence_text_span": ev_text,
                            "evidence_fp_120": ev_fp_120,
                            "status": mapped_status,
                            "db_status": st,
                            "synthesis_eligible": synthesis_eligible,
                            "review_required": not synthesis_eligible,
                            "review_reason": getattr(cand_obj, "review_reason", None) if cand_obj else None,
                            "is_ambiguous": getattr(cand_obj, "is_ambiguous", False) if cand_obj else False,
                            "normalization_history": getattr(cand_obj, "normalization_history", []) if cand_obj else [],
                            "structured_values": svals_dict,
                            "document_version": CORPUS_VERSION,
                        })

                checkpoint["completed"][rel_path] = doc_entry
                checkpoint["failed"].pop(rel_path, None)
                last_err = None
                break
            except Exception as e:
                last_err = f"{type(e).__name__}: {e}"
                print(f"  [WARN] Attempt {attempt} failed for {rel_path}: {last_err}", flush=True)
                if attempt <= max_retries:
                    await asyncio.sleep(2 ** attempt)

        if last_err is not None:
            doc_entry["status"] = "FAILED"
            doc_entry["error"] = last_err
            checkpoint["failed"][rel_path] = doc_entry

        manifest_docs_by_path[rel_path] = doc_entry
        CHECKPOINT_PATH.write_text(json.dumps(checkpoint, indent=2), encoding="utf-8")

    manifest_docs = list(manifest_docs_by_path.values())
    now_iso = datetime.now(timezone.utc).isoformat()
    manifest_payload = {
        "corpus_version": CORPUS_VERSION,
        "extraction_mode": "llm_taxonomy_v2",
        "base_corpus_version": BASE_CORPUS_VERSION,
        "organization_id": str(LLM_ORG_ID),
        "organization_name": LLM_ORG_NAME,
        "organization_slug": LLM_ORG_SLUG,
        "workspace_id": LLM_WORKSPACE_ID,
        "generated_at": now_iso,
        "total_documents": len(manifest_docs),
        "total_pinned_claims": len(pinned_claims),
        "documents": manifest_docs,
    }
    MANIFEST_PATH.write_text(json.dumps(manifest_payload, indent=2), encoding="utf-8")
    CLAIMS_PINNED_PATH.write_text(json.dumps(pinned_claims, indent=2), encoding="utf-8")

    extraction_report = {
        "corpus_version": CORPUS_VERSION,
        "organization_id": str(LLM_ORG_ID),
        "generated_at": now_iso,
        "documents_attempted": len(manifest_docs),
        "documents_persisted": sum(1 for d in manifest_docs if d["status"] == "PERSISTED"),
        "documents_failed": sum(1 for d in manifest_docs if d["status"] == "FAILED"),
        "total_claims_extracted": total_extracted,
        "total_claims_valid": total_valid,
        "total_claims_quarantined": total_quarantined,
        "approved_claims": sum(1 for c in pinned_claims if c["status"] == "APPROVED"),
        "review_claims": sum(1 for c in pinned_claims if c["status"] == "REVIEW"),
        "rejected_claims": sum(1 for c in pinned_claims if c["status"] == "REJECTED"),
        "evidence_span_validity_pct": round((total_span_valid / total_extracted) * 100, 1) if total_extracted else 0.0,
        "claim_validity_pct": round((total_valid / total_extracted) * 100, 1) if total_extracted else 0.0,
        "quarantine_rate_pct": round((total_quarantined / total_extracted) * 100, 1) if total_extracted else 0.0,
        "documents": manifest_docs,
    }
    EXTRACTION_REPORT_PATH.write_text(json.dumps(extraction_report, indent=2), encoding="utf-8")
    print(
        f"\nDone. Persisted {extraction_report['documents_persisted']}/{len(manifest_docs)} docs, "
        f"{len(pinned_claims)} claims (APPROVED={extraction_report['approved_claims']}, "
        f"REVIEW={extraction_report['review_claims']}, REJECTED={extraction_report['rejected_claims']})."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Isolated LLM Taxonomy V2 ingestion for microsoft_llm_v2_taxonomy.")
    parser.add_argument("--resume", action="store_true", help="Resume from checkpoint.json")
    parser.add_argument("--doc-timeout", type=float, default=180.0, help="Per-document timeout in seconds")
    parser.add_argument("--max-retries", type=int, default=2, help="Retries per document with exponential backoff")
    parser.add_argument("--batch", choices=list(BATCH_MAP.keys()), default="priority", help="Document batch to ingest")
    args = parser.parse_args()
    asyncio.run(run_ingestion(resume=args.resume, doc_timeout=args.doc_timeout, max_retries=args.max_retries, batch=args.batch))


if __name__ == "__main__":
    main()
