"""
Slack API client wrapper.

Provides a simplified interface to the Slack SDK for common operations.
Uses AsyncWebClient for proper async/await support.
"""

import asyncio
import hashlib
import logging
import re
import threading
from typing import Optional, List, Dict, Any

from cachetools import TTLCache
from slack_sdk.web.async_client import AsyncWebClient
from slack_sdk.errors import SlackApiError

logger = logging.getLogger(__name__)


# ============================================================================
# Constants
# ============================================================================

# Slack API limits
SLACK_MESSAGE_MAX_LENGTH = 3000
SLACK_SUMMARY_MAX_LENGTH = 500
SLACK_EVIDENCE_MAX_ITEMS = 3
SLACK_TOPICS_MAX_ITEMS = 5
SLACK_OBJECTIONS_MAX_ITEMS = 3

# Retry configuration
MAX_RETRIES = 3
RETRY_DELAY_SECONDS = 1.0
RETRYABLE_ERRORS = {"rate_limited", "service_unavailable", "timeout", "internal_error"}

# Cache configuration
CLIENT_CACHE_MAX_SIZE = 100  # Max number of clients to cache
CLIENT_CACHE_TTL_SECONDS = 3600  # 1 hour TTL


# ============================================================================
# Client Cache (per bot token) - Thread-safe with TTL
# ============================================================================

_client_cache: TTLCache = TTLCache(maxsize=CLIENT_CACHE_MAX_SIZE, ttl=CLIENT_CACHE_TTL_SECONDS)
_cache_lock = threading.Lock()


def get_slack_client(bot_token: str) -> "SlackClient":
    """
    Get or create a cached SlackClient for the given bot token.

    Uses a thread-safe TTLCache to:
    - Reuse connections for the same organization
    - Limit memory usage (max 100 clients)
    - Auto-expire stale clients after 1 hour

    Args:
        bot_token: Slack bot token (xoxb-...)

    Returns:
        Cached or new SlackClient instance
    """
    # Hash the token for cache key (don't store raw tokens as keys)
    token_hash = hashlib.sha256(bot_token.encode()).hexdigest()[:16]

    with _cache_lock:
        if token_hash not in _client_cache:
            logger.debug(f"Creating new SlackClient for token hash {token_hash}")
            _client_cache[token_hash] = SlackClient(bot_token)

        return _client_cache[token_hash]


def clear_client_cache():
    """Clear the client cache. Useful for testing or token rotation."""
    with _cache_lock:
        _client_cache.clear()
    logger.info("Cleared Slack client cache")


class SlackApiResult:
    """
    Result wrapper for Slack API calls to provide consistent error handling.

    Usage:
        result = await client.post_message(...)
        if result.ok:
            message_ts = result.data.get("ts")
        else:
            logger.error(f"Failed: {result.error}")
    """

    def __init__(
        self,
        ok: bool,
        data: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
        retryable: bool = False,
    ):
        self.ok = ok
        self.data = data or {}
        self.error = error
        self.retryable = retryable

    @classmethod
    def success(cls, data: Dict[str, Any]) -> "SlackApiResult":
        return cls(ok=True, data=data)

    @classmethod
    def failure(cls, error: str, retryable: bool = False) -> "SlackApiResult":
        return cls(ok=False, error=error, retryable=retryable)


