"""
Slack Events API handler.

Receives and processes events from Slack's Events API.
"""

import asyncio
import logging
from typing import Dict, Any

from fastapi import APIRouter, Request, HTTPException, BackgroundTasks
from fastapi.responses import JSONResponse

from db.postgres.postgres_session import get_postgres_session
from db.repositories.slack_integration_repository import SlackIntegrationRepository
from .signature import verify_slack_signature
from .handlers.mention_handler import handle_mention

logger = logging.getLogger(__name__)

router = APIRouter(tags=["slack-events"])


@router.post("/events")
async def handle_slack_event(
    request: Request,
    background_tasks: BackgroundTasks,
):
    """
    Handle incoming Slack events.

    This endpoint receives all Slack Events API callbacks including:
    - url_verification: Initial challenge for endpoint verification
    - event_callback: Actual events (app_mention, etc.)
    """
    # Get raw body for signature verification
    body = await request.body()

    # Parse JSON first to check if it's url_verification (which may happen before signing is configured)
    try:
        payload = await request.json()
    except Exception as e:
        logger.error(f"Failed to parse Slack event: {e}")
        raise HTTPException(status_code=400, detail="Invalid JSON")

    # Skip signature verification for url_verification challenge only
    # (this happens during initial setup before signing secret is configured)
    if payload.get("type") != "url_verification":
        await verify_slack_signature(request)

    event_type = payload.get("type")

    # Handle URL verification challenge
    if event_type == "url_verification":
        challenge = payload.get("challenge")
        logger.info("Responding to Slack URL verification challenge")
        return JSONResponse(content={"challenge": challenge})

    # Handle event callbacks
    if event_type == "event_callback":
        event = payload.get("event", {})
        team_id = payload.get("team_id")

        if not team_id:
            logger.warning("Missing team_id in event callback")
            return JSONResponse(content={"ok": True})

        # Acknowledge immediately (Slack expects response within 3 seconds)
        # Process event in background
        background_tasks.add_task(process_event, team_id, event)

        return JSONResponse(content={"ok": True})

    # Unknown event type
    logger.warning(f"Unknown Slack event type: {event_type}")
    return JSONResponse(content={"ok": True})


async def process_event(team_id: str, event: Dict[str, Any]) -> None:
    """
    Process a Slack event in the background.

    Args:
        team_id: Slack team/workspace ID
        event: Event payload
    """
    event_type = event.get("type")
    channel_id = event.get("channel")

    logger.info(f"Processing Slack event: {event_type} from team {team_id} in channel {channel_id}")

    try:
        # Get integration for this team + channel
        async with get_postgres_session() as session:
            repo = SlackIntegrationRepository(session)

            integration = None

            # First try to find by team + mention channel (for multi-org workspaces)
            if channel_id:
                integration = await repo.get_by_team_and_channel(team_id, channel_id)

            # Fall back to team-only lookup (backwards compatibility)
            if not integration:
                integration = await repo.get_by_team_id(team_id)

            if not integration:
                logger.warning(f"No integration found for Slack team {team_id} channel {channel_id}")
                return

            # Route to appropriate handler
            if event_type == "app_mention":
                await handle_mention(event, integration)
            else:
                logger.debug(f"Unhandled event type: {event_type}")

    except Exception as e:
        logger.error(f"Error processing Slack event: {e}", exc_info=True)
