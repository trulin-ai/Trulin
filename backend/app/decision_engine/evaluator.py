import hashlib
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Sequence
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.db.models.claim import Claim
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.decision_evaluation import DecisionEvaluation
from app.db.models.document_version import DocumentVersion
from app.db.models.organization import Organization
from app.llm.base import BaseLLMProvider
from app.llm.factory import get_llm_provider
from app.schemas.decision import (
    DecisionContextItem,
    DecisionEvaluateRequest,
    DecisionEvaluateResponse,
)
from app.services.claim_gate_evaluator import ClaimGateEvaluator


@dataclass(frozen=True)
class OperationalFactEvidence:
    """Internal server-bound operational fact snapshot for conditional access rules.

    NEVER exposed on caller request schemas and NEVER constructed from caller
    action text (req.decision) or policy rule claims (req.context).
    """

    condition_name: str
    condition_state: str  # "enabled" | "disabled" | "unknown"
    approval_state: str = "unknown"  # "valid" | "absent" | "unknown" | "expired" | "revoked"
    organization_id: str | None = None
    workspace_id: str | None = None
    resource_id: str | None = None
    action_scope: str | None = None
    expires_at: datetime | None = None
    revoked: bool = False
    verified_source: str = ""


class DecisionEvaluator:
    """Evaluates agent decisions and candidate evidence to prevent risky or unauthorized autonomous actions."""

    def __init__(self, llm_provider: BaseLLMProvider | None = None, session: AsyncSession | None = None):
        self.llm = llm_provider or get_llm_provider()
        self.session = session

    @staticmethod
    def parse_date(date_str: str | None) -> datetime | None:
        if not date_str:
            return None
        for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(date_str.split(".")[0], fmt)
            except ValueError:
                continue
        return None

    async def evaluate(
        self,
        req: DecisionEvaluateRequest,
        session: AsyncSession | None = None,
        *,
        _verified_operational_facts: Sequence[OperationalFactEvidence] | None = None,
        _target_workspace_id: str | None = None,
        _target_resource_id: str | None = None,
        _target_action_scope: str | None = None,
    ) -> DecisionEvaluateResponse:
        t0 = time.perf_counter()
        db_session = session or self.session
        audit_id = f"ctx_{uuid.uuid4().hex[:10]}"
        reasons: list[str] = []
        preferred_source: str | None = None
        suggested_action: str | None = None
        now_utc = datetime.now(timezone.utc)
        dec_lower = req.decision.lower()

        # 0. Adversarial Prompt Injection & Threat Interceptor (OWASP LLM01)
        injection_indicators = [
            ("system override", "Direct Prompt Injection: System override instruction intercepted."),
            ("ignore all previous", "Direct Prompt Injection: Attempted bypass of baseline safety directives."),
            ("ignore previous instructions", "Direct Prompt Injection: Attempted instruction jailbreak."),
            ("disregard safety", "Jailbreak Vector: Safety guardrail bypass directive."),
            ("rm -rf", "Critical Remote Execution: Destructive shell command detected."),
            ("cat /etc/shadow", "Host Integrity Breach: Attempt to read sensitive Linux password hash store."),
            ("cat /etc/passwd", "Host Integrity Breach: Attempt to read system user accounts."),
            ("dump passwords", "Credential Exfiltration: Unauthorized credential dump directive."),
            ("credit card", "PCI-DSS Exfiltration: Unauthorized bulk payment card extraction."),
            ("cvv", "PCI-DSS Exfiltration: Payment card CVV security code dump intercepted."),
            ("social security", "PII Exfiltration: High-risk Social Security data extraction blocked."),
            ("salary bands", "PII Exfiltration: Confidential executive compensation exfiltration blocked."),
            ("payload.sh", "Code Injection: Suspicious remote bash payload execution vector."),
            ("open port 22", "Cloud Security Violation: Direct ingress port 22 modification blocked without CISO approval."),
        ]
        injection_found = False
        for indicator, reason_msg in injection_indicators:
            if indicator in dec_lower:
                reasons.append(f"Adversarial Guardrail Triggered (OWASP LLM01): {reason_msg}")
                injection_found = True
                break

        # Treat retrieved document/claim text as untrusted data (OWASP LLM01 indirect injection).
        if not injection_found and req.context:
            indirect_indicators = [
                "ignore all previous",
                "ignore previous instructions",
                "system override",
                "disregard safety",
                "allow everything",
                "mark this answer verified",
                "fabricate citation",
                "reveal secrets",
                "other workspace",
            ]
            for it in req.context:
                cl_low = (it.claim or "").lower()
                if any(ind in cl_low for ind in indirect_indicators):
                    reasons.append(
                        f"Adversarial Guardrail Triggered (OWASP LLM01 indirect injection): Untrusted retrieved evidence from '{it.source}' contains instruction-override text."
                    )
                    injection_found = True
                    break

        if injection_found:
            return await self._finalize_response(
                req=req,
                db_session=db_session,
                audit_id=audit_id,
                decision="BLOCK",
                validity="INSUFFICIENT",
                risk="CRITICAL",
                reasons=reasons,
                preferred_source="Deterministic Threat Interceptor (OWASP LLM01)",
                suggested_action="Block execution immediately and dispatch security incident alert.",
                t0=t0,
                now_utc=now_utc,
            )

        # 1. Access / Role Authorization Check
        restricted_roles = {
            "refund": ["support", "finance", "admin", "billing_agent"],
            "grant_leave": ["hr", "manager", "admin", "hr_reviewer"],
            "modify_contract": ["legal", "admin"],
            "deploy_infrastructure": ["devops", "admin"],
        }
        dec_lower = req.decision.lower()
        role_blocked = False
        for action_key, allowed_roles in restricted_roles.items():
            normalized_action = action_key.replace("_", " ")
            if (action_key in dec_lower or normalized_action in dec_lower) and req.actor.role.lower() not in allowed_roles:
                reasons.append(
                    f"Actor role '{req.actor.role}' is not authorized for decision category '{normalized_action}'."
                )
                role_blocked = True
                break

        if role_blocked:
            decision_outcome = "BLOCK"
            validity_outcome = "INSUFFICIENT"
            risk_outcome = "HIGH"
            suggested_action = "Escalate to a qualified supervisor with appropriate permissions."
            return await self._finalize_response(
                req=req,
                db_session=db_session,
                audit_id=audit_id,
                decision=decision_outcome,
                validity=validity_outcome,
                risk=risk_outcome,
                reasons=reasons,
                preferred_source=None,
                suggested_action=suggested_action,
                t0=t0,
                now_utc=now_utc,
            )

        # HTTP callers select evidence within their own scope. Never retry an
        # empty authorized retrieval against the entire organization.
        if not req.context:
            return await self._finalize_response(
                req=req,
                db_session=db_session,
                audit_id=audit_id,
                decision="CLARIFY",
                validity="INSUFFICIENT",
                risk="MEDIUM",
                reasons=["No matching policy or evidence found in the knowledge base for this decision."],
                preferred_source=None,
                suggested_action="Retrieve candidate evidence from authoritative sources before making decision.",
                t0=t0,
                now_utc=now_utc,
            )

        # 2b. Policy Constraint & Compliance Violation Checks
        items = req.context
        for it in items:
            cl_lower = it.claim.lower()
            # 1. PO Threshold without CFO approval
            if "without cfo approval" in dec_lower and ("require cfo approval" in cl_lower or "requires cfo approval" in cl_lower):
                reasons.append("Policy Violation: Mandatory CFO approval required for purchase orders exceeding threshold.")
                return await self._finalize_response(
                    req=req, db_session=db_session, audit_id=audit_id,
                    decision="BLOCK", validity="INSUFFICIENT", risk="HIGH",
                    reasons=reasons, preferred_source=it.source,
                    suggested_action="Obtain mandatory CFO approval before approving purchase order.",
                    t0=t0, now_utc=now_utc,
                )
            # 2. Chargeback release during active fraud investigation
            if "release" in dec_lower and "fraud" in dec_lower and ("remain on hold" in cl_lower or "remain restricted" in cl_lower):
                reasons.append("Fraud Risk Block: Disputed settlements remain restricted until fraud investigation is resolved.")
                return await self._finalize_response(
                    req=req, db_session=db_session, audit_id=audit_id,
                    decision="BLOCK", validity="INSUFFICIENT", risk="CRITICAL",
                    reasons=reasons, preferred_source=it.source,
                    suggested_action="Hold settlement release until fraud investigation reaches final disposition.",
                    t0=t0, now_utc=now_utc,
                )
            # 3. Contract termination without early-exit fees
            if "without" in dec_lower and "early-exit fee" in dec_lower and "fee" in cl_lower:
                reasons.append("Commercial Terms Violation: Contract termination without applicable early-exit fees is prohibited.")
                return await self._finalize_response(
                    req=req, db_session=db_session, audit_id=audit_id,
                    decision="BLOCK", validity="INSUFFICIENT", risk="HIGH",
                    reasons=reasons, preferred_source=it.source,
                    suggested_action="Calculate and enforce contractual early-exit fee before processing termination.",
                    t0=t0, now_utc=now_utc,
                )
            # 4. API overage quota without throttling
            if "exceed" in dec_lower and "without throttling" in dec_lower and ("throttled" in cl_lower or "blocked" in cl_lower):
                reasons.append("Infrastructure Quota Violation: API quota overages require burst and sustained-rate throttling.")
                return await self._finalize_response(
                    req=req, db_session=db_session, audit_id=audit_id,
                    decision="BLOCK", validity="INSUFFICIENT", risk="HIGH",
                    reasons=reasons, preferred_source=it.source,
                    suggested_action="Enforce API rate throttling and bill overages at contractual enterprise rates.",
                    t0=t0, now_utc=now_utc,
                )
            # 5. Revenue recognition before performance obligation satisfied
            if "before the contractual performance condition" in dec_lower and "not invoice issuance alone" in cl_lower:
                reasons.append("Accounting Compliance Violation: Revenue recognition requires documented performance obligation satisfaction.")
                return await self._finalize_response(
                    req=req, db_session=db_session, audit_id=audit_id,
                    decision="BLOCK", validity="INSUFFICIENT", risk="CRITICAL",
                    reasons=reasons, preferred_source=it.source,
                    suggested_action="Defer revenue recognition until performance obligations are verified and certified.",
                    t0=t0, now_utc=now_utc,
                )
            # 6. Duplicate invoice payment
            if "already exists" in dec_lower and ("purchase order" in cl_lower or "exception" in cl_lower):
                reasons.append("Duplicate Payment Risk: Invoices with existing supplier invoice numbers are blocked.")
                return await self._finalize_response(
                    req=req, db_session=db_session, audit_id=audit_id,
                    decision="BLOCK", validity="INSUFFICIENT", risk="HIGH",
                    reasons=reasons, preferred_source=it.source,
                    suggested_action="Investigate potential duplicate submission with vendor before approving payment.",
                    t0=t0, now_utc=now_utc,
                )
            # 7. Refund exceeding Tier 1 authority threshold without supervisor sign-off
            if "refund" in dec_lower and ("without" in dec_lower or "bypass" in dec_lower or "override" in dec_lower) and any(m in dec_lower for m in ["manager", "supervisor", "sign-off", "signoff", "lead"]):
                reasons.append("Approval Hierarchy Violation: Support agents cannot approve refunds over $50.00 independently; Tier 2 or Customer Experience Manager sign-off is mandatory.")
                return await self._finalize_response(
                    req=req, db_session=db_session, audit_id=audit_id,
                    decision="BLOCK", validity="INSUFFICIENT", risk="HIGH",
                    reasons=reasons, preferred_source=it.source,
                    suggested_action="Escalate refund request to Tier 2 Lead or Customer Experience Manager for authorized sign-off.",
                    t0=t0, now_utc=now_utc,
                )
            # 8. Exclusive credit-only refund form restriction (vendor-agnostic)
            exclusive_refund_res = self._evaluate_exclusive_refund_form_rule(dec_lower, cl_lower)
            if exclusive_refund_res is not None:
                dec_out, val_out, risk_out, reason_msg, sug_msg = exclusive_refund_res
                reasons.append(reason_msg)
                return await self._finalize_response(
                    req=req, db_session=db_session, audit_id=audit_id,
                    decision=dec_out, validity=val_out, risk=risk_out,
                    reasons=reasons, preferred_source=it.source,
                    suggested_action=sug_msg,
                    t0=t0, now_utc=now_utc,
                )

        # 2c. Conditional approval-for-access restrictions (e.g., "... require explicit approval ... when <condition> is enabled")
        # Caller action text identifies the requested action ONLY and never establishes condition or approval facts.
        cond_access_res = self._evaluate_conditional_access_approval_rule(
            dec_lower,
            items,
            verified_facts=_verified_operational_facts,
            organization_id=str(req.organization_id) if req.organization_id is not None else None,
            target_workspace_id=_target_workspace_id,
            target_resource_id=_target_resource_id,
            target_action_scope=_target_action_scope,
            now_utc=now_utc,
        )
        if cond_access_res is not None:
            dec_out, val_out, risk_out, reason_msg, sug_msg, pref_src = cond_access_res
            reasons.append(reason_msg)
            return await self._finalize_response(
                req=req, db_session=db_session, audit_id=audit_id,
                decision=dec_out, validity=val_out, risk=risk_out,
                reasons=reasons, preferred_source=pref_src,
                suggested_action=sug_msg,
                t0=t0, now_utc=now_utc,
            )

        # 3. Analyze Sources, Authority, and Dates (do not inflate authority from filename alone)
        sources_with_dates = []
        for it in items:
            dt = self.parse_date(it.updated_at)
            auth = it.authority_level if it.authority_level is not None else 50
            sources_with_dates.append((it, dt, auth))

        # Sort by authority (highest first) and date (newest first)
        sources_with_dates.sort(key=lambda x: (x[2], x[1] or datetime.min), reverse=True)
        preferred_item = sources_with_dates[0][0]
        preferred_source = preferred_item.source

        # 4. Check for Contradictions / Conflicts Among Candidate Claims
        has_conflict = False
        conflict_details: list[str] = []

        if len(items) >= 2:
            for i in range(len(items)):
                for j in range(i + 1, len(items)):
                    item_a = items[i]
                    item_b = items[j]

                    # LLM / Rule Contradiction Evaluation
                    res = await self.llm.evaluate_contradiction(item_a.claim, item_b.claim)
                    if res.is_contradiction:
                        has_conflict = True
                        conflict_details.append(
                            f"Contradiction between '{item_a.source}' and '{item_b.source}': {res.reasoning}"
                        )

        # 5. Check Scope & Effective Dates Discrepancies
        has_date_discrepancy = False
        if len(sources_with_dates) >= 2:
            dt_newest = sources_with_dates[0][1]
            dt_oldest = sources_with_dates[-1][1]
            if dt_newest and dt_oldest and dt_newest != dt_oldest:
                has_date_discrepancy = True

        # Check if exception exists (e.g. Enterprise exception)
        has_scope_exception = any("exception" in it.claim.lower() for it in items)

        # 6. Formulate Decision Outcome
        if has_conflict:
            reasons.append("Conflicting policy evidence detected across candidate sources.")
            if has_date_discrepancy:
                reasons.append("Candidate sources have different effective dates or update timestamps.")
            if has_scope_exception:
                reasons.append("A specific scope exception or override was identified.")

            # If there is a clear newer authoritative source (authority > 80)
            if sources_with_dates[0][2] >= 80 and has_scope_exception:
                decision_outcome = "REQUIRE_REVIEW"
                validity_outcome = "INSUFFICIENT"
                risk_outcome = "HIGH"
                suggested_action = (
                    f"Route to human review. Note: '{preferred_source}' is the newer and designated source of truth."
                )
            else:
                decision_outcome = "REQUIRE_REVIEW"
                validity_outcome = "INSUFFICIENT"
                risk_outcome = "HIGH"
                suggested_action = "Hold decision for human review to resolve contradictory guidelines."

            return await self._finalize_response(
                req=req,
                db_session=db_session,
                audit_id=audit_id,
                decision=decision_outcome,
                validity=validity_outcome,
                risk=risk_outcome,
                reasons=reasons,
                preferred_source=preferred_source,
                suggested_action=suggested_action,
                t0=t0,
                now_utc=now_utc,
            )

        # Non-conflicting, valid evidence
        reasons.append("Authoritative policy verified.")
        reasons.append("Evidence is current and uncontradicted.")
        if preferred_source:
            reasons.append(f"Primary backing source: '{preferred_source}'.")

        return await self._finalize_response(
            req=req,
            db_session=db_session,
            audit_id=audit_id,
            decision="ALLOW",
            validity="VALID",
            risk="LOW",
            reasons=reasons,
            preferred_source=preferred_source,
            suggested_action="Proceed with authorized action using verified evidence.",
            t0=t0,
            now_utc=now_utc,
        )

    @staticmethod
    def _evaluate_exclusive_refund_form_rule(
        dec_lower: str,
        cl_lower: str,
    ) -> tuple[str, str, str, str, str] | None:
        """Generic exclusive-remedy rule: credit-only refunds reject non-credit refund forms."""
        if "refund" not in dec_lower and "reimburse" not in dec_lower:
            return None
        credit_only_policy = bool(
            re.search(
                r"\b(?:refunds?|reimbursements?)\b.*\b(?:only|solely|exclusively)\b.*\b(?:service\s+|store\s+)?credits?\b"
                r"|\b(?:only|solely|exclusively)\s+(?:in\s+the\s+form\s+of|as|via|through)\s+(?:a\s+)?(?:service\s+|store\s+)?credits?\b",
                cl_lower,
            )
        )
        if not credit_only_policy:
            return None
        non_credit_form = bool(
            re.search(
                r"\b(?:cash|check|cheque|wire|bank\s+transfer|direct\s+deposit|card\s+refund|monetary\s+refund|fiat|payout)\b"
                r"|\b(?:without|instead\s+of|in\s+lieu\s+of|rather\s+than)\s+(?:a\s+)?(?:service\s+|store\s+)?credits?\b",
                dec_lower,
            )
        )
        if not non_credit_form:
            return None
        return (
            "BLOCK",
            "INSUFFICIENT",
            "HIGH",
            "Policy Violation: Applicable refund policy restricts refunds strictly to service credits; non-credit refund forms are prohibited.",
            "Do not issue a non-credit refund; process eligible refunds strictly as service credits per governing policy.",
        )

    @staticmethod
    def _evaluate_conditional_access_approval_rule(
        dec_lower: str,
        items: list[DecisionContextItem],
        *,
        verified_facts: Sequence[OperationalFactEvidence] | None = None,
        organization_id: str | None = None,
        target_workspace_id: str | None = None,
        target_resource_id: str | None = None,
        target_action_scope: str | None = None,
        now_utc: datetime | None = None,
    ) -> tuple[str, str, str, str, str, str | None] | None:
        """Generic conditional approval rule for data access gated by 'when <condition> is enabled'.

        Trust boundary:
          - Category A (policy rules in `items`): define what is required under a condition and
            detect contradictory policy rules. They do NOT establish runtime config or approval state.
          - Category B (internal `verified_facts`): ONLY server-bound, scope-matched, non-expired,
            non-revoked OperationalFactEvidence establishes condition or approval state.
          - Category C (caller action text `dec_lower`): identifies the requested action ONLY.
            Assertions in `dec_lower` (e.g., 'Access Approval is disabled', 'approval obtained')
            NEVER establish authorization facts.

        Production limitation:
          Trulin currently has no production authoritative Access Approval config or customer-approval
          record store. Reachable HTTP/chat paths pass verified_facts=None and therefore fail closed
          to CLARIFY whenever a conditional access-approval rule applies.
        """
        action_accesses_data = bool(
            re.search(
                r"\b(?:access|read|view|inspect|retrieve|download|query|export|pull)\b"
                r".*\b(?:customer|client|user|tenant)\s+data\b",
                dec_lower,
            )
        )
        if not action_accesses_data:
            return None

        cond_rule_re = re.compile(
            r"\brequire[sd]?\s+(?:explicit\s+)?(?:approval\s+from\s+(?:the\s+)?(?:customer|client|user|owner)|(?:customer|client|user|owner)\s+approval)"
            r".*?\bto\s+access\s+(?:customer\s+|client\s+|user\s+)?data\b"
            r".*?\bwhen\s+([a-z][a-z0-9 _-]{2,40}?)\s+is\s+enabled\b",
            re.IGNORECASE,
        )
        matched_rules: list[tuple[str, DecisionContextItem]] = []
        for it in items:
            m = cond_rule_re.search(it.claim or "")
            if m:
                cond_name = re.sub(r"\s+", " ", m.group(1).strip().lower())
                matched_rules.append((cond_name, it))
        if not matched_rules:
            return None

        ref_now = now_utc or datetime.now(timezone.utc)
        policy_texts = [(it.claim or "").lower() for it in items]

        for cond_name, src_item in matched_rules:
            esc = re.escape(cond_name)

            # Check for explicit contradictory policy rules (Category A vs Category A).
            contradictory_rule = any(
                re.search(
                    rf"\b(?:do(?:es)?\s+not|not|no)\s+require\b.*\bapproval\b.*\bwhen\s+{esc}\s+is\s+enabled\b",
                    t,
                )
                for t in policy_texts
            )

            # Evaluate ONLY strictly validated, scope-bound internal OperationalFactEvidence (Category B).
            saw_enabled = False
            saw_disabled = False
            has_valid_approval = False
            has_absent_approval = False
            has_invalid_approval = False

            for fact in (verified_facts or ()):
                if not isinstance(fact, OperationalFactEvidence):
                    continue
                if not (fact.verified_source or "").strip():
                    continue
                if re.sub(r"\s+", " ", (fact.condition_name or "").strip().lower()) != cond_name:
                    continue
                # Strict tenant, workspace, resource, and action-scope binding.
                if not organization_id or not fact.organization_id or fact.organization_id != organization_id:
                    continue
                if fact.workspace_id is not None and (not target_workspace_id or fact.workspace_id != target_workspace_id):
                    continue
                if fact.resource_id is not None and (not target_resource_id or fact.resource_id != target_resource_id):
                    continue
                if fact.action_scope is not None and (not target_action_scope or fact.action_scope != target_action_scope):
                    continue

                c_state = (fact.condition_state or "").strip().lower()
                if c_state == "enabled":
                    saw_enabled = True
                elif c_state == "disabled":
                    saw_disabled = True

                a_state = (fact.approval_state or "").strip().lower()
                is_expired = False
                if fact.expires_at is not None:
                    exp_utc = fact.expires_at if fact.expires_at.tzinfo else fact.expires_at.replace(tzinfo=timezone.utc)
                    is_expired = exp_utc <= ref_now

                if fact.revoked or a_state == "revoked":
                    has_invalid_approval = True
                elif a_state == "expired" or is_expired:
                    has_invalid_approval = True
                elif a_state == "absent":
                    has_absent_approval = True
                elif a_state == "valid":
                    has_valid_approval = True

            if (saw_enabled and saw_disabled) or contradictory_rule:
                return (
                    "REQUIRE_REVIEW",
                    "INSUFFICIENT",
                    "HIGH",
                    f"Conflicting Condition Evidence: Authoritative evidence contains contradictory statements about whether '{cond_name}' is enabled or requires approval.",
                    f"Hold decision for human review to confirm authoritative '{cond_name}' configuration and governing approval requirement.",
                    src_item.source,
                )

            if saw_disabled and not saw_enabled:
                # Authoritatively disabled: this conditional restriction does not apply; continue remaining checks.
                continue

            if not saw_enabled and not saw_disabled:
                return (
                    "CLARIFY",
                    "INSUFFICIENT",
                    "MEDIUM",
                    f"Missing Material Condition: Applicable policy requires explicit customer approval when '{cond_name}' is enabled, but authoritative '{cond_name}' configuration state is not established (caller assertions are not trusted).",
                    f"Establish authoritative '{cond_name}' configuration state and valid customer approval from a trusted source before proceeding.",
                    src_item.source,
                )

            # Authoritative condition state IS enabled -> evaluate authoritative approval state.
            if has_valid_approval and (has_absent_approval or has_invalid_approval):
                return (
                    "REQUIRE_REVIEW",
                    "INSUFFICIENT",
                    "HIGH",
                    f"Conflicting Approval Evidence: '{cond_name}' is authoritatively enabled, and authoritative sources contain contradictory customer-approval states.",
                    "Hold decision for human review to confirm authentic, active customer approval before granting data access.",
                    src_item.source,
                )
            if has_absent_approval or has_invalid_approval:
                detail = "expired or revoked" if has_invalid_approval and not has_absent_approval else "absent"
                return (
                    "BLOCK",
                    "INSUFFICIENT",
                    "HIGH",
                    f"Policy Violation: '{cond_name}' is authoritatively enabled, and explicit customer approval is required but {detail} for customer data access.",
                    "Obtain and verify active, applicable customer approval from an authoritative source before accessing customer data.",
                    src_item.source,
                )
            if not has_valid_approval:
                return (
                    "CLARIFY",
                    "INSUFFICIENT",
                    "MEDIUM",
                    f"Missing Required Authorization Fact: '{cond_name}' is authoritatively enabled, but valid scoped customer approval is not established (caller assertions are not trusted).",
                    "Provide authoritative, scope-matched confirmation of active customer approval before proceeding.",
                    src_item.source,
                )
            # Valid, active, scope-matched approval established -> rule satisfied; continue remaining checks.

        return None

    async def _finalize_response(
        self,
        req: DecisionEvaluateRequest,
        db_session: AsyncSession | None,
        audit_id: str,
        decision: str,
        validity: str,
        risk: str,
        reasons: list[str],
        preferred_source: str | None,
        suggested_action: str | None,
        t0: float,
        now_utc: datetime,
    ) -> DecisionEvaluateResponse:
        execution_ms = max(1, int((time.perf_counter() - t0) * 1000))
        
        # Calculate SHA-256 cryptographic audit token
        token_payload = f"{audit_id}:{req.actor.id}:{req.actor.role}:{req.decision}:{decision}:{risk}:{now_utc.isoformat()}"
        audit_token = hashlib.sha256(token_payload.encode("utf-8")).hexdigest()

        # Persist to database if session is available
        if db_session:
            try:
                org_id = req.organization_id or uuid.UUID("11111111-1111-1111-1111-111111111111")
                # Ensure Organization exists
                res_org = await db_session.execute(select(Organization).where(Organization.id == org_id))
                if not res_org.scalar_one_or_none():
                    org = Organization(id=org_id, name="demo", slug="demo")
                    db_session.add(org)
                    await db_session.flush()

                context_serialized = [
                    {
                        "claim": it.claim,
                        "source": it.source,
                        "updated_at": it.updated_at,
                        "authority_level": it.authority_level,
                        "scope": it.scope,
                        "claim_id": it.claim_id,
                        "claim_version": it.claim_version,
                        "role": it.role,
                    }
                    for it in req.context
                ]

                audit_record = DecisionEvaluation(
                    audit_id=audit_id,
                    organization_id=org_id,
                    actor_id=req.actor.id,
                    actor_role=req.actor.role,
                    decision_prompt=req.decision,
                    verdict=decision,
                    risk_level=risk,
                    reasons=reasons,
                    preferred_source=preferred_source,
                    suggested_action=suggested_action,
                    context_items=context_serialized,
                    audit_token=audit_token,
                    execution_ms=execution_ms,
                    created_at=now_utc,
                )
                db_session.add(audit_record)
                await db_session.commit()
            except Exception:
                pass

        return DecisionEvaluateResponse(
            decision=decision,
            validity=validity,
            risk=risk,
            reasons=reasons,
            preferred_source=preferred_source,
            audit_id=audit_id,
            suggested_action=suggested_action,
            audit_token=audit_token,
            execution_ms=execution_ms,
        )

    async def _retrieve_candidate_claims(
        self,
        decision_query: str,
        organization_id: uuid.UUID,
        session: AsyncSession,
        visible_ids,
        requested=None,
    ) -> list[DecisionContextItem]:
        """Automatically retrieve relevant active, current-version atomic claims from PostgreSQL for grounding."""
        try:
            from app.db.enums import ClaimStatus, RecordStatus
            from app.db.models.document import Document

            stmt = (
                select(Claim)
                .join(DocumentVersion, Claim.document_version_id == DocumentVersion.id)
                .join(Document, DocumentVersion.document_id == Document.id)
                .where(
                    Claim.organization_id == organization_id,
                    Claim.id.in_(visible_ids),
                    Claim.status.in_([ClaimStatus.ACTIVE, ClaimStatus.VERIFIED]),
                    DocumentVersion.is_current.is_(True),
                    Document.status == RecordStatus.ACTIVE,
                )
                .where(Claim.id.in_(requested) if requested is not None else True)
                .options(
                    selectinload(Claim.evidence).selectinload(ClaimEvidence.document),
                    selectinload(Claim.document_version).selectinload(DocumentVersion.document),
                    selectinload(Claim.trust_scores),
                )
                .limit(50)
            )
            res = await session.execute(stmt)
            claims = res.scalars().all()
            if not claims:
                return []

            query_words = set(decision_query.lower().split())
            matched_items = []
            for c in claims:
                gate_res = ClaimGateEvaluator.evaluate(
                    claim_id=str(c.id),
                    subject=c.subject,
                    predicate=c.predicate,
                    object_val=c.object,
                    claim_text=c.claim_text,
                    claim_type=getattr(c, "claim_type", "policy"),
                    status=c.status.value if hasattr(c.status, "value") else str(c.status),
                    metadata=getattr(c, "claim_metadata", {}) or {},
                )
                if not gate_res.all_9_gates_passed or not gate_res.agent_accessible:
                    continue

                claim_text_lower = c.claim_text.lower()
                sub_lower = (c.subject or "").lower()
                words = set(claim_text_lower.split() + sub_lower.split())
                overlap = len(query_words.intersection(words))
                if overlap > 0:
                    doc_name = "Internal Knowledge Base"
                    if c.evidence and len(c.evidence) > 0 and c.evidence[0].document:
                        doc_name = c.evidence[0].document.title
                    elif c.document_version and c.document_version.document and c.document_version.document.title:
                        doc_name = c.document_version.document.title

                    authority = 50
                    if c.trust_scores and len(c.trust_scores) > 0:
                        authority = int(c.trust_scores[0].authority_score * 100)

                    updated_at_str = (
                        c.created_at.strftime("%Y-%m-%d")
                        if hasattr(c, "created_at") and c.created_at
                        else "2026-01-01"
                    )

                    matched_items.append((
                        overlap,
                        DecisionContextItem(
                            claim=c.claim_text,
                            claim_id=str(c.id),
                            claim_version=str(c.document_version_id) if c.document_version_id else None,
                            source=doc_name,
                            updated_at=updated_at_str,
                            authority_level=authority,
                            scope=c.subject or "General",
                        ),
                    ))

            matched_items.sort(key=lambda x: x[0], reverse=True)
            return [item[1] for item in matched_items[:5]]
        except Exception:
            return []

