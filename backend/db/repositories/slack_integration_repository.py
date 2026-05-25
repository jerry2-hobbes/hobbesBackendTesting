"""
Repository for Slack integration database operations.
"""

import logging
from typing import Optional, List
from uuid import UUID
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.slack_integration import SlackIntegration

logger = logging.getLogger(__name__)


class SlackIntegrationRepository:
    """Repository for Slack integration CRUD operations."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_by_id(self, integration_id: UUID) -> Optional[SlackIntegration]:
        """Get a Slack integration by ID."""
        result = await self.session.execute(
            select(SlackIntegration).where(SlackIntegration.id == integration_id)
        )
        return result.scalar_one_or_none()

    async def get_by_organization_id(self, organization_id: UUID) -> Optional[SlackIntegration]:
        """Get a Slack integration by organization ID."""
        result = await self.session.execute(
            select(SlackIntegration).where(SlackIntegration.organization_id == organization_id)
        )
        return result.scalar_one_or_none()

    async def get_by_team_id(self, slack_team_id: str) -> Optional[SlackIntegration]:
        """Get a Slack integration by Slack team/workspace ID."""
        result = await self.session.execute(
            select(SlackIntegration).where(SlackIntegration.slack_team_id == slack_team_id)
        )
        return result.scalar_one_or_none()

    async def get_by_team_and_channel(self, slack_team_id: str, channel_id: str) -> Optional[SlackIntegration]:
        """
        Get a Slack integration by team ID and mention channel.

        This allows multiple orgs to share the same Slack workspace,
        with each org listening to mentions in a specific channel.
        """
        result = await self.session.execute(
            select(SlackIntegration).where(
                SlackIntegration.slack_team_id == slack_team_id,
                SlackIntegration.mention_channel_id == channel_id
            )
        )
        return result.scalar_one_or_none()

    async def get_all_by_team_id(self, slack_team_id: str) -> List[SlackIntegration]:
        """Get all Slack integrations for a team (for multi-org workspaces)."""
        result = await self.session.execute(
            select(SlackIntegration).where(SlackIntegration.slack_team_id == slack_team_id)
        )
        return list(result.scalars().all())

    async def create(
        self,
        organization_id: UUID,
        slack_team_id: str,
        slack_team_name: str,
        bot_token: str,
        bot_user_id: Optional[str] = None,
        installed_by_user_id: Optional[UUID] = None,
    ) -> SlackIntegration:
        """Create a new Slack integration."""
        integration = SlackIntegration(
            organization_id=organization_id,
            slack_team_id=slack_team_id,
            slack_team_name=slack_team_name,
            bot_token=bot_token,
            bot_user_id=bot_user_id,
            installed_by_user_id=installed_by_user_id,
        )
        self.session.add(integration)
        await self.session.commit()
        await self.session.refresh(integration)
        logger.info(f"Created Slack integration for org {organization_id}, team {slack_team_name}")
        return integration

    async def create_or_update(
        self,
        organization_id: UUID,
        slack_team_id: str,
        slack_team_name: str,
        bot_token: str,
        bot_user_id: Optional[str] = None,
        installed_by_user_id: Optional[UUID] = None,
    ) -> SlackIntegration:
        """Create or update a Slack integration for an organization."""
        existing = await self.get_by_organization_id(organization_id)

        if existing:
            # Update existing integration
            existing.slack_team_id = slack_team_id
            existing.slack_team_name = slack_team_name
            existing.bot_token = bot_token
            existing.bot_user_id = bot_user_id
            existing.updated_at = datetime.now(timezone.utc)
            await self.session.commit()
            await self.session.refresh(existing)
            logger.info(f"Updated Slack integration for org {organization_id}")
            return existing
        else:
            return await self.create(
                organization_id=organization_id,
                slack_team_id=slack_team_id,
                slack_team_name=slack_team_name,
                bot_token=bot_token,
                bot_user_id=bot_user_id,
                installed_by_user_id=installed_by_user_id,
            )

    async def update_notification_config(
        self,
        organization_id: UUID,
        notification_channel_id: Optional[str] = None,
        notification_channel_name: Optional[str] = None,
        notify_on_qualified: Optional[bool] = None,
        notify_on_booked: Optional[bool] = None,
        notify_on_high_intent: Optional[bool] = None,
        notify_on_all_calls: Optional[bool] = None,
        notify_on_active_session: Optional[bool] = None,
    ) -> Optional[SlackIntegration]:
        """Update notification configuration for a Slack integration."""
        integration = await self.get_by_organization_id(organization_id)
        if not integration:
            return None

        if notification_channel_id is not None:
            integration.notification_channel_id = notification_channel_id
        if notification_channel_name is not None:
            integration.notification_channel_name = notification_channel_name
        if notify_on_qualified is not None:
            integration.notify_on_qualified = notify_on_qualified
        if notify_on_booked is not None:
            integration.notify_on_booked = notify_on_booked
        if notify_on_high_intent is not None:
            integration.notify_on_high_intent = notify_on_high_intent
        if notify_on_all_calls is not None:
            integration.notify_on_all_calls = notify_on_all_calls
        if notify_on_active_session is not None:
            integration.notify_on_active_session = notify_on_active_session

        integration.updated_at = datetime.now(timezone.utc)
        await self.session.commit()
        await self.session.refresh(integration)
        logger.info(f"Updated notification config for org {organization_id}")
        return integration

    async def update_mention_channel(
        self,
        organization_id: UUID,
        mention_channel_id: str,
        mention_channel_name: Optional[str] = None,
    ) -> Optional[SlackIntegration]:
        """Update the mention channel for a Slack integration."""
        integration = await self.get_by_organization_id(organization_id)
        if not integration:
            return None

        integration.mention_channel_id = mention_channel_id
        if mention_channel_name is not None:
            integration.mention_channel_name = mention_channel_name

        integration.updated_at = datetime.now(timezone.utc)
        await self.session.commit()
        await self.session.refresh(integration)
        logger.info(f"Updated mention channel for org {organization_id} to {mention_channel_id}")
        return integration

    async def update_digest_config(
        self,
        organization_id: UUID,
        digest_enabled: Optional[bool] = None,
        digest_frequency: Optional[str] = None,
        digest_channel_id: Optional[str] = None,
        digest_channel_name: Optional[str] = None,
        digest_time_utc: Optional[str] = None,
        digest_day_of_week: Optional[str] = None,
    ) -> Optional[SlackIntegration]:
        """Update digest configuration for a Slack integration."""
        integration = await self.get_by_organization_id(organization_id)
        if not integration:
            return None

        if digest_enabled is not None:
            integration.digest_enabled = digest_enabled
        if digest_frequency is not None:
            integration.digest_frequency = digest_frequency
        if digest_channel_id is not None:
            integration.digest_channel_id = digest_channel_id
        if digest_channel_name is not None:
            integration.digest_channel_name = digest_channel_name
        if digest_time_utc is not None:
            integration.digest_time_utc = digest_time_utc
        if digest_day_of_week is not None:
            integration.digest_day_of_week = digest_day_of_week

        integration.updated_at = datetime.now(timezone.utc)
        await self.session.commit()
        await self.session.refresh(integration)
        logger.info(f"Updated digest config for org {organization_id}")
        return integration

    async def get_all_with_digest_enabled(self) -> List[SlackIntegration]:
        """Get all integrations with digest enabled (for scheduled digest job)."""
        result = await self.session.execute(
            select(SlackIntegration).where(SlackIntegration.digest_enabled == True)
        )
        return list(result.scalars().all())

    async def get_integrations_for_digest_hour(self, hour_utc: str) -> List[SlackIntegration]:
        """
        Get all integrations scheduled for digest at the given hour.

        Args:
            hour_utc: Hour in HH:MM format (e.g., "09:00")
        """
        result = await self.session.execute(
            select(SlackIntegration).where(
                SlackIntegration.digest_enabled == True,
                SlackIntegration.digest_time_utc == hour_utc
            )
        )
        return list(result.scalars().all())

    async def delete(self, organization_id: UUID) -> bool:
        """Delete a Slack integration (disconnect)."""
        integration = await self.get_by_organization_id(organization_id)
        if not integration:
            return False

        await self.session.delete(integration)
        await self.session.commit()
        logger.info(f"Deleted Slack integration for org {organization_id}")
        return True
