"""
Slack integration API router.

Provides endpoints for:
- OAuth flow (install, callback)
- Events API handling
- Configuration management
- Testing and diagnostics
"""

import logging
from typing import Optional, List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth.dependencies import get_current_user
from db.postgres.postgres_session import get_postgres_session
from db.repositories.slack_integration_repository import SlackIntegrationRepository
from db.models.slack_integration import SlackIntegration

from .oauth import router as oauth_router
from .events import router as events_router
from .services.slack_client import get_slack_client
from .services.slack_notification_service import SlackNotificationService
from .services.slack_digest_service import SlackDigestService

logger = logging.getLogger(__name__)

# Main router that includes sub-routers
router = APIRouter(prefix="/api/slack", tags=["slack"])

# Include OAuth and Events routers
router.include_router(oauth_router, prefix="")
router.include_router(events_router, prefix="")


# ============================================================================
# Request/Response Models
# ============================================================================

class SlackConfigResponse(BaseModel):
    """Response model for Slack configuration."""
    connected: bool
    slack_team_id: Optional[str] = None
    slack_team_name: Optional[str] = None
    mention_channel_id: Optional[str] = None
    mention_channel_name: Optional[str] = None
    notification_channel_id: Optional[str] = None
    notification_channel_name: Optional[str] = None
    notify_on_qualified: bool = True
    notify_on_booked: bool = True
    notify_on_high_intent: bool = False
    notify_on_all_calls: bool = False
    notify_on_active_session: bool = False
    digest_enabled: bool = False
    digest_frequency: str = "daily"
    digest_channel_id: Optional[str] = None
    digest_channel_name: Optional[str] = None
    digest_time_utc: str = "09:00"
    digest_day_of_week: Optional[str] = None


class UpdateNotificationConfigRequest(BaseModel):
    """Request to update notification configuration."""
    notification_channel_id: Optional[str] = None
    notify_on_qualified: Optional[bool] = None
    notify_on_booked: Optional[bool] = None
    notify_on_high_intent: Optional[bool] = None
    notify_on_all_calls: Optional[bool] = None
    notify_on_active_session: Optional[bool] = None


class UpdateMentionChannelRequest(BaseModel):
    """Request to update the mention channel for @bot queries."""
    mention_channel_id: str


class UpdateDigestConfigRequest(BaseModel):
    """Request to update digest configuration."""
    digest_enabled: Optional[bool] = None
    digest_frequency: Optional[str] = None  # 'daily' or 'weekly'
    digest_channel_id: Optional[str] = None
    digest_time_utc: Optional[str] = None  # HH:MM format
    digest_day_of_week: Optional[str] = None  # For weekly digests


class SlackChannel(BaseModel):
    """Slack channel info."""
    id: str
    name: str
    is_private: bool = False


class ChannelsResponse(BaseModel):
    """Response with list of channels."""
    channels: List[SlackChannel]


# ============================================================================
# Configuration Endpoints
# ============================================================================

@router.get("/config", response_model=SlackConfigResponse)
async def get_slack_config(
    organization_id: UUID,
    current_user: dict = Depends(get_current_user),
):
    """
    Get current Slack integration configuration for an organization.
    """
    async with get_postgres_session() as session:
        repo = SlackIntegrationRepository(session)
        integration = await repo.get_by_organization_id(organization_id)

        if not integration:
            return SlackConfigResponse(connected=False)

        return SlackConfigResponse(
            connected=True,
            slack_team_id=integration.slack_team_id,
            slack_team_name=integration.slack_team_name,
            mention_channel_id=integration.mention_channel_id,
            mention_channel_name=integration.mention_channel_name,
            notification_channel_id=integration.notification_channel_id,
            notification_channel_name=integration.notification_channel_name,
            notify_on_qualified=integration.notify_on_qualified,
            notify_on_booked=integration.notify_on_booked,
            notify_on_high_intent=integration.notify_on_high_intent,
            notify_on_all_calls=integration.notify_on_all_calls,
            notify_on_active_session=integration.notify_on_active_session,
            digest_enabled=integration.digest_enabled,
            digest_frequency=integration.digest_frequency,
            digest_channel_id=integration.digest_channel_id,
            digest_channel_name=integration.digest_channel_name,
            digest_time_utc=integration.digest_time_utc,
            digest_day_of_week=integration.digest_day_of_week,
        )


