"""
Slack notification service for qualified leads and call alerts.

Sends notifications to configured Slack channels when lead qualification criteria are met.
"""

import os
import logging
from typing import Optional, List
from uuid import UUID

from db.models.slack_integration import SlackIntegration
from db.models.session_recording import SessionRecording
from db.models.session_sales_summary import SessionSalesSummary
from .slack_client import get_slack_client

logger = logging.getLogger(__name__)


class SlackNotificationService:
    """Service for sending Slack notifications about leads and calls."""

    def __init__(self, integration: SlackIntegration):
        """
        Initialize the notification service.

        Args:
            integration: Slack integration with bot token and notification config
        """
        self.integration = integration
        self.client = get_slack_client(integration.bot_token)

    def should_notify(self, summary: SessionSalesSummary) -> bool:
        """
        Check if this session should trigger a notification based on config.

        Args:
            summary: Session sales summary with qualification and intent

        Returns:
            True if notification should be sent
        """
        if not self.integration.notification_channel_id:
            logger.debug("No notification channel configured, skipping")
            return False

        # Check each trigger condition
        qualification_status = (summary.qualification_status or "").lower()
        booked_status = (summary.booked_status or "").lower()
        buying_intent = (summary.buying_intent or "").lower()
        session_status = (summary.session_status or "").lower()

        if self.integration.notify_on_all_calls:
            return True

        if self.integration.notify_on_qualified and qualification_status == "qualified":
            return True

        if self.integration.notify_on_booked and booked_status == "booked":
            return True

        if self.integration.notify_on_high_intent and buying_intent == "high":
            return True

        if self.integration.notify_on_active_session and session_status == "active":
            return True

        return False

    async def notify_qualified_lead(
        self,
        session: SessionRecording,
        summary: SessionSalesSummary,
    ) -> bool:
        """
        Send a notification for a qualified lead.

        Args:
            session: Session recording with metadata
            summary: Sales summary with qualification data

        Returns:
            True if notification was sent successfully
        """
        if not self.should_notify(summary):
            return False

        channel_id = self.integration.notification_channel_id
        organization_id = self.integration.organization_id

        # Build session URL
        frontend_url = os.getenv("FRONTEND_URL", "https://app.hihobbes.com")
        session_url = f"{frontend_url}/analytics/sessions?sessionId={session.id}"

        # Get summary bullets and next steps
        summary_bullets = summary.summary_bullets or []
        next_steps = summary.next_steps or []

        # Build blocks
        blocks = self.client.build_qualified_lead_blocks(
            email=session.email or "Unknown",
            summary_bullets=summary_bullets,
            qualification_status=summary.qualification_status or "unknown",
            booked_status=summary.booked_status or "not_booked",
            buying_intent=summary.buying_intent or "unknown",
            next_steps=next_steps,
            session_url=session_url,
        )

        # Post message
        result = await self.client.post_message(
            channel=channel_id,
            text=f"New {summary.qualification_status or 'unknown'} lead: {session.email or 'Unknown'}",
            blocks=blocks,
        )

        if result.ok:
            logger.info(f"Sent qualified lead notification to channel {channel_id} for session {session.id}")
            return True
        else:
            logger.error(f"Failed to send notification to channel {channel_id}: {result.error}")
            return False

    async def notify_call_summary(
        self,
        session: SessionRecording,
        summary: SessionSalesSummary,
    ) -> bool:
        """
        Send a summary notification for any completed call.

        Args:
            session: Session recording
            summary: Sales summary

        Returns:
            True if sent successfully
        """
        if not self.integration.notify_on_all_calls:
            return False

        if not self.integration.notification_channel_id:
            return False

        return await self.notify_qualified_lead(session, summary)

    async def send_test_notification(self) -> bool:
        """
        Send a test notification to verify the integration is working.

        Returns:
            True if test notification was sent successfully
        """
        channel_id = self.integration.notification_channel_id

        if not channel_id:
            logger.warning("Cannot send test notification: no channel configured")
            return False

        blocks = [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": ":white_check_mark: Hobbes Integration Test",
                    "emoji": True
                }
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "Your Slack integration is working! You'll receive notifications here when qualified leads are detected."
                }
            },
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"Team: *{self.integration.slack_team_name}* | Channel: <#{channel_id}>"
                    }
                ]
            }
        ]

        result = await self.client.post_message(
            channel=channel_id,
            text="Hobbes integration test - your Slack connection is working!",
            blocks=blocks,
        )

        return result.ok


async def notify_if_configured(
    organization_id: UUID,
    session: SessionRecording,
    summary: SessionSalesSummary,
) -> bool:
    """
    Check if organization has Slack configured and send notification if conditions are met.

    This is the main entry point called from phone_session_analytics_service.

    Args:
        organization_id: Organization ID
        session: Session recording
        summary: Sales summary

    Returns:
        True if notification was sent
    """
    from db.postgres.postgres_session import get_postgres_session
    from db.repositories.slack_integration_repository import SlackIntegrationRepository

    try:
        async with get_postgres_session() as db_session:
            repo = SlackIntegrationRepository(db_session)
            integration = await repo.get_by_organization_id(organization_id)

            if not integration:
                logger.debug(f"No Slack integration for org {organization_id}")
                return False

            service = SlackNotificationService(integration)
            return await service.notify_qualified_lead(session, summary)

    except Exception as e:
        logger.error(f"Failed to send Slack notification: {e}", exc_info=True)
        return False
