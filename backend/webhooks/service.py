"""
Webhook delivery service for sending notifications to configured endpoints.

Sends webhook POST requests when session analytics complete,
filtered by organization-specific configuration.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import os
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

import httpx

from db.models.session_recording import SessionRecording
from db.models.session_diagnostics import SessionDiagnostics
from db.models.session_sales_summary import SessionSalesSummary
from db.models.webhook_configuration import WebhookConfiguration

logger = logging.getLogger(__name__)

WEBHOOK_TIMEOUT_SECONDS = 10
MAX_RETRIES = 3
RETRY_BASE_DELAY = 1  # seconds


def should_send(config: WebhookConfiguration, summary: SessionSalesSummary) -> bool:
    """
    Check if this session should trigger a webhook based on config filters.

    Uses OR logic — fires if ANY enabled filter matches the session data.

    Args:
        config: Webhook configuration with filter settings
        summary: Session sales summary with qualification/booking/status data

    Returns:
        True if webhook should be sent
    """
    session_status = (summary.session_status or "").lower()
    booked_status = (summary.booked_status or "").lower()
    qualification_status = (summary.qualification_status or "").lower()

    if config.notify_on_active_session and session_status == "active":
        return True

    if config.notify_on_booked and booked_status == "booked":
        return True

    if config.notify_on_qualified and qualification_status == "qualified":
        return True

    return False


def build_payload(
    session: SessionRecording,
    summary: SessionSalesSummary,
    diagnostics: Optional[SessionDiagnostics] = None,
) -> dict:
    """
    Build the webhook POST body.

    Args:
        session: Session recording with metadata
        summary: Sales summary with qualification data

    Returns:
        Dictionary payload for the webhook POST
    """
    frontend_url = os.getenv("FRONTEND_URL", "https://app.hihobbes.com")
    session_url = f"{frontend_url}/analytics/sessions?sessionId={session.id}"

    duration_seconds = None
    if session.start_time and session.end_time:
        duration_seconds = (session.end_time - session.start_time).total_seconds()

    tracking = diagnostics.to_dict() if diagnostics else {}
    tracking.pop("session_recording_id", None)
    tracking.pop("organization_id", None)

    return {
        "event": "session.completed",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "session": {
            "id": str(session.id),
            "email": session.email,
            "session_url": session_url,
            "start_time": session.start_time.isoformat() if session.start_time else None,
            "end_time": session.end_time.isoformat() if session.end_time else None,
            "duration_seconds": duration_seconds,
            "tracking": tracking,
        },
        "sales_summary": {
            "primary_intent": summary.primary_intent,
            "qualification_status": summary.qualification_status,
            "booked_status": summary.booked_status,
            "session_status": summary.session_status,
            "buying_intent": summary.buying_intent,
            "engagement_level": summary.engagement_level,
            "sentiment": summary.sentiment,
            "summary_bullets": summary.summary_bullets,
            "next_steps": summary.next_steps,
            "confidence_score": summary.confidence_score,
        },
    }


def compute_signature(payload_bytes: bytes, secret: str) -> str:
    """
    Compute HMAC-SHA256 signature for webhook payload.

    Args:
        payload_bytes: JSON-encoded payload as bytes
        secret: Webhook signing secret

    Returns:
        Hex-encoded HMAC-SHA256 signature
    """
    return hmac.new(
        secret.encode("utf-8"),
        payload_bytes,
        hashlib.sha256,
    ).hexdigest()


async def deliver_webhook(config: WebhookConfiguration, payload: dict) -> bool:
    """
    Send a webhook POST request to the configured URL with retry on transient failures.

    Retries up to MAX_RETRIES times with exponential backoff on timeouts and 5xx
    responses. Does not retry on 4xx (client errors).

    Args:
        config: Webhook configuration with URL and optional secret
        payload: Dictionary payload to send as JSON

    Returns:
        True if the webhook was delivered successfully (2xx response)
    """
    payload_bytes = json.dumps(payload, default=str).encode("utf-8")

    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Hobbes-Webhook/1.0",
    }

    if config.secret:
        signature = compute_signature(payload_bytes, config.secret)
        headers["X-Webhook-Signature"] = f"sha256={signature}"

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            async with httpx.AsyncClient(timeout=WEBHOOK_TIMEOUT_SECONDS) as client:
                response = await client.post(
                    config.url,
                    content=payload_bytes,
                    headers=headers,
                )

            if response.is_success:
                logger.info(
                    f"Webhook delivered to {config.url} (status={response.status_code}, "
                    f"config={config.id}, name={config.name})"
                )
                return True

            if response.status_code < 500:
                # 4xx — don't retry, endpoint is rejecting the request
                logger.warning(
                    f"Webhook rejected by {config.url} (status={response.status_code}, "
                    f"config={config.id}, name={config.name})"
                )
                return False

            # 5xx — transient server error, retry
            logger.warning(
                f"Webhook delivery failed (attempt {attempt}/{MAX_RETRIES}, "
                f"status={response.status_code}, config={config.id})"
            )

        except httpx.TimeoutException:
            logger.warning(
                f"Webhook timed out (attempt {attempt}/{MAX_RETRIES}, config={config.id})"
            )
        except Exception as e:
            logger.error(
                f"Webhook delivery error (attempt {attempt}/{MAX_RETRIES}, config={config.id}): {e}"
            )

        if attempt < MAX_RETRIES:
            delay = RETRY_BASE_DELAY * (2 ** (attempt - 1))
            await asyncio.sleep(delay)

    logger.error(
        f"Webhook delivery failed after {MAX_RETRIES} attempts for {config.url} (config={config.id})"
    )
    return False


async def send_webhooks_if_configured(
    organization_id: UUID,
    session: SessionRecording,
    summary: SessionSalesSummary,
) -> None:
    """
    Check if organization has webhooks configured and send to all matching endpoints.

    This is the main entry point called from phone_session_analytics_service.

    Args:
        organization_id: Organization ID
        session: Session recording
        summary: Sales summary
    """
    from db.postgres.postgres_session import get_postgres_session
    from db.repositories.webhook_configuration_repository import WebhookConfigurationRepository

    try:
        async with get_postgres_session() as db_session:
            repo = WebhookConfigurationRepository(db_session)
            configs = await repo.get_enabled_by_organization_id(organization_id)

            if not configs:
                logger.debug(f"No webhook configurations for org {organization_id}")
                return

            payload = build_payload(session, summary)
            if session.id:
                try:
                    from db.repositories.session_diagnostics_repository import SessionDiagnosticsRepository

                    diagnostics_repo = SessionDiagnosticsRepository(db_session)
                    diagnostics = await diagnostics_repo.find_one({
                        "session_recording_id": str(session.id),
                    })
                    payload = build_payload(session, summary, diagnostics)
                except Exception:
                    logger.warning(
                        f"Failed to fetch diagnostics for session {session.id}; "
                        "sending webhook without tracking data",
                        exc_info=True,
                    )

            for config in configs:
                if should_send(config, summary):
                    await deliver_webhook(config, payload)
                else:
                    logger.debug(
                        f"Webhook {config.id} ({config.name}) skipped — "
                        f"filters did not match session {session.id}"
                    )

    except Exception as e:
        logger.error(f"Failed to send webhooks for org {organization_id}: {e}", exc_info=True)
