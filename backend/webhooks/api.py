"""
Webhook configuration API router.

Provides CRUD endpoints for managing organization webhook configurations
and a test endpoint for verifying delivery.
"""

import ipaddress
import logging
import os
from datetime import datetime, timezone
from typing import Optional, List
from urllib.parse import urlparse
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator

from auth.dependencies import get_current_user, ensure_user_org_access
from db.postgres.postgres_session import get_postgres_session
from db.repositories.webhook_configuration_repository import WebhookConfigurationRepository
from webhooks.service import build_payload, deliver_webhook

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])

_BLOCKED_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}


def _validate_webhook_url(url: str) -> str:
    """Validate webhook URL: require HTTPS and block private/loopback addresses."""
    if not url.startswith("https://"):
        raise ValueError("Webhook URL must use HTTPS")
    parsed = urlparse(url)
    hostname = parsed.hostname or ""
    if hostname in _BLOCKED_HOSTS:
        raise ValueError("Webhook URL cannot point to localhost")
    try:
        ip = ipaddress.ip_address(hostname)
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            raise ValueError("Webhook URL cannot point to a private network")
    except ValueError as e:
        if "private" in str(e) or "localhost" in str(e):
            raise
        # hostname is a domain name, not an IP — that's fine
    return url


# ============================================================================
# Request/Response Models
# ============================================================================

class CreateWebhookRequest(BaseModel):
    """Request to create a new webhook configuration."""
    name: Optional[str] = None
    url: str
    secret: Optional[str] = None
    notify_on_active_session: bool = True
    notify_on_booked: bool = True
    notify_on_qualified: bool = True

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: str) -> str:
        return _validate_webhook_url(v)


class UpdateWebhookRequest(BaseModel):
    """Request to update a webhook configuration."""
    name: Optional[str] = None
    url: Optional[str] = None
    secret: Optional[str] = None
    enabled: Optional[bool] = None
    notify_on_active_session: Optional[bool] = None
    notify_on_booked: Optional[bool] = None
    notify_on_qualified: Optional[bool] = None

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            return _validate_webhook_url(v)
        return v


class WebhookResponse(BaseModel):
    """Response model for a webhook configuration (excludes secret)."""
    id: str
    organization_id: str
    name: Optional[str] = None
    url: str
    enabled: bool
    notify_on_active_session: bool
    notify_on_booked: bool
    notify_on_qualified: bool
    created_at: str
    updated_at: str


class WebhookListResponse(BaseModel):
    """Response model for listing webhooks."""
    webhooks: List[WebhookResponse]


# ============================================================================
# Endpoints
# ============================================================================

@router.get("", response_model=WebhookListResponse)
async def list_webhooks(
    organization_id: UUID,
    current_user: dict = Depends(get_current_user),
):
    """List all webhook configurations for an organization."""
    ensure_user_org_access(current_user, str(organization_id))
    async with get_postgres_session() as session:
        repo = WebhookConfigurationRepository(session)
        webhooks = await repo.get_by_organization_id(organization_id)

        return WebhookListResponse(
            webhooks=[
                WebhookResponse(**webhook.to_dict())
                for webhook in webhooks
            ]
        )


@router.post("", response_model=WebhookResponse)
async def create_webhook(
    organization_id: UUID,
    request: CreateWebhookRequest,
    current_user: dict = Depends(get_current_user),
):
    """Create a new webhook configuration for an organization."""
    ensure_user_org_access(current_user, str(organization_id))
    async with get_postgres_session() as session:
        repo = WebhookConfigurationRepository(session)
        webhook = await repo.create({
            "organization_id": organization_id,
            "name": request.name,
            "url": request.url,
            "secret": request.secret,
            "notify_on_active_session": request.notify_on_active_session,
            "notify_on_booked": request.notify_on_booked,
            "notify_on_qualified": request.notify_on_qualified,
        })

        return WebhookResponse(**webhook.to_dict())


