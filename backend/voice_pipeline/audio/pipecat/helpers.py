from __future__ import annotations

import asyncio
import re
from typing import Any, Awaitable, Callable

from loguru import logger
from pipecat.adapters.schemas.function_schema import FunctionSchema
from pipecat.adapters.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import LLMMessagesAppendFrame

from voice_pipeline.core.models import PhoneCallSession


async def _dispatch_callback(
    callback: Callable[..., Awaitable[None] | None],
    *args,
) -> None:
    """Dispatch a callback, handling both sync and async callbacks."""
    try:
        result = callback(*args)
        if asyncio.iscoroutine(result):
            await result
    except Exception as exc:
        logger.warning("Metrics callback raised: {}", exc)


def _append_bounded_history(history: list[str], entry: str, *, max_entries: int) -> None:
    history.append(entry)
    if len(history) > max_entries:
        del history[:-max_entries]


def _normalize_context_content(content: Any) -> Any:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        normalized_parts: list[Any] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                normalized_part = dict(part)
                normalized_part["text"] = str(normalized_part.get("text") or "")
                normalized_parts.append(normalized_part)
            else:
                normalized_parts.append(part)
        return normalized_parts
    return str(content)


def _sanitize_context_messages(messages: list[Any]) -> list[Any]:
    sanitized: list[Any] = []
    for message in messages:
        if not isinstance(message, dict):
            sanitized.append(message)
            continue

        normalized_message = dict(message)
        normalized_message["content"] = _normalize_context_content(
            normalized_message.get("content")
        )
        sanitized.append(normalized_message)
    return sanitized


def _build_messages_append_frame(
    *,
    messages: list[dict[str, Any]],
    run_llm: bool = False,
) -> LLMMessagesAppendFrame:
    return LLMMessagesAppendFrame(
        messages=_sanitize_context_messages(messages),
        run_llm=run_llm,
    )


_TRAILING_QUESTION_SENTENCE_RE = re.compile(
    r"(?is)(?P<body>.*?)(?:\s+)?(?P<question>(?:[^.?!]*\?)\s*)$"
)
_PLAYLIST_NARRATION_PREFIX_RE = re.compile(
    r"^\s*\[(?:SEGMENT_NARRATION|PLAYLIST_NARRATION)[^\]]*\]\s*(?:[.:,-]\s*)?",
    re.IGNORECASE,
)
_LEAKED_CONTROL_BRACKET_RE = re.compile(
    r"^\s*\[(?:SYSTEM|INTERNAL(?:\s+CONTEXT)?|CONTROL|PLAYLIST(?:\s+LOCK(?:\s+ACTIVE)?)?)[^\]]*\]\s*(?:[.:,-]\s*)?",
    re.IGNORECASE,
)
_LEAKED_CONTROL_INLINE_RE = re.compile(
    r"^\s*(?:SYSTEM|INTERNAL(?:\s+CONTEXT)?|CONTROL|PLAYLIST(?:\s+LOCK(?:\s+ACTIVE)?)?)\s*:\s*"
    r"(?:[^.?!\n]*(?:[.?!]|$)\s*)?",
    re.IGNORECASE,
)
_TOOL_CALL_TOKEN_RE = re.compile(
    r"to=functions\.\w+.*",
    re.DOTALL,
)

_PLAYLIST_SEGMENT_LABEL_METADATA_KEY = "current_playlist_segment_label"
_PLAYLIST_SEGMENT_CONTEXT_METADATA_KEY = "current_playlist_segment_ai_context"


def _strip_tool_call_tokens(text: str) -> str:
    """Remove leaked OpenAI tool-call wire tokens from text.

    GPT models occasionally emit function-call syntax
    (e.g. ``to=functions.fetch_video_segment {"url": ...}``) as regular
    text content instead of proper ``tool_calls`` deltas.  This helper
    strips those tokens so they never reach TTS, the browser chat, or
    persisted transcripts.
    """
    cleaned = _TOOL_CALL_TOKEN_RE.sub("", str(text or ""))
    return cleaned.strip()


