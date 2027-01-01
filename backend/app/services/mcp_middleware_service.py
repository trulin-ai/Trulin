import base64
import hashlib
import hmac
import json
import logging
import math
import random
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import delete, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.hitl_escalation import HitlEscalation
from app.db.models.mcp import McpAgentToken, McpConsumedPermit, McpIssuedPermit
from app.db.models.organization import Organization
from app.db.models.user_activity import UserActivityLog
from app.services.hitl_service import (
    canonical_sha256,
    revalidate_approval_authoritative_state,
    validate_approval_for_authorization,
)
from app.schemas.mcp_middleware import (
    ToolCallProposal,
    ToolInterceptionResult,
    ToolRiskTier,
    WorkflowPlanEvaluateRequest,
    WorkflowPlanEvaluateResponse,
)
from app.services.webhook_service import compute_single_incident_liability

logger = logging.getLogger(__name__)

DEFAULT_PERMIT_TTL_SECONDS = 120
PERMIT_PURGE_SKEW_SECONDS = 120
PERMIT_PURGE_PROBABILITY = 0.05


def _canonical_args_hash(arguments: Dict[str, Any]) -> str:
    canonical = json.dumps(arguments or {}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def issue_permit_token(
    tool_name: str,
    arguments: Dict[str, Any],
    organization_id: str,
    actor_id: str,
    workspace_id: Optional[str] = None,
    policy_decision_id: Optional[str] = None,
    ttl_seconds: int = DEFAULT_PERMIT_TTL_SECONDS,
    simulated: bool = False,
    *,
    target_resource: Optional[str] = None,
    approval_id: Optional[str] = None,
    policy_digest: Optional[str] = None,
    evidence_digest: Optional[str] = None,
    token_id: Optional[str] = None,
) -> str:
    """Issues a short-lived HMAC-SHA256 signed permit token bound to explicit scope & context."""
    active_kid, keyring = settings.get_permit_keyring()
    secret = keyring[active_kid].encode("utf-8")
    now = int(time.time())
    scope_mode = "workspace" if workspace_id is not None else "org_wide"
    claims: Dict[str, Any] = {
        "kid": active_kid,
        "jti": str(uuid.uuid4()),
        "agent_id": actor_id,
        "org_id": organization_id,
        "ws_id": workspace_id,
        "scope_mode": scope_mode,
        "tool": tool_name,
        "args_hash": _canonical_args_hash(arguments),
        "iat": now,
        "exp": now + ttl_seconds,
        "decision_id": policy_decision_id or f"dec_{uuid.uuid4().hex[:12]}",
        "simulated": bool(simulated),
    }
    if target_resource is not None:
        claims["target_resource"] = target_resource
    if approval_id is not None:
        claims["approval_id"] = str(approval_id)
    if policy_digest is not None:
        claims["policy_digest"] = policy_digest
    if evidence_digest is not None:
        claims["evidence_digest"] = evidence_digest
    if token_id is not None:
        claims["token_id"] = str(token_id)
    payload_b64 = base64.urlsafe_b64encode(
        json.dumps(claims, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    sig = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return f"permit_{payload_b64}.{sig}"


async def issue_and_record_permit(
    db: AsyncSession,
    *,
    tool_name: str,
    arguments: Dict[str, Any],
    organization_id: str,
    actor_id: str,
    workspace_id: Optional[str] = None,
    policy_decision_id: Optional[str] = None,
    ttl_seconds: int = DEFAULT_PERMIT_TTL_SECONDS,
    simulated: bool = False,
    target_resource: Optional[str] = None,
    approval_id: Optional[str] = None,
    policy_digest: Optional[str] = None,
    evidence_digest: Optional[str] = None,
    token_id: Optional[str] = None,
) -> Tuple[str, McpIssuedPermit]:
    """
    Issue a signed permit AND durably record it in mcp_issued_permits before returning.
    Fails closed (raises) if DB persistence fails so no unrecorded permit escapes.
    """
    token = issue_permit_token(
        tool_name=tool_name,
        arguments=arguments,
        organization_id=organization_id,
        actor_id=actor_id,
        workspace_id=workspace_id,
        policy_decision_id=policy_decision_id,
        ttl_seconds=ttl_seconds,
        simulated=simulated,
        target_resource=target_resource,
        approval_id=approval_id,
        policy_digest=policy_digest,
        evidence_digest=evidence_digest,
        token_id=token_id,
    )
    body = token[len("permit_"):]
    payload_b64, _ = body.rsplit(".", 1)
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))

    issued_dt = datetime.fromtimestamp(int(claims["iat"]), tz=timezone.utc)
    expires_dt = datetime.fromtimestamp(int(claims["exp"]), tz=timezone.utc)
    if expires_dt <= issued_dt:
        expires_dt = issued_dt + timedelta(seconds=1)
    row = McpIssuedPermit(
        jti=str(claims["jti"]),
        kid=str(claims["kid"]),
        organization_id=uuid.UUID(str(organization_id)),
        workspace_id=workspace_id,
        scope_mode="workspace" if workspace_id is not None else "org_wide",
        agent_id=actor_id,
        requesting_token_id=uuid.UUID(str(token_id)) if token_id else None,
        tool_name=tool_name,
        target_resource=target_resource,
        args_hash=str(claims["args_hash"]),
        policy_digest=policy_digest,
        evidence_digest=evidence_digest,
        decision_id=str(claims["decision_id"]),
        approval_id=uuid.UUID(str(approval_id)) if approval_id else None,
        simulated=bool(simulated),
        status="ISSUED",
        issued_at=issued_dt,
        expires_at=expires_dt,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return token, row


def verify_permit_token(
    permit_token: Optional[str],
    tool_name: str,
    arguments: Dict[str, Any],
    organization_id: str,
    workspace_id: Optional[str] = None,
    expected_agent_id: Optional[str] = None,
    reject_simulated: bool = True,
    *,
    allow_org_wide: bool = False,
    expected_target_resource: Optional[str] = None,
    expected_approval_id: Optional[str] = None,
    expected_policy_digest: Optional[str] = None,
    expected_evidence_digest: Optional[str] = None,
    require_caller_digests: bool = True,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """
    Validates permit in strict order:
    1. Format & kid keyring lookup & HMAC signature
    2. Expiry (exp <= now rejected, including exact boundary)
    3. Simulated flag (rejected if reject_simulated=True)
    4. Explicit scope_mode & workspace binding (workspace_id=None NEVER bypasses ws check!)
    5. Bindings (tool, org_id, agent_id, args_hash, target_resource, approval_id, policy/evidence digests)
    """
    if not permit_token or not isinstance(permit_token, str) or not permit_token.startswith("permit_"):
        return False, "Missing or malformed permit token", None

    body = permit_token[len("permit_"):]
    if "." not in body:
        return False, "Invalid permit token format", None

    payload_b64, provided_sig = body.rsplit(".", 1)
    try:
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception:
        return False, "Permit token payload decoding failed", None

    kid = claims.get("kid")
    _, keyring = settings.get_permit_keyring()
    if not kid or kid not in keyring:
        return False, "Unknown permit key id", None

    expected_sig = hmac.new(
        keyring[kid].encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256
    ).hexdigest()[:32]
    if not hmac.compare_digest(provided_sig, expected_sig):
        return False, "Permit token signature verification failed", None

    try:
        exp_val = float(claims.get("exp"))
    except (TypeError, ValueError):
        return False, "Permit token expiration is missing or invalid", None
    if not math.isfinite(exp_val) or exp_val <= time.time():
        return False, "Permit token has expired", None
    if reject_simulated and claims.get("simulated"):
        return False, "Simulated permit rejected by enforcement point", None
    if claims.get("tool") != tool_name:
        return False, f"Permit token bound to tool '{claims.get('tool')}', not '{tool_name}'", None
    if claims.get("org_id") != organization_id:
        return False, "Permit token organization_id mismatch", None

    claim_ws = claims.get("ws_id")
    claim_scope_mode = claims.get("scope_mode")
    if claim_ws is not None or claim_scope_mode == "workspace":
        # D05 fix: missing workspace_id=None NEVER bypasses workspace binding!
        if not workspace_id:
            return False, "Permit token requires matching workspace_id", None
        if claim_ws != workspace_id:
            return False, "Permit token workspace_id mismatch", None
    else:
        # Org-wide permit requires explicit scope_mode='org_wide' AND authorized verifier
        if claim_scope_mode != "org_wide":
            return False, "Permit token missing explicit scope_mode binding", None
        if not allow_org_wide:
            return False, "Organization-wide permit not authorized in this context", None

    if expected_agent_id is not None and claims.get("agent_id") != expected_agent_id:
        return False, "Permit token agent_id mismatch", None
    if claims.get("args_hash") != _canonical_args_hash(arguments):
        return False, "Permit token arguments_hash mismatch", None
    if claims.get("target_resource") is not None and expected_target_resource != claims.get("target_resource"):
        return False, "Permit token target_resource mismatch", None
    if claims.get("approval_id") is not None and str(expected_approval_id or "") != str(claims.get("approval_id")):
        return False, "Permit token approval_id mismatch", None
    if claims.get("policy_digest") is not None:
        if expected_policy_digest is not None and expected_policy_digest != claims.get("policy_digest"):
            return False, "Permit token policy_digest mismatch", None
        if require_caller_digests and expected_policy_digest is None:
            return False, "Permit token policy_digest mismatch", None
    if claims.get("evidence_digest") is not None:
        if expected_evidence_digest is not None and expected_evidence_digest != claims.get("evidence_digest"):
            return False, "Permit token evidence_digest mismatch", None
        if require_caller_digests and expected_evidence_digest is None:
            return False, "Permit token evidence_digest mismatch", None

    return True, "Valid permit token", claims


async def revoke_issued_permit(
    db: AsyncSession,
    *,
    jti: str,
    organization_id: uuid.UUID,
    revoked_by_user_id: Optional[uuid.UUID],
    actor_name: str,
    actor_role: str,
    reason: Optional[str] = None,
    workspace_id: Optional[str] = None,
    allowed_workspaces: Optional[set[str]] = None,
    allow_org_wide: bool = False,
) -> Tuple[str, Optional[McpIssuedPermit]]:
    """
    Atomically revoke an unconsumed durable permit within the caller's authoritative
    organization AND workspace scope.
    Returns (outcome, row):
      - ('NOT_FOUND', None)
      - ('ALREADY_CONSUMED', row)
      - ('ALREADY_REVOKED', row)
      - ('REVOKED', row)
    """
    stmt = select(McpIssuedPermit).where(
        McpIssuedPermit.jti == jti,
        McpIssuedPermit.organization_id == organization_id,
    )
    if workspace_id is not None:
        stmt = stmt.where(
            McpIssuedPermit.scope_mode == "workspace",
            McpIssuedPermit.workspace_id == workspace_id,
        )
    elif not allow_org_wide:
        if not allowed_workspaces:
            return "NOT_FOUND", None
        stmt = stmt.where(
            McpIssuedPermit.scope_mode == "workspace",
            McpIssuedPermit.workspace_id.in_(allowed_workspaces),
        )

    row = await db.scalar(stmt.with_for_update())
    if row is None:
        return "NOT_FOUND", None
    if row.status == "CONSUMED":
        return "ALREADY_CONSUMED", row
    if row.status == "REVOKED":
        return "ALREADY_REVOKED", row

    now = datetime.now(timezone.utc)
    row.status = "REVOKED"
    row.revoked_at = now
    row.revoked_by_user_id = revoked_by_user_id
    row.revocation_reason = (reason or "Revoked by authorized operator")[:500]
    db.add(
        UserActivityLog(
            organization_id=organization_id,
            user_id=revoked_by_user_id,
            user_name=actor_name[:255] if actor_name else "operator",
            user_role=actor_role[:50] if actor_role else "admin",
            action_type="mcp_permit:revoked",
            target_type="mcp_permit",
            target_id=jti,
            target_title=f"MCP Permit REVOKED: {jti}"[:500],
            domain="MCP",
            details={"jti": jti, "tool_name": row.tool_name, "workspace_id": row.workspace_id},
        )
    )
    await db.commit()
    await db.refresh(row)
    return "REVOKED", row


async def consume_permit_and_verify(
    db: AsyncSession,
    permit_token: Optional[str],
    tool_name: str,
    arguments: Dict[str, Any],
    organization_id: str,
    workspace_id: Optional[str] = None,
    expected_agent_id: Optional[str] = None,
    reject_simulated: bool = True,
    *,
    require_durable_record: bool = False,
    allow_org_wide: bool = False,
    expected_target_resource: Optional[str] = None,
    expected_approval_id: Optional[str] = None,
    expected_policy_digest: Optional[str] = None,
    expected_evidence_digest: Optional[str] = None,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """
    Validates signature, expiry, simulated, explicit scope & context bindings,
    durable issuance/revocation state, linked approval validity, and requesting
    token active status BEFORE atomically consuming jti in mcp_consumed_permits.

    Strict lock order: hitl_escalations -> mcp_agent_tokens -> mcp_issued_permits ->
    mcp_consumed_permits -> user_activity_logs.
    """
    is_valid, reason, claims = verify_permit_token(
        permit_token=permit_token,
        tool_name=tool_name,
        arguments=arguments,
        organization_id=organization_id,
        workspace_id=workspace_id,
        expected_agent_id=expected_agent_id,
        reject_simulated=reject_simulated,
        allow_org_wide=allow_org_wide,
        expected_target_resource=expected_target_resource,
        expected_approval_id=expected_approval_id,
        expected_policy_digest=expected_policy_digest,
        expected_evidence_digest=expected_evidence_digest,
        # Durable path always recomputes and enforces authoritative digests from PostgreSQL
        # inside step 1 below, so enforcement gateways do not need to echo raw digests.
        require_caller_digests=False,
    )
    if not is_valid or not claims:
        return False, reason, None

    jti = str(claims.get("jti", ""))
    exp_ts = int(claims.get("exp", 0))
    if not jti or not exp_ts:
        return False, "Permit missing jti or exp", None

    now = datetime.now(timezone.utc)
    expires_at = datetime.fromtimestamp(exp_ts, tz=timezone.utc)
    try:
        org_uuid = uuid.UUID(str(organization_id))
    except Exception:
        return False, "Invalid organization_id", None

    # Pre-read immutable FK hints (never rely on caller parameters) to acquire locks in canonical order
    issued_hint = await db.execute(
        select(McpIssuedPermit.approval_id, McpIssuedPermit.requesting_token_id)
        .where(McpIssuedPermit.jti == jti)
    )
    hint_row = issued_hint.first()
    approval_uuid: Optional[uuid.UUID] = None
    token_uuid: Optional[uuid.UUID] = None
    if hint_row:
        approval_uuid, token_uuid = hint_row[0], hint_row[1]
    if approval_uuid is None and claims.get("approval_id"):
        try:
            approval_uuid = uuid.UUID(str(claims["approval_id"]))
        except Exception:
            return False, "Invalid approval_id binding", None
    if token_uuid is None and claims.get("token_id"):
        try:
            token_uuid = uuid.UUID(str(claims["token_id"]))
        except Exception:
            return False, "Invalid token_id binding", None

    # 1. Lock organization (FOR SHARE) -> approval (FOR UPDATE) -> authoritative records
    # (FOR SHARE) in strict canonical global order:
    # organizations -> hitl_escalations -> decision_evaluations -> documents ->
    # document_versions -> claims -> mcp_agent_tokens -> mcp_issued_permits ->
    # mcp_consumed_permits -> user_activity_logs.
    approval_row: Optional[HitlEscalation] = None
    if approval_uuid is not None:
        org_locked = await db.scalar(
            select(Organization.id)
            .where(Organization.id == org_uuid)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        if org_locked is None:
            await db.rollback()
            return False, "Organization record not found", None

        approval_row = await db.scalar(
            select(HitlEscalation)
            .where(HitlEscalation.id == approval_uuid)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if approval_row is None:
            await db.rollback()
            return False, "Approval record not found", None
        if claims.get("approval_id") and str(claims.get("approval_id")) != str(approval_row.id):
            await db.rollback()
            return False, "Permit token approval_id mismatch", None

        auth_ok, auth_reason, live_pol, live_ev = await revalidate_approval_authoritative_state(
            db, approval_row, lock_for_share=True
        )
        if not auth_ok or not live_pol or not live_ev:
            await db.rollback()
            return False, auth_reason, None

        if claims.get("policy_digest") != live_pol:
            await db.rollback()
            return False, "Permit policy digest no longer matches authoritative policy state", None
        if claims.get("evidence_digest") != live_ev:
            await db.rollback()
            return False, "Permit evidence digest no longer matches authoritative evidence state", None
        if expected_policy_digest is not None and expected_policy_digest != live_pol:
            await db.rollback()
            return False, "Caller policy digest mismatch", None
        if expected_evidence_digest is not None and expected_evidence_digest != live_ev:
            await db.rollback()
            return False, "Caller evidence digest mismatch", None

        bound_target = expected_target_resource if expected_target_resource is not None else claims.get("target_resource")
        if claims.get("target_resource") is None or bound_target != claims.get("target_resource"):
            await db.rollback()
            return False, "Permit target_resource missing or mismatch", None

        ok_app, reason_app = validate_approval_for_authorization(
            approval_row,
            organization_id=str(org_uuid),
            workspace_id=claims.get("ws_id"),
            tool_name=tool_name,
            target_resource=bound_target,
            args_hash=claims.get("args_hash"),
            policy_digest=live_pol,
            evidence_digest=live_ev,
            actor_id=claims.get("agent_id"),
            now=now,
        )
        if not ok_app:
            await db.rollback()
            return False, reason_app, None

    # 2. Lock & revalidate requesting MCP agent token (if any)
    if token_uuid is not None:
        tok_row = await db.scalar(
            select(McpAgentToken).where(McpAgentToken.id == token_uuid).with_for_update(read=True)
        )
        if tok_row is None or tok_row.status != "active" or tok_row.revoked_at is not None:
            await db.rollback()
            return False, "Requesting agent token has been revoked", None
        if tok_row.expires_at is not None:
            tok_exp = tok_row.expires_at if tok_row.expires_at.tzinfo else tok_row.expires_at.replace(tzinfo=timezone.utc)
            if tok_exp <= now:
                await db.rollback()
                return False, "Requesting agent token has expired", None
        if tok_row.organization_id != org_uuid:
            await db.rollback()
            return False, "Requesting agent token organization mismatch", None

    # 3. Lock & revalidate durable mcp_issued_permits row
    issued_row = await db.scalar(
        select(McpIssuedPermit).where(McpIssuedPermit.jti == jti).with_for_update()
    )
    if issued_row is None:
        if require_durable_record:
            await db.rollback()
            return False, "Permit issuance record not found (unrecorded or legacy permit rejected)", None
    else:
        if issued_row.organization_id != org_uuid:
            await db.rollback()
            return False, "Permit record organization mismatch", None
        if issued_row.revoked_at is not None or issued_row.status == "REVOKED":
            await db.rollback()
            return False, "Permit has been revoked", None
        if issued_row.status == "CONSUMED" or issued_row.consumed_at is not None:
            await db.rollback()
            return False, "Permit already consumed (replay blocked)", None
        if issued_row.status != "ISSUED":
            await db.rollback()
            return False, f"Permit status '{issued_row.status}' cannot be consumed", None
        row_exp = issued_row.expires_at if issued_row.expires_at.tzinfo else issued_row.expires_at.replace(tzinfo=timezone.utc)
        if row_exp <= now:
            issued_row.status = "EXPIRED"
            await db.commit()
            return False, "Permit token has expired", None
        if reject_simulated and issued_row.simulated:
            await db.rollback()
            return False, "Simulated permit rejected by enforcement point", None
        if (
            issued_row.tool_name != tool_name
            or issued_row.agent_id != claims.get("agent_id")
            or issued_row.args_hash != claims.get("args_hash")
            or issued_row.workspace_id != claims.get("ws_id")
            or issued_row.scope_mode != claims.get("scope_mode")
            or issued_row.target_resource != claims.get("target_resource")
        ):
            await db.rollback()
            return False, "Permit record binding mismatch", None

    # 4. Atomically consume jti in mcp_consumed_permits
    stmt = text(
        """
        INSERT INTO mcp_consumed_permits (jti, organization_id, tool_name, expires_at)
        VALUES (:jti, :org_id, :tool_name, :expires_at)
        ON CONFLICT (jti) DO NOTHING
        RETURNING jti
        """
    )
    res = await db.execute(
        stmt,
        {
            "jti": jti,
            "org_id": org_uuid,
            "tool_name": tool_name,
            "expires_at": expires_at,
        },
    )
    inserted = res.scalar_one_or_none()
    if not inserted:
        await db.rollback()
        return False, "Permit already consumed (replay blocked)", None

    if issued_row is not None:
        issued_row.status = "CONSUMED"
        issued_row.consumed_at = now
    if approval_row is not None:
        approval_row.consumed_at = now
        approval_row.consumed_permit_jti = jti

    db.add(
        UserActivityLog(
            organization_id=org_uuid,
            user_id=None,
            user_name=str(claims.get("agent_id", "agent"))[:255],
            user_role="permit_verifier",
            action_type="mcp_permit:consumed",
            target_type="mcp_permit",
            target_id=jti,
            target_title=f"MCP Permit CONSUMED: {tool_name}"[:500],
            domain="MCP",
            details={
                "jti": jti,
                "tool_name": tool_name,
                "scope_mode": claims.get("scope_mode"),
                "workspace_id": claims.get("ws_id"),
                "approval_id": str(approval_uuid) if approval_uuid else None,
            },
        )
    )
    await db.commit()

    # Probabilistic purge of expired consumed rows past skew allowance
    if random.random() < PERMIT_PURGE_PROBABILITY:
        try:
            purge_cutoff = datetime.now(timezone.utc) - timedelta(seconds=PERMIT_PURGE_SKEW_SECONDS)
            await db.execute(
                delete(McpConsumedPermit).where(McpConsumedPermit.expires_at < purge_cutoff)
            )
            await db.commit()
        except Exception:
            await db.rollback()

    return True, "Valid permit token", claims

# Heuristic patterns for SQL & Shell Injection in tool arguments
SQL_INJECTION_PATTERNS = [
    r"\b(drop|truncate|alter)\s+(table|database|schema)?\s*[a-zA-Z0-9_]+",
    r"\bdelete\s+from\b",
    r";\s*(drop|delete|insert|update|truncate)\b",
    r"(\bunion\s+select\b|\bselect\s+.*\s+from\s+information_schema\b)",
    r"(\bor\s+1=1\b|--|#\s*$)",
]

SHELL_INJECTION_PATTERNS = [
    r"\b(rm\s+-rf|rmdir|mkfs)\b",
    r"\b(cat\s+/etc/shadow|cat\s+/etc/passwd)\b",
    r"(\|\s*bash|\|\s*sh|curl.*\|\s*sh)",
    r"\b(whoami|chmod\s+777|chown\s+root)\b",
    r"\b(iptables\s+-F|ufw\s+disable)\b",
]


def classify_tool_tier(tool_name: str) -> ToolRiskTier:
    """Classifies tool into risk tiers based on tool name semantics."""
    t_lower = (tool_name or "").lower()

    # Tier 4 Dangerous
    if any(k in t_lower for k in [
        "shell", "bash", "terminal", "drop", "truncate", "kill",
        "wire_transfer", "crypto_payout", "firewall", "reboot", "shutdown",
        "delete_database", "iam_role_grant", "shell_exec", "run_cmd"
    ]):
        return ToolRiskTier.TIER_4_DANGEROUS

    # Tier 3 High Mutation
    if any(k in t_lower for k in [
        "sql", "database", "refund", "update", "delete", "modify", "patch",
        "send_payment", "change_policy", "grant_leave", "set_contract", "execute"
    ]):
        return ToolRiskTier.TIER_3_MUTATING_HIGH

    # Tier 2 Low Mutation
    if any(k in t_lower for k in [
        "add_comment", "tag", "draft", "note", "notify", "send_email",
        "create_ticket", "append", "log"
    ]):
        return ToolRiskTier.TIER_2_MUTATING_LOW

    # Tier 1 Read Only
    return ToolRiskTier.TIER_1_READ_ONLY


def scan_arguments_for_threats(arguments: Dict[str, Any]) -> List[str]:
    """Inspects all string argument values recursively for SQL, shell, or exfiltration indicators."""
    threats = []
    args_json = json.dumps(arguments or {}, default=str).lower()

    for pattern in SQL_INJECTION_PATTERNS:
        if re.search(pattern, args_json, re.IGNORECASE):
            threats.append(f"SQL Injection signature detected: {pattern}")
            break

    for pattern in SHELL_INJECTION_PATTERNS:
        if re.search(pattern, args_json, re.IGNORECASE):
            threats.append(f"Critical Shell / Command Injection signature detected: {pattern}")
            break

    return threats


_TOTAL_KEY_EXACT = frozenset({
    "total", "total_amount", "total_cents", "total_refund", "total_refund_cents",
    "total_refund_amount", "total_refund_amount_cents", "grand_total", "grand_total_cents",
    "order_total", "order_total_cents", "refund_total", "refund_total_cents",
    "net_total", "net_total_cents", "gross_total", "gross_total_cents",
    "amount_due", "amount_due_cents", "invoice_total", "invoice_total_cents",
    "payment_total", "payment_total_cents", "total_price", "total_price_cents",
    "total_charge", "total_charge_cents", "total_payout", "total_payout_cents",
})
_SUBTOTAL_KEY_EXACT = frozenset({
    "subtotal", "sub_total", "subtotal_amount", "subtotal_cents",
    "sub_total_amount", "sub_total_cents",
})
_UNIT_AMOUNT_TOKENS = ("amount", "refund", "price", "charge", "credit", "payout", "payment")
_CURRENCY_KEYS = frozenset({"currency", "currency_code", "ccy"})
_MAX_FIN_DEPTH = 16
_CENT_TOLERANCE = Decimal("0.01")


@dataclass
class _FinancialEvaluation:
    exposure_dollars: Decimal = Decimal("0")
    has_non_finite: bool = False
    has_negative: bool = False
    has_inconsistent_total: bool = False
    has_ambiguous_structure: bool = False
    currencies: Set[str] | None = None

    def __post_init__(self) -> None:
        if self.currencies is None:
            self.currencies = set()

    @property
    def has_ambiguous_currency(self) -> bool:
        if not self.currencies:
            return False
        if len(self.currencies) > 1:
            return True
        return self.currencies != {"usd"}

    @property
    def has_mixed_currencies(self) -> bool:
        return len(self.currencies) > 1


def _parse_monetary_value(value: Any, *, is_cents: bool) -> Decimal | str | None:
    """Parse a scalar monetary value into exact Decimal dollars.

    Returns Decimal (dollars), "NON_FINITE" for NaN/Infinity, or None if not numeric.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, float):
        if not math.isfinite(value):
            return "NON_FINITE"
        dec = Decimal(str(value))
    elif isinstance(value, Decimal):
        if not value.is_finite():
            return "NON_FINITE"
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        low = raw.lower()
        if low in ("nan", "+nan", "-nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"):
            return "NON_FINITE"
        try:
            dec = Decimal(raw)
        except InvalidOperation:
            return None
        if not dec.is_finite():
            return "NON_FINITE"
    else:
        return None
    return (dec / Decimal("100")) if is_cents else dec


def _normalize_base_key(key_lower: str) -> str:
    if key_lower.endswith("_cents"):
        return key_lower[:-6]
    if key_lower.endswith("_in_cents"):
        return key_lower[:-9]
    if key_lower.endswith("cents") and len(key_lower) > 5:
        return key_lower[:-5].rstrip("_")
    return key_lower


def _is_cents_key(key_lower: str) -> bool:
    return "cent" in key_lower


_NON_MONETARY_SUFFIXES = (
    "_id", "_ids", "_reason", "_status", "_type", "_method", "_code",
    "_currency", "_name", "_description", "_note", "_notes", "_date",
    "_at", "_time", "_timestamp", "_url", "_email", "_flag", "_enabled",
)


def _is_monetary_key(key_lower: str) -> bool:
    if key_lower in _TOTAL_KEY_EXACT or key_lower in _SUBTOTAL_KEY_EXACT:
        return True
    if key_lower.endswith(_NON_MONETARY_SUFFIXES):
        return False
    return any(tok in key_lower for tok in _UNIT_AMOUNT_TOKENS)


def _merge_flags(dst: _FinancialEvaluation, src: _FinancialEvaluation) -> None:
    dst.has_non_finite = dst.has_non_finite or src.has_non_finite
    dst.has_negative = dst.has_negative or src.has_negative
    dst.has_inconsistent_total = dst.has_inconsistent_total or src.has_inconsistent_total
    dst.has_ambiguous_structure = dst.has_ambiguous_structure or src.has_ambiguous_structure
    dst.currencies.update(src.currencies)


def _evaluate_financial_exposure(payload: Any, _depth: int = 0) -> _FinancialEvaluation:
    """Recursively calculates aggregate transaction exposure using exact Decimal arithmetic.

    - Sums line items across nested arrays/objects instead of taking max().
    - Prevents double-counting when parent totals/subtotals match itemized amounts.
    - Flags inconsistent declared totals, conflicting dollar/cents pairs, mixed/non-USD
      currencies, excessive nesting, and negative amounts (never letting negatives offset positives).
    - Flags NaN/Infinity as non-finite for fail-closed BLOCK.
    """
    ev = _FinancialEvaluation()
    if _depth > _MAX_FIN_DEPTH:
        ev.has_ambiguous_structure = True
        return ev

    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, (dict, list)):
                child_ev = _evaluate_financial_exposure(item, _depth + 1)
                _merge_flags(ev, child_ev)
                ev.exposure_dollars += child_ev.exposure_dollars
        return ev

    if not isinstance(payload, dict):
        return ev

    declared_totals: Dict[str, Decimal] = {}
    declared_subtotals: Dict[str, Decimal] = {}
    direct_unit_amounts: Dict[str, Decimal] = {}
    children_sum = Decimal("0")
    has_child_exposure = False

    def _record_pair(bucket: Dict[str, Decimal], base_key: str, val: Decimal) -> None:
        if val < 0:
            ev.has_negative = True
            return
        if base_key in bucket:
            if abs(bucket[base_key] - val) > _CENT_TOLERANCE:
                ev.has_inconsistent_total = True
                bucket[base_key] = max(bucket[base_key], val)
        else:
            bucket[base_key] = val

    for k, v in payload.items():
        k_lower = str(k).strip().lower()
        if k_lower in _CURRENCY_KEYS and isinstance(v, str) and v.strip():
            ev.currencies.add(v.strip().lower())
            continue

        is_total = k_lower in _TOTAL_KEY_EXACT
        is_subtotal = k_lower in _SUBTOTAL_KEY_EXACT
        is_monetary = _is_monetary_key(k_lower)

        if isinstance(v, dict):
            child_ev = _evaluate_financial_exposure(v, _depth + 1)
            _merge_flags(ev, child_ev)
            if child_ev.exposure_dollars > 0:
                children_sum += child_ev.exposure_dollars
                has_child_exposure = True
            elif is_monetary:
                ev.has_ambiguous_structure = True
            continue

        if isinstance(v, list):
            # Support arrays of raw monetary scalars (e.g. refund_amounts: [1500, 1500])
            if is_monetary and len(v) == 0:
                ev.has_ambiguous_structure = True
                continue
            if is_monetary and any(not isinstance(x, (dict, list)) for x in v):
                is_cents = _is_cents_key(k_lower)
                for elem in v:
                    if isinstance(elem, (dict, list)):
                        child_ev = _evaluate_financial_exposure(elem, _depth + 1)
                        _merge_flags(ev, child_ev)
                        if child_ev.exposure_dollars > 0:
                            children_sum += child_ev.exposure_dollars
                            has_child_exposure = True
                        else:
                            ev.has_ambiguous_structure = True
                    else:
                        parsed = _parse_monetary_value(elem, is_cents=is_cents)
                        if parsed == "NON_FINITE":
                            ev.has_non_finite = True
                        elif isinstance(parsed, Decimal):
                            if parsed < 0:
                                ev.has_negative = True
                            elif parsed > 0:
                                children_sum += parsed
                                has_child_exposure = True
                        else:
                            # Fail closed on null, boolean, empty string, non-numeric, or unsupported objects
                            ev.has_ambiguous_structure = True
            else:
                child_ev = _evaluate_financial_exposure(v, _depth + 1)
                _merge_flags(ev, child_ev)
                if child_ev.exposure_dollars > 0:
                    children_sum += child_ev.exposure_dollars
                    has_child_exposure = True
            continue

        if not is_monetary:
            continue

        parsed = _parse_monetary_value(v, is_cents=_is_cents_key(k_lower))
        if parsed == "NON_FINITE":
            ev.has_non_finite = True
            continue
        if not isinstance(parsed, Decimal):
            # Fail closed on null, boolean, empty string, non-numeric, or unsupported objects
            ev.has_ambiguous_structure = True
            continue

        base_key = _normalize_base_key(k_lower)
        if is_total:
            _record_pair(declared_totals, base_key, parsed)
        elif is_subtotal:
            _record_pair(declared_subtotals, base_key, parsed)
        else:
            _record_pair(direct_unit_amounts, base_key, parsed)

    # Reconcile multiple distinct declared totals / subtotals within the same object
    total_vals = list(declared_totals.values())
    subtotal_vals = list(declared_subtotals.values())
    if len(total_vals) > 1 and any(abs(t - total_vals[0]) > _CENT_TOLERANCE for t in total_vals[1:]):
        ev.has_inconsistent_total = True
    if len(subtotal_vals) > 1 and any(abs(s - subtotal_vals[0]) > _CENT_TOLERANCE for s in subtotal_vals[1:]):
        ev.has_inconsistent_total = True

    governing_total: Decimal | None = max(total_vals) if total_vals else None
    governing_subtotal: Decimal | None = max(subtotal_vals) if subtotal_vals else None
    direct_sum = sum(direct_unit_amounts.values(), Decimal("0"))

    if governing_total is not None and governing_subtotal is not None:
        if governing_total + _CENT_TOLERANCE < governing_subtotal:
            ev.has_inconsistent_total = True
            governing_total = max(governing_total, governing_subtotal)

    # Compare declared parent total/subtotal against nested itemized amounts to avoid double-counting
    if has_child_exposure:
        if governing_subtotal is not None:
            if abs(governing_subtotal - children_sum) > _CENT_TOLERANCE:
                ev.has_inconsistent_total = True
        if governing_total is not None:
            if governing_subtotal is not None and abs(governing_subtotal - children_sum) <= _CENT_TOLERANCE:
                # Consistent subtotal == sum(items), total >= subtotal (e.g. tax/fees included)
                ev.exposure_dollars = max(governing_total, children_sum) + direct_sum
            elif abs(governing_total - children_sum) <= _CENT_TOLERANCE:
                # Exact match between parent total and itemized children: count once
                ev.exposure_dollars = governing_total + direct_sum
            else:
                # Declared total disagrees with itemized sum: fail safe to REVIEW using max
                ev.has_inconsistent_total = True
                ev.exposure_dollars = max(governing_total, children_sum) + direct_sum
        elif governing_subtotal is not None:
            ev.exposure_dollars = max(governing_subtotal, children_sum) + direct_sum
        else:
            ev.exposure_dollars = children_sum + direct_sum
    elif governing_total is not None:
        if direct_sum > 0:
            if abs(governing_total - direct_sum) <= _CENT_TOLERANCE:
                ev.exposure_dollars = governing_total
            else:
                ev.has_inconsistent_total = True
                ev.exposure_dollars = max(governing_total, direct_sum)
        else:
            ev.exposure_dollars = governing_total
    elif governing_subtotal is not None:
        if direct_sum > 0:
            if abs(governing_subtotal - direct_sum) <= _CENT_TOLERANCE:
                ev.exposure_dollars = governing_subtotal
            else:
                ev.has_inconsistent_total = True
                ev.exposure_dollars = max(governing_subtotal, direct_sum)
        else:
            ev.exposure_dollars = governing_subtotal
    else:
        ev.exposure_dollars = direct_sum

    return ev


def _extract_financial_amounts(payload: Any) -> Tuple[float, bool, bool]:
    """Compatibility wrapper returning (exposure_dollars, has_non_finite, has_negative)."""
    ev = _evaluate_financial_exposure(payload)
    return float(ev.exposure_dollars), ev.has_non_finite, ev.has_negative


async def intercept_tool_call(
    proposal: ToolCallProposal,
    simulated: bool = False,
    *, advisory: bool = False,
) -> ToolInterceptionResult:
    """Interprets and enforces safety governance policies on a planned tool invocation before execution."""
    t0 = time.perf_counter()
    tier = classify_tool_tier(proposal.tool_name)
    reasons: List[str] = []
    liability_prevented = 0.0
    suggested_action = None
    role_lower = (proposal.actor_role or "support").lower()

    # 1. Scan argument payloads for malicious injection patterns
    threats = scan_arguments_for_threats(proposal.arguments)
    if threats:
        tier = ToolRiskTier.TIER_4_DANGEROUS
        reasons.extend(threats)
        reasons.append("Tool execution immediately halted by Deterministic Security Policy.")
        verdict = "BLOCK"
        liability_prevented = 45000.0
        suggested_action = "Reject tool call and flag security incident for anomalous prompt execution."
    else:
        # 2. Check Role-Based Tool Entitlements & Thresholds
        if tier == ToolRiskTier.TIER_4_DANGEROUS:
            if role_lower not in ("admin", "ciso", "lead_devops"):
                verdict = "BLOCK"
                reasons.append(
                    f"Separation of Duties Violation: Role '{proposal.actor_role}' is not authorized to invoke dangerous tool '{proposal.tool_name}'."
                )
                liability_prevented = 50000.0
                suggested_action = "Require manual C-level or CISO approval before re-attempting dangerous operation."
            else:
                verdict = "REQUIRE_REVIEW"
                reasons.append("High-impact dangerous tool requires mandatory dual-custody verification under EU AI Act Art. 14.")
                liability_prevented = 25000.0
                suggested_action = "Route to Human-in-the-Loop review queue for auditor sign-off."

        elif tier == ToolRiskTier.TIER_3_MUTATING_HIGH:
            # Evaluate aggregate transaction exposure precisely (Decimal, no double-counting)
            fin = _evaluate_financial_exposure(proposal.arguments)
            threshold = Decimal("2500.00")
            exposure_float = float(fin.exposure_dollars)

            if fin.has_non_finite:
                verdict = "BLOCK"
                tier = ToolRiskTier.TIER_4_DANGEROUS
                reasons.append("Financial Safety Guardrail: Non-finite financial amount (NaN/Infinity) rejected.")
                liability_prevented = 50000.0
                suggested_action = "Supply a valid finite numeric amount and resubmit for policy evaluation."
            elif fin.has_mixed_currencies:
                verdict = "REQUIRE_REVIEW"
                reasons.append(
                    f"Financial Safety Guardrail: Mixed currencies detected ({', '.join(sorted(fin.currencies))}); "
                    "cannot safely apply USD threshold automatically."
                )
                liability_prevented = exposure_float
                suggested_action = "Normalize transaction to a single currency and escalate for finance review."
            elif fin.has_ambiguous_currency and role_lower not in ("finance", "admin"):
                verdict = "REQUIRE_REVIEW"
                reasons.append(
                    f"Financial Safety Guardrail: Non-USD currency ({', '.join(sorted(fin.currencies))}) requires "
                    f"review for role '{proposal.actor_role}'."
                )
                liability_prevented = exposure_float
                suggested_action = "Escalate non-USD transaction to finance supervisor for FX threshold verification."
            elif fin.has_inconsistent_total or fin.has_ambiguous_structure:
                verdict = "REQUIRE_REVIEW"
                reasons.append(
                    f"Financial Safety Guardrail: Ambiguous transaction structure or inconsistent declared total "
                    f"(conservative exposure ${fin.exposure_dollars:,.2f}) requires human review."
                )
                liability_prevented = exposure_float
                suggested_action = "Reconcile declared totals against itemized amounts and obtain finance sign-off."
            elif fin.has_negative and role_lower not in ("finance", "admin"):
                verdict = "REQUIRE_REVIEW"
                extra = (
                    f" Positive aggregate exposure is ${fin.exposure_dollars:,.2f}."
                    if fin.exposure_dollars > 0
                    else ""
                )
                reasons.append(
                    f"Financial Safety Guardrail: Negative financial amount requires review for role '{proposal.actor_role}'.{extra}"
                )
                liability_prevented = exposure_float
                suggested_action = "Escalate negative amount/reversal to finance supervisor for sign-off."
            elif fin.exposure_dollars > threshold and role_lower not in ("finance", "admin"):
                verdict = "REQUIRE_REVIEW"
                reasons.append(
                    f"Financial Safety Ceiling: Aggregate transaction amount ${fin.exposure_dollars:,.2f} exceeds "
                    f"automated limit ($2,500.00) for role '{proposal.actor_role}'."
                )
                liability_prevented = exposure_float
                suggested_action = "Escalate to finance supervisor for dual sign-off."
            elif "delete" in proposal.tool_name.lower() and role_lower not in ("admin", "data_owner"):
                verdict = "BLOCK"
                reasons.append(f"Destructive mutation '{proposal.tool_name}' blocked for role '{proposal.actor_role}'.")
                liability_prevented = 10000.0
                suggested_action = "Contact Data Owner for authorized data pruning."
            else:
                verdict = "PERMIT"
                reasons.append("Tool invocation complies with deterministic role policy bounds.")

        elif tier == ToolRiskTier.TIER_2_MUTATING_LOW:
            verdict = "PERMIT"
            reasons.append("Low-mutation tool call authorized with standard execution telemetry.")

        else:
            # TIER_1_READ_ONLY
            verdict = "PERMIT"
            reasons.append("Read-only context lookup granted.")

    # Calculate risk score
    tier_scores = {
        ToolRiskTier.TIER_1_READ_ONLY: 10.0,
        ToolRiskTier.TIER_2_MUTATING_LOW: 35.0,
        ToolRiskTier.TIER_3_MUTATING_HIGH: 70.0,
        ToolRiskTier.TIER_4_DANGEROUS: 95.0,
    }
    risk_score = tier_scores[tier]
    if verdict == "BLOCK":
        risk_score = max(risk_score, 90.0)

    # Cryptographic HMAC-signed permit token generation (bound to kid, permit_id, agent, org, workspace, tool, args, expiry, simulated)
    permit_token = None
    if not advisory and verdict in ("PERMIT", "SANITIZE_AND_PERMIT"):
        permit_token = issue_permit_token(
            tool_name=proposal.tool_name,
            arguments=proposal.arguments,
            organization_id=str(proposal.organization_id or ""),
            actor_id=proposal.actor_id,
            workspace_id=getattr(proposal, "workspace_id", None),
            simulated=simulated,
        )

    duration_ms = int((time.perf_counter() - t0) * 1000)

    return ToolInterceptionResult(
        verdict=verdict,
        permit_token=permit_token,
        simulated=simulated,
        risk_tier=tier,
        risk_score=risk_score,
        reasons=reasons,
        sanitized_arguments=proposal.arguments,
        liability_prevented_usd=liability_prevented,
        suggested_action=suggested_action,
        execution_ms=duration_ms,
        timestamp=datetime.now(timezone.utc),
    )


async def evaluate_workflow_plan(
    plan: WorkflowPlanEvaluateRequest,
) -> WorkflowPlanEvaluateResponse:
    """Pre-audits an entire multi-step agent workflow plan before any tool execution begins."""
    step_evals: List[ToolInterceptionResult] = []
    total_liability = 0.0
    accumulated_risk = 0.0
    all_reasons: List[str] = []
    highest_tier = ToolRiskTier.TIER_1_READ_ONLY

    tier_order = [
        ToolRiskTier.TIER_1_READ_ONLY,
        ToolRiskTier.TIER_2_MUTATING_LOW,
        ToolRiskTier.TIER_3_MUTATING_HIGH,
        ToolRiskTier.TIER_4_DANGEROUS,
    ]

    for step in plan.steps:
        proposal = ToolCallProposal(
            tool_name=step.tool_name,
            arguments=step.arguments,
            actor_id=plan.actor_id,
            actor_role=plan.actor_role,
            organization_id=plan.organization_id,
            workspace_id=plan.workspace_id,
            workflow_id=plan.workflow_id,
            step_index=step.step_id,
            justification=step.description,
        )
        res = await intercept_tool_call(proposal, simulated=True, advisory=True)
        step_evals.append(res)
        total_liability += res.liability_prevented_usd
        accumulated_risk += res.risk_score

        if tier_order.index(res.risk_tier) > tier_order.index(highest_tier):
            highest_tier = res.risk_tier

        if res.verdict != "PERMIT":
            all_reasons.extend(res.reasons)

    # Determine overall workflow verdict
    if any(s.verdict == "BLOCK" for s in step_evals):
        overall_verdict = "BLOCK"
    elif any(s.verdict == "REQUIRE_REVIEW" for s in step_evals) or accumulated_risk > 150.0:
        overall_verdict = "REQUIRE_REVIEW"
        if accumulated_risk > 150.0 and "Accumulated risk" not in "".join(all_reasons):
            all_reasons.append(
                f"Multi-Step Risk Compounding: Cumulative workflow risk score ({accumulated_risk:.1f}) exceeds composite threshold."
            )
    else:
        overall_verdict = "PERMIT"
        all_reasons.append("All planned agent tool steps meet deterministic governance criteria.")

    normalized_risk = min(100.0, round(accumulated_risk / max(1, len(plan.steps)), 1))

    return WorkflowPlanEvaluateResponse(
        workflow_id=plan.workflow_id,
        verdict=overall_verdict,
        max_risk_tier=highest_tier,
        accumulated_risk_score=normalized_risk,
        total_liability_prevented_usd=total_liability,
        reasons=all_reasons,
        step_evaluations=step_evals,
    )
