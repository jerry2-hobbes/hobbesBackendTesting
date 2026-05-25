"""
Handler for Slack @mention events.

Processes app_mention events and routes them to the query service.
"""

import logging
from typing import Dict, Any

from db.models.slack_integration import SlackIntegration
from slack.services.slack_query_service import SlackQueryService

logger = logging.getLogger(__name__)


async def handle_mention(event: Dict[str, Any], integration: SlackIntegration) -> None:
    """
    Handle an app_mention event.

    Args:
        event: Slack event payload containing:
            - channel: Channel ID
            - user: User ID who mentioned the bot
            - text: Message text
            - ts: Message timestamp
            - thread_ts: Thread timestamp (if in thread)
        integration: Slack integration with bot token
    """
    channel_id = event.get("channel")
    user_id = event.get("user")
    text = event.get("text", "")
    message_ts = event.get("ts")
    thread_ts = event.get("thread_ts")

    if not channel_id or not text:
        logger.warning(f"Invalid mention event: missing channel or text")
        return

    logger.info(f"Processing mention from user {user_id} in channel {channel_id}")

    # Create query service and process the mention
    query_service = SlackQueryService(integration)

    await query_service.process_mention(
        channel_id=channel_id,
        user_id=user_id,
        text=text,
        thread_ts=thread_ts,
        message_ts=message_ts,
    )