@router.put("/{webhook_id}", response_model=WebhookResponse)
async def update_webhook(
    webhook_id: UUID,
    request: UpdateWebhookRequest,
    current_user: dict = Depends(get_current_user),
):
    """Update a webhook configuration."""
    update_data = request.model_dump(exclude_none=True)

    if not update_data:
        raise HTTPException(status_code=400, detail="No fields to update")

    async with get_postgres_session() as session:
        repo = WebhookConfigurationRepository(session)
        existing = await repo.get_by_id(str(webhook_id))
        if not existing:
            raise HTTPException(status_code=404, detail="Webhook configuration not found")
        ensure_user_org_access(current_user, str(existing.organization_id))

        webhook = await repo.update(str(webhook_id), update_data)
        return WebhookResponse(**webhook.to_dict())


@router.delete("/{webhook_id}")
async def delete_webhook(
    webhook_id: UUID,
    current_user: dict = Depends(get_current_user),
):
    """Delete a webhook configuration."""
    async with get_postgres_session() as session:
        repo = WebhookConfigurationRepository(session)
        existing = await repo.get_by_id(str(webhook_id))
        if not existing:
            raise HTTPException(status_code=404, detail="Webhook configuration not found")
        ensure_user_org_access(current_user, str(existing.organization_id))

        await repo.delete(str(webhook_id))
        return {"success": True, "message": "Webhook configuration deleted"}


@router.post("/{webhook_id}/test")
async def test_webhook(
    webhook_id: UUID,
    current_user: dict = Depends(get_current_user),
):
    """
    Send a test payload to a webhook endpoint.

    Sends a sample payload to verify the webhook URL is reachable
    and the signing secret works correctly.
    """
    async with get_postgres_session() as session:
        repo = WebhookConfigurationRepository(session)
        webhook = await repo.get_by_id(str(webhook_id))

        if not webhook:
            raise HTTPException(status_code=404, detail="Webhook configuration not found")
        ensure_user_org_access(current_user, str(webhook.organization_id))

        if not webhook.enabled:
            raise HTTPException(status_code=400, detail="Webhook is disabled")

        frontend_url = os.getenv("FRONTEND_URL", "https://app.hihobbes.com")

        test_payload = {
            "event": "webhook.test",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "session": {
                "id": "00000000-0000-0000-0000-000000000000",
                "email": "test@example.com",
                "session_url": f"{frontend_url}/analytics/sessions?sessionId=test",
                "start_time": datetime.now(timezone.utc).isoformat(),
                "end_time": datetime.now(timezone.utc).isoformat(),
                "duration_seconds": 120,
                "tracking": {
                    "utm_source": "google",
                    "utm_medium": "cpc",
                    "utm_campaign": "spring-demo",
                    "utm_term": "ai demo",
                    "utm_content": "hero-cta",
                    "gclid": "test-gclid",
                    "fbclid": None,
                    "msclkid": None,
                    "ttclid": None,
                    "referrer_url": "https://www.google.com/",
                    "landing_page_url": "https://example.com/?utm_source=google",
                    "device": "desktop",
                    "browser": "Chrome",
                    "os": "macOS",
                    "user_agent": "Mozilla/5.0",
                    "geo_country": "US",
                    "geo_region": "CA",
                    "geo_city": "San Francisco",
                },
            },
            "sales_summary": {
                "primary_intent": "This is a test webhook delivery",
                "qualification_status": "qualified",
                "booked_status": "not_booked",
                "session_status": "active",
                "buying_intent": "high",
                "engagement_level": "engaged",
                "sentiment": "positive",
                "summary_bullets": ["Test bullet point 1", "Test bullet point 2"],
                "next_steps": ["Verify webhook integration"],
                "confidence_score": 1.0,
            },
        }

        success = await deliver_webhook(webhook, test_payload)

        if success:
            return {"success": True, "message": "Test webhook delivered successfully"}
        else:
            raise HTTPException(
                status_code=502,
                detail="Test webhook delivery failed — check the URL and try again"
            )
