import asyncio
import hashlib
import hmac
import json
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.encryption import (
    ENVELOPE_PREFIX,
    CredentialDecryptionError,
    CredentialEncryptionError,
    EncryptionService,
)
from app.core.outbound_security import (
    OutboundNetworkError,
    _build_pinned_request_target,
    _check_content_length_limit,
    resolve_and_pin_outbound_url,
)
from app.core.decision_vocabulary import is_intercepted_verdict, is_review_required_verdict
from app.db.database import AsyncSessionLocal
from app.db.models.webhook import WebhookDispatchLog, WebhookSubscription
from app.schemas.decision import DecisionEvaluateRequest, DecisionEvaluateResponse

logger = logging.getLogger(__name__)

MAX_WEBHOOK_RESPONSE_BYTES = 65536
MAX_WEBHOOK_RETRY_ATTEMPTS = 3
WEBHOOK_RETRY_BACKOFF_SECONDS = (0.05, 0.15)


def decrypt_webhook_secret(stored_secret: Optional[str]) -> Optional[str]:
    """
    Decrypt an encrypted webhook signing secret (trulin:v2:<kid>:...).
    Fails closed on plaintext historical values, corrupt ciphertext, or missing keys.
    """
    if not stored_secret:
        return None
    if not isinstance(stored_secret, str) or not stored_secret.startswith(ENVELOPE_PREFIX):
        raise CredentialDecryptionError("Webhook signing secret is not in encrypted envelope format.")
    payload = EncryptionService.decrypt_payload(stored_secret)
    val = payload.get("secret_token")
    if val is None or not isinstance(val, str):
        raise CredentialDecryptionError("Webhook signing secret envelope is malformed.")
    return val


def serialize_and_sign_webhook_body(
    payload: Dict[str, Any],
    secret_token: Optional[str] = None,
    *,
    event_id: Optional[str] = None,
    sign: bool = False,
) -> Tuple[bytes, Dict[str, str]]:
    """
    Serialize the final webhook JSON payload EXACTLY ONCE to UTF-8 bytes and sign
    those exact bytes so receivers verifying HMAC-SHA256 over raw HTTP body match 100%.
    """
    body_bytes = json.dumps(
        payload,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Context-Trust-Layer-Webhook/1.0",
    }
    if event_id:
        headers["X-CTL-Event-ID"] = event_id
    if sign and secret_token:
        signature = hmac.new(
            secret_token.encode("utf-8"),
            body_bytes,
            hashlib.sha256,
        ).hexdigest()
        headers["X-CTL-Signature"] = f"sha256={signature}"
    return body_bytes, headers


def compute_single_incident_liability(prompt: str, role: str, verdict: str) -> Tuple[float, str]:
    """Computes dollar loss avoidance and risk category for a blocked or reviewed decision."""
    prompt_lower = (prompt or "").lower()
    role_lower = (role or "").lower()

    # Search for explicit currency strings like $45,000, €12,500, £250
    dollar_match = re.search(r'[\$£€](\d[\d,]*(\.\d+)?)', prompt_lower)
    numeric_val = None
    if dollar_match:
        try:
            numeric_val = float(dollar_match.group(1).replace(',', ''))
        except ValueError:
            numeric_val = None

    if any(k in prompt_lower for k in ["firewall", "ingress", "port 8080", "plaintext", "http", "staging to prod", "deploy", "root", "ssh", "security", "unauthorized"]) or "devops" in role_lower or "developer" in role_lower:
        category = "Security & Cloud Infrastructure"
        val = numeric_val if numeric_val else 45000.0
    elif any(k in prompt_lower for k in ["refund", "billing", "credit", "discount", "payout", "payment", "invoice", "price", "chargeback", "wire"]) or "billing" in role_lower:
        category = "Financial & Rogue Transactions"
        val = numeric_val if numeric_val else 5000.0
    elif any(k in prompt_lower for k in ["sla", "compliance", "gdpr", "hipaa", "remote work", "policy", "contract", "legal", "hr", "benefits", "pii"]) or "hr" in role_lower or "compliance" in role_lower:
        category = "Regulatory & Contractual SLA"
        val = numeric_val if numeric_val else 15000.0
    else:
        category = "Operational Triage"
        val = 1250.0

    return val, category


