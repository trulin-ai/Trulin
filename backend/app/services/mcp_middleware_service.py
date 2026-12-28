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

from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.mcp import McpConsumedPermit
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
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def issue_permit_token(
    tool_name: str,
    arguments: Dict[str, Any],
    organization_id: str,
    actor_id: str,
    workspace_id: Optional[str] = None,
    policy_decision_id: Optional[str] = None,
    ttl_seconds: int = DEFAULT_PERMIT_TTL_SECONDS,
    simulated: bool = False,
) -> str:
    """Issues a short-lived HMAC-SHA256 signed permit token using the active keyring kid."""
    active_kid, keyring = settings.get_permit_keyring()
    secret = keyring[active_kid].encode("utf-8")
    now = int(time.time())
    claims = {
        "kid": active_kid,
        "jti": str(uuid.uuid4()),
        "agent_id": actor_id,
        "org_id": organization_id,
        "ws_id": workspace_id,
        "tool": tool_name,
        "args_hash": _canonical_args_hash(arguments),
        "iat": now,
        "exp": now + ttl_seconds,
        "decision_id": policy_decision_id or f"dec_{uuid.uuid4().hex[:12]}",
        "simulated": bool(simulated),
    }
    payload_b64 = base64.urlsafe_b64encode(
        json.dumps(claims, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    sig = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return f"permit_{payload_b64}.{sig}"


def verify_permit_token(
    permit_token: Optional[str],
    tool_name: str,
    arguments: Dict[str, Any],
    organization_id: str,
    workspace_id: Optional[str] = None,
    expected_agent_id: Optional[str] = None,
    reject_simulated: bool = True,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """
    Validates permit in strict order:
    1. Format & kid keyring lookup & HMAC signature
    2. Expiry (exp)
    3. Simulated flag (rejected if reject_simulated=True)
    4. Bindings (tool, org_id, ws_id, agent_id, args_hash)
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
    if workspace_id is not None and claims.get("ws_id") != workspace_id:
        return False, "Permit token workspace_id mismatch", None
    if expected_agent_id is not None and claims.get("agent_id") != expected_agent_id:
        return False, "Permit token agent_id mismatch", None
    if claims.get("args_hash") != _canonical_args_hash(arguments):
        return False, "Permit token arguments_hash mismatch", None

    return True, "Valid permit token", claims


async def consume_permit_and_verify(
    db: AsyncSession,
    permit_token: Optional[str],
    tool_name: str,
    arguments: Dict[str, Any],
    organization_id: str,
    workspace_id: Optional[str] = None,
    expected_agent_id: Optional[str] = None,
    reject_simulated: bool = True,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """
    Validates signature, exp, simulated, and bindings BEFORE atomically consuming jti
    in mcp_consumed_permits via INSERT ... ON CONFLICT (jti) DO NOTHING.
    """
    is_valid, reason, claims = verify_permit_token(
        permit_token=permit_token,
        tool_name=tool_name,
        arguments=arguments,
        organization_id=organization_id,
        workspace_id=workspace_id,
        expected_agent_id=expected_agent_id,
        reject_simulated=reject_simulated,
    )
    if not is_valid or not claims:
        return False, reason, None

    jti = str(claims.get("jti", ""))
    exp_ts = int(claims.get("exp", 0))
    if not jti or not exp_ts:
        return False, "Permit missing jti or exp", None

    expires_at = datetime.fromtimestamp(exp_ts, tz=timezone.utc)
    try:
        org_uuid = uuid.UUID(str(organization_id))
    except Exception:
        return False, "Invalid organization_id", None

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
    await db.commit()

    # Probabilistic purge of expired consumed rows past skew allowance (keeps DELETE off the hot path)
    if random.random() < PERMIT_PURGE_PROBABILITY:
        try:
            purge_cutoff = datetime.now(timezone.utc) - timedelta(seconds=PERMIT_PURGE_SKEW_SECONDS)
            await db.execute(
                delete(McpConsumedPermit).where(McpConsumedPermit.expires_at < purge_cutoff)
            )
            await db.commit()
        except Exception:
            await db.rollback()

    if not inserted:
        return False, "Permit already consumed (replay blocked)", None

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