def _strip_playlist_narration_prefix(text: str) -> str:
    cleaned = str(text or "")
    while True:
        stripped = _PLAYLIST_NARRATION_PREFIX_RE.sub("", cleaned, count=1)
        stripped = _LEAKED_CONTROL_BRACKET_RE.sub("", stripped, count=1)
        stripped = _LEAKED_CONTROL_INLINE_RE.sub("", stripped, count=1)
        if stripped == cleaned:
            break
        cleaned = stripped.lstrip()
    return cleaned.strip()


def _strip_playlist_prompt_scaffolding(text: str, session: PhoneCallSession) -> str:
    cleaned = str(text or "").strip()
    label = str(session.metadata.get(_PLAYLIST_SEGMENT_LABEL_METADATA_KEY) or "").strip()
    ai_context = str(session.metadata.get(_PLAYLIST_SEGMENT_CONTEXT_METADATA_KEY) or "").strip()

    prompt_prefixes = [
        "Narrate the currently visible product segment.",
        "This is the first segment of a multi-step walkthrough.",
    ]
    if label:
        prompt_prefixes.extend(
            [
                f"Narrate the currently visible product segment titled '{label}'.",
                f'Narrate the currently visible product segment titled "{label}".',
            ]
        )

    while True:
        previous = cleaned

        for prefix in prompt_prefixes:
            if cleaned.lower().startswith(prefix.strip().lower()):
                cleaned = cleaned[len(prefix.strip()) :].lstrip()

        if ai_context:
            visible_context_prefix = f"Visible context: {ai_context}"
            if cleaned.startswith(visible_context_prefix):
                cleaned = cleaned[len(visible_context_prefix) :].lstrip()
            elif cleaned.startswith(ai_context):
                cleaned = cleaned[len(ai_context) :].lstrip()

        if cleaned.lower().startswith("visible context:"):
            cleaned = cleaned[len("visible context:") :].lstrip()

        if cleaned == previous:
            break

    return cleaned.strip()


def _strip_trailing_follow_up_question(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned or "?" not in cleaned:
        return cleaned

    match = _TRAILING_QUESTION_SENTENCE_RE.match(cleaned)
    if not match:
        return cleaned

    body = match.group("body").strip()
    return body if body else ""


def _fallback_nonfinal_playlist_narration(session: PhoneCallSession) -> str:
    label = str(session.metadata.get(_PLAYLIST_SEGMENT_LABEL_METADATA_KEY) or "").strip()
    if label:
        return f"This section focuses on {label}."

    ai_context = str(session.metadata.get(_PLAYLIST_SEGMENT_CONTEXT_METADATA_KEY) or "").strip()
    if ai_context:
        sentences = [
            part.strip()
            for part in re.split(r"(?<=[.!?])\s+", ai_context)
            if part.strip()
        ]
        for sentence in sentences:
            if "?" not in sentence:
                return sentence

    return "This section shows the next step."


def _normalize_schema_types(value: Any) -> Any:
    if isinstance(value, dict):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if key == "type" and isinstance(item, str):
                normalized[key] = item.lower()
            else:
                normalized[key] = _normalize_schema_types(item)
        return normalized
    if isinstance(value, list):
        return [_normalize_schema_types(item) for item in value]
    return value


def _build_standard_tools_schema(tool_definitions: list[dict[str, Any]]) -> ToolsSchema:
    standard_tools = []
    for tool in tool_definitions:
        parameters = tool.get("parameters") or {}
        standard_tools.append(
            FunctionSchema(
                name=tool["name"],
                description=tool.get("description", ""),
                properties=_normalize_schema_types(parameters.get("properties", {})),
                required=list(parameters.get("required", [])),
            )
        )
    return ToolsSchema(standard_tools=standard_tools)
