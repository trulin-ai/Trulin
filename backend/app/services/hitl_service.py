import hashlib
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.decision_vocabulary import is_review_required_verdict
from app.db.database import AsyncSessionLocal
from app.db.enums import ClaimStatus, OrganizationStatus, RecordStatus
from app.db.models.claim import Claim
from app.db.models.decision_evaluation import DecisionEvaluation
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.hitl_escalation import HitlEscalation
from app.db.models.organization import Organization
from app.schemas.decision import DecisionEvaluateRequest, DecisionEvaluateResponse
from app.services.webhook_service import compute_single_incident_liability

logger = logging.getLogger(__name__)

DEFAULT_HITL_APPROVAL_TTL_SECONDS = 3600  # 1 hour default validity
MAX_HITL_APPROVAL_TTL_SECONDS = 86400  # 24 hour maximum validity


class HitlPersistenceError(RuntimeError):
    """Raised when a governed HITL escalation cannot be durably persisted in PostgreSQL."""


def canonical_sha256(value: Any) -> str:
    """Deterministic full 64-character SHA-256 hex digest (rejects NaN/Infinity)."""
    canonical = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _extract_org_policy_snapshot(org: Optional[Organization]) -> dict[str, Any]:
    if org is None:
        return {"org_status": "missing", "policy": {}}
    cfg = org.governance_config if isinstance(org.governance_config, dict) else {}
    policy_keys = {
        k: v
        for k, v in cfg.items()
        if k not in ("workspaces", "ui_preferences", "onboarding")
    }
    return {
        "org_status": org.status.value if hasattr(org.status, "value") else str(org.status),
        "policy": policy_keys,
    }


def compute_policy_digest(
    *,
    verdict: str,
    risk_level: str,
    reasons: list[str] | None = None,
    tool_name: str | None = None,
    category: str | None = None,
    org_policy_snapshot: dict[str, Any] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "verdict": (verdict or "").upper(),
        "risk_level": (risk_level or "").upper(),
        "reasons": list(reasons or []),
        "tool_name": tool_name or "",
        "category": category or "",
    }
    if org_policy_snapshot is not None:
        payload["org_policy"] = org_policy_snapshot
    return canonical_sha256(payload)


def compute_evidence_digest(context_items: list[Any] | None) -> str:
    """Digest immutable server-derived evidence identities and versions."""
    normalized = []
    for item in context_items or []:
        if isinstance(item, dict):
            normalized.append({
                "claim_id": str(item.get("claim_id") or ""),
                "claim_version": str(item.get("claim_version") or ""),
                "source_id": str(item.get("source_id") or ""),
            })
        else:
            normalized.append({
                "claim_id": str(getattr(item, "claim_id", "") or ""),
                "claim_version": str(getattr(item, "claim_version", "") or ""),
                "source_id": str(getattr(item, "source_id", "") or ""),
            })
    normalized.sort(key=lambda x: (x["claim_id"], x["claim_version"], x["source_id"]))
    return canonical_sha256(normalized)


async def compute_authoritative_policy_digest(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    verdict: str,
    risk_level: str,
    reasons: list[str] | None = None,
    tool_name: str | None = None,
    category: str | None = None,
    lock_for_share: bool = False,
) -> Tuple[Optional[str], str]:
    """Compute policy digest from live PostgreSQL Organization status/policy state."""
    stmt = (
        select(Organization)
        .where(Organization.id == organization_id)
        .execution_options(populate_existing=True)
    )
    if lock_for_share:
        stmt = stmt.with_for_update(read=True)
    org = await db.scalar(stmt)
    if org is None or org.status != OrganizationStatus.ACTIVE:
        return None, "Organization missing or inactive"
    digest = compute_policy_digest(
        verdict=verdict,
        risk_level=risk_level,
        reasons=reasons,
        tool_name=tool_name,
        category=category,
        org_policy_snapshot=_extract_org_policy_snapshot(org),
    )
    return digest, ""


