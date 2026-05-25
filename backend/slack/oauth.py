"""
Slack OAuth flow for workspace installation.

Handles the OAuth 2.0 flow for installing the Hobbes Slack App to customer workspaces.
"""

import os
import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from slack_sdk.oauth import AuthorizeUrlGenerator
from slack_sdk.web.async_client import AsyncWebClient
from slack_sdk.oauth.installation_store import Installation
from sqlalchemy.ext.asyncio import AsyncSession

from db.postgres.postgres_session import get_postgres_session
from db.repositories.slack_integration_repository import SlackIntegrationRepository

logger = logging.getLogger(__name__)

router = APIRouter(tags=["slack-oauth"])


def get_slack_config():
    """Get Slack OAuth configuration from environment."""
    client_id = os.getenv("SLACK_CLIENT_ID")
    client_secret = os.getenv("SLACK_CLIENT_SECRET")

    if not client_id or not client_secret:
        raise ValueError("SLACK_CLIENT_ID and SLACK_CLIENT_SECRET must be set")

    # Construct redirect URI from API base URL if not explicitly set
    redirect_uri = os.getenv("SLACK_REDIRECT_URI")
    if not redirect_uri:
        api_base_url = os.getenv("API_BASE_URL", os.getenv("FRONTEND_URL", "").replace("app.", "api."))
        if api_base_url:
            redirect_uri = f"{api_base_url.rstrip('/')}/api/slack/oauth/callback"
        else:
            raise ValueError("SLACK_REDIRECT_URI or API_BASE_URL must be set for Slack OAuth")

    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "scopes": ["app_mentions:read", "chat:write", "channels:read", "groups:read"],
    }


@router.get("/install")
async def slack_install(
    organization_id: str = Query(..., description="Organization ID to link Slack workspace to"),
    user_id: Optional[str] = Query(None, description="User ID who initiated installation"),
):
    """
    Initiate Slack OAuth flow.

    Redirects to Slack authorization page where user grants permissions.
    The organization_id is passed through state parameter.
    """
    try:
        config = get_slack_config()
    except ValueError as e:
        logger.error(f"Slack OAuth not configured: {e}")
        raise HTTPException(status_code=500, detail="Slack integration not configured")

    # Build state parameter (org_id:user_id)
    state = f"{organization_id}:{user_id or ''}"

    authorize_url_generator = AuthorizeUrlGenerator(
        client_id=config["client_id"],
        scopes=config["scopes"],
        redirect_uri=config["redirect_uri"],
    )

    authorize_url = authorize_url_generator.generate(state=state)

    logger.info(f"Redirecting org {organization_id} to Slack OAuth")
    return RedirectResponse(url=authorize_url)


@router.get("/oauth/callback")
async def slack_oauth_callback(
    code: str = Query(..., description="OAuth authorization code"),
    state: str = Query(..., description="State parameter with organization ID"),
    error: Optional[str] = Query(None, description="Error code if authorization failed"),
):
    """
    Handle Slack OAuth callback.

    Exchanges authorization code for access token and stores integration.
    """
    # Handle OAuth errors
    if error:
        logger.warning(f"Slack OAuth error: {error}")
        frontend_url = os.getenv("FRONTEND_URL", "https://app.hihobbes.com")
        return RedirectResponse(url=f"{frontend_url}/integrations?error={error}")

    # Parse state
    try:
        parts = state.split(":", 1)
        organization_id = UUID(parts[0])
        user_id = UUID(parts[1]) if len(parts) > 1 and parts[1] else None
    except (ValueError, IndexError) as e:
        logger.error(f"Invalid state parameter: {state}")
        raise HTTPException(status_code=400, detail="Invalid state parameter")

    try:
        config = get_slack_config()
    except ValueError as e:
        raise HTTPException(status_code=500, detail="Slack integration not configured")

    # Exchange code for token
    client = AsyncWebClient()

    try:
        oauth_response = await client.oauth_v2_access(
            client_id=config["client_id"],
            client_secret=config["client_secret"],
            code=code,
            redirect_uri=config["redirect_uri"],
        )
    except Exception as e:
        logger.error(f"Failed to exchange OAuth code: {e}")
        raise HTTPException(status_code=400, detail="Failed to complete OAuth flow")

    if not oauth_response.get("ok"):
        error_msg = oauth_response.get("error", "unknown_error")
        logger.error(f"Slack OAuth failed: {error_msg}")
        raise HTTPException(status_code=400, detail=f"Slack authorization failed: {error_msg}")

    # Extract token info
    access_token = oauth_response.get("access_token")
    team_info = oauth_response.get("team", {})
    bot_user_id = oauth_response.get("bot_user_id")

    team_id = team_info.get("id")
    team_name = team_info.get("name")

    if not access_token or not team_id:
        logger.error("Missing token or team info in OAuth response")
        raise HTTPException(status_code=400, detail="Invalid OAuth response")

    # Store integration
    async with get_postgres_session() as session:
        repo = SlackIntegrationRepository(session)

        integration = await repo.create_or_update(
            organization_id=organization_id,
            slack_team_id=team_id,
            slack_team_name=team_name,
            bot_token=access_token,
            bot_user_id=bot_user_id,
            installed_by_user_id=user_id,
        )

        logger.info(f"Slack integration created for org {organization_id}, team {team_name}")

    # Redirect to success page
    frontend_url = os.getenv("FRONTEND_URL", "https://app.hihobbes.com")
    return RedirectResponse(url=f"{frontend_url}/integrations?slack=connected")
