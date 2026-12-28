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
from app.services.webhook_service import test_webhook_delivery

logger = logging.getLogger(__name__)

from app.api.resource_access import workspace_access
from app.core.outbound_security import OutboundNetworkError, validate_outbound_url
from app.core.permissions import Permission

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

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
    return (await db.scalars(select(WebhookSubscription).where(
        WebhookSubscription.organization_id == scope[0]
    ).order_by(WebhookSubscription.created_at.desc()))).all()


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
    wh = WebhookSubscription(
        id=uuid.uuid4(),
        organization_id=req.organization_id,
        name=req.name.strip(),
        url=clean_url,
        channel_type=req.channel_type.lower(),
        min_liability_threshold_usd=req.min_liability_threshold_usd,
        trigger_on_block=req.trigger_on_block,
        trigger_on_review=req.trigger_on_review,
        secret_token=req.secret_token,
        is_active=True,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )

    db.add(wh)
    await db.flush()
    response = WebhookResponse.model_validate(wh, from_attributes=True)
    await db.commit()
    return response


@router.patch("/{webhook_id}", response_model=WebhookResponse)
async def update_webhook(
    req: WebhookUpdateRequest,
    wh=Depends(_subscription),
    db: AsyncSession = Depends(get_db),
):
    updates = req.model_dump(exclude_none=True)
    if "url" in updates:
        try:
            updates["url"] = validate_outbound_url(updates["url"].strip(), resolve_dns=False)
        except OutboundNetworkError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    for key, value in updates.items():
        setattr(wh, key, value)
    wh.updated_at = datetime.now(timezone.utc)
    response = WebhookResponse.model_validate(wh, from_attributes=True)
    await db.commit()
    return response


@router.delete("/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_webhook(wh=Depends(_subscription), db: AsyncSession = Depends(get_db)):
    await db.delete(wh)
    await db.commit()


@router.post("/{webhook_id}/test", response_model=WebhookTestResponse)
async def trigger_test_webhook(wh=Depends(_subscription), db: AsyncSession = Depends(get_db)):
    success, code, body, payload = await test_webhook_delivery(wh, db)
    return WebhookTestResponse(
        success=success,
        status_code=code,
        message=f"Test alert delivered with status {code}" if success else f"Delivery failed: {body}",
        delivered_payload=payload,
    )


@router.get("/logs", response_model=List[WebhookDispatchLogResponse])
async def list_dispatch_logs(
    limit: int = Query(default=30, ge=1, le=100),
    scope=Depends(workspace_access(Permission.ORG_SETTINGS_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Fetch recent incident notification dispatch history for compliance auditing."""
    return (await db.scalars(
        select(WebhookDispatchLog).join(WebhookSubscription, WebhookSubscription.id == WebhookDispatchLog.webhook_id)
        .where(WebhookDispatchLog.organization_id == scope[0], WebhookSubscription.organization_id == scope[0])
        .order_by(WebhookDispatchLog.created_at.desc()).limit(limit)
    )).all()