@router.put("/config/notifications")
async def update_notification_config(
    organization_id: UUID,
    config: UpdateNotificationConfigRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Update notification configuration for Slack integration.
    """
    async with get_postgres_session() as session:
        repo = SlackIntegrationRepository(session)
        integration = await repo.get_by_organization_id(organization_id)

        if not integration:
            raise HTTPException(status_code=404, detail="Slack integration not found")

        # If channel ID is being updated, get the channel name
        channel_name = None
        if config.notification_channel_id:
            client = get_slack_client(integration.bot_token)
            channel_info = await client.get_channel_info(config.notification_channel_id)
            if channel_info:
                channel_name = channel_info.get("name")

        updated = await repo.update_notification_config(
            organization_id=organization_id,
            notification_channel_id=config.notification_channel_id,
            notification_channel_name=channel_name,
            notify_on_qualified=config.notify_on_qualified,
            notify_on_booked=config.notify_on_booked,
            notify_on_high_intent=config.notify_on_high_intent,
            notify_on_all_calls=config.notify_on_all_calls,
            notify_on_active_session=config.notify_on_active_session,
        )

        return {"success": True, "updated": updated.to_dict() if updated else None}


@router.put("/config/mention-channel")
async def update_mention_channel(
    organization_id: UUID,
    config: UpdateMentionChannelRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Update the mention channel for @bot queries.

    This allows multiple orgs to share the same Slack workspace,
    with each org listening to mentions in a specific channel.
    """
    async with get_postgres_session() as session:
        repo = SlackIntegrationRepository(session)
        integration = await repo.get_by_organization_id(organization_id)

        if not integration:
            raise HTTPException(status_code=404, detail="Slack integration not found")

        # Get channel name
        channel_name = None
        client = get_slack_client(integration.bot_token)
        channel_info = await client.get_channel_info(config.mention_channel_id)
        if channel_info:
            channel_name = channel_info.get("name")

        updated = await repo.update_mention_channel(
            organization_id=organization_id,
            mention_channel_id=config.mention_channel_id,
            mention_channel_name=channel_name,
        )

        return {"success": True, "updated": updated.to_dict() if updated else None}


@router.put("/config/digest")
async def update_digest_config(
    organization_id: UUID,
    config: UpdateDigestConfigRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Update digest configuration for Slack integration.
    """
    async with get_postgres_session() as session:
        repo = SlackIntegrationRepository(session)
        integration = await repo.get_by_organization_id(organization_id)

        if not integration:
            raise HTTPException(status_code=404, detail="Slack integration not found")

        # Validate frequency
        if config.digest_frequency and config.digest_frequency not in ("daily", "weekly"):
            raise HTTPException(status_code=400, detail="digest_frequency must be 'daily' or 'weekly'")

        # If channel ID is being updated, get the channel name
        channel_name = None
        if config.digest_channel_id:
            client = get_slack_client(integration.bot_token)
            channel_info = await client.get_channel_info(config.digest_channel_id)
            if channel_info:
                channel_name = channel_info.get("name")

        updated = await repo.update_digest_config(
            organization_id=organization_id,
            digest_enabled=config.digest_enabled,
            digest_frequency=config.digest_frequency,
            digest_channel_id=config.digest_channel_id,
            digest_channel_name=channel_name,
            digest_time_utc=config.digest_time_utc,
            digest_day_of_week=config.digest_day_of_week,
        )

        return {"success": True, "updated": updated.to_dict() if updated else None}


@router.get("/channels", response_model=ChannelsResponse)
async def list_channels(
    organization_id: UUID,
    current_user: dict = Depends(get_current_user),
):
    """
    List Slack channels the bot has access to.
    Used for populating channel selection dropdowns.
    """
    async with get_postgres_session() as session:
        repo = SlackIntegrationRepository(session)
        integration = await repo.get_by_organization_id(organization_id)

        if not integration:
            raise HTTPException(status_code=404, detail="Slack integration not found")

        client = get_slack_client(integration.bot_token)
        channels_data = await client.list_conversations()

        channels = sorted(
            [
                SlackChannel(
                    id=ch.get("id"),
                    name=ch.get("name", ""),
                    is_private=ch.get("is_private", False),
                )
                for ch in channels_data
                if ch.get("id") and ch.get("name")
            ],
            key=lambda c: c.name.lower(),
        )

        return ChannelsResponse(channels=channels)


@router.post("/test-notification")
async def send_test_notification(
    organization_id: UUID,
    current_user: dict = Depends(get_current_user),
):
    """
    Send a test notification to verify the Slack integration is working.
    """
    async with get_postgres_session() as session:
        repo = SlackIntegrationRepository(session)
        integration = await repo.get_by_organization_id(organization_id)

        if not integration:
            raise HTTPException(status_code=404, detail="Slack integration not found")

        if not integration.notification_channel_id:
            raise HTTPException(status_code=400, detail="No notification channel configured")

        notification_service = SlackNotificationService(integration)
        success = await notification_service.send_test_notification()

        if success:
            return {"success": True, "message": "Test notification sent"}
        else:
            raise HTTPException(status_code=500, detail="Failed to send test notification")


@router.post("/trigger-digest")
async def trigger_digest(
    organization_id: UUID,
    current_user: dict = Depends(get_current_user),
):
    """
    Manually trigger a digest for an organization (for testing).
    """
    async with get_postgres_session() as session:
        repo = SlackIntegrationRepository(session)
        integration = await repo.get_by_organization_id(organization_id)

        if not integration:
            raise HTTPException(status_code=404, detail="Slack integration not found")

        if not integration.digest_enabled:
            raise HTTPException(status_code=400, detail="Digest not enabled for this organization")

        channel_id = integration.digest_channel_id or integration.notification_channel_id
        if not channel_id:
            raise HTTPException(status_code=400, detail="No digest channel configured")

        digest_service = SlackDigestService(integration, session)
        success = await digest_service.send_digest()

        if success:
            return {"success": True, "message": "Digest sent"}
        else:
            raise HTTPException(status_code=500, detail="Failed to send digest")


@router.delete("/disconnect")
async def disconnect_slack(
    organization_id: UUID,
    current_user: dict = Depends(get_current_user),
):
    """
    Disconnect Slack integration for an organization.
    This removes the stored tokens and configuration.
    """
    async with get_postgres_session() as session:
        repo = SlackIntegrationRepository(session)
        deleted = await repo.delete(organization_id)

        if deleted:
            logger.info(f"Disconnected Slack for org {organization_id}")
            return {"success": True, "message": "Slack integration disconnected"}
        else:
            raise HTTPException(status_code=404, detail="Slack integration not found")
