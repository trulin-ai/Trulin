import logging
import uuid
from datetime import datetime, timezone
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.db.models.webhook import WebhookDispatchLog, WebhookSubscription
from app.schemas.webhook import (
    WebhookCreateRequest,
    WebhookDispatchLogResponse,
    WebhookResponse,
    WebhookTestResponse,
    WebhookUpdateRequest,
)
from app.services.webhook_service import sanitize_webhook_diagnostic, test_webhook_delivery

logger = logging.getLogger(__name__)

from app.api.resource_access import workspace_access
from app.core.encryption import CredentialEncryptionError, EncryptionService, is_masked_secret
from app.core.outbound_security import OutboundNetworkError, validate_outbound_url
from app.core.permissions import Permission

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


def _to_webhook_response(wh: WebhookSubscription) -> WebhookResponse:
    return WebhookResponse(
        id=wh.id,
        organization_id=wh.organization_id,
        name=wh.name,
        url=wh.url,
        channel_type=wh.channel_type,
        min_liability_threshold_usd=wh.min_liability_threshold_usd,
        trigger_on_block=wh.trigger_on_block,
        trigger_on_review=wh.trigger_on_review,
        is_active=wh.is_active,
        has_secret=bool(wh.secret_token),
        last_triggered_at=wh.last_triggered_at,
        last_status_code=wh.last_status_code,
        last_error=sanitize_webhook_diagnostic(wh.last_error),
        created_at=wh.created_at,
        updated_at=wh.updated_at,
    )


def _encrypt_webhook_secret_or_raise(raw_secret: str) -> str:
    if is_masked_secret(raw_secret):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A non-masked signing secret is required when replacing webhook credentials.",
        )
    try:
        return EncryptionService.encrypt_payload({"secret_token": raw_secret})
    except CredentialEncryptionError as exc:
        logger.error("Webhook secret encryption unavailable: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhook secret encryption is not configured properly.",
        ) from None

async def _subscription(webhook_id: uuid.UUID,
                        scope=Depends(workspace_access(Permission.ORG_SETTINGS_MANAGE)),
                        db: AsyncSession = Depends(get_db)):
    row = await db.scalar(select(WebhookSubscription).where(
        WebhookSubscription.id == webhook_id,
        WebhookSubscription.organization_id == scope[0],
    ).with_for_update())
    if row is None:
        raise HTTPException(404, "Webhook not found.")
    return row


@router.get("", response_model=List[WebhookResponse])
async def list_webhooks(
    scope=Depends(workspace_access(Permission.ORG_SETTINGS_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Retrieve all configured webhook endpoints for the specified organization."""
    return [_to_webhook_response(w) for w in (await db.scalars(select(WebhookSubscription).where(
        WebhookSubscription.organization_id == scope[0]
    ).order_by(WebhookSubscription.created_at.desc()))).all()]


@router.post("", response_model=WebhookResponse, status_code=status.HTTP_201_CREATED)
async def create_webhook(
    req: WebhookCreateRequest,
    scope=Depends(workspace_access(Permission.ORG_SETTINGS_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Register a new incident notification webhook (Slack, PagerDuty, Teams, Generic)."""
    if req.organization_id != scope[0]:
        raise HTTPException(403, "Organization mismatch.")
    try:
        clean_url = validate_outbound_url(req.url.strip(), resolve_dns=False)
    except OutboundNetworkError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    encrypted_secret: str | None = None
    if req.secret_token is not None and req.secret_token.strip() != "":
        encrypted_secret = _encrypt_webhook_secret_or_raise(req.secret_token.strip())

    wh = WebhookSubscription(
        id=uuid.uuid4(),
        organization_id=req.organization_id,
        name=req.name.strip(),
        url=clean_url,
        channel_type=req.channel_type.lower(),
        min_liability_threshold_usd=req.min_liability_threshold_usd,
        trigger_on_block=req.trigger_on_block,
        trigger_on_review=req.trigger_on_review,
        secret_token=encrypted_secret,
        is_active=True,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )

    db.add(wh)
    await db.flush()
    response = _to_webhook_response(wh)
    await db.commit()
    return response


@router.patch("/{webhook_id}", response_model=WebhookResponse)
async def update_webhook(
    req: WebhookUpdateRequest,
    wh=Depends(_subscription),
    db: AsyncSession = Depends(get_db),
):
    updates = req.model_dump(exclude_none=True)
    secret_action = updates.pop("secret_action", None)
    raw_secret = updates.pop("secret_token", None)
    if "url" in updates:
        try:
            updates["url"] = validate_outbound_url(updates["url"].strip(), resolve_dns=False)
        except OutboundNetworkError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    if secret_action == "clear":
        wh.secret_token = None
    elif secret_action == "replace":
        if raw_secret is None or not str(raw_secret).strip():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="secret_token is required when secret_action is 'replace'.",
            )
        wh.secret_token = _encrypt_webhook_secret_or_raise(str(raw_secret).strip())
    elif secret_action == "preserve":
        pass
    elif raw_secret is not None:
        if not str(raw_secret).strip():
            wh.secret_token = None
        else:
            wh.secret_token = _encrypt_webhook_secret_or_raise(str(raw_secret).strip())

    for key, value in updates.items():
        setattr(wh, key, value)
    wh.updated_at = datetime.now(timezone.utc)
    response = _to_webhook_response(wh)
    await db.commit()
    return response


@router.delete("/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_webhook(wh=Depends(_subscription), db: AsyncSession = Depends(get_db)):
    await db.delete(wh)
    await db.commit()


@router.post("/{webhook_id}/test", response_model=WebhookTestResponse)
async def trigger_test_webhook(wh=Depends(_subscription), db: AsyncSession = Depends(get_db)):
    success, code, body, payload = await test_webhook_delivery(wh, db)
    safe_diag = sanitize_webhook_diagnostic(body)
    return WebhookTestResponse(
        success=success,
        status_code=code,
        message=f"Test alert delivered with status {code}" if success else f"Delivery failed: {safe_diag}",
        delivered_payload=payload,
    )


@router.get("/logs", response_model=List[WebhookDispatchLogResponse])
async def list_dispatch_logs(
    limit: int = Query(default=30, ge=1, le=100),
    scope=Depends(workspace_access(Permission.ORG_SETTINGS_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Fetch recent incident notification dispatch history for compliance auditing."""
    rows = (await db.scalars(
        select(WebhookDispatchLog).join(WebhookSubscription, WebhookSubscription.id == WebhookDispatchLog.webhook_id)
        .where(WebhookDispatchLog.organization_id == scope[0], WebhookSubscription.organization_id == scope[0])
        .order_by(WebhookDispatchLog.created_at.desc()).limit(limit)
    )).all()
    results: List[WebhookDispatchLogResponse] = []
    for row in rows:
        item = WebhookDispatchLogResponse.model_validate(row)
        item.response_body = sanitize_webhook_diagnostic(row.response_body)
        results.append(item)
    return results
