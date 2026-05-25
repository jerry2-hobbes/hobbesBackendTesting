"""
Transcript Generator for Sales Agent Experiments.

Generates simulated sales conversations using:
- Dataset item inputs (persona, goal, constraint)
- Compiled sales agent prompt from LangFuse or local
- gpt-5.4 (OpenAI) for the sales agent side
- gpt-5.4-mini (OpenAI) for the buyer/visitor side
(via LangFuse for tracing)
"""

import os
import json
import logging
import re
import hashlib
import datetime as dt
from typing import Any, Optional
from dataclasses import dataclass, field
from pathlib import Path

from anthropic import Anthropic
import openai
from openai import OpenAI

from evaluators.persona_formatter import format_persona_fields

logger = logging.getLogger(__name__)


import time
import random

_DEFAULT_USER_REALISM_ANCHOR_PATH = (
    Path(__file__).resolve().parent / "assets" / "default_user_realism_anchors.json"
)
_DEFAULT_USER_REALISM_ANCHOR_CACHE: dict[str, list[str]] = {}
_ANTHROPIC_CLIENT_MAX_RETRIES = 4
_PROMPT_CACHE_MIN_CHARS = 256
_ALLOWED_TOOL_CALL_NAMES = {
    "fetch_video_segment",
    "replay_video",
    "show_presentation_slide",
    "show_documentation",
    "schedule_meeting",
}
_CONTENT_TOOL_CALL_NAMES = {
    "fetch_video_segment",
    "replay_video",
    "show_presentation_slide",
    "show_documentation",
}
_LEADING_TOOL_BRIDGE_SENTENCE_RE = re.compile(
    r"^(?:"
    r"(?:for now,\s+)?let me (?:show|walk) you|"
    r"i(?:'| wi)ll (?:show|walk) you|"
    r"want me to show you|"
    r"let me pull up|"
    r"i(?:'| wi)ll pull up|"
    r"let's (?:look at|take a look at)|"
    r"here(?:'s| is) how(?: it works| we handle that)?|"
    r"i can show you"
    r")\b",
    re.IGNORECASE,
)
_SHORT_ACK_BEFORE_BRIDGE_RE = re.compile(
    r"^(?:"
    r"that's(?: exactly)?(?: the [^.?!]+| a [^.?!]+| what we solve)?|"
    r"that is(?: exactly)?(?: the [^.?!]+| a [^.?!]+| what we solve)?|"
    r"great(?: question)?|"
    r"perfect|"
    r"totally fair|"
    r"fair (?:pushback|question|point)|"
    r"makes sense|"
    r"good one|"
    r"i hear you|"
    r"no worries|"
    r"right|"
    r"exactly|"
    r"absolutely"
    r")\b",
    re.IGNORECASE,
)
_TRAILING_QUESTION_SENTENCE_RE = re.compile(
    r"(?is)(?P<body>.*?)(?:\s+)?(?P<question>(?:[^.?!]*\?)\s*)$"
)
_INCOMPLETE_TRAILING_WORDS = {
    "a",
    "an",
    "and",
    "as",
    "at",
    "because",
    "but",
    "call",
    "called",
    "for",
    "from",
    "if",
    "in",
    "into",
    "is",
    "it",
    "like",
    "of",
    "on",
    "or",
    "our",
    "so",
    "that",
    "the",
    "their",
    "then",
    "to",
    "using",
    "we",
    "what",
    "when",
    "where",
    "which",
    "while",
    "with",
    "whether",
}
_BOOKING_POSITIVE_GOAL_MARKERS = {
    "buy",
    "demo",
    "evaluate",
    "explore",
    "fit",
    "implementation",
    "learn",
    "pilot",
    "pricing",
    "qualify",
    "rollout",
    "see",
    "understand",
}
_BOOKING_NEGATIVE_CONSTRAINT_MARKERS = {
    "cannot book",
    "decline call",
    "do not book",
    "just browsing",
    "no call",
    "no meeting",
    "no sales call",
    "not interested",
}


@dataclass
class TranscriptConfig:
    """Configuration for transcript generation."""
    agent_model: str = field(
        default_factory=lambda: os.getenv("EVAL_TRANSCRIPT_AGENT_MODEL", "gpt-5.4")
    )
    buyer_model: str = field(
        default_factory=lambda: os.getenv("EVAL_TRANSCRIPT_BUYER_MODEL", "gpt-5.4-mini")
    )
    # Keep old field for backward compat / single-shot mode
    model: str = field(
        default_factory=lambda: os.getenv("EVAL_TRANSCRIPT_MODEL", "gpt-5.4")
    )
    max_turns: int = 18  # Increased for longer, more dynamic conversations (15-20 messages)
    temperature: float = 0.7
    max_retries: int = 3  # Number of retries for API calls
    retry_base_delay: float = 1.0  # Base delay for exponential backoff


def _with_eval_tool_call_instrumentation(
    sales_agent_prompt: str,
    asset_catalog_text: str = "",
) -> str:
    """
    Append eval-only instructions so simulated transcripts expose tool call intent.

    When *asset_catalog_text* is provided it is injected between the base prompt
    and the instrumentation block so the model can reference real asset IDs.
    """
    instrumentation = """

## EVAL TOOL-CALL VISIBILITY (EVALUATION ONLY)

For this offline transcript simulation, expose internal tool-call intent so evaluators can inspect it.

If you would call a tool, prepend your response with exactly one line:
ToolCall: <tool_name> <json_arguments>

Rules:
- Tool names must be one of: fetch_video_segment, replay_video, show_presentation_slide, show_documentation, schedule_meeting
- Arguments must be valid JSON
- For playlist video calls, use "segment_ids" as an array (2-5 IDs)
- After the ToolCall line, continue with your normal spoken response text
- If no tool should be called, do not include a ToolCall line
- NEVER use argument wrappers like {"raw": "..."} or {"value": "..."}
- Use these exact argument shapes:
  - fetch_video_segment: {"segment_id":"<id>"} OR {"segment_ids":["<id1>","<id2>"]}
  - replay_video: {"query":"..."} OR {}
  - show_presentation_slide: {"slide_number": 3, "context":"..."}
  - show_documentation: {"page_path":"...", "section":"..."}
  - schedule_meeting: {} or {"email":"...", "name":"..."}
- ONLY use segment IDs, slide numbers, and page paths that appear in the asset catalogs above. Do NOT invent or hallucinate IDs.
"""
    parts = [sales_agent_prompt]
    if asset_catalog_text:
        parts.append(asset_catalog_text)
    parts.append(instrumentation)
    return "\n\n".join(parts)


def _extract_tool_call_annotation(text: str) -> tuple[str, Optional[dict[str, Any]]]:
    """
    Extract tool-call annotations from a model response.

    Supports both eval marker format:
      [TOOL_CALL] {"name":"...","arguments":{...}}
    and rendered transcript format:
      ToolCall: <tool_name> <json_arguments>
    """
    if not text:
        return text, None

    lines = str(text).splitlines()
    cleaned_lines: list[str] = []
    tool_call: Optional[dict[str, Any]] = None

    for line in lines:
        is_marker_line, parsed_tool_call = _parse_tool_call_line(line)
        if is_marker_line:
            if tool_call is None and parsed_tool_call:
                tool_call = parsed_tool_call
            continue
        cleaned_lines.append(line)

    remaining = "\n".join(cleaned_lines).strip()
    return remaining, tool_call


def _parse_tool_call_line(line: str) -> tuple[bool, Optional[dict[str, Any]]]:
    """
    Parse a line that may contain a tool-call annotation.

    Returns:
      (is_tool_call_marker_line, normalized_tool_call_or_none)
    """
    stripped = str(line or "").strip()
    if not stripped:
        return False, None

    marker = "[TOOL_CALL]"
    if stripped.startswith(marker):
        payload = stripped[len(marker):].strip()
        if not payload:
            return True, None
        try:
            parsed = json.loads(payload)
            if isinstance(parsed, dict):
                return True, _normalize_tool_call_dict(parsed)
        except json.JSONDecodeError:
            return True, None
        return True, None

    label = "ToolCall:"
    if stripped.startswith(label):
        payload = stripped[len(label):].strip()
        if not payload:
            return True, None

        parts = payload.split(" ", 1)
        tool_name = parts[0].strip() if parts else ""
        arguments: Any = {}
        if len(parts) > 1:
            arg_text = parts[1].strip()
            if arg_text:
                try:
                    parsed_args = json.loads(arg_text)
                    if not isinstance(parsed_args, dict):
                        return True, None
                    arguments = parsed_args
                except json.JSONDecodeError:
                    return True, None

        return True, _normalize_tool_call_dict({"name": tool_name, "arguments": arguments})

    return False, None