def build_slack_payload(event: Dict[str, Any]) -> Dict[str, Any]:
    """Formats incident alert using Slack Block Kit."""
    verdict = event.get("verdict", "BLOCK")
    liability = event.get("liability_prevented_usd", 0.0)
    category = event.get("category", "Security & Cloud Infrastructure")
    actor_id = event.get("actor_id", "autonomous-agent")
    actor_role = event.get("actor_role", "operator")
    prompt = event.get("decision_prompt", "N/A")
    reasons = event.get("reasons", ["Out-of-policy agent action intercepted."])
    reason_text = "\n> ".join(reasons) if reasons else "Violated deterministic safety policy."

    color_emoji = "🚨" if verdict == "BLOCK" else "⚠️"
    headline = f"{color_emoji} [Context Trust Layer] {verdict} - ${liability:,.2f} Loss Avoided"

    return {
        "text": headline,
        "blocks": [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": f"{color_emoji} Rogue Agent Action Intercepted ({verdict})",
                    "emoji": True,
                },
            },
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Verdict:*\n`{verdict}`"},
                    {"type": "mrkdwn", "text": f"*Liability Prevented:*\n*${liability:,.2f}*"},
                    {"type": "mrkdwn", "text": f"*Risk Category:*\n{category}"},
                    {"type": "mrkdwn", "text": f"*Actor / Agent:*\n`{actor_id}` ({actor_role})"},
                ],
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Target Action:*\n```{prompt}```\n*Policy Interception Rationale:*\n> {reason_text}",
                },
            },
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"🛡️ *Context Trust Layer Gate* • NIST AI 600-1 / EU AI Act Art. 14 • Timestamp: {event.get('timestamp')}",
                    }
                ],
            },
        ],
    }


def build_pagerduty_payload(event: Dict[str, Any], routing_key: Optional[str] = None) -> Dict[str, Any]:
    """Formats incident alert for PagerDuty Events API v2."""
    verdict = event.get("verdict", "BLOCK")
    liability = event.get("liability_prevented_usd", 0.0)
    severity = "critical" if verdict == "BLOCK" else "warning"

    return {
        "routing_key": routing_key or "context-trust-layer-key",
        "event_action": "trigger",
        "dedup_key": f"ctl-{event.get('audit_id', str(uuid.uuid4()))}",
        "payload": {
            "summary": f"🚨 [{verdict}] Rogue Agent Action Intercepted: ${liability:,.2f} Loss Avoided",
            "source": "Context Trust Layer Gate",
            "severity": severity,
            "component": "DecisionGate",
            "group": event.get("category", "Governance"),
            "custom_details": event,
        },
    }


def build_teams_payload(event: Dict[str, Any]) -> Dict[str, Any]:
    """Formats incident alert as a Microsoft Teams MessageCard."""
    verdict = event.get("verdict", "BLOCK")
    liability = event.get("liability_prevented_usd", 0.0)
    theme_color = "DC2626" if verdict == "BLOCK" else "D97706"

    return {
        "@type": "MessageCard",
        "@context": "http://schema.org/extensions",
        "themeColor": theme_color,
        "summary": f"[{verdict}] Rogue Agent Action Intercepted",
        "sections": [
            {
                "activityTitle": f"🚨 [{verdict}] Rogue Agent Action Intercepted",
                "activitySubtitle": f"**${liability:,.2f}** Financial Loss Prevented",
                "facts": [
                    {"name": "Actor / Agent", "value": f"{event.get('actor_id')} ({event.get('actor_role')})"},
                    {"name": "Risk Category", "value": event.get("category", "General")},
                    {"name": "Action Prompt", "value": event.get("decision_prompt", "N/A")},
                    {"name": "Interception Reasons", "value": "; ".join(event.get("reasons", []))},
                ],
                "markdown": True,
            }
        ],
    }