class SlackClient:
    """
    Wrapper around Slack AsyncWebClient for common operations.

    Features:
    - Proper async/await support with AsyncWebClient
    - Consistent error handling via SlackApiResult
    - Automatic retry for transient failures
    - Cached bot user ID
    """

    def __init__(self, bot_token: str):
        """
        Initialize the Slack client.

        Args:
            bot_token: Slack bot token (xoxb-...)
        """
        self.client = AsyncWebClient(token=bot_token)
        self._bot_user_id: Optional[str] = None

    async def _call_with_retry(
        self,
        method,
        *args,
        max_retries: int = MAX_RETRIES,
        **kwargs,
    ) -> SlackApiResult:
        """
        Call a Slack API method with retry logic for transient failures.

        Args:
            method: The async Slack API method to call
            max_retries: Maximum number of retry attempts
            *args, **kwargs: Arguments to pass to the method

        Returns:
            SlackApiResult with success/failure status
        """
        import time
        from services.langfuse_service import trace_generation

        method_name = getattr(method, "__name__", str(method))
        start_time = time.time()
        last_error = None
        total_attempts = 0

        for attempt in range(max_retries + 1):
            total_attempts = attempt + 1
            try:
                response = await method(*args, **kwargs)
                duration_ms = (time.time() - start_time) * 1000

                # Trace successful call
                trace_generation(
                    name=f"slack-api-{method_name}",
                    model="slack-api",
                    input={"method": method_name, "kwargs": {k: v for k, v in kwargs.items() if k != "token"}},
                    output={"ok": True, "attempts": total_attempts},
                    metadata={"duration_ms": duration_ms, "attempts": total_attempts},
                )

                return SlackApiResult.success(response.data if hasattr(response, 'data') else dict(response))
            except SlackApiError as e:
                error_code = e.response.get("error", "unknown_error")
                is_retryable = error_code in RETRYABLE_ERRORS
                last_error = error_code

                if is_retryable and attempt < max_retries:
                    delay = RETRY_DELAY_SECONDS * (2 ** attempt)  # Exponential backoff

                    # Check for rate limit retry-after header
                    if error_code == "rate_limited":
                        retry_after = int(e.response.headers.get("Retry-After", delay))
                        delay = min(retry_after, 30)  # Cap at 30 seconds

                    logger.warning(
                        f"Slack API error (attempt {attempt + 1}/{max_retries + 1}): {error_code}. "
                        f"Retrying in {delay}s..."
                    )
                    await asyncio.sleep(delay)
                    continue

                # Non-retryable or exhausted retries - trace error
                duration_ms = (time.time() - start_time) * 1000
                trace_generation(
                    name=f"slack-api-{method_name}",
                    model="slack-api",
                    input={"method": method_name, "kwargs": {k: v for k, v in kwargs.items() if k != "token"}},
                    output={"ok": False, "error": error_code, "attempts": total_attempts},
                    metadata={"duration_ms": duration_ms, "attempts": total_attempts, "retryable": is_retryable},
                    level="ERROR",
                )

                logger.error(f"Slack API error: {error_code} - {e.response}")
                return SlackApiResult.failure(error_code, retryable=is_retryable)
            except Exception as e:
                duration_ms = (time.time() - start_time) * 1000
                trace_generation(
                    name=f"slack-api-{method_name}",
                    model="slack-api",
                    input={"method": method_name},
                    output={"ok": False, "error": str(e), "attempts": total_attempts},
                    metadata={"duration_ms": duration_ms, "attempts": total_attempts},
                    level="ERROR",
                )

                logger.error(f"Unexpected error calling Slack API: {e}", exc_info=True)
                return SlackApiResult.failure(str(e), retryable=False)

        return SlackApiResult.failure(last_error or "max_retries_exceeded", retryable=True)

    async def get_bot_user_id(self) -> Optional[str]:
        """Get the bot's user ID (cached after first call)."""
        if self._bot_user_id:
            return self._bot_user_id

        result = await self._call_with_retry(self.client.auth_test)
        if result.ok:
            self._bot_user_id = result.data.get("user_id")
            return self._bot_user_id

        logger.error(f"Failed to get bot user ID: {result.error}")
        return None

    async def post_message(
        self,
        channel: str,
        text: str,
        thread_ts: Optional[str] = None,
        blocks: Optional[List[Dict[str, Any]]] = None,
        unfurl_links: bool = False,
        unfurl_media: bool = False,
    ) -> SlackApiResult:
        """
        Post a message to a Slack channel.

        Args:
            channel: Channel ID (C01234567)
            text: Fallback text for notifications
            thread_ts: Thread timestamp to reply in
            blocks: Slack Block Kit blocks
            unfurl_links: Whether to unfurl links
            unfurl_media: Whether to unfurl media

        Returns:
            SlackApiResult with message data or error
        """
        # Truncate text to Slack limit
        truncated_text = text[:SLACK_MESSAGE_MAX_LENGTH] if len(text) > SLACK_MESSAGE_MAX_LENGTH else text

        return await self._call_with_retry(
            self.client.chat_postMessage,
            channel=channel,
            text=truncated_text,
            thread_ts=thread_ts,
            blocks=blocks,
            unfurl_links=unfurl_links,
            unfurl_media=unfurl_media,
        )

    async def update_message(
        self,
        channel: str,
        ts: str,
        text: str,
        blocks: Optional[List[Dict[str, Any]]] = None,
    ) -> SlackApiResult:
        """
        Update an existing message.

        Args:
            channel: Channel ID
            ts: Message timestamp to update
            text: New text
            blocks: New blocks

        Returns:
            SlackApiResult with updated message data or error
        """
        truncated_text = text[:SLACK_MESSAGE_MAX_LENGTH] if len(text) > SLACK_MESSAGE_MAX_LENGTH else text

        return await self._call_with_retry(
            self.client.chat_update,
            channel=channel,
            ts=ts,
            text=truncated_text,
            blocks=blocks,
        )

    async def add_reaction(
        self,
        channel: str,
        timestamp: str,
        emoji: str,
    ) -> SlackApiResult:
        """
        Add a reaction to a message.

        Args:
            channel: Channel ID
            timestamp: Message timestamp
            emoji: Emoji name without colons (e.g., "eyes")

        Returns:
            SlackApiResult (ok=True even if already_reacted)
        """
        try:
            await self.client.reactions_add(
                channel=channel,
                timestamp=timestamp,
                name=emoji,
            )
            return SlackApiResult.success({})
        except SlackApiError as e:
            error_code = e.response.get("error")
            # Ignore "already_reacted" - treat as success
            if error_code == "already_reacted":
                return SlackApiResult.success({})
            logger.error(f"Failed to add reaction: {e}")
            return SlackApiResult.failure(error_code)

    async def list_conversations(
        self,
        types: str = "public_channel,private_channel",
        limit: int = 200,
        max_pages: int = 20,
    ) -> List[Dict[str, Any]]:
        """
        List all channels the bot has access to, handling cursor-based pagination.

        The Slack API may return far fewer items than ``limit`` per page, so
        this method follows ``response_metadata.next_cursor`` until all
        channels have been fetched.

        Args:
            types: Comma-separated channel types
            limit: Max channels per API page (Slack may return fewer)
            max_pages: Safety cap on pagination iterations

        Returns:
            List of channel objects (empty list on failure)
        """
        all_channels: List[Dict[str, Any]] = []
        cursor: Optional[str] = None

        for _ in range(max_pages):
            kwargs: Dict[str, Any] = {
                "types": types,
                "limit": limit,
                "exclude_archived": True,
            }
            if cursor:
                kwargs["cursor"] = cursor

            result = await self._call_with_retry(
                self.client.conversations_list,
                **kwargs,
            )

            if not result.ok:
                logger.error(f"Failed to list conversations: {result.error}")
                break

            all_channels.extend(result.data.get("channels", []))

            next_cursor = (
                result.data.get("response_metadata", {}).get("next_cursor", "")
            )
            if not next_cursor:
                break
            cursor = next_cursor

        return all_channels

    async def get_channel_info(self, channel_id: str) -> Optional[Dict[str, Any]]:
        """
        Get information about a channel.

        Args:
            channel_id: Channel ID

        Returns:
            Channel info or None
        """
        result = await self._call_with_retry(
            self.client.conversations_info,
            channel=channel_id,
        )

        if result.ok:
            return result.data.get("channel")

        logger.error(f"Failed to get channel info for {channel_id}: {result.error}")
        return None

    def format_mrkdwn(self, markdown: str) -> str:
        """
        Convert standard markdown to Slack mrkdwn format.

        Args:
            markdown: Standard markdown text

        Returns:
            Slack mrkdwn formatted text
        """
        if not markdown:
            return ""

        text = markdown

        # Convert bold: **text** → *text* (non-greedy, handles nested)
        text = re.sub(r'\*\*([^*]+)\*\*', r'*\1*', text)

        # Convert links: [text](url) → <url|text>
        text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'<\2|\1>', text)

        return text

    def build_qualified_lead_blocks(
        self,
        email: str,
        summary_bullets: List[str],
        qualification_status: str,
        booked_status: str,
        buying_intent: str,
        next_steps: List[str],
        session_url: str,
    ) -> List[Dict[str, Any]]:
        """
        Build Slack blocks for a qualified lead notification.

        Args:
            email: Prospect email
            summary_bullets: List of 3 concise bullet points
            qualification_status: Qualification status (qualified, unqualified, unknown)
            booked_status: Booked status (booked, not_booked)
            buying_intent: Intent level
            next_steps: List of next steps (2-3 concise actions)
            session_url: Link to session in Hobbes dashboard

        Returns:
            List of Slack blocks
        """
        # Format summary bullets
        summary_text = "\n".join([f"• {b}" for b in summary_bullets[:3]]) if summary_bullets else "_No summary available_"

        # Format next steps
        next_steps_text = "\n".join([f"• {s}" for s in next_steps[:3]]) if next_steps else "_No next steps_"

        # Qualification emoji
        normalized_qualification = (qualification_status or "").lower()
        normalized_booked = (booked_status or "").lower()

        qualification_emoji = {
            "qualified": ":white_check_mark:",
            "unqualified": ":x:",
            "unknown": ":question:",
        }.get(normalized_qualification, ":question:")

        header_suffix = " (Booked)" if normalized_booked == "booked" else ""

        # Intent emoji
        intent_emoji = {
            "high": ":fire:",
            "medium": ":chart_with_upwards_trend:",
            "low": ":snowflake:",
        }.get(buying_intent, "")

        blocks = [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": f"{qualification_emoji} New {normalized_qualification.title() or 'Unknown'} Lead{header_suffix}",
                    "emoji": True
                }
            },
            {
                "type": "section",
                "fields": [
                    {
                        "type": "mrkdwn",
                        "text": f"*Email:*\n{email}"
                    },
                    {
                        "type": "mrkdwn",
                        "text": f"*Buying Intent:*\n{intent_emoji} {buying_intent.title()}"
                    }
                ]
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Summary:*\n{summary_text}"
                }
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Next Steps:*\n{next_steps_text}"
                }
            },
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": "View Full Details",
                            "emoji": True
                        },
                        "url": session_url,
                        "action_id": "view_session"
                    }
                ]
            },
            {
                "type": "divider"
            }
        ]

        return blocks

    def build_digest_blocks(
        self,
        period: str,
        total_calls: int,
        qualified_count: int,
        booked_count: int,
        top_topics: List[str],
        unhandled_objections: List[str],
        dashboard_url: str,
    ) -> List[Dict[str, Any]]:
        """
        Build Slack blocks for a digest summary.

        Args:
            period: "Daily" or "Weekly"
            total_calls: Total number of calls
            qualified_count: Number of qualified leads
            booked_count: Number of booked meetings
            top_topics: Top discussed topics
            unhandled_objections: Unresolved objections
            dashboard_url: Link to Hobbes dashboard

        Returns:
            List of Slack blocks
        """
        topics_text = "\n".join([f"• {t}" for t in top_topics[:SLACK_TOPICS_MAX_ITEMS]]) if top_topics else "_No topics recorded_"
        objections_text = "\n".join([f"• {o}" for o in unhandled_objections[:SLACK_OBJECTIONS_MAX_ITEMS]]) if unhandled_objections else "_None_"

        blocks = [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": f":bar_chart: {period} Sales Summary",
                    "emoji": True
                }
            },
            {
                "type": "section",
                "fields": [
                    {
                        "type": "mrkdwn",
                        "text": f"*Total Calls:*\n{total_calls}"
                    },
                    {
                        "type": "mrkdwn",
                        "text": f"*Qualified Leads:*\n:white_check_mark: {qualified_count}"
                    },
                    {
                        "type": "mrkdwn",
                        "text": f"*Meetings Booked:*\n:calendar: {booked_count}"
                    },
                    {
                        "type": "mrkdwn",
                        "text": f"*Conversion Rate:*\n{(qualified_count / total_calls * 100):.1f}%" if total_calls > 0 else "*Conversion Rate:*\n-"
                    }
                ]
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Top Topics Discussed:*\n{topics_text}"
                }
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Unhandled Objections:*\n{objections_text}"
                }
            },
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": "View Dashboard",
                            "emoji": True
                        },
                        "url": dashboard_url,
                        "action_id": "view_dashboard"
                    }
                ]
            }
        ]

        return blocks
