from __future__ import annotations

import logging

CONVERSATION_CONTROL_MODE_EXPLORATORY = "exploratory"
CONVERSATION_CONTROL_MODE_BALANCED = "balanced"
CONVERSATION_CONTROL_MODE_DIRECTIVE = "directive"

CONVERSATION_CONTROL_MODES = (
    CONVERSATION_CONTROL_MODE_EXPLORATORY,
    CONVERSATION_CONTROL_MODE_BALANCED,
    CONVERSATION_CONTROL_MODE_DIRECTIVE,
)

DEFAULT_CONVERSATION_CONTROL_MODE = CONVERSATION_CONTROL_MODE_BALANCED

logger = logging.getLogger(__name__)


def normalize_conversation_control_mode(value: str | None) -> str:
    if not value:
        return DEFAULT_CONVERSATION_CONTROL_MODE

    normalized = value.strip().lower()
    if normalized in CONVERSATION_CONTROL_MODES:
        return normalized

    if normalized:
        logger.warning(
            "Invalid conversation_control_mode=%r; defaulting to %s",
            value,
            DEFAULT_CONVERSATION_CONTROL_MODE,
        )
    return DEFAULT_CONVERSATION_CONTROL_MODE
