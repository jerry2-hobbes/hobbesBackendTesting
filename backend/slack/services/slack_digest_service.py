"""
Slack digest service for daily/weekly summaries.

Generates and sends periodic digest summaries to configured Slack channels.
"""

import os
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Any
from uuid import UUID

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.slack_integration import SlackIntegration
from db.models.session_recording import SessionRecording
from db.models.session_sales_summary import SessionSalesSummary
from db.models.session_topics import SessionTopics
from db.models.session_objections import SessionObjections
from .slack_client import get_slack_client

logger = logging.getLogger(__name__)


class SlackDigestService:
    """Service for generating and sending periodic digests."""

    def __init__(self, integration: SlackIntegration, session: AsyncSession):
        """
        Initialize the digest service.

        Args:
            integration: Slack integration config
            session: Database session
        """
        self.integration = integration
        self.session = session
        self.client = get_slack_client(integration.bot_token)

    async def generate_digest(self) -> Dict[str, Any]:
        """
        Generate digest data for the organization.

        Returns:
            Dictionary with digest metrics
        """
        organization_id = self.integration.organization_id
        frequency = self.integration.digest_frequency

        # Calculate time window
        now = datetime.now(timezone.utc)
        if frequency == "weekly":
            start_time = now - timedelta(days=7)
            period = "Weekly"
        else:  # daily
            start_time = now - timedelta(days=1)
            period = "Daily"

        # Query session recordings
        recordings_query = select(SessionRecording).where(
            SessionRecording.organization_id == organization_id,
            SessionRecording.created_at >= start_time,
        )
        recordings_result = await self.session.execute(recordings_query)
        recordings = list(recordings_result.scalars().all())

        total_calls = len(recordings)
        session_ids = [r.id for r in recordings]

        if not session_ids:
            return {
                "period": period,
                "total_calls": 0,
                "qualified_count": 0,
                "booked_count": 0,
                "top_topics": [],
                "unhandled_objections": [],
            }

        # Query sales summaries
        summaries_query = select(SessionSalesSummary).where(
            SessionSalesSummary.session_recording_id.in_(session_ids)
        )
        summaries_result = await self.session.execute(summaries_query)
        summaries = list(summaries_result.scalars().all())

        qualified_count = sum(1 for s in summaries if s.qualification_status == "qualified")
        booked_count = sum(1 for s in summaries if s.booked_status == "booked")

        # Query top topics
        topics_query = select(
            SessionTopics.topic,
            func.count(SessionTopics.id).label("count")
        ).where(
            SessionTopics.session_recording_id.in_(session_ids)
        ).group_by(
            SessionTopics.topic
        ).order_by(
            func.count(SessionTopics.id).desc()
        ).limit(5)
        topics_result = await self.session.execute(topics_query)
        top_topics = [row.topic for row in topics_result]

        # Query unhandled objections
        objections_query = select(SessionObjections).where(
            SessionObjections.session_recording_id.in_(session_ids),
            SessionObjections.handled == False
        ).order_by(
            SessionObjections.created_at.desc()
        ).limit(5)
        objections_result = await self.session.execute(objections_query)
        unhandled_objections = [obj.description for obj in objections_result.scalars().all()]

        return {
            "period": period,
            "total_calls": total_calls,
            "qualified_count": qualified_count,
            "booked_count": booked_count,
            "top_topics": top_topics,
            "unhandled_objections": unhandled_objections,
        }

    async def send_digest(self) -> bool:
        """
        Generate and send the digest to the configured channel.

        Returns:
            True if sent successfully
        """
        if not self.integration.digest_enabled:
            logger.debug(f"Digest not enabled for org {self.integration.organization_id}")
            return False

        channel_id = self.integration.digest_channel_id or self.integration.notification_channel_id
        if not channel_id:
            logger.warning(f"No digest channel configured for org {self.integration.organization_id}")
            return False

        # Generate digest data
        digest = await self.generate_digest()

        if digest["total_calls"] == 0:
            logger.info(f"No calls to report for org {self.integration.organization_id}")
            # Still send a "no activity" message
            await self.client.post_message(
                channel=channel_id,
                text=f":bar_chart: {digest['period']} Summary: No calls recorded in this period.",
            )
            return True

        # Build dashboard URL
        frontend_url = os.getenv("FRONTEND_URL", "https://app.hihobbes.com")
        dashboard_url = f"{frontend_url}/dashboard"

        # Build blocks
        blocks = self.client.build_digest_blocks(
            period=digest["period"],
            total_calls=digest["total_calls"],
            qualified_count=digest["qualified_count"],
            booked_count=digest["booked_count"],
            top_topics=digest["top_topics"],
            unhandled_objections=digest["unhandled_objections"],
            dashboard_url=dashboard_url,
        )

        # Send message
        result = await self.client.post_message(
            channel=channel_id,
            text=f"{digest['period']} Summary: {digest['total_calls']} calls, {digest['qualified_count']} qualified leads",
            blocks=blocks,
        )

        if result.ok:
            logger.info(f"Sent {digest['period'].lower()} digest to channel {channel_id}")
            return True
        else:
            logger.error(f"Failed to send digest to channel {channel_id}: {result.error}")
            return False


async def run_scheduled_digests(hour_utc: str) -> int:
    """
    Run scheduled digests for all organizations with matching digest time.

    This function is meant to be called by a scheduled job every hour.

    Args:
        hour_utc: Current hour in HH:MM format (e.g., "09:00")

    Returns:
        Number of digests sent
    """
    from db.postgres.postgres_session import get_postgres_session
    from db.repositories.slack_integration_repository import SlackIntegrationRepository

    logger.info(f"Running scheduled digests for hour {hour_utc}")

    sent_count = 0

    try:
        async with get_postgres_session() as session:
            repo = SlackIntegrationRepository(session)
            integrations = await repo.get_integrations_for_digest_hour(hour_utc)

            logger.info(f"Found {len(integrations)} integrations for digest at {hour_utc}")

            for integration in integrations:
                # For weekly digests, check if it's the right day
                if integration.digest_frequency == "weekly":
                    today = datetime.now(timezone.utc).strftime("%A").lower()
                    if integration.digest_day_of_week and integration.digest_day_of_week.lower() != today:
                        continue

                try:
                    digest_service = SlackDigestService(integration, session)
                    if await digest_service.send_digest():
                        sent_count += 1
                except Exception as e:
                    logger.error(f"Failed to send digest for org {integration.organization_id}: {e}")

    except Exception as e:
        logger.error(f"Error running scheduled digests: {e}", exc_info=True)

    logger.info(f"Sent {sent_count} digests")
    return sent_count