async def compute_authoritative_evidence_digest(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    context_items: list[Any] | None,
    lock_for_share: bool = False,
) -> Tuple[Optional[str], str]:
    """
    Recompute canonical evidence digest from live PostgreSQL Claim/Version/Document records.
    When lock_for_share=True, acquires FOR SHARE locks in canonical parent-to-child,
    UUID-sorted order (documents -> document_versions -> claims) and holds them until
    the caller's transaction commits or rolls back, preventing TOCTOU mutations.
    """
    items = list(context_items or [])
    if not items:
        return canonical_sha256([]), ""

    parsed_refs: list[tuple[uuid.UUID, Optional[str]]] = []
    for item in items:
        raw_cid = item.get("claim_id") if isinstance(item, dict) else getattr(item, "claim_id", None)
        raw_ver = item.get("claim_version") if isinstance(item, dict) else getattr(item, "claim_version", None)
        if not raw_cid:
            return None, "Authoritative evidence reference missing claim_id"
        try:
            cid = uuid.UUID(str(raw_cid))
        except Exception:
            return None, "Authoritative evidence reference has invalid claim_id"
        parsed_refs.append((cid, str(raw_ver) if raw_ver else None))

    unique_claim_ids = sorted({cid for cid, _ in parsed_refs})

    if lock_for_share:
        # Step 1: Resolve parent Document/DocumentVersion ID hints (unlocked) to lock in
        # strict parent-before-child, UUID-sorted canonical order without AB-BA deadlocks.
        hint_rows = (
            await db.execute(
                select(Claim.id, Claim.document_version_id, DocumentVersion.document_id)
                .join(DocumentVersion, Claim.document_version_id == DocumentVersion.id)
                .join(Document, DocumentVersion.document_id == Document.id)
                .where(
                    Claim.id.in_(unique_claim_ids),
                    Claim.organization_id == organization_id,
                    Document.organization_id == organization_id,
                )
            )
        ).all()
        if len({r[0] for r in hint_rows}) != len(unique_claim_ids):
            return None, "Referenced authoritative evidence claim is missing or inaccessible"

        doc_ids = sorted({r[2] for r in hint_rows})
        dv_ids = sorted({r[1] for r in hint_rows})

        # Step 2: Acquire FOR SHARE locks in deterministic order:
        # documents -> document_versions -> claims (held through transaction commit).
        locked_docs = (
            await db.scalars(
                select(Document)
                .where(Document.id.in_(doc_ids), Document.organization_id == organization_id)
                .order_by(Document.id.asc())
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
        ).all()
        docs_by_id = {d.id: d for d in locked_docs}

        locked_dvs = (
            await db.scalars(
                select(DocumentVersion)
                .where(DocumentVersion.id.in_(dv_ids))
                .order_by(DocumentVersion.id.asc())
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
        ).all()
        dvs_by_id = {dv.id: dv for dv in locked_dvs}

        locked_claims = (
            await db.scalars(
                select(Claim)
                .where(Claim.id.in_(unique_claim_ids), Claim.organization_id == organization_id)
                .order_by(Claim.id.asc())
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
        ).all()
        claims_by_id = {c.id: c for c in locked_claims}

        snapshot: list[dict[str, Any]] = []
        for cid, raw_ver in parsed_refs:
            claim_obj = claims_by_id.get(cid)
            if claim_obj is None:
                return None, "Referenced authoritative evidence claim is missing or inaccessible"
            dv_obj = dvs_by_id.get(claim_obj.document_version_id)
            if dv_obj is None:
                return None, "Referenced evidence document version changed or is unavailable"
            doc_obj = docs_by_id.get(dv_obj.document_id)
            if doc_obj is None or doc_obj.organization_id != organization_id:
                return None, "Referenced evidence document changed or is unavailable"
            if claim_obj.status not in (ClaimStatus.ACTIVE, ClaimStatus.VERIFIED):
                return None, f"Referenced evidence claim is no longer active ({claim_obj.status.value})"
            if not dv_obj.is_current:
                return None, "Referenced evidence document version is no longer current"
            if doc_obj.status != RecordStatus.ACTIVE:
                return None, f"Referenced evidence document is no longer active ({doc_obj.status.value})"
            if raw_ver and str(claim_obj.document_version_id) != raw_ver:
                return None, "Referenced evidence document version has changed"

            snapshot.append({
                "claim_id": str(claim_obj.id),
                "claim_version": str(claim_obj.document_version_id),
                "claim_status": claim_obj.status.value,
                "claim_text_sha256": canonical_sha256(claim_obj.claim_text),
                "is_current_version": bool(dv_obj.is_current),
                "document_id": str(doc_obj.id),
                "document_status": doc_obj.status.value,
                "document_source_id": str(doc_obj.source_id or ""),
            })
        snapshot.sort(key=lambda x: (x["claim_id"], x["claim_version"], x["document_id"]))
        return canonical_sha256(snapshot), ""

    snapshot = []
    for cid, raw_ver in parsed_refs:
        row = (
            await db.execute(
                select(Claim, DocumentVersion, Document)
                .join(DocumentVersion, Claim.document_version_id == DocumentVersion.id)
                .join(Document, DocumentVersion.document_id == Document.id)
                .where(
                    Claim.id == cid,
                    Claim.organization_id == organization_id,
                    Document.organization_id == organization_id,
                )
                .execution_options(populate_existing=True)
            )
        ).first()
        if row is None:
            return None, "Referenced authoritative evidence claim is missing or inaccessible"
        claim_obj, dv_obj, doc_obj = row
        if claim_obj.status not in (ClaimStatus.ACTIVE, ClaimStatus.VERIFIED):
            return None, f"Referenced evidence claim is no longer active ({claim_obj.status.value})"
        if not dv_obj.is_current:
            return None, "Referenced evidence document version is no longer current"
        if doc_obj.status != RecordStatus.ACTIVE:
            return None, f"Referenced evidence document is no longer active ({doc_obj.status.value})"
        if raw_ver and str(claim_obj.document_version_id) != raw_ver:
            return None, "Referenced evidence document version has changed"

        snapshot.append({
            "claim_id": str(claim_obj.id),
            "claim_version": str(claim_obj.document_version_id),
            "claim_status": claim_obj.status.value,
            "claim_text_sha256": canonical_sha256(claim_obj.claim_text),
            "is_current_version": bool(dv_obj.is_current),
            "document_id": str(doc_obj.id),
            "document_status": doc_obj.status.value,
            "document_source_id": str(doc_obj.source_id or ""),
        })

    snapshot.sort(key=lambda x: (x["claim_id"], x["claim_version"], x["document_id"]))
    return canonical_sha256(snapshot), ""


async def revalidate_approval_authoritative_state(
    db: AsyncSession,
    record: HitlEscalation,
    *,
    lock_for_share: bool = True,
) -> Tuple[bool, str, Optional[str], Optional[str]]:
    """
    Revalidate current authoritative Organization policy state, linked DecisionEvaluation,
    and referenced Claim/DocumentVersion/Document evidence records from PostgreSQL.

    When lock_for_share=True (default), holds FOR SHARE row locks on all authoritative
    records through the caller's transaction commit in canonical order:
    organizations -> decision_evaluations -> documents -> document_versions -> claims
    (caller must already hold organizations FOR SHARE/UPDATE and hitl_escalations FOR UPDATE).

    Returns (ok, reason, live_policy_digest, live_evidence_digest).
    """
    if not record.decision_id:
        return False, "Approval missing linked decision_id; re-approval required", None, None

    live_policy_digest, pol_err = await compute_authoritative_policy_digest(
        db,
        organization_id=record.organization_id,
        verdict="REQUIRE_REVIEW",
        risk_level="LOW",
        reasons=[],
        tool_name=record.tool_name,
        category=record.category,
        lock_for_share=lock_for_share,
    )
    if live_policy_digest is None:
        return False, pol_err or "Authoritative policy validation failed", None, None

    eval_stmt = (
        select(DecisionEvaluation)
        .where(
            DecisionEvaluation.audit_id == record.decision_id,
            DecisionEvaluation.organization_id == record.organization_id,
        )
        .execution_options(populate_existing=True)
    )
    if lock_for_share:
        eval_stmt = eval_stmt.with_for_update(read=True)
    decision_eval = await db.scalar(eval_stmt)
    if decision_eval is None:
        return False, "Linked decision evaluation record missing or unavailable", None, None
    if not is_review_required_verdict(decision_eval.verdict):
        return False, "Linked decision evaluation verdict does not require human approval", None, None

    live_policy_digest, pol_err = await compute_authoritative_policy_digest(
        db,
        organization_id=record.organization_id,
        verdict=decision_eval.verdict,
        risk_level=decision_eval.risk_level,
        reasons=list(decision_eval.reasons or []),
        tool_name=record.tool_name,
        category=record.category,
        lock_for_share=lock_for_share,
    )
    if live_policy_digest is None:
        return False, pol_err or "Authoritative policy validation failed", None, None
    if not record.policy_digest or live_policy_digest != record.policy_digest:
        return False, "Authoritative policy state changed since approval; re-approval required", None, None

    live_evidence_digest, ev_err = await compute_authoritative_evidence_digest(
        db,
        organization_id=record.organization_id,
        context_items=decision_eval.context_items,
        lock_for_share=lock_for_share,
    )
    if live_evidence_digest is None:
        return False, ev_err or "Authoritative evidence validation failed", None, None
    if not record.evidence_digest or live_evidence_digest != record.evidence_digest:
        return False, "Authoritative evidence state changed since approval; re-approval required", None, None

    return True, "Authoritative state valid", live_policy_digest, live_evidence_digest


def compute_action_args_hash(arguments: dict[str, Any] | None, action_prompt: str | None = None) -> str:
    if arguments is not None:
        return canonical_sha256(arguments)
    return canonical_sha256({"action_prompt": action_prompt or ""})


def effective_approval_status(record: HitlEscalation, now: Optional[datetime] = None) -> str:
    """Derive effective authorization state using server-controlled UTC time."""
    ref = now or datetime.now(timezone.utc)
    raw = (record.status or "PENDING").upper()
    if raw in ("PENDING", "APPROVED") and record.expires_at is not None:
        exp = record.expires_at if record.expires_at.tzinfo else record.expires_at.replace(tzinfo=timezone.utc)
        if exp <= ref:
            return "EXPIRED"
    return raw


def _clamp_ttl_seconds(ttl_seconds: Optional[int]) -> int:
    if ttl_seconds is None:
        return DEFAULT_HITL_APPROVAL_TTL_SECONDS
    return max(1, min(int(ttl_seconds), MAX_HITL_APPROVAL_TTL_SECONDS))


def validate_approval_for_authorization(
    record: Optional[HitlEscalation],
    *,
    organization_id: str,
    workspace_id: Optional[str],
    tool_name: Optional[str],
    target_resource: Optional[str],
    args_hash: Optional[str],
    policy_digest: Optional[str],
    evidence_digest: Optional[str],
    actor_id: Optional[str] = None,
    now: Optional[datetime] = None,
    allow_consumed_jti: Optional[str] = None,
) -> Tuple[bool, str]:
    """Fail-closed validation that an approval authorizes the exact requested action."""
    if record is None:
        return False, "Approval record not found"
    ref = now or datetime.now(timezone.utc)
    if record.revoked_at is not None or (record.status or "").upper() == "REVOKED":
        return False, "Approval has been revoked"
    if not record.binding_complete:
        return False, "Historical unbound approval cannot authorize execution; re-approval required"
    if record.expires_at is None:
        return False, "Approval missing mandatory expiry timestamp"
    exp = record.expires_at if record.expires_at.tzinfo else record.expires_at.replace(tzinfo=timezone.utc)
    if exp <= ref:
        return False, "Approval has expired"
    if (record.status or "").upper() != "APPROVED":
        return False, f"Approval status '{record.status}' cannot authorize execution"
    if record.consumed_at is not None:
        if not allow_consumed_jti or record.consumed_permit_jti != allow_consumed_jti:
            return False, "Approval has already been consumed"
    if str(record.organization_id) != str(organization_id):
        return False, "Approval organization_id mismatch"
    if record.workspace_id != workspace_id:
        return False, "Approval workspace_id mismatch"
    if actor_id is not None and record.actor_id != actor_id:
        return False, "Approval actor_id mismatch"
    if not record.tool_name or tool_name != record.tool_name:
        return False, "Approval tool_name missing or mismatch"
    if not record.target_resource or target_resource != record.target_resource:
        return False, "Approval target_resource missing or mismatch"
    if not record.args_hash or not args_hash or record.args_hash != args_hash:
        return False, "Approval arguments digest mismatch"
    if not record.policy_digest or not policy_digest or policy_digest != record.policy_digest:
        return False, "Approval policy digest mismatch"
    if not record.evidence_digest or not evidence_digest or evidence_digest != record.evidence_digest:
        return False, "Approval evidence digest mismatch"
    return True, "Valid approval"


async def record_hitl_escalation_if_needed(
    req: DecisionEvaluateRequest,
    decision: DecisionEvaluateResponse,
    organization_id: uuid.UUID,
    audit_id: str,
    *,
    db: Optional[AsyncSession] = None,
    workspace_id: Optional[str] = None,
    requested_by_user_id: Optional[uuid.UUID] = None,
    requesting_token_id: Optional[uuid.UUID] = None,
    tool_name: Optional[str] = None,
    target_resource: Optional[str] = None,
    arguments: Optional[dict[str, Any]] = None,
    ttl_seconds: Optional[int] = None,
) -> Optional[HitlEscalation]:
    """
    Durably persist a HITL escalation in PostgreSQL when verdict requires human review.
    Fails closed (raises HitlPersistenceError) if persistence fails — NO in-memory
    fallback is ever returned as a durable escalation request.
    """
    verdict = (decision.verdict or "ALLOW").upper()
    if not is_review_required_verdict(verdict):
        return None

    liability_val, category = compute_single_incident_liability(
        req.decision_prompt, req.actor.role, verdict
    )
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=_clamp_ttl_seconds(ttl_seconds))
    clean_tool = (tool_name or "").strip() or None
    clean_target = (target_resource or "").strip() or None
    args_hash = compute_action_args_hash(arguments, req.decision_prompt)

    async def _build_and_persist(session: AsyncSession) -> HitlEscalation:
        org = await session.scalar(
            select(Organization)
            .where(Organization.id == organization_id)
            .execution_options(populate_existing=True)
        )
        if org is None or org.status != OrganizationStatus.ACTIVE:
            raise HitlPersistenceError("Target organization not found; HITL escalation could not be persisted.")
        policy_digest = compute_policy_digest(
            verdict=verdict,
            risk_level=decision.risk_level,
            reasons=decision.reasons,
            tool_name=clean_tool,
            category=category,
            org_policy_snapshot=_extract_org_policy_snapshot(org),
        )
        evidence_digest, ev_err = await compute_authoritative_evidence_digest(
            session,
            organization_id=organization_id,
            context_items=req.context,
            lock_for_share=True,
        )
        if evidence_digest is None:
            raise HitlPersistenceError(f"Authoritative evidence binding failed: {ev_err}")

        # D07C: binding_complete requires server-bound workspace, tool, target,
        # structured arguments, and authoritative policy/evidence digests.
        binding_complete = bool(
            workspace_id
            and clean_tool
            and clean_target
            and arguments is not None
            and args_hash
            and policy_digest
            and evidence_digest
        )

        escalation = HitlEscalation(
            id=uuid.uuid4(),
            organization_id=organization_id,
            workspace_id=workspace_id,
            requesting_token_id=requesting_token_id,
            requested_by_user_id=requested_by_user_id,
            audit_id=audit_id,
            decision_id=audit_id,
            actor_id=req.actor.id,
            actor_role=req.actor.role,
            action_prompt=req.decision_prompt,
            tool_name=clean_tool,
            target_resource=clean_target,
            args_hash=args_hash,
            policy_digest=policy_digest,
            evidence_digest=evidence_digest,
            binding_complete=binding_complete,
            reasons=decision.reasons or ["Action requires human verification prior to release."],
            category=category,
            liability_prevented_usd=liability_val,
            status="PENDING",
            suggested_action=decision.suggested_action or "Review agent proposal and authorize override or permanent block.",
            expires_at=expires_at,
            created_at=now,
        )
        session.add(escalation)
        await session.commit()
        await session.refresh(escalation)
        return escalation

    try:
        if db is not None:
            return await _build_and_persist(db)
        async with AsyncSessionLocal() as session:
            return await _build_and_persist(session)
    except HitlPersistenceError:
        if db is not None:
            await db.rollback()
        raise
    except Exception as exc:
        if db is not None:
            await db.rollback()
        logger.error("Durable HITL escalation persistence failed (%s)", type(exc).__name__)
        raise HitlPersistenceError(
            "Database unavailable for durable HITL escalation persistence."
        ) from exc
