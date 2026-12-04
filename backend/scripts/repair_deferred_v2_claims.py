"""
Quarantine the 4 malformed deferred v2 claims and persist repaired claims
from verified source PDF text (preserving verbatim evidence spans and
requiring valid grammatical subjects).

Usage:
  python backend/scripts/repair_deferred_v2_claims.py
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from pypdf import PdfReader
from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.database import AsyncSessionLocal  # noqa: E402
from app.db.models.claim import Claim, ClaimStatus  # noqa: E402
from app.db.models.claim_evidence import ClaimEvidence  # noqa: E402

V2_ORG_ID = uuid.UUID("e7a10000-0000-4000-8000-000000000020")
CORPUS_VERSION = "microsoft_llm_v2_taxonomy"
CORPUS_ROOT = REPO_ROOT / "research" / "validation_50" / "raw_documents" / "Microsoft"
V2_DIR = REPO_ROOT / "evaluation" / "corpus" / "microsoft_llm_v2_taxonomy"
V2_PINNED_PATH = V2_DIR / "claims_pinned.json"
V2_MANIFEST_PATH = V2_DIR / "manifest.json"


def norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip()


def norm_alnum(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (s or "").lower())).strip()


REPAIRS: List[Dict[str, Any]] = [
    {
        "old_claim_id": "518df47f-78b4-5a96-b383-58fdec76ea3f",
        "quarantine_reason": "corrupt_subject_or_wrong_modality",
        "document_id": "doc_get_an_exchange_or_refund_on_devices_bough_bc44e3",
        "claim_text": "If you don't see Request a return, or cannot request a return online, you should contact Sales support.",
        "evidence_text_span": "Online returns are not available in all markets. If you don't see Request a return, or cannot request a return online, please contact Sales support.",
        "subject": "Customer",
        "predicate": "contact",
        "object": "Sales support if Request a return is unavailable or online return cannot be requested",
        "modality": "OBLIGATION",
        "claim_type": "policy_rule",
        "page_number": 2,
    },
    {
        "old_claim_id": "4523c335-37cb-5f27-91f1-9c834e97e9aa",
        "quarantine_reason": "unresolved_pronoun_it",
        "document_id": "doc_privacy_in_microsoft_cloud_services_679fcf",
        "claim_text": "The Privacy in Microsoft Cloud Services document is confidential and proprietary to Microsoft, and it is disclosed and can be used only pursuant to a non-disclosure agreement.",
        "evidence_text_span": "This document is confidential and proprietary to Microsoft. It is disclosed and can be used only pursuant to a non-disclosure agreement.",
        "subject": "Privacy in Microsoft Cloud Services document",
        "predicate": "requires",
        "object": "disclosure and use only pursuant to a non-disclosure agreement",
        "modality": "OBLIGATION",
        "claim_type": "policy_rule",
        "page_number": 1,
    },
    {
        "old_claim_id": "2d2be1ca-7327-5a3d-8b9e-8c36d3038112",
        "quarantine_reason": "truncated_clause_missing_condition",
        "document_id": "doc_how_to_get_a_refund_on_a_microsoft_subscri_4c89e3",
        "claim_text": "If you cancel a subscription in Canada, Denmark, Finland, Germany, Israel, Korea, Netherlands, Poland, Portugal or Turkey, you may be entitled to a prorated refund.",
        "evidence_text_span": "If you cancel a subscription in Canada, Denmark, Finland, Germany, Israel, Korea, Netherlands, Poland, Portugal or Turkey, you may be entitled to a prorated refund.",
        "subject": "Customer",
        "predicate": "entitled_to",
        "object": "a prorated refund when canceling a subscription in Canada, Denmark, Finland, Germany, Israel, Korea, Netherlands, Poland, Portugal, or Turkey",
        "modality": "ENTITLEMENT",
        "claim_type": "policy_rule",
        "page_number": 2,
    },
    {
        "old_claim_id": "c28edb01-a24d-5468-bdc1-9be1d49ed6a2",
        "quarantine_reason": "noisy_web_nav_header_concatenation",
        "document_id": "doc_microsoft_subscription_refund_policy_micro_09e209",
        "claim_text": "In most cases, you may receive a refund within 30 days of your initial purchase or before your first recurring billing date (whichever is sooner) by canceling your subscription in the steps that are outlined in the section How to request a refund.",
        "evidence_text_span": "In most cases, you may receive a refund within 30 days of your initial purchase or before your first recurring billing date (whichever is sooner) by canceling your subscription in the steps that are outlined in the section How to request a refund.",
        "subject": "Customer",
        "predicate": "receive_refund",
        "object": "within 30 days of initial purchase or before first recurring billing date (whichever is sooner) by canceling subscription",
        "modality": "PERMISSION",
        "claim_type": "policy_rule",
        "page_number": 1,
    },
]

INVALID_SUBJECTS = {"", "or", "and", "it", "this", "that", "they", "them"}


async def main() -> int:
    manifest = json.loads(V2_MANIFEST_PATH.read_text(encoding="utf-8"))
    doc_by_id = {d["document_id"]: d for d in manifest.get("documents", [])}
    pinned: List[Dict[str, Any]] = json.loads(V2_PINNED_PATH.read_text(encoding="utf-8"))
    pinned_by_id = {c["claim_id"]: c for c in pinned}

    now_iso = datetime.now(timezone.utc).isoformat()

    async with AsyncSessionLocal() as session:
        for rep in REPAIRS:
            old_id = rep["old_claim_id"]
            doc_id = rep["document_id"]
            doc_meta = doc_by_id[doc_id]
            rel_path = doc_meta["relative_path"]
            pdf_path = CORPUS_ROOT / rel_path
            reader = PdfReader(str(pdf_path))
            full_norm = norm_ws(" ".join((p.extract_text() or "") for p in reader.pages))

            ev_norm = norm_ws(rep["evidence_text_span"])
            if ev_norm not in full_norm:
                raise RuntimeError(f"Evidence span not found verbatim in {rel_path}: {ev_norm}")
            subj = rep["subject"].strip()
            if subj.lower() in INVALID_SUBJECTS or len(subj) < 3:
                raise RuntimeError(f"Invalid subject for {old_id}: {subj}")

            # 1. Quarantine the malformed claim
            await session.execute(
                text(
                    "UPDATE claims SET status = 'rejected', updated_at = NOW() "
                    "WHERE organization_id = :oid AND id::text = :cid"
                ),
                {"oid": V2_ORG_ID, "cid": old_id},
            )
            if old_id in pinned_by_id:
                pinned_by_id[old_id]["status"] = "REJECTED"
                pinned_by_id[old_id]["db_status"] = "rejected"
                pinned_by_id[old_id]["synthesis_eligible"] = False
                pinned_by_id[old_id]["review_required"] = False
                pinned_by_id[old_id]["review_reason"] = rep["quarantine_reason"]
                pinned_by_id[old_id]["reviewed_at"] = now_iso

            # 2. Insert repaired claim (idempotent by deterministic UUID)
            new_uuid = uuid.uuid5(uuid.NAMESPACE_URL, f"trulin-llm-v2-tax-repair:{doc_id}:{rep['claim_text']}")
            new_id = str(new_uuid)
            doc_ver_id = uuid.UUID(doc_meta["document_version_id"])
            db_doc_uuid = (
                await session.execute(
                    text("SELECT document_id FROM document_versions WHERE id = :dvid"),
                    {"dvid": doc_ver_id},
                )
            ).scalar_one()

            existing = await session.get(Claim, new_uuid)
            if existing:
                existing.claim_type = rep["claim_type"]
            else:
                claim_row = Claim(
                    id=new_uuid,
                    organization_id=V2_ORG_ID,
                    document_version_id=doc_ver_id,
                    claim_text=rep["claim_text"],
                    subject=subj,
                    predicate=rep["predicate"],
                    object=rep["object"],
                    claim_type=rep["claim_type"],
                    extraction_method="repaired_v2_taxonomy",
                    extraction_model="human_audited_reextraction",
                    status=ClaimStatus.VERIFIED,
                )
                session.add(claim_row)
                await session.flush()

                ev_row = ClaimEvidence(
                    id=uuid.uuid5(uuid.NAMESPACE_URL, f"trulin-llm-v2-tax-repair-ev:{new_id}"),
                    claim_id=new_uuid,
                    document_id=db_doc_uuid,
                    evidence_type="direct_quote",
                    page_number=rep["page_number"],
                    text_span=rep["evidence_text_span"],
                )
                session.add(ev_row)
                await session.flush()

            ctext = rep["claim_text"]
            ext_key = f"cl_{hashlib.sha256(f'{doc_id}:{ctext}'.encode('utf-8')).hexdigest()[:10]}"
            repaired_entry = {
                "claim_id": new_id,
                "extraction_key": ext_key,
                "document_id": doc_id,
                "document_version_id": str(doc_ver_id),
                "document_title": doc_meta["title"],
                "category": doc_meta["category"],
                "claim_text": rep["claim_text"],
                "subject": subj,
                "predicate": rep["predicate"],
                "raw_verb": rep["predicate"],
                "object": rep["object"],
                "modality": rep["modality"],
                "evidence_text_span": rep["evidence_text_span"],
                "evidence_fp_120": norm_alnum(rep["evidence_text_span"])[:120],
                "status": "APPROVED",
                "db_status": "verified",
                "synthesis_eligible": True,
                "review_required": False,
                "review_reason": None,
                "is_ambiguous": False,
                "repaired_from_claim_id": old_id,
                "reviewed_by": "human_audit_v2_repair",
                "reviewed_at": now_iso,
                "document_version": CORPUS_VERSION,
            }
            if new_id in pinned_by_id:
                pinned_by_id[new_id].update(repaired_entry)
            else:
                pinned.append(repaired_entry)
                pinned_by_id[new_id] = repaired_entry

            print(f"[REPAIRED] {old_id[:8]} (REJECTED) -> {new_id} (APPROVED) | subj={subj}")

        await session.commit()

    V2_PINNED_PATH.write_text(json.dumps(pinned, indent=2), encoding="utf-8")
    print(f"[OK] Saved {len(pinned)} claims to {V2_PINNED_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