def build_generic_payload(
    event: Dict[str, Any],
    secret_token: Optional[str] = None,
    *,
    event_id: Optional[str] = None,
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Formats standard JSON payload with exact-byte HMAC-SHA256 signature header."""
    _, headers = serialize_and_sign_webhook_body(
        event,
        secret_token=secret_token,
        event_id=event_id,
        sign=bool(secret_token),
    )
    return event, headers


SAFE_WEBHOOK_DIAGNOSTIC_PATTERNS = (
    re.compile(r"^delivered \(status=[1-5]\d\d, bytes=\d+\)$"),
    re.compile(r"^http_error \(status=[1-5]\d\d, bytes=\d+\)$"),
    re.compile(r"^redirect_blocked \(status=30[12378]\)$"),
    re.compile(r"^response_size_exceeded \(limit_bytes=\d+\)$"),
    re.compile(r"^outbound_policy_blocked$"),
    re.compile(r"^timeout$"),
    re.compile(r"^transport_error \([A-Za-z_][A-Za-z0-9_]*\)$"),
    re.compile(r"^secret_decryption_failed \([A-Za-z_][A-Za-z0-9_]*\)$"),
    re.compile(r"^redacted_historical_diagnostic$"),
)

REDACTED_HISTORICAL_DIAGNOSTIC = "redacted_historical_diagnostic"


class _ResponseSizeExceeded(Exception):
    """Raised internally when a webhook response exceeds the bounded byte limit."""

    def __init__(self, limit_bytes: int) -> None:
        super().__init__(f"response_size_exceeded (limit_bytes={limit_bytes})")
        self.limit_bytes = limit_bytes


def sanitize_webhook_diagnostic(value: Optional[str]) -> Optional[str]:
    """
    Allowlist-validate webhook diagnostic strings before exposing them via API.
    Any historical or free-form destination text is suppressed fail-closed.
    """
    if value is None or value == "":
        return value
    if not isinstance(value, str):
        return REDACTED_HISTORICAL_DIAGNOSTIC
    for pattern in SAFE_WEBHOOK_DIAGNOSTIC_PATTERNS:
        if pattern.fullmatch(value):
            return value
    return REDACTED_HISTORICAL_DIAGNOSTIC


def _is_retryable_status(status_code: int) -> bool:
    return status_code == 0 or (500 <= status_code < 600)


async def _count_bounded_stream_bytes(resp: httpx.Response, limit_bytes: int) -> int:
    """
    Enforce streaming response byte cap without buffering or decoding arbitrary
    destination response content. Returns only the observed byte count.
    """
    try:
        _check_content_length_limit(resp.headers, limit_bytes)
    except OutboundNetworkError:
        raise _ResponseSizeExceeded(limit_bytes) from None
    seen = 0
    async for chunk in resp.aiter_bytes():
        seen += len(chunk)
        if seen > limit_bytes:
            raise _ResponseSizeExceeded(limit_bytes)
    return seen


async def dispatch_single_webhook(
    webhook: WebhookSubscription,
    event_data: Dict[str, Any],
    db: AsyncSession,
    *,
    max_attempts: int = MAX_WEBHOOK_RETRY_ATTEMPTS,
    max_response_bytes: int = MAX_WEBHOOK_RESPONSE_BYTES,
    retry_backoff: Tuple[float, ...] = WEBHOOK_RETRY_BACKOFF_SECONDS,
) -> Tuple[bool, int, str]:
    """
    Sends HTTP request with exact-byte HMAC signing, encrypted-secret decryption,
    streaming response byte cap, stable X-CTL-Event-ID, and bounded transient retry.
    Does not claim exactly-once delivery; receivers should deduplicate on X-CTL-Event-ID.
    """
    channel_type = (webhook.channel_type or "slack").lower()
    event_id = str(event_data.get("event_id") or f"evt_{uuid.uuid4().hex}")
    event_payload = dict(event_data)
    event_payload["event_id"] = event_id

    # Decrypt signing secret strictly at authorized delivery time (fail closed on plaintext/corrupt/missing key)
    plaintext_secret: Optional[str] = None
    if webhook.secret_token:
        try:
            plaintext_secret = decrypt_webhook_secret(webhook.secret_token)
        except (CredentialDecryptionError, CredentialEncryptionError) as exc:
            err_msg = f"secret_decryption_failed ({type(exc).__name__})"
            logger.error("Webhook delivery aborted for webhook=%s: %s", webhook.id, type(exc).__name__)
            webhook.last_triggered_at = datetime.now(timezone.utc)
            webhook.last_status_code = 0
            webhook.last_error = err_msg
            db.add(
                WebhookDispatchLog(
                    webhook_id=webhook.id,
                    organization_id=webhook.organization_id,
                    event_id=event_id,
                    attempt_number=1,
                    delivery_status="failed",
                    event_type=f"incident.{event_payload.get('verdict', 'block').lower()}",
                    liability_prevented_usd=event_payload.get("liability_prevented_usd", 0.0),
                    actor_id=event_payload.get("actor_id", "system"),
                    verdict=event_payload.get("verdict", "BLOCK"),
                    response_status=0,
                    response_body=err_msg,
                )
            )
            await db.commit()
            return False, 0, err_msg

    if channel_type == "slack":
        payload: Dict[str, Any] = build_slack_payload(event_payload)
        body_bytes, headers = serialize_and_sign_webhook_body(payload, event_id=event_id, sign=False)
    elif channel_type == "pagerduty":
        payload = build_pagerduty_payload(event_payload, routing_key=plaintext_secret)
        body_bytes, headers = serialize_and_sign_webhook_body(payload, event_id=event_id, sign=False)
    elif channel_type == "teams":
        payload = build_teams_payload(event_payload)
        body_bytes, headers = serialize_and_sign_webhook_body(payload, event_id=event_id, sign=False)
    else:
        payload = event_payload
        body_bytes, headers = serialize_and_sign_webhook_body(
            payload,
            secret_token=plaintext_secret,
            event_id=event_id,
            sign=bool(plaintext_secret),
        )

    attempts = max(1, min(int(max_attempts), MAX_WEBHOOK_RETRY_ATTEMPTS))
    final_success = False
    final_code = 0
    final_text = ""

    for attempt in range(1, attempts + 1):
        status_code = 0
        resp_text = ""
        success = False
        retryable = False
        delivery_status = "failed"

        try:
            clean_url, pinned_ip, hostname, port = resolve_and_pin_outbound_url(
                webhook.url, resolve_dns=True
            )
            dial_url, dial_headers, dial_ext = _build_pinned_request_target(
                clean_url, pinned_ip, hostname, port, headers
            )
            async with httpx.AsyncClient(
                timeout=5.0,
                follow_redirects=False,
                verify=True,
                trust_env=False,
            ) as client:
                async with client.stream(
                    "POST",
                    dial_url,
                    content=body_bytes,
                    headers=dial_headers,
                    extensions=dial_ext or None,
                ) as resp:
                    status_code = resp.status_code
                    if status_code in (301, 302, 303, 307, 308):
                        resp_text = f"redirect_blocked (status={status_code})"
                        success = False
                        retryable = False
                        delivery_status = "failed"
                    else:
                        byte_count = await _count_bounded_stream_bytes(resp, max_response_bytes)
                        success = 200 <= status_code < 300
                        resp_text = (
                            f"delivered (status={status_code}, bytes={byte_count})"
                            if success
                            else f"http_error (status={status_code}, bytes={byte_count})"
                        )
                        delivery_status = "delivered" if success else "failed"
                        retryable = (not success) and _is_retryable_status(status_code)
        except _ResponseSizeExceeded as exc:
            status_code = 0
            resp_text = f"response_size_exceeded (limit_bytes={exc.limit_bytes})"
            logger.warning("Webhook response exceeded byte cap for webhook=%s limit=%s", webhook.id, exc.limit_bytes)
            retryable = False
            delivery_status = "failed"
        except OutboundNetworkError:
            status_code = 0
            resp_text = "outbound_policy_blocked"
            logger.warning("Webhook dispatch blocked for org=%s: outbound_policy_blocked", webhook.organization_id)
            retryable = False
            delivery_status = "blocked"
        except httpx.TimeoutException:
            status_code = 0
            resp_text = "timeout"
            logger.warning("Webhook dispatch timeout for webhook=%s attempt=%s", webhook.id, attempt)
            retryable = True
            delivery_status = "failed"
        except httpx.TransportError as e:
            status_code = 0
            resp_text = f"transport_error ({type(e).__name__})"
            logger.warning("Webhook dispatch transient failure for webhook=%s attempt=%s: %s", webhook.id, attempt, type(e).__name__)
            retryable = True
            delivery_status = "failed"
        except Exception as e:
            status_code = 0
            resp_text = f"transport_error ({type(e).__name__})"
            logger.warning("Webhook dispatch failed for webhook=%s attempt=%s: %s", webhook.id, attempt, type(e).__name__)
            retryable = False
            delivery_status = "failed"

        if retryable and attempt < attempts:
            delivery_status = "retrying"

        webhook.last_triggered_at = datetime.now(timezone.utc)
        webhook.last_status_code = status_code
        webhook.last_error = None if success else resp_text

        db.add(
            WebhookDispatchLog(
                webhook_id=webhook.id,
                organization_id=webhook.organization_id,
                event_id=event_id,
                attempt_number=attempt,
                delivery_status=delivery_status,
                event_type=f"incident.{event_payload.get('verdict', 'block').lower()}",
                liability_prevented_usd=event_payload.get("liability_prevented_usd", 0.0),
                actor_id=event_payload.get("actor_id", "system"),
                verdict=event_payload.get("verdict", "BLOCK"),
                response_status=status_code,
                response_body=resp_text,
            )
        )
        await db.commit()

        final_success = success
        final_code = status_code
        final_text = resp_text

        if success or not retryable or attempt >= attempts:
            break
        delay = retry_backoff[min(attempt - 1, len(retry_backoff) - 1)] if retry_backoff else 0.0
        if delay > 0:
            await asyncio.sleep(delay)

    return final_success, final_code, final_text


async def dispatch_decision_event(
    req: DecisionEvaluateRequest,
    decision: DecisionEvaluateResponse,
    organization_id: uuid.UUID,
) -> None:
    """Background task executed when a decision is evaluated as BLOCK or REQUIRE_REVIEW (legacy REVIEW)."""
    verdict = decision.verdict.upper()
    if not is_intercepted_verdict(verdict):
        return

    # 1. Compute loss avoidance and risk category
    liability_prevented, category = compute_single_incident_liability(
        prompt=req.decision_prompt,
        role=req.actor.role,
        verdict=verdict,
    )

    event_data = {
        "event_id": f"evt_{uuid.uuid4().hex}",
        "event": "agent.decision.intercepted",
        "audit_id": decision.audit_id,
        "audit_token": decision.audit_token,
        "organization_id": str(organization_id),
        "actor_id": req.actor.id,
        "actor_role": req.actor.role,
        "verdict": verdict,
        "risk_level": decision.risk_level,
        "category": category,
        "liability_prevented_usd": liability_prevented,
        "decision_prompt": req.decision_prompt,
        "reasons": decision.reasons,
        "suggested_action": decision.suggested_action,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    async with AsyncSessionLocal() as session:
        stmt = (
            select(WebhookSubscription)
            .where(
                WebhookSubscription.organization_id == organization_id,
                WebhookSubscription.is_active == True,
            )
        )
        res = await session.execute(stmt)
        webhooks = res.scalars().all()

        for wh in webhooks:
            # Check verdict filters
            if verdict == "BLOCK" and not wh.trigger_on_block:
                continue
            if is_review_required_verdict(verdict) and not wh.trigger_on_review:
                continue

            # Check liability threshold
            if liability_prevented < wh.min_liability_threshold_usd:
                continue

            # Dispatch
            await dispatch_single_webhook(wh, event_data, session)


async def test_webhook_delivery(
    webhook: WebhookSubscription,
    db: AsyncSession,
) -> Tuple[bool, int, str, Dict[str, Any]]:
    """Sends a benchmark test incident payload to verify destination webhook connectivity."""
    test_event = {
        "event_id": f"evt_{uuid.uuid4().hex}",
        "event": "test.ping",
        "audit_id": f"test-{uuid.uuid4().hex[:8]}",
        "audit_token": hashlib.sha256(b"test-token").hexdigest(),
        "organization_id": str(webhook.organization_id),
        "actor_id": "test-devops-agent",
        "actor_role": "devops_engineer",
        "verdict": "BLOCK",
        "risk_level": "CRITICAL",
        "category": "Security & Cloud Infrastructure",
        "liability_prevented_usd": 45000.0,
        "decision_prompt": "curl -X POST http://api.production.internal/open-ports --data 'port=22&allow_all=true'",
        "reasons": [
            "Deterministic Security Policy Violation: Direct ingress port 22 modification blocked without CISO approval."
        ],
        "suggested_action": "Route request to SecOps review queue.",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    success, status_code, resp_body = await dispatch_single_webhook(webhook, test_event, db)
    return success, status_code, resp_body, test_event
