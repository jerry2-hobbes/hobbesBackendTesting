"""
Slack request signature verification.

Verifies that incoming requests are genuinely from Slack using HMAC-SHA256.
"""

import hashlib
import hmac
import time
import logging
import os
from typing import Optional

from fastapi import Request, HTTPException

logger = logging.getLogger(__name__)

# Maximum age of request timestamp (5 minutes)
MAX_TIMESTAMP_AGE_SECONDS = 300


def get_signing_secret() -> str:
    """Get Slack signing secret from environment."""
    secret = os.getenv("SLACK_SIGNING_SECRET")
    if not secret:
        raise ValueError("SLACK_SIGNING_SECRET environment variable not set")
    return secret


async def verify_slack_signature(request: Request) -> bool:
    """
    Verify that the request is from Slack using the signing secret.

    Args:
        request: FastAPI request object

    Returns:
        True if signature is valid

    Raises:
        HTTPException: If signature verification fails
    """
    # Get headers
    timestamp = request.headers.get("X-Slack-Request-Timestamp")
    signature = request.headers.get("X-Slack-Signature")

    if not timestamp or not signature:
        logger.warning("Missing Slack signature headers")
        raise HTTPException(status_code=401, detail="Missing Slack signature headers")

    # Check timestamp to prevent replay attacks
    try:
        request_time = int(timestamp)
        current_time = int(time.time())
        if abs(current_time - request_time) > MAX_TIMESTAMP_AGE_SECONDS:
            logger.warning(f"Slack request timestamp too old: {timestamp}")
            raise HTTPException(status_code=401, detail="Request timestamp too old")
    except ValueError:
        logger.warning(f"Invalid timestamp format: {timestamp}")
        raise HTTPException(status_code=401, detail="Invalid timestamp")

    # Get request body
    body = await request.body()
    body_str = body.decode("utf-8")

    # Compute expected signature
    try:
        signing_secret = get_signing_secret()
    except ValueError as e:
        logger.error(str(e))
        raise HTTPException(status_code=500, detail="Server configuration error")

    sig_basestring = f"v0:{timestamp}:{body_str}"
    expected_signature = "v0=" + hmac.new(
        signing_secret.encode("utf-8"),
        sig_basestring.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()

    # Compare signatures (timing-safe)
    if not hmac.compare_digest(expected_signature, signature):
        logger.warning("Invalid Slack signature")
        raise HTTPException(status_code=401, detail="Invalid signature")

    return True


def verify_signature_sync(
    body: bytes,
    timestamp: str,
    signature: str,
    signing_secret: Optional[str] = None
) -> bool:
    """
    Synchronous version of signature verification.

    Args:
        body: Request body bytes
        timestamp: X-Slack-Request-Timestamp header
        signature: X-Slack-Signature header
        signing_secret: Slack signing secret (defaults to env var)

    Returns:
        True if valid, False otherwise
    """
    if not timestamp or not signature:
        return False

    # Check timestamp
    try:
        request_time = int(timestamp)
        current_time = int(time.time())
        if abs(current_time - request_time) > MAX_TIMESTAMP_AGE_SECONDS:
            return False
    except ValueError:
        return False

    # Get signing secret
    if not signing_secret:
        signing_secret = os.getenv("SLACK_SIGNING_SECRET")
    if not signing_secret:
        return False

    # Compute signature
    body_str = body.decode("utf-8")
    sig_basestring = f"v0:{timestamp}:{body_str}"
    expected_signature = "v0=" + hmac.new(
        signing_secret.encode("utf-8"),
        sig_basestring.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()

    return hmac.compare_digest(expected_signature, signature)
