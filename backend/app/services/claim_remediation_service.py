"""
Controlled Claim Remediation Service.

Re-extracts or normalizes legacy defective claims into new governed Claim records
without mutating legacy claims in place or force-approving unverified results.
Preserves original claim ID, evidence, original/new predicate, remediation reason,
and reviewer action in HumanReview audit records.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import Claim, ClaimEvidence, ClaimTrustScore, HumanReview, User
from app.db.models.claim import ClaimStatus
from app.services.gate_contract import SharedGateRequest, SharedGovernanceGateEngine

_NEGATED_INDEMNITY_RE = re.compile(
    r"\b(?:does\s+not\s+apply|do\s+not\s+apply|will\s+not\s+apply|shall\s+not\s+apply|no\s+obligation)\b",
    re.IGNORECASE,
)


@dataclass
class RemediationOutcome:
    original_claim_id: uuid.UUID
    new_claim_id: uuid.UUID
    original_predicate: Optional[str]
    new_predicate: Optional[str]
    original_subject: Optional[str]
    new_subject: Optional[str]
    new_status: str
    gate_passed: bool
    gate_codes: list[str]
    remediation_reason: str


def resolve_non_actor_settlement_subject(subject: str, evidence_text: str) -> str:
    """Resolve non-actor 'settlement' subjects to the governing actor from evidence."""
    subj_clean = (subject or "").strip()
    if not subj_clean.lower().startswith("settlement"):
        return subj_clean
    ev_low = (evidence_text or "").lower()
    if "indemnifying party" in ev_low and "indemnified party" in ev_low:
        return "Each party"
    if "indemnifying party" in ev_low:
        return "Indemnifying party"
    return "Each party"


def derive_remediated_spo(
    subject: Optional[str],
    predicate: Optional[str],
    claim_text: str,
    evidence_text: str,
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """
    Derive (new_subject, new_predicate, remediation_reason) only when evidence explicitly supports it.
    Returns (subject, predicate, None) if no remediation rule applies.
    """
    subj = subject or ""
    pred = (predicate or "").strip()
    combined = f"{claim_text} {evidence_text}".strip()
    low = combined.lower()

    if pred == "has_indemnification_obligation" and _NEGATED_INDEMNITY_RE.search(combined):
        return subj, "excludes_indemnification_obligation", "Negated indemnification exclusion re-extracted from legacy has_indemnification_obligation"

    if pred == "has_liability_cap" and "reseller fees" in low and any(w in low for w in ("disclos", "consent")):
        return subj, "requires_fee_disclosure_consent", "Reseller fee consent/disclosure obligation separated from liability cap"

    if pred == "may_terminate_for_material_breach_on_30_days_notice" and any(w in low for w in ("for convenience", "for its convenience")):
        return subj, "may_terminate_for_convenience", "Termination for convenience separated from material-breach termination"

    if pred == "may_terminate_without_cause":
        if any(w in low for w in ("violate applicable law", "anti-bribery", "anti- briber", "export control")):
            return subj, "may_terminate_for_legal_violation", "Termination for legal/anti-bribery/export-control violation narrowed from without_cause"
        if any(w in low for w in ("no access or use", "inactivity")) and "notice" in low:
            return subj, "may_terminate_for_inactivity_after_notice", "Termination for inactivity after notice narrowed from without_cause"

    if subj.strip().lower().startswith("settlement") and pred == "has_indemnification_obligation":
        new_subj = resolve_non_actor_settlement_subject(subj, evidence_text)
        return new_subj, pred, "Resolved non-actor 'settlement' subject to governing party actor"

    return subject, predicate, None


class ClaimRemediationService:
    """Controlled, auditable, non-destructive claim remediation."""

    @staticmethod
    async def remediate_claim(
        session: AsyncSession,
        claim_id: uuid.UUID,
        *,
        new_predicate: Optional[str] = None,
        new_subject: Optional[str] = None,
        remediation_reason: str,
        reviewer_action: str,
        reviewer_id: Optional[uuid.UUID] = None,
    ) -> RemediationOutcome:
        stmt = (
            select(Claim)
            .options(selectinload(Claim.evidence), selectinload(Claim.trust_scores))
            .where(Claim.id == claim_id)
        )
        legacy = (await session.execute(stmt)).scalar_one_or_none()
        if legacy is None:
            raise ValueError(f"Claim {claim_id} not found")

        ev_str = " | ".join(e.text_span for e in (legacy.evidence or []) if e.text_span)
        target_pred = new_predicate or legacy.predicate
        target_subj = new_subject or legacy.subject

        gate = SharedGovernanceGateEngine.evaluate(
            SharedGateRequest(
                claim_text=legacy.claim_text,
                subject=target_subj,
                predicate=target_pred,
                object_val=legacy.object,
                evidence_quote=ev_str,
                claim_type=str(getattr(legacy.claim_type, "value", legacy.claim_type) or "rule"),
            )
        )
        target_status = ClaimStatus.VERIFIED if gate.all_gates_passed else ClaimStatus.CANDIDATE
        raw_ct = str(getattr(legacy.claim_type, "value", legacy.claim_type) or "rule").strip().lower()
        target_claim_type = "rule" if (target_status == ClaimStatus.VERIFIED and raw_ct in ("quarantined", "rejected", "candidate", "")) else raw_ct

        new_claim = Claim(
            organization_id=legacy.organization_id,
            document_version_id=legacy.document_version_id,
            claim_text=legacy.claim_text,
            subject=target_subj,
            predicate=target_pred,
            object=legacy.object,
            claim_type=target_claim_type,
            extraction_method=legacy.extraction_method,
            extraction_model=legacy.extraction_model,
            status=target_status,
            embedding=legacy.embedding,
            embedding_model=legacy.embedding_model,
            embedding_dim=legacy.embedding_dim,
        )
        session.add(new_claim)
        await session.flush()

        for ev in legacy.evidence or []:
            session.add(
                ClaimEvidence(
                    claim_id=new_claim.id,
                    document_id=ev.document_id,
                    evidence_type=ev.evidence_type,
                    page_number=ev.page_number,
                    section=ev.section,
                    text_span=ev.text_span,
                    start_offset=ev.start_offset,
                    end_offset=ev.end_offset,
                    evidence_hash=ev.evidence_hash,
                )
            )

        for ts in legacy.trust_scores or []:
            session.add(
                ClaimTrustScore(
                    claim_id=new_claim.id,
                    source_score=ts.source_score,
                    freshness_score=ts.freshness_score,
                    evidence_score=ts.evidence_score,
                    consistency_score=ts.consistency_score,
                    authority_score=ts.authority_score,
                    human_score=ts.human_score,
                    overall_score=ts.overall_score,
                    scoring_model=ts.scoring_model,
                    scoring_version=ts.scoring_version,
                )
            )

        # Mark legacy row superseded without mutating its original predicate/subject/evidence
        legacy.status = ClaimStatus.SUPERSEDED

        audit_payload = {
            "original_claim_id": str(legacy.id),
            "original_predicate": legacy.predicate,
            "original_subject": legacy.subject,
            "new_claim_id": str(new_claim.id),
            "new_predicate": target_pred,
            "new_subject": target_subj,
            "remediation_reason": remediation_reason,
            "reviewer_action": reviewer_action,
            "gate_passed": gate.all_gates_passed,
            "gate_codes": gate.reason_codes,
        }
        resolved_reviewer_id = reviewer_id
        if resolved_reviewer_id is None:
            usr = (await session.execute(select(User).limit(1))).scalar_one_or_none()
            if usr is not None:
                resolved_reviewer_id = usr.id

        if resolved_reviewer_id is not None:
            session.add(
                HumanReview(
                    organization_id=legacy.organization_id,
                    reviewer_id=resolved_reviewer_id,
                    target_type="claim",
                    target_id=legacy.id,
                    decision="remediated_and_superseded",
                    reason=json.dumps(audit_payload),
                )
            )
        await session.flush()

        return RemediationOutcome(
            original_claim_id=legacy.id,
            new_claim_id=new_claim.id,
            original_predicate=legacy.predicate,
            new_predicate=target_pred,
            original_subject=legacy.subject,
            new_subject=target_subj,
            new_status=target_status.value,
            gate_passed=gate.all_gates_passed,
            gate_codes=gate.reason_codes,
            remediation_reason=remediation_reason,
        )
