"""
Slack query service for handling @Hobbes mentions.

Integrates with the org-ask Claude service to answer questions in Slack.
"""

import logging
import re
from typing import Optional
from uuid import UUID

from db.models.slack_integration import SlackIntegration
from session_analytics.services.claude_org_ask_service import claude_org_ask
from .slack_client import get_slack_client, SLACK_MESSAGE_MAX_LENGTH, SLACK_EVIDENCE_MAX_ITEMS

logger = logging.getLogger(__name__)


class SlackQueryService:
    """Service for processing queries from Slack mentions."""

    def __init__(self, integration: SlackIntegration):
        """
        Initialize the query service.

        Args:
            integration: Slack integration with bot token
        """
        self.integration = integration
        self.client = get_slack_client(integration.bot_token)

    def _extract_query(self, text: str, bot_user_id: Optional[str] = None) -> str:
        """
        Extract the query from a mention message.

        Removes the @Hobbes mention and cleans up the text.

        Args:
            text: Full message text including mention
            bot_user_id: Bot's user ID to strip mention

        Returns:
            Cleaned query text
        """
        query = text

        # Remove bot mention: <@U01234567>
        if bot_user_id:
            query = re.sub(rf'<@{bot_user_id}>', '', query)

        # Remove any other user mentions for cleaner query
        query = re.sub(r'<@[A-Z0-9]+>', '', query)

        # Remove channel mentions: <#C01234567|channel-name>
        query = re.sub(r'<#[A-Z0-9]+\|[^>]+>', '', query)

        # Remove special Slack formatting
        query = re.sub(r'<[^>]+\|([^>]+)>', r'\1', query)  # <url|text> → text

        # Clean up whitespace
        query = ' '.join(query.split()).strip()

        return query

    async def process_mention(
        self,
        channel_id: str,
        user_id: str,
        text: str,
        thread_ts: Optional[str] = None,
        message_ts: Optional[str] = None,
    ) -> None:
        """
        Process an @Hobbes mention and respond with an answer.

        Args:
            channel_id: Channel where mention occurred
            user_id: User who mentioned the bot
            text: Full message text
            thread_ts: Thread timestamp (if in a thread)
            message_ts: Message timestamp (for reactions)
        """
        organization_id = self.integration.organization_id
        bot_user_id = self.integration.bot_user_id

        # Extract the query
        query = self._extract_query(text, bot_user_id)

        if not query:
            logger.info(f"Empty query from mention in channel {channel_id}")
            await self.client.post_message(
                channel=channel_id,
                text="Hi! Ask me a question about your sales data. For example: _What were our top objections this week?_",
                thread_ts=thread_ts or message_ts,
            )
            return

        logger.info(f"Processing query for org {organization_id}: {query[:100]}")

        # Add eyes reaction to show we're processing
        if message_ts:
            await self.client.add_reaction(channel_id, message_ts, "eyes")

        # Post "thinking" message
        thinking_result = await self.client.post_message(
            channel=channel_id,
            text=":hourglass_flowing_sand: Analyzing your data...",
            thread_ts=thread_ts or message_ts,
        )

        thinking_ts = thinking_result.data.get("ts") if thinking_result.ok else None

        try:
            # Call org-ask service - returns (content, evidence, thinking_text)
            content, evidence, _ = await claude_org_ask(
                organization_id=str(organization_id),
                prompt=query,
                include_thinking=False,
            )

            if not content:
                content = "I couldn't find an answer to that question."
            if not evidence:
                evidence = []

            # Format response for Slack
            response_text = self.client.format_mrkdwn(content)

            # Build response blocks
            blocks = [
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": response_text[:SLACK_MESSAGE_MAX_LENGTH],
                    }
                }
            ]

            # Add evidence if available
            if evidence:
                evidence_texts = []
                for item in evidence[:SLACK_EVIDENCE_MAX_ITEMS]:
                    if item.get("type") == "session":
                        session_id = item.get("session", "")[:8]
                        evidence_texts.append(f"• Session `{session_id}`: {item.get('content', '')[:100]}")
                    elif item.get("type") == "aggregate":
                        evidence_texts.append(f"• {item.get('content', '')[:150]}")

                if evidence_texts:
                    blocks.append({
                        "type": "context",
                        "elements": [
                            {
                                "type": "mrkdwn",
                                "text": "*Sources:*\n" + "\n".join(evidence_texts)
                            }
                        ]
                    })

            # Update thinking message with response
            if thinking_ts:
                await self.client.update_message(
                    channel=channel_id,
                    ts=thinking_ts,
                    text=response_text[:SLACK_MESSAGE_MAX_LENGTH],
                    blocks=blocks,
                )
            else:
                await self.client.post_message(
                    channel=channel_id,
                    text=response_text[:SLACK_MESSAGE_MAX_LENGTH],
                    thread_ts=thread_ts or message_ts,
                    blocks=blocks,
                )

            # Add checkmark reaction
            if message_ts:
                await self.client.add_reaction(channel_id, message_ts, "white_check_mark")

            logger.info(f"Successfully responded to query in channel {channel_id}")

        except Exception as e:
            logger.error(f"Failed to process query: {e}", exc_info=True)

            error_text = "Sorry, I encountered an error while processing your question. Please try again."

            if thinking_ts:
                await self.client.update_message(
                    channel=channel_id,
                    ts=thinking_ts,
                    text=f":x: {error_text}",
                )
            else:
                await self.client.post_message(
                    channel=channel_id,
                    text=f":x: {error_text}",
                    thread_ts=thread_ts or message_ts,
                )

            # Add X reaction
            if message_ts:
                await self.client.add_reaction(channel_id, message_ts, "x")
