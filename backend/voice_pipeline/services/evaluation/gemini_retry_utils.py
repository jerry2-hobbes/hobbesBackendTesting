"""Shared retry helpers for Gemini structured-output phone agents."""

import os

from pydantic import ValidationError


STRUCTURED_OUTPUT_RETRY_ATTEMPTS = max(int(os.getenv("PHONE_STRUCTURED_OUTPUT_RETRY_ATTEMPTS", "1")), 0)
STRUCTURED_OUTPUT_RETRY_DELAY_SECONDS = max(
    float(os.getenv("PHONE_STRUCTURED_OUTPUT_RETRY_DELAY_SECONDS", "0.35")),
    0.0,
)


def should_retry_structured_output(exception: Exception) -> bool:
    """Retry once when Gemini returns truncated or otherwise invalid JSON."""
    if isinstance(exception, ValidationError):
        return any(error.get("type") == "json_invalid" for error in exception.errors())
    return False