def _normalize_tool_call_dict(tool_call: Any) -> Optional[dict[str, Any]]:
    """
    Normalize model-emitted tool-call dicts to a strict schema.

    Returns None for malformed or unsupported tool-call payloads.
    """
    if not isinstance(tool_call, dict):
        return None

    raw_name = (
        tool_call.get("name")
        or tool_call.get("tool_name")
        or tool_call.get("tool")
    )
    name = str(raw_name or "").strip()
    if not name or name not in _ALLOWED_TOOL_CALL_NAMES:
        return None

    arguments = (
        tool_call.get("arguments")
        if "arguments" in tool_call
        else tool_call.get("args", {})
    )
    if isinstance(arguments, dict):
        normalized_args = arguments
    else:
        normalized_args = {"value": arguments}

    return {"name": name, "arguments": normalized_args}


def _sanitize_dialogue_text(text: str) -> str:
    """
    Normalize dialogue content to match persisted voice transcript style.

    - strips leaked tool-call markers
    - strips role prefixes if present
    - collapses multi-line/irregular whitespace into single spaces
    """
    if text is None:
        return ""

    cleaned = str(text).strip()
    if not cleaned:
        return ""

    cleaned, _ = _extract_tool_call_annotation(cleaned)
    cleaned = re.sub(
        r"(?im)^\s*(?:\[TOOL_CALL\]\s*.*|ToolCall:\s*.*)\s*$",
        "",
        cleaned,
    )
    cleaned = re.sub(
        r"^(?:User|user|Visitor|visitor|Agent|agent|Assistant|assistant):\s*",
        "",
        cleaned,
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _strip_pre_tool_bridge_text(text: str, tool_call: Optional[dict[str, Any]]) -> str:
    """
    Make simulated content-tool turns look like the live voice experience.

    The live Pipecat pipeline suppresses bridge text like "Let me show you..."
    when a content tool takes over. Offline transcript generation does not have
    that runtime gate, so strip only explicit leading bridge/transition sentences.
    """
    normalized = _normalize_tool_call_dict(tool_call)
    cleaned = _sanitize_dialogue_text(text)
    if not cleaned or not normalized:
        return cleaned

    if normalized["name"] not in _CONTENT_TOOL_CALL_NAMES:
        return cleaned

    sentences = re.split(r"(?<=[.!?])\s+", cleaned)
    if len(sentences) <= 1:
        return cleaned

    strip_count = 0
    total = len(sentences)

    while strip_count < total:
        sentence = sentences[strip_count].strip()
        if not sentence:
            strip_count += 1
            continue

        if _LEADING_TOOL_BRIDGE_SENTENCE_RE.match(sentence):
            strip_count += 1
            continue

        next_sentence = sentences[strip_count + 1].strip() if strip_count + 1 < total else ""
        if (
            next_sentence
            and _SHORT_ACK_BEFORE_BRIDGE_RE.match(sentence)
            and len(re.findall(r"[A-Za-z0-9_'-]+", sentence)) <= 12
            and _LEADING_TOOL_BRIDGE_SENTENCE_RE.match(next_sentence)
        ):
            strip_count += 1
            continue

        break

    if strip_count:
        stripped = " ".join(part.strip() for part in sentences[strip_count:] if part.strip()).strip()
        return stripped or cleaned

    return cleaned


def _strip_trailing_follow_up_question(text: str) -> str:
    """
    Remove a trailing follow-up question from playlist narration.

    Live playlist behavior asks a follow-up only after the final segment. Earlier
    segments should narrate and stop.
    """
    cleaned = _sanitize_dialogue_text(text)
    if not cleaned or "?" not in cleaned:
        return cleaned

    match = _TRAILING_QUESTION_SENTENCE_RE.match(cleaned)
    if not match:
        return cleaned

    body = match.group("body").strip()
    return body or cleaned


def _normalize_playlist_narration_text(text: str, *, index: int, total: int) -> str:
    cleaned = _sanitize_dialogue_text(text)
    if not cleaned:
        return cleaned
    if index < total:
        return _strip_trailing_follow_up_question(cleaned)
    return cleaned


def _fallback_agent_message(tool_call: Optional[dict[str, Any]] = None) -> str:
    """
    Provide a safe spoken fallback when the model emits an empty agent utterance.
    """
    if not tool_call:
        return "Could you share a little more about your current process?"

    tool_name = tool_call.get("name")
    if tool_name == "fetch_video_segment":
        return "Let me pull up the most relevant demo segment for that."
    if tool_name == "show_presentation_slide":
        return "Let me bring up the slide that best answers that."
    if tool_name == "show_documentation":
        return "Let me pull up the relevant documentation so we can walk through it."
    if tool_name == "replay_video":
        return "Let me replay that section so we can review it together."
    if tool_name == "schedule_meeting":
        return "Let’s get a time on the calendar that works for you."

    return "Let me show you that."


def _fallback_playlist_narration_message(index: int, total: int) -> str:
    if index >= total:
        return "That wraps the final segment in this walkthrough. What part should we go deeper on?"
    return "You're now seeing the next segment in the walkthrough."


def _tool_call_arguments_look_valid(tool_call: Optional[dict[str, Any]]) -> bool:
    """
    Validate tool-call argument shapes so transcript output mirrors runtime tool usage.
    """
    normalized = _normalize_tool_call_dict(tool_call)
    if not normalized:
        return False

    name = normalized["name"]
    args = normalized.get("arguments", {})
    if not isinstance(args, dict):
        return False

    # Reject synthetic wrappers from malformed generations.
    if set(args.keys()) <= {"raw", "value"} and args:
        return False

    def _non_empty_str(value: Any) -> bool:
        return isinstance(value, str) and bool(value.strip())

    if name == "fetch_video_segment":
        segment_id = args.get("segment_id")
        segment_ids = args.get("segment_ids")
        if _non_empty_str(segment_id):
            return True
        if isinstance(segment_ids, list) and segment_ids:
            ids = [str(v).strip() for v in segment_ids]
            if not all(ids):
                return False
            return len(ids) <= 5
        return False

    if name == "replay_video":
        if not args:
            return True
        if "query" in args and _non_empty_str(args.get("query")):
            return True
        segment_id = args.get("segment_id")
        segment_ids = args.get("segment_ids")
        if _non_empty_str(segment_id):
            return True
        if isinstance(segment_ids, list) and segment_ids and all(str(v).strip() for v in segment_ids):
            return True
        return False

    if name == "show_presentation_slide":
        if "slide_number" not in args:
            return False
        slide_number = args.get("slide_number")
        if isinstance(slide_number, int):
            return slide_number > 0
        if isinstance(slide_number, str):
            return slide_number.strip().isdigit() and int(slide_number.strip()) > 0
        return False

    if name == "show_documentation":
        return _non_empty_str(args.get("page_path"))

    if name == "schedule_meeting":
        if not args:
            return True
        allowed = {"email", "name"}
        if not set(args.keys()).issubset(allowed):
            return False
        if "email" in args and args["email"] is not None and not _non_empty_str(args["email"]):
            return False
        if "name" in args and args["name"] is not None and not _non_empty_str(args["name"]):
            return False
        return True

    return False


def _extract_playlist_segment_ids(tool_call: Optional[dict[str, Any]]) -> list[str]:
    """
    Return ordered segment IDs for a fetch_video_segment playlist call.
    """
    normalized = _normalize_tool_call_dict(tool_call)
    if not normalized or normalized.get("name") != "fetch_video_segment":
        return []

    args = normalized.get("arguments", {})
    if not isinstance(args, dict):
        return []

    raw_segment_ids = args.get("segment_ids")
    if isinstance(raw_segment_ids, list):
        ids = [str(seg_id).strip() for seg_id in raw_segment_ids if str(seg_id).strip()]
        return ids

    raw_segment_id = args.get("segment_id")
    if raw_segment_id:
        segment_id = str(raw_segment_id).strip()
        return [segment_id] if segment_id else []

    return []


def _build_segment_narration_prompt(index: int, total: int, segment_id: str) -> str:
    """
    Match the runtime browser serializer's segment narration prompt shape.
    """
    prompt = f"[SEGMENT_NARRATION:{index}/{total}] Now showing: '{segment_id}'. "
    if index >= total:
        prompt += (
            "This is the LAST segment in the playlist. "
            "Briefly narrate what's on screen, then tie back to the user's "
            "original request and ask a specific follow-up question. "
            "After asking the question, STOP and WAIT for the user to respond. "
            "Do NOT call any tools or show more content until the user replies."
        )
    else:
        prompt += (
            "Narrate only what the user is seeing right now - be conversational and brief. "
            "Do NOT ask a question, offer a next step, or invite the user to go deeper yet. "
            "Just narrate this segment and STOP."
        )
    return prompt


def _build_booking_confirmation_marker(timezone_name: str = "America/Los_Angeles") -> str:
    """
    Emit a user booking marker that mirrors widget transcript behavior.
    """
    now = dt.datetime.now(dt.timezone.utc)
    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(timezone_name)
        start = (now + dt.timedelta(days=1)).astimezone(tz)
    except Exception:
        start = (now + dt.timedelta(days=1)).astimezone(dt.timezone.utc)
    start = start.replace(minute=0, second=0, microsecond=0)
    end = start + dt.timedelta(minutes=30)

    day = str(start.day)
    start_time = start.strftime("%I:%M %p").lstrip("0")
    end_time = end.strftime("%I:%M %p").lstrip("0")
    return (
        f"User booked meeting: {start.strftime('%A, %B')} {day}, {start.year} "
        f"at {start_time} - {end_time} ({timezone_name})"
    )


def _enforce_first_turn_brevity(text: str, max_words: int = 30) -> str:
    """
    Keep first user reply concise and conversational.
    """
    if not text:
        return text

    compact = re.sub(r"\s+", " ", text).strip()
    words = compact.split()
    if len(words) <= max_words:
        return compact

    # Prefer a complete first sentence when possible.
    sentence_match = re.match(r"^(.+?[.!?])(?:\s|$)", compact)
    if sentence_match:
        first_sentence = sentence_match.group(1).strip()
        sentence_words = first_sentence.split()
        if 4 <= len(sentence_words) <= max_words:
            return first_sentence

    return " ".join(words[:max_words]).rstrip(",;:") + "."


def _enforce_user_turn_realism(text: str, max_words: int = 70, max_sentences: int = 3) -> str:
    """
    Keep visitor turns closer to natural buyer chat patterns.
    """
    compact = re.sub(r"\s+", " ", str(text or "")).strip()
    if not compact:
        return compact

    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", compact) if s.strip()]
    if len(sentences) > max_sentences:
        compact = " ".join(sentences[:max_sentences]).strip()

    words = compact.split()
    if len(words) > max_words:
        compact = " ".join(words[:max_words]).rstrip(",;:") + "."

    return compact


def _contains_booking_intent(text: str) -> bool:
    lower = str(text or "").lower()
    patterns = (
        r"\bbook\b",
        r"\bschedule\b",
        r"\bcalendar\b",
        r"\bmeeting\b",
        r"\bcall with\b",
        r"\bnext step\b",
        r"\btalk to (?:your|the) team\b",
        r"\bconnect with (?:your|the) team\b",
    )
    return any(re.search(pattern, lower) for pattern in patterns)


def _goal_prefers_booking(goal: str, constraint: str) -> bool:
    goal_lower = str(goal or "").lower()
    constraint_lower = str(constraint or "").lower()

    if any(marker in constraint_lower for marker in _BOOKING_NEGATIVE_CONSTRAINT_MARKERS):
        return False
    return any(marker in goal_lower for marker in _BOOKING_POSITIVE_GOAL_MARKERS)


def _text_token_set(text: str) -> set[str]:
    tokens = re.findall(r"[a-zA-Z0-9']+", str(text or "").lower())
    stopwords = {
        "a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "do", "for",
        "from", "how", "i", "if", "in", "is", "it", "of", "on", "or", "so", "that",
        "the", "this", "to", "we", "what", "with", "you",
    }
    return {token for token in tokens if token not in stopwords and len(token) > 2}


def _is_repetitive_user_turn(current: str, prior_turns: list[str], threshold: float = 0.7) -> bool:
    current_tokens = _text_token_set(current)
    if not current_tokens:
        return False

    for prior in prior_turns:
        prior_tokens = _text_token_set(prior)
        if not prior_tokens:
            continue
        overlap = len(current_tokens & prior_tokens)
        union = len(current_tokens | prior_tokens)
        if union and (overlap / union) >= threshold:
            return True
    return False


def _parse_structured_transcript_text(transcript_text: str) -> list[dict[str, Any]]:
    """
    Parse a transcript string into structured turns.

    Handles:
    - User:/Agent:/Assistant: role labels
    - ToolCall: ... lines
    - [TOOL_CALL] ... lines
    - multi-line utterances
    """
    transcript: list[dict[str, Any]] = []

    current_role: Optional[str] = None
    current_lines: list[str] = []
    current_tool_call: Optional[dict[str, Any]] = None
    pending_tool_call: Optional[dict[str, Any]] = None

    def flush_current() -> None:
        nonlocal current_role, current_lines, current_tool_call, pending_tool_call
        if not current_role:
            return

        tool_call = current_tool_call if current_role == "agent" else None
        content = _strip_pre_tool_bridge_text(
            "\n".join(current_lines),
            tool_call,
        )

        if not content and not (current_role == "agent" and tool_call):
            current_role = None
            current_lines = []
            current_tool_call = None
            return

        msg: dict[str, Any] = {"role": current_role, "content": content}
        if current_role == "agent" and tool_call:
            msg["tool_call"] = tool_call
            if not content:
                msg["content"] = _fallback_agent_message(tool_call)
        transcript.append(msg)

        current_role = None
        current_lines = []
        current_tool_call = None

    lines = str(transcript_text or "").splitlines()
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue

        lower = line.lower()
        if lower.startswith("user:") or lower.startswith("agent:") or lower.startswith("assistant:"):
            flush_current()

            if lower.startswith("user:"):
                current_role = "user"
                content = line[5:].strip()
            elif lower.startswith("assistant:"):
                current_role = "agent"
                content = line[10:].strip()
            else:
                current_role = "agent"
                content = line[6:].strip()

            if current_role == "agent" and pending_tool_call:
                current_tool_call = pending_tool_call
                pending_tool_call = None
            else:
                current_tool_call = None

            if content:
                current_lines.append(content)
            continue

        is_marker_line, parsed_tool_call = _parse_tool_call_line(line)
        if is_marker_line:
            if current_role == "agent":
                if parsed_tool_call and not current_tool_call:
                    current_tool_call = parsed_tool_call
            elif parsed_tool_call:
                pending_tool_call = parsed_tool_call
            continue

        if current_role:
            current_lines.append(line)

    flush_current()
    return transcript


def _is_env_true(var_name: str, default: bool = False) -> bool:
    raw = os.getenv(var_name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _get_default_realism_anchor_path() -> Path:
    override = (os.getenv("EVAL_DEFAULT_USER_REALISM_ANCHORS_PATH") or "").strip()
    if override:
        return Path(override).expanduser()
    return _DEFAULT_USER_REALISM_ANCHOR_PATH


def _get_default_realism_sample_count() -> int:
    raw = (os.getenv("EVAL_DEFAULT_USER_REALISM_SAMPLE_COUNT") or "").strip()
    if not raw:
        return 3
    try:
        parsed = int(raw)
    except ValueError:
        return 3
    return max(1, min(parsed, 5))


def _sanitize_reference_example_text(text: str) -> str:
    """
    Remove sensitive or brand-specific tokens from reference examples.
    """
    if not text:
        return ""

    sanitized = text.strip()
    # PII scrubbing.
    sanitized = re.sub(r"\b[\w.\-+%]+@[\w.\-]+\.[A-Za-z]{2,}\b", "[EMAIL]", sanitized)
    sanitized = re.sub(r"\+?\d[\d\-\(\)\s]{7,}\d", "[PHONE]", sanitized)
    sanitized = re.sub(r"https?://\S+", "[LINK]", sanitized)
    # Keep examples platform-agnostic.
    sanitized = re.sub(r"\bhobbes(?:\s+ai|\s+platform|\s+backend)?\b", "the platform", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"\bhobbs\b", "the platform", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"\bask\s+hobb?e?s?\b", "the platform", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"\bask the platform\b", "the platform", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"\bdemos?\s+view\b", "the demo workflow", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"\bkey moments?\b", "key highlights", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"\bmcp\b", "integration interface", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"\bagent memory platforms?\b", "other platforms", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"\bhyperspell\b", "the product", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"\blinear\b", "the product", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"\bplatform feature\b", "platform", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"\b(\w+)\s+\1\b", r"\1", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"\s+", " ", sanitized).strip()
    return sanitized


def _is_high_quality_anchor(text: str) -> bool:
    if not text:
        return False
    if any(ord(ch) > 127 for ch in text):
        return False
    word_count = len(re.findall(r"\b\w+\b", text))
    if word_count < 8 or word_count > 55:
        return False
    lower = text.lower()
    if re.fullmatch(r"[a-z][a-z'\-]{1,30}[.!]?", lower):
        return False
    if lower in {"hi", "hello", "hey", "yep", "yes", "no", "ok", "okay"}:
        return False
    first_token_match = re.match(r"^\W*([a-zA-Z']+)", lower)
    if first_token_match and first_token_match.group(1) in {"and", "or", "but", "into"}:
        return False
    if lower.startswith(("uh", "um", "hmm")):
        return False
    if "<noise>" in lower or "<laugh>" in lower or "<inaudible>" in lower:
        return False
    if "daddy" in lower:
        return False
    if "..." in text:
        return False
    noisy_markers = {
        "user silent",
        "toolcall:",
        "[tool_call]",
        "llist",
        "walk me to home",
        "robots will be",
        "how about you? i'm sure it's the same",
    }
    if any(marker in lower for marker in noisy_markers):
        return False
    last_token_match = re.search(r"([a-zA-Z]+)\W*$", lower)
    if last_token_match:
        last_token = last_token_match.group(1)
        if last_token in {"and", "or", "but", "that", "with", "to", "the", "a", "an", "for", "of"}:
            return False
    if lower.endswith((" with my", " for my", " to my", " and my")):
        return False
    if re.search(r"\b([a-z]{1,6})\W+\1\W+\1\b", lower):
        return False
    intent_patterns = [
        r"\bhow\b",
        r"\bwhat\b",
        r"\bcan\b",
        r"\bcould\b",
        r"\bwould\b",
        r"\bdo\b",
        r"\bdoes\b",
        r"\bwalk me\b",
        r"\bshow me\b",
        r"\blooking\b",
        r"\bwant\b",
        r"\bneed\b",
        r"\bintegrat",
        r"\barchitecture\b",
        r"\btimeline\b",
    ]
    if not any(re.search(pat, lower) for pat in intent_patterns):
        return False
    return True


def _load_default_user_realism_anchors() -> list[str]:
    """
    Load shared user realism anchors from disk once per path.
    """
    path = _get_default_realism_anchor_path()
    cache_key = str(path.resolve()) if path.exists() else str(path)
    cached = _DEFAULT_USER_REALISM_ANCHOR_CACHE.get(cache_key)
    if cached is not None:
        return cached

    if not path.exists():
        _DEFAULT_USER_REALISM_ANCHOR_CACHE[cache_key] = []
        return []

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("Failed to load user realism anchors from %s: %s", path, e)
        _DEFAULT_USER_REALISM_ANCHOR_CACHE[cache_key] = []
        return []

    if isinstance(payload, dict):
        raw_examples = payload.get("examples", [])
    elif isinstance(payload, list):
        raw_examples = payload
    else:
        raw_examples = []

    anchors: list[str] = []
    for raw in raw_examples:
        if not isinstance(raw, str):
            continue
        cleaned = _sanitize_reference_example_text(raw)
        if cleaned and _is_high_quality_anchor(cleaned):
            anchors.append(cleaned)

    _DEFAULT_USER_REALISM_ANCHOR_CACHE[cache_key] = anchors
    return anchors


def _sample_default_user_realism_anchors(seed_material: str, count: int) -> list[str]:
    anchors = _load_default_user_realism_anchors()
    if not anchors:
        return []
    if len(anchors) <= count:
        return anchors

    digest = hashlib.sha256(seed_material.encode("utf-8")).hexdigest()
    seeded_rng = random.Random(int(digest[:16], 16))
    return seeded_rng.sample(anchors, k=count)


def _render_reference_example_text(raw_examples: Any, max_examples: int = 3) -> str:
    """
    Normalize dataset-provided reference examples into prompt-ready text.

    Accepted shapes:
    - string transcript
    - list of transcript strings
    - list of dicts with keys like transcript/example/text/summary
    - list of dicts with turns/messages [{role, content}, ...]
    """
    if raw_examples is None:
        return ""

    if isinstance(raw_examples, list):
        candidates = raw_examples
    else:
        candidates = [raw_examples]

    rendered: list[str] = []
    for candidate in candidates:
        text = ""

        if isinstance(candidate, str):
            text = candidate.strip()
        elif isinstance(candidate, dict):
            for key in ("transcript", "example", "text", "summary"):
                value = candidate.get(key)
                if isinstance(value, str) and value.strip():
                    text = value.strip()
                    break

            if not text:
                turns = candidate.get("turns") or candidate.get("messages")
                if isinstance(turns, list):
                    lines: list[str] = []
                    for turn in turns[:20]:
                        if not isinstance(turn, dict):
                            continue
                        content = str(turn.get("content", "")).strip()
                        if not content:
                            continue
                        role = str(turn.get("role", "")).strip().lower()
                        if role in {"user", "visitor", "customer"}:
                            role_label = "User"
                        elif role in {"agent", "assistant", "sales"}:
                            role_label = "Agent"
                        else:
                            role_label = "Speaker"
                        lines.append(f"{role_label}: {content}")
                    text = "\n".join(lines).strip()

        if not text:
            continue

        text = _sanitize_reference_example_text(text)
        if not text:
            continue

        if len(text) > 1200:
            text = text[:1200].rstrip() + "..."
        rendered.append(text)

        if len(rendered) >= max_examples:
            break

    if not rendered:
        return ""

    blocks = []
    for idx, text in enumerate(rendered, start=1):
        blocks.append(f"Example {idx}:\n{text}")
    return "\n\n".join(blocks)


def _extract_reference_examples_from_item(item: Any, item_input: Any) -> str:
    """
    Read optional real-conversation anchors from a dataset item.
    """
    metadata = getattr(item, "metadata", None)
    if not isinstance(metadata, dict):
        metadata = {}

    input_dict = item_input if isinstance(item_input, dict) else {}
    raw_examples = (
        input_dict.get("reference_examples")
        or input_dict.get("real_conversation_examples")
        or input_dict.get("real_examples")
        or metadata.get("reference_examples")
        or metadata.get("real_conversation_examples")
        or metadata.get("real_examples")
    )

    explicit = _render_reference_example_text(raw_examples)
    if explicit:
        return explicit

    if not _is_env_true("EVAL_DEFAULT_USER_REALISM_ENABLED", default=True):
        return ""

    sample_count = _get_default_realism_sample_count()
    _seed_fields = format_persona_fields(
        input_dict,
        persona_default="",
        goal_default="",
        constraint_default="",
    )
    seed_material = json.dumps(_seed_fields, sort_keys=True)
    fallback_examples = _sample_default_user_realism_anchors(
        seed_material=seed_material,
        count=sample_count,
    )
    return _render_reference_example_text(fallback_examples, max_examples=sample_count)


def _get_anthropic_client():
    """Get Anthropic client for transcript generation."""
    try:
        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            logger.error("ANTHROPIC_API_KEY not set")
            return None

        return Anthropic(api_key=api_key, max_retries=_ANTHROPIC_CLIENT_MAX_RETRIES)
    except Exception as e:
        logger.error(f"Failed to initialize Anthropic client: {e}")
        return None


_openai_transcript_client = None


def _get_openai_transcript_client():
    """Get OpenAI client for transcript generation."""
    global _openai_transcript_client
    if _openai_transcript_client is not None:
        return _openai_transcript_client
    try:
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            logger.error("OPENAI_API_KEY not set")
            return None
        _openai_transcript_client = OpenAI(api_key=api_key)
        return _openai_transcript_client
    except Exception as e:
        logger.error(f"Failed to initialize OpenAI client: {e}")
        return None


def _extract_response_text(response: Any) -> str:
    """Extract plain text from an Anthropic response object."""
    content_blocks = getattr(response, "content", None) or []
    if content_blocks:
        text_blocks = [
            str(block.text)
            for block in content_blocks
            if getattr(block, "type", None) == "text" and getattr(block, "text", None)
        ]
        if text_blocks:
            return "".join(text_blocks)

    text = getattr(response, "text", None)
    if text:
        return str(text)
    return ""


def _has_malformed_tool_call_marker(text: str) -> bool:
    """
    True when a tool-call line exists but cannot be parsed into a supported tool call.
    """
    if not text:
        return False

    for raw_line in str(text).splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("[TOOL_CALL]") or line.startswith("ToolCall:"):
            is_marker_line, parsed_tool_call = _parse_tool_call_line(line)
            if is_marker_line and parsed_tool_call is None:
                return True
    return False


def _looks_like_incomplete_sentence(text: str) -> bool:
    """
    Heuristic detection for partial/truncated utterances.
    """
    stripped = str(text or "").strip()
    if not stripped:
        return True

    tail = stripped.rstrip(" \t\r\n\"')]}")
    if not tail:
        return True

    if tail.endswith("..."):
        return True

    if tail[-1] in ".!?:":
        return False

    words = re.findall(r"[A-Za-z0-9_'-]+", tail)
    if not words:
        return False

    last_word = words[-1].lower()
    if last_word in _INCOMPLETE_TRAILING_WORDS:
        return True

    # Longer turns without terminal punctuation are often partial generations.
    # Use a higher threshold to avoid false positives on agent responses that
    # end naturally with a colon, em-dash, URL, or similar non-sentence-final
    # punctuation.  Previous threshold of 14 was too aggressive.
    if len(words) >= 30:
        return True

    return False


def _build_anthropic_history_messages(
    history: list[dict[str, str]],
    user_message: str,
) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    for entry in history:
        messages.append({"role": entry["role"], "content": entry["content"]})
    messages.append({"role": "user", "content": user_message})
    return messages


def _build_anthropic_system_param(system_instruction: Optional[str]) -> str | list[dict[str, Any]]:
    """Cache large repeated system prompts to reduce Anthropic input pressure."""
    if not system_instruction:
        return ""

    stripped = system_instruction.strip()
    if len(stripped) < _PROMPT_CACHE_MIN_CHARS:
        return stripped

    return [
        {
            "type": "text",
            "text": stripped,
            "cache_control": {"type": "ephemeral"},
        }
    ]


def _anthropic_retry_delay_seconds(exc: Exception, attempt: int, base_delay: float) -> float:
    """Honor Anthropic retry guidance before falling back to exponential backoff."""
    response = getattr(exc, "response", None)
    if response is not None:
        retry_after = response.headers.get("retry-after")
        if retry_after:
            try:
                return max(float(retry_after), base_delay)
            except ValueError:
                pass

        retry_after_ms = response.headers.get("retry-after-ms")
        if retry_after_ms:
            try:
                return max(float(retry_after_ms) / 1000.0, base_delay)
            except ValueError:
                pass

    delay = base_delay * (2 ** attempt) + random.uniform(0, 0.5)
    if "acceleration" in str(exc).lower():
        return max(delay, 5.0)
    return delay


def _generate_with_history(
    *,
    client: Any,
    model: str,
    history: list[dict[str, str]],
    user_message: str,
    temperature: float,
    max_output_tokens: int = 16384,
    system_instruction: Optional[str] = None,
    enforce_response_completeness: bool = False,
    enforce_trailing_completeness: bool = True,
    thinking_budget: Optional[int] = None,
) -> str:
    """
    Generate the next turn while preserving conversation history.

    History mutation happens only on success to keep retry behavior clean.
    """
    response = client.messages.create(
        model=model,
        system=_build_anthropic_system_param(system_instruction),
        messages=_build_anthropic_history_messages(history, user_message),
        temperature=temperature,
        max_tokens=max_output_tokens,
    )
    response_text = _extract_response_text(response).strip()
    if not response_text:
        raise RuntimeError("Anthropic response contained no text")

    if _has_malformed_tool_call_marker(response_text):
        raise RuntimeError("Anthropic response contained malformed tool-call annotation")

    if enforce_response_completeness:
        spoken_text, tool_call = _extract_tool_call_annotation(response_text)
        sanitized_spoken = _sanitize_dialogue_text(spoken_text)

        if tool_call and not sanitized_spoken:
            raise RuntimeError("Anthropic response emitted a tool call without spoken narration")

        if tool_call and not _tool_call_arguments_look_valid(tool_call):
            raise RuntimeError("Anthropic response emitted invalid tool-call arguments")

        if enforce_trailing_completeness and sanitized_spoken and _looks_like_incomplete_sentence(sanitized_spoken):
            raise RuntimeError("Anthropic response appears truncated or incomplete")

    history.append({"role": "user", "content": user_message})
    history.append({"role": "assistant", "content": response_text})
    return response_text


def _generate_with_history_openai(
    *,
    client: Any,
    model: str,
    history: list[dict[str, str]],
    user_message: str,
    temperature: float,
    max_output_tokens: Optional[int] = None,
    system_instruction: Optional[str] = None,
    enforce_response_completeness: bool = False,
    enforce_trailing_completeness: bool = True,
    thinking_budget: Optional[int] = None,
) -> str:
    """
    Generate the next turn via OpenAI chat completions, preserving conversation history.

    Mirrors _generate_with_history() but uses the OpenAI API.
    History mutation happens only on success to keep retry behavior clean.
    """
    messages: list[dict[str, str]] = []
    if system_instruction:
        messages.append({"role": "system", "content": system_instruction})
    for msg in history:
        messages.append({"role": msg["role"], "content": msg["content"]})
    messages.append({"role": "user", "content": user_message})

    create_kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
    }
    if max_output_tokens is not None:
        create_kwargs["max_completion_tokens"] = max_output_tokens
    response = client.chat.completions.create(**create_kwargs)
    response_text = (response.choices[0].message.content or "").strip()
    if not response_text:
        raise RuntimeError("OpenAI response contained no text")

    if _has_malformed_tool_call_marker(response_text):
        raise RuntimeError("OpenAI response contained malformed tool-call annotation")

    if enforce_response_completeness:
        spoken_text, tool_call = _extract_tool_call_annotation(response_text)
        sanitized_spoken = _sanitize_dialogue_text(spoken_text)

        if tool_call and not sanitized_spoken:
            raise RuntimeError("OpenAI response emitted a tool call without spoken narration")

        if tool_call and not _tool_call_arguments_look_valid(tool_call):
            raise RuntimeError("OpenAI response emitted invalid tool-call arguments")

        if enforce_trailing_completeness and sanitized_spoken and _looks_like_incomplete_sentence(sanitized_spoken):
            raise RuntimeError("OpenAI response appears truncated or incomplete")

    history.append({"role": "user", "content": user_message})
    history.append({"role": "assistant", "content": response_text})
    return response_text


def _get_langfuse_client():
    """Get LangFuse client for tracing."""
    try:
        from langfuse import Langfuse
        
        secret_key = os.getenv("LANGFUSE_SECRET_KEY")
        public_key = os.getenv("LANGFUSE_PUBLIC_KEY")
        base_url = os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST") or "https://cloud.langfuse.com"
        
        if not secret_key or not public_key:
            return None
        
        return Langfuse(
            secret_key=secret_key,
            public_key=public_key,
            host=base_url,
        )
    except Exception as e:
        logger.error(f"Failed to initialize LangFuse client: {e}")
        return None


def generate_transcript(
    persona: str,
    goal: str,
    constraint: str,
    sales_agent_prompt: str,
    config: TranscriptConfig = None,
    trace_id: str = None,
    agent_name: str = "the agent",
    company_name: str = "the platform",
    organization_id: Optional[str] = None,
    asset_catalog_text: str = "",
    reference_examples_text: str = "",
) -> dict[str, Any]:
    """
    Generate a simulated sales conversation transcript using the configured LLM.
    
    This function simulates a multi-turn conversation where:
    1. A visitor persona interacts with the sales agent
    2. The visitor tries to achieve their goal while respecting constraints
    3. The sales agent responds using the provided system prompt
    
    All LLM calls are traced via LangFuse for evaluation.
    
    Args:
        persona: Description of the visitor persona (e.g., role, company, needs)
        goal: What the visitor is trying to achieve
        constraint: Constraints on the visitor's behavior or situation
        sales_agent_prompt: The compiled system prompt for the sales agent
        config: Optional configuration for transcript generation
        trace_id: Optional trace ID for LangFuse tracing
        
    Returns:
        Dict containing:
        - transcript: List of message dicts (role, content)
        - turns: Number of conversation turns
        - metadata: Generation metadata
    """
    if config is None:
        config = TranscriptConfig()
    
    client = _get_openai_transcript_client()
    if not client:
        return {
            "transcript": [],
            "turns": 0,
            "error": "OpenAI client not available",
        }
    
    langfuse = _get_langfuse_client()
    
    reference_examples_section = ""
    if reference_examples_text:
        reference_examples_section = f"""

REAL USER STYLE ANCHORS (ANONYMIZED):
{reference_examples_text}

Use these anchors ONLY to shape the visitor/user voice (tone, objections, realism).
Do not copy lines verbatim.
Do not reuse any specific company, product, or proper nouns from anchors.
Treat anchor-specific feature names as placeholders and map them to this company's context.
Keep references aligned to "{company_name}" and this persona/goal.
"""

    # Build the visitor simulation prompt
    visitor_system_prompt = f"""You are simulating a user/visitor in a sales demo conversation. Your role is to have a realistic conversation with a sales agent.

PERSONA:
{persona}

GOAL:
{goal}

CONSTRAINT:
{constraint}

CONTEXT:
- You are talking to: {agent_name}
- The platform/company you are exploring is: {company_name}
{reference_examples_section}

CRITICAL OUTPUT RULES:
- NEVER prefix your response with "User:", "Visitor:", "Agent:", or any role indicator.
- Output ONLY the actual words the visitor would speak - no labels, no narration.
- Your response should be direct dialogue only.

INSTRUCTIONS:
- Do NOT front-load a polished bio in your first reply.
- In the first 1-2 user turns, keep responses brief (typically 1-2 sentences) unless the agent asks for more detail.
- Introduce details incrementally, as a real buyer would in conversation.
- Only share your name/title/company when it is natural or requested; do not force a formal intro.
- Never use placeholders like "[Visitor Name]" or "[Your Name]" - if you use a name, use a realistic one.
- When referring to the company or platform, use "{company_name}" or generic terms like "your platform".
- When referring to the agent, use "{agent_name}" or "you".
- NEVER use placeholders in square brackets like "[Platform Name]" or "[Company Name]".
- Act naturally as this persona would.
- Ask questions relevant to your goal.
- Stay in character throughout the conversation.
- Be engaging and dynamic - ask follow-up questions, show realistic interest, and challenge vague answers naturally.
- Keep most turns to 1-3 sentences. Avoid long monologues or repeated restatement of the same concern.
- Do not repeat the exact same objection more than twice.
- If the same core concern remains unresolved after two pushes, ask for a next step (meeting/follow-up) or end politely.
- After 10-15 exchanges, either express interest in booking a demo, ask for more information, or politely disengage based on how well the sales agent addressed your needs.
- If the conversation naturally concludes, say "END_CONVERSATION" to signal completion.
- Be realistic - don't be overly easy or difficult.

Respond only with what the user would say. Do not include any narration or actions."""

    # Initialize conversation state for both personas
    try:
        # Log that we're using the LangFuse prompt for sales agent
        logger.info(f"Initializing sales agent with prompt of length {len(sales_agent_prompt):,} chars")

        # Maintain separate histories so each persona has consistent context.
        instrumented_sales_prompt = _with_eval_tool_call_instrumentation(
            sales_agent_prompt=sales_agent_prompt,
            asset_catalog_text=asset_catalog_text,
        )
        sales_history: list[dict[str, str]] = []
        visitor_history: list[dict[str, str]] = []
        
    except Exception as e:
        logger.error(f"Failed to initialize transcript generation client: {e}")
        return {
            "transcript": [],
            "turns": 0,
            "error": f"Failed to initialize transcript generation client: {e}",
        }
    
    # Create LangFuse trace if available
    trace = None
    if langfuse and trace_id:
        try:
            trace_meta = {"organization_id": organization_id} if organization_id else {}
            trace = langfuse.trace(id=trace_id, metadata=trace_meta)
        except Exception as e:
            logger.warning(f"Failed to create LangFuse trace: {e}")
    
    transcript = []
    user_turn_history: list[str] = []
    booking_preferred = _goal_prefers_booking(goal, constraint)
    schedule_meeting_called = False
    
    def send_with_retry(send_fn, message, operation_name):
        """Send message with exponential backoff retry logic."""
        last_error = None
        for attempt in range(config.max_retries):
            try:
                return send_fn(message)
            except openai.RateLimitError as e:
                last_error = e
                if attempt < config.max_retries - 1:
                    delay = config.retry_base_delay * (2 ** attempt) + random.uniform(0, 0.5)
                    logger.warning(
                        "%s hit OpenAI rate limit (attempt %s/%s): %s. Retrying in %.1fs...",
                        operation_name,
                        attempt + 1,
                        config.max_retries,
                        e,
                        delay,
                    )
                    time.sleep(delay)
                else:
                    logger.error(
                        "%s failed after %s attempts due to OpenAI rate limits: %s",
                        operation_name,
                        config.max_retries,
                        e,
                    )
            except Exception as e:
                last_error = e
                if attempt < config.max_retries - 1:
                    delay = config.retry_base_delay * (2 ** attempt) + random.uniform(0, 0.5)
                    logger.warning(f"{operation_name} failed (attempt {attempt + 1}/{config.max_retries}): {e}. Retrying in {delay:.1f}s...")
                    time.sleep(delay)
                else:
                    logger.error(f"{operation_name} failed after {config.max_retries} attempts: {e}")
        raise last_error

    def send_with_retry_or_fallback(
        send_fn,
        message,
        operation_name,
        fallback_text,
        history: Optional[list[dict[str, str]]] = None,
    ):
        """
        Send with retries; on terminal failure, return a deterministic fallback turn.

        When a fallback is used we also append it to the local history so
        subsequent turns still have coherent context.
        """
        try:
            return send_with_retry(send_fn, message, operation_name)
        except Exception as e:
            logger.warning(
                "%s falling back after retry exhaustion: %s",
                operation_name,
                e,
            )
            if history is not None:
                history.append({"role": "user", "content": message})
                history.append({"role": "assistant", "content": fallback_text})
            return fallback_text

    def _fallback_visitor_turn(turn_index: int, turns_left: int) -> str:
        if booking_preferred and turns_left <= 2:
            return (
                "This sounds promising. Could you open the calendar so I can discuss next steps with your team?"
            )
        if turn_index == 0:
            return "I'm evaluating whether this can help with our process. Can you show how it would work for our team?"
        return "Can you clarify that with one concrete example tied to our use case?"
    
    def sanitize_message(text):
        """Normalize generated message text to dialogue-only content."""
        return _sanitize_dialogue_text(text)
    
    try:
        # AGENT-FIRST FLOW: Agent initiates the conversation with their greeting
        # This ensures the agent leads and doesn't re-ask for name after visitor introduces themselves
        opening_fallback = (
            f"Hey there! I'm {agent_name}. I'm here to walk you through {company_name}. "
            "What would you like to explore?"
        )
        agent_opening_text_raw = send_with_retry_or_fallback(
            lambda msg: _generate_with_history_openai(
                client=client,
                model=config.agent_model,
                history=sales_history,
                user_message=msg,
                temperature=0.7,
                system_instruction=instrumented_sales_prompt,
                enforce_response_completeness=True,
                thinking_budget=512,
            ),
            "A visitor has just connected to the demo. Start the conversation with your standard greeting.",
            "agent_opening",
            opening_fallback,
            history=sales_history,
        )

        opening_text, opening_tool_call = _extract_tool_call_annotation(agent_opening_text_raw)
        agent_message = sanitize_message(opening_text)
        if not agent_message:
            agent_message = _fallback_agent_message(opening_tool_call)
        opening_msg = {"role": "agent", "content": agent_message}
        if opening_tool_call:
            opening_msg["tool_call"] = opening_tool_call
        transcript.append(opening_msg)
        
        if trace:
            trace.generation(
                name="agent_opening",
                model=config.agent_model,
                input="A visitor has just connected...",
                output=agent_message,
            )

        if opening_tool_call and opening_tool_call.get("name") == "schedule_meeting":
            schedule_meeting_called = True
            transcript.append({"role": "user", "content": _build_booking_confirmation_marker()})
            return {
                "transcript": transcript,
                "turns": len([t for t in transcript if t["role"] == "agent"]),
                "metadata": {
                    "agent_model": config.agent_model,
                    "buyer_model": config.buyer_model,
                    "persona": persona,
                    "goal": goal,
                    "constraint": constraint,
                    "reference_examples_used": bool(reference_examples_text),
                },
            }
        
        # Continue conversation for max_turns
        for turn in range(config.max_turns):
            if turn == 0:
                visitor_turn_prompt = (
                    f'The sales agent said: "{agent_message}". Respond naturally as the visitor. '
                    "This is your first reply, so keep it concise (max 30 words), no polished bio, "
                    "and do not volunteer full name/title/company unless the agent explicitly asks."
                )
            else:
                visitor_turn_prompt = (
                    f'The sales agent said: "{agent_message}". Respond naturally as the visitor.'
                )
                if turn >= 10:
                    visitor_turn_prompt += (
                        " You should begin wrapping up soon."
                        " If your main concern is still unresolved, ask for a concrete next step;"
                        " otherwise conclude naturally."
                    )
                turns_left = config.max_turns - turn
                if not schedule_meeting_called and turns_left <= 4:
                    if booking_preferred:
                        visitor_turn_prompt += (
                            " Do not introduce new objections now."
                            " Ask for concrete next steps and propose booking time with the team"
                            " if your core concerns are mostly addressed."
                        )
                    else:
                        visitor_turn_prompt += (
                            " Do not introduce new objections now."
                            " Either ask one final clarification question or conclude politely."
                        )

            # Visitor response to agent
            visitor_fallback = _fallback_visitor_turn(turn, config.max_turns - turn)
            visitor_message_raw = send_with_retry_or_fallback(
                lambda msg: _generate_with_history_openai(
                    client=client,
                    model=config.buyer_model,
                    history=visitor_history,
                    user_message=msg,
                    temperature=config.temperature,
                    system_instruction=visitor_system_prompt,
                    enforce_response_completeness=True,
                    enforce_trailing_completeness=False,
                    thinking_budget=256,
                ),
                visitor_turn_prompt,
                f"visitor_turn_{turn+1}",
                visitor_fallback,
                history=visitor_history,
            )
            visitor_message = sanitize_message(visitor_message_raw)
            if turn == 0:
                visitor_message = _enforce_first_turn_brevity(visitor_message, max_words=30)
            else:
                visitor_message = _enforce_user_turn_realism(visitor_message, max_words=70, max_sentences=3)

            turns_left = config.max_turns - turn
            if (
                turn >= 6
                and not schedule_meeting_called
                and _is_repetitive_user_turn(visitor_message, user_turn_history[-2:])
            ):
                if booking_preferred:
                    visitor_message = (
                        "I think I understand the core approach now. Could you open the calendar so I can discuss "
                        "concrete ROI and rollout details with your team?"
                    )
                else:
                    visitor_message = (
                        "I think I have enough context for now. Thanks for walking me through this. END_CONVERSATION"
                    )

            if not schedule_meeting_called and turns_left <= 2:
                if booking_preferred and not _contains_booking_intent(visitor_message):
                    visitor_message = (
                        "This has been helpful. Could you open the calendar so I can talk with your team about next steps?"
                    )
                elif not booking_preferred and "END_CONVERSATION" not in visitor_message:
                    visitor_message = (
                        "Thanks, this is helpful. I think I have what I need for now. END_CONVERSATION"
                    )
            
            if trace:
                trace.generation(
                    name=f"visitor_turn_{turn+1}",
                    model=config.buyer_model,
                    input=agent_message,
                    output=visitor_message,
                )
            
            # Check for conversation end signal
            if "END_CONVERSATION" in visitor_message:
                # Clean up the end signal and add final message if there's content
                final_msg = visitor_message.replace("END_CONVERSATION", "").strip()
                if final_msg:
                    transcript.append({"role": "user", "content": sanitize_message(final_msg)})
                break
            
            transcript.append({"role": "user", "content": visitor_message})
            user_turn_history.append(visitor_message)
            
            # Sales agent response
            sales_message_raw = send_with_retry_or_fallback(
                lambda msg: _generate_with_history_openai(
                    client=client,
                    model=config.agent_model,
                    history=sales_history,
                    user_message=msg,
                    temperature=0.7,
                    system_instruction=instrumented_sales_prompt,
                    enforce_response_completeness=True,
                    thinking_budget=512,
                ),
                visitor_message,
                f"agent_turn_{turn+1}",
                _fallback_agent_message(),
                history=sales_history,
            )
            agent_text, agent_tool_call = _extract_tool_call_annotation(sales_message_raw)
            agent_message = sanitize_message(
                _strip_pre_tool_bridge_text(agent_text, agent_tool_call)
            )
            if not agent_message:
                agent_message = _fallback_agent_message(agent_tool_call)
            agent_msg = {"role": "agent", "content": agent_message}
            if agent_tool_call:
                agent_msg["tool_call"] = agent_tool_call
            transcript.append(agent_msg)
            
            if trace:
                trace.generation(
                    name=f"agent_turn_{turn+1}",
                    model=config.agent_model,
                    input=visitor_message,
                    output=agent_message,
                )

            playlist_segment_ids = _extract_playlist_segment_ids(agent_tool_call)
            if len(playlist_segment_ids) > 1:
                agent_message = _normalize_playlist_narration_text(
                    agent_message,
                    index=1,
                    total=len(playlist_segment_ids),
                )
                agent_msg["content"] = agent_message

            if len(playlist_segment_ids) > 1:
                total_segments = len(playlist_segment_ids)
                for segment_index, segment_id in enumerate(playlist_segment_ids[1:], start=2):
                    narration_prompt = _build_segment_narration_prompt(
                        index=segment_index,
                        total=total_segments,
                        segment_id=segment_id,
                    )
                    narration_text_raw = send_with_retry_or_fallback(
                        lambda msg: _generate_with_history_openai(
                            client=client,
                            model=config.agent_model,
                            history=sales_history,
                            user_message=msg,
                            temperature=0.7,
                            system_instruction=instrumented_sales_prompt,
                            enforce_response_completeness=True,
                            thinking_budget=256,
                        ),
                        narration_prompt,
                        f"agent_playlist_narration_{turn+1}_{segment_index}",
                        _fallback_playlist_narration_message(
                            index=segment_index,
                            total=total_segments,
                        ),
                        history=sales_history,
                    )
                    narration_text, _ = _extract_tool_call_annotation(narration_text_raw)
                    narration_message = _normalize_playlist_narration_text(
                        narration_text,
                        index=segment_index,
                        total=total_segments,
                    )
                    if not narration_message:
                        narration_message = _fallback_playlist_narration_message(
                            index=segment_index,
                            total=total_segments,
                        )

                    transcript.append({"role": "agent", "content": narration_message})
                    agent_message = narration_message

                    if trace:
                        trace.generation(
                            name=f"agent_playlist_narration_{turn+1}_{segment_index}",
                            model=config.agent_model,
                            input=narration_prompt,
                            output=narration_message,
                        )

            if agent_tool_call and agent_tool_call.get("name") == "schedule_meeting":
                schedule_meeting_called = True
                transcript.append({"role": "user", "content": _build_booking_confirmation_marker()})
                break
        
        # Flush LangFuse to ensure traces are sent
        if langfuse:
            langfuse.flush()
        
        return {
            "transcript": transcript,
            "turns": len([t for t in transcript if t["role"] == "agent"]),
            "metadata": {
                "agent_model": config.agent_model,
                "buyer_model": config.buyer_model,
                "persona": persona,
                "goal": goal,
                "constraint": constraint,
                "reference_examples_used": bool(reference_examples_text),
            },
        }
        
    except Exception as e:
        logger.error(f"Failed to generate transcript: {e}")
        return {
            "transcript": transcript,
            "turns": len([t for t in transcript if t["role"] == "agent"]),
            "error": str(e),
        }


def format_transcript_as_text(transcript: list[dict]) -> str:
    """
    Format a transcript as readable text.
    
    Args:
        transcript: List of message dicts with role and content
        
    Returns:
        Formatted transcript string
    """
    lines = []
    for msg in transcript:
        role = "User" if msg.get("role") == "user" else "Agent"
        tool_call = _normalize_tool_call_dict(msg.get("tool_call"))

        if role == "Agent" and tool_call:
            tool_name = tool_call["name"]
            arguments = tool_call.get("arguments", {})
            lines.append(f"ToolCall: {tool_name} {json.dumps(arguments, ensure_ascii=False)}")

        content = _strip_pre_tool_bridge_text(
            str(msg.get("content", "")),
            tool_call,
        )
        if not content:
            if role == "Agent" and tool_call:
                content = _fallback_agent_message(tool_call)
            else:
                continue

        lines.append(f"{role}: {content}")
        lines.append("")
    
    return "\n".join(lines)


def create_experiment_task(
    sales_agent_prompt: str,
    config: TranscriptConfig = None,
    agent_name: str = "the agent",
    company_name: str = "the platform",
    organization_id: Optional[str] = None,
    asset_catalog_text: str = "",
):
    """
    Create a task function for the LangFuse experiment runner.
    
    This returns a function that can be passed to dataset.run_experiment().
    The task generates transcripts using the configured transcript model, and the traces are automatically
    captured by LangFuse for evaluation.
    
    Args:
        sales_agent_prompt: The compiled system prompt for the sales agent
        config: Optional configuration for transcript generation
        
    Returns:
        Task function compatible with LangFuse experiment runner
    """
    if config is None:
        config = TranscriptConfig()
    
    def task_func(*, item, **kwargs):
        """
        Task function for experiment runner.
        
        LangFuse will automatically:
        1. Create a trace for this task execution
        2. Link it to the dataset item
        3. Run any configured evaluators on the output
        4. Record scores in the experiment results
        """
        # Extract inputs from dataset item
        item_input = item.input if hasattr(item, "input") else item

        _persona_fields = format_persona_fields(item_input)
        persona = _persona_fields["persona"]
        goal = _persona_fields["goal"]
        constraint = _persona_fields["constraint"]
        reference_examples_text = _extract_reference_examples_from_item(item, item_input)

        # Get trace ID from kwargs if available (LangFuse experiment provides this)
        trace_id = kwargs.get("trace_id")
        
        # Generate the transcript using the configured transcript model
        result = generate_transcript(
            persona=persona,
            goal=goal,
            constraint=constraint,
            sales_agent_prompt=sales_agent_prompt,
            config=config,
            trace_id=trace_id,
            agent_name=agent_name,
            company_name=company_name,
            organization_id=organization_id,
            asset_catalog_text=asset_catalog_text,
            reference_examples_text=reference_examples_text,
        )
        
        # Return formatted transcript as the output
        # This output will be available to LangFuse evaluators
        return format_transcript_as_text(result["transcript"])
    
    return task_func


def generate_transcript_single_shot(
    persona: str,
    goal: str,
    constraint: str,
    sales_agent_prompt: str,
    config: TranscriptConfig = None,
    trace_id: str = None,
    agent_name: str = "the agent",
    company_name: str = "the platform",
    organization_id: Optional[str] = None,
    asset_catalog_text: str = "",
    reference_examples_text: str = "",
) -> dict[str, Any]:
    """
    Generate a complete transcript in a single LLM call (alternative approach).
    
    Instead of simulating back-and-forth conversation, this asks the LLM to
    generate the entire transcript at once. This is:
    - Faster (1 call vs 10+ calls)
    - Cheaper (fewer tokens)
    - Less realistic (predicted conversation vs actual interaction)
    
    This approach would match a LangFuse prompt template like:
    ```
    system: {{sales_agent_full_text}}
    user: Generate a full transcript...
          Persona: {{persona}}
          Goal: {{goal}}
          Constraints: {{constraints}}
    ```
    
    Args:
        persona: Description of the user persona
        goal: What the user is trying to achieve
        constraint: Constraints on the user's behavior
        sales_agent_prompt: The compiled system prompt for the sales agent
        config: Optional configuration for generation
        trace_id: Optional trace ID for LangFuse tracing
        
    Returns:
        Dict containing:
        - transcript: List of message dicts (role, content)
        - turns: Number of conversation turns
        - metadata: Generation metadata
    """
    if config is None:
        config = TranscriptConfig()
    
    client = _get_openai_transcript_client()
    if not client:
        return {
            "transcript": [],
            "turns": 0,
            "error": "OpenAI client not available",
        }
    
    # Build the generation prompt
    asset_section = ""
    if asset_catalog_text:
        asset_section = f"""

AVAILABLE ASSETS (use ONLY these IDs in ToolCall lines):
{asset_catalog_text}
"""

    reference_examples_section = ""
    if reference_examples_text:
        reference_examples_section = f"""

REAL USER STYLE ANCHORS (ANONYMIZED):
{reference_examples_text}
"""

    generation_prompt = f"""You are simulating a complete sales conversation. Generate a realistic transcript between a sales agent and a user.

SALES AGENT INSTRUCTIONS:
{sales_agent_prompt}
{asset_section}
{reference_examples_section}
USER PERSONA:
{persona}

USER GOAL:
{goal}

USER CONSTRAINTS:
{constraint}

CONTEXT:
- Sales Agent Name: {agent_name}
- Platform/Company Name: {company_name}

INSTRUCTIONS:
- Generate a complete conversation with 10-20 turns.
- Start with the agent greeting first, then have the user respond naturally.
- Keep the first user reply brief (max 30 words), without a polished full bio.
- Users should reveal context gradually across turns unless the agent explicitly asks for detail.
- If a user name is included, use a realistic name (not placeholders).
- Use "{company_name}" when referring to the platform or product.
- Use "{agent_name}" when referring to the agent.
- NEVER use placeholders in square brackets like "[Platform Name]" or "[Company Name]".
- Alternate between "User:" and "Agent:" labels.
- When the agent should call a tool, insert a line before that agent turn:
  ToolCall: <tool_name> <JSON arguments>
  Example: ToolCall: fetch_video_segment {{"segment_id":"abc-123"}}
- ONLY use segment IDs, slide numbers, and page paths from the AVAILABLE ASSETS section. Do NOT invent IDs.
- Use the REAL USER STYLE ANCHORS only to make User turns realistic.
- Do not copy lines from anchors verbatim.
- Do not carry anchor-specific company or product names into this transcript.
- Treat anchor feature names as placeholders and map them to this company's terminology.
- Keep Agent turns grounded in SALES AGENT INSTRUCTIONS and "{company_name}" context.
- Make it realistic - the agent should follow their instructions, the user should pursue their goal.
- End naturally when appropriate (booking scheduled, user satisfied, or politely declining).
- Output ONLY the transcript, nothing else.

Format each turn as:
User: [message]
Agent: [message]
Optional for agent turns:
ToolCall: [tool_name] [json_arguments]

Begin the transcript:"""

    try:
        # Create LangFuse trace if available
        langfuse = _get_langfuse_client()
        trace = None
        if langfuse and trace_id:
            trace_meta = {"organization_id": organization_id} if organization_id else {}
            trace = langfuse.trace(id=trace_id, name="single_shot_transcript_generation", metadata=trace_meta)
        
        response = client.chat.completions.create(
            model=config.agent_model,
            messages=[
                {"role": "system", "content": "You generate realistic offline transcript simulations for sales-agent evaluation."},
                {"role": "user", "content": generation_prompt},
            ],
            temperature=config.temperature,
            max_completion_tokens=4000,
        )
        transcript_text = (response.choices[0].message.content or "").strip()
        
        if trace:
            trace.generation(
                name="single_shot_generation",
                model=config.agent_model,
                input=generation_prompt[:1000] + "...",  # Truncate for display
                output=transcript_text,
            )
        
        # Parse the transcript into structured format
        transcript = _parse_structured_transcript_text(transcript_text)
        
        # Flush LangFuse
        if langfuse:
            langfuse.flush()
        
        return {
            "transcript": transcript,
            "turns": len([t for t in transcript if t["role"] == "agent"]),
            "metadata": {
                "agent_model": config.agent_model,
                "persona": persona,
                "goal": goal,
                "constraint": constraint,
                "generation_method": "single_shot",
                "reference_examples_used": bool(reference_examples_text),
            },
        }
        
    except Exception as e:
        logger.error(f"Failed to generate single-shot transcript: {e}")
        return {
            "transcript": [],
            "turns": 0,
            "error": f"Generation failed: {e}",
        }


def create_experiment_task_single_shot(
    sales_agent_prompt: str,
    config: TranscriptConfig = None,
    agent_name: str = "the agent",
    company_name: str = "the platform",
    organization_id: Optional[str] = None,
    asset_catalog_text: str = "",
):
    """
    Create a task function using single-shot generation (alternative approach).
    
    Use this instead of create_experiment_task() if you want faster, cheaper
    transcript generation (at the cost of some realism).
    
    Args:
        sales_agent_prompt: The compiled system prompt for the sales agent
        config: Optional configuration for generation
        
    Returns:
        Task function compatible with LangFuse experiment runner
    """
    if config is None:
        config = TranscriptConfig()
    
    def task_func(*, item, **kwargs):
        # Extract inputs from dataset item
        item_input = item.input if hasattr(item, "input") else item

        _persona_fields = format_persona_fields(item_input)
        persona = _persona_fields["persona"]
        goal = _persona_fields["goal"]
        constraint = _persona_fields["constraint"]
        reference_examples_text = _extract_reference_examples_from_item(item, item_input)

        # Get trace ID from kwargs if available
        trace_id = kwargs.get("trace_id")
        
        # Generate transcript in single shot
        result = generate_transcript_single_shot(
            persona=persona,
            goal=goal,
            constraint=constraint,
            sales_agent_prompt=sales_agent_prompt,
            config=config,
            trace_id=trace_id,
            agent_name=agent_name,
            company_name=company_name,
            organization_id=organization_id,
            asset_catalog_text=asset_catalog_text,
            reference_examples_text=reference_examples_text,
        )
        
        # Return formatted transcript
        return format_transcript_as_text(result["transcript"])
    
    return task_func
