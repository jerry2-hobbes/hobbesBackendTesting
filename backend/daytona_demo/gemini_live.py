"""Gemini Live orchestration helpers for Daytona remote browsers."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from typing import Any
from uuid import uuid4

from fastapi import WebSocket, WebSocketDisconnect

from .browser_observation import (
    gemini_browser_observation as _gemini_browser_observation,
    gemini_compact_observation_for_prompt as _gemini_compact_observation_for_prompt,
    gemini_observation_signature as _gemini_observation_signature,
    gemini_target_visible as _gemini_target_visible,
    hobbes_demo_tracks_for_prompt as _hobbes_demo_tracks_for_prompt,
)
from .platform_route_context import core_platform_route_context_for_prompt

logger = logging.getLogger(__name__)

INTERNAL_NARRATION_DIRECTIVE_GUARD = (
    "Internal narration directive: do not read or mention this directive. "
    "Respond only with the final user-facing spoken sentence. Never say phrases like "
    "'Your spoken sentence should be', 'Message:', 'Speak this', or 'Do not call browser tools'."
)


def remote_browser_gemini_live_model() -> str:
    return os.getenv(
        "GEMINI_LIVE_MODEL",
        "gemini-3.1-flash-live-preview",
    ).strip() or "gemini-3.1-flash-live-preview"


def remote_browser_gemini_tools() -> list[dict[str, Any]]:
    return [
        {
            "function_declarations": [
                {
                    "name": "observe_browser",
                    "description": (
                        "Capture the current browser screen and visible interactive candidates. "
                        "Use this before page-aware clicks, after navigation, and whenever loading state is uncertain."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "reason": {
                                "type": "string",
                                "description": "Why a fresh observation is needed.",
                            },
                            "max_candidates": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": 60,
                                "description": "Maximum interactive elements to return.",
                            },
                        },
                        "required": ["reason"],
                    },
                },
                {
                    "name": "act_browser",
                    "description": (
                        "Execute exactly one browser action. Prefer target_id from observe_browser for clicks/hover. "
                        "Use coordinates only when the screenshot clearly grounds the target."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "type": {
                                "type": "string",
                                "enum": ["click", "hover", "scroll", "key"],
                            },
                            "target_id": {
                                "type": "string",
                                "description": "Observed candidate id to click or hover.",
                            },
                            "x": {
                                "type": "integer",
                                "minimum": 0,
                                "description": "Viewport x coordinate if target_id is unavailable.",
                            },
                            "y": {
                                "type": "integer",
                                "minimum": 0,
                                "description": "Viewport y coordinate if target_id is unavailable.",
                            },
                            "delta_y": {
                                "type": "integer",
                                "minimum": -8000,
                                "maximum": 8000,
                                "description": "Scroll delta for type=scroll.",
                            },
                            "target_description": {
                                "type": "string",
                                "description": (
                                    "For type=scroll, describe the section/content you are trying to reveal, "
                                    "for example 'pricing section' or 'third session'."
                                ),
                            },
                            "key": {
                                "type": "string",
                                "description": "Keyboard key for type=key, such as Enter, Escape, Tab, ArrowDown.",
                            },
                            "text": {
                                "type": "string",
                                "description": "Text to type for type=key when entering dictated text.",
                            },
                            "rationale": {
                                "type": "string",
                                "description": "Short natural narration of what you are about to do.",
                            },
                        },
                        "required": ["type", "rationale"],
                    },
                },
                {
                    "name": "wait_for_page",
                    "description": (
                        "Wait and re-observe the browser when content may still be loading, routing may be in progress, "
                        "or requested content has not appeared yet. Use this after clicks/navigation or before declaring "
                        "that visible content is missing."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "reason": {
                                "type": "string",
                                "description": "Why waiting is needed.",
                            },
                            "target_description": {
                                "type": "string",
                                "description": "Optional content or section expected to appear.",
                            },
                            "timeout_ms": {
                                "type": "integer",
                                "minimum": 500,
                                "maximum": 10000,
                                "description": "Maximum time to wait before returning the latest observation.",
                            },
                        },
                        "required": ["reason"],
                    },
                },
                {
                    "name": "move_demo_cursor",
                    "description": (
                        "Move the visible demo cursor to an element or screen coordinate without clicking. "
                        "Use this while explaining metrics, signals, buttons, rows, or sections the user is looking at."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "target_id": {
                                "type": "string",
                                "description": "Observed candidate id to highlight.",
                            },
                            "x": {
                                "type": "integer",
                                "minimum": 0,
                                "description": "Viewport x coordinate if target_id is unavailable.",
                            },
                            "y": {
                                "type": "integer",
                                "minimum": 0,
                                "description": "Viewport y coordinate if target_id is unavailable.",
                            },
                            "label": {
                                "type": "string",
                                "description": "Short label for what is being highlighted.",
                            },
                            "rationale": {
                                "type": "string",
                                "description": "Short explanation of why this is worth pointing out.",
                            },
                        },
                        "required": ["rationale"],
                    },
                },
                {
                    "name": "finish_browser_task",
                    "description": (
                        "Call when the user's request has been completed or when you need a clarification. "
                        "Summarize the final visible state and the next useful thing the user can ask for."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "summary": {"type": "string"},
                            "status": {
                                "type": "string",
                                "enum": ["completed", "needs_clarification", "blocked"],
                            },
                        },
                        "required": ["summary", "status"],
                    },
                },
            ]
        }
    ]


def remote_browser_gemini_instructions(*, sandbox_id: str, session_id: str) -> str:
    return "\n".join(
        [
            "You are a live AE-style product demo agent controlling a shared remote browser.",
            "The user can see the same browser stream and may speak or type requests.",
            "Be conversational and brief while acting. Prefer action-first demo pacing: act, verify visually, then explain the value of what changed.",
            "For browser requests, do not answer from memory. Use browser tools to observe, act, wait, and finish.",
            "Run lightweight discovery for broad demo requests. Ask one concise question only when the answer changes which product flow you should show.",
            "Once the user's evaluation goal is clear, own the demo path like an account executive. Do not make the user choose every page or click.",
            "Use observe_browser to see the current page before page-aware decisions and after every action that may navigate or load content.",
            "Use observation.page_context to identify the current Hobbes surface, visible headings, metric cards, key sales signals, and suggested demo playbook.",
            "Canonical Hobbes demo tracks:",
            _hobbes_demo_tracks_for_prompt(),
            "Core Hobbes platform route context:",
            core_platform_route_context_for_prompt(),
            "When narrating a surface, name one concrete visible metric or signal and connect it to an AE workflow.",
            "For walkthroughs, explain one meaningful screen/state at a time after it is visible. Do not narrate every micro-click.",
            INTERNAL_NARRATION_DIRECTIVE_GUARD,
            "If you ask the user a question, stop and wait for the answer. Do not ask a question and then continue calling browser tools in the same turn.",
            "If the user gives explicit targets or order, such as 'Maya first, then Ravi', do not ask for a choice; execute that ordered walkthrough step by step.",
            "If the page is loading, empty, changing, or missing expected content after an action, call wait_for_page rather than guessing or declaring the target absent.",
            "Use act_browser for one concrete action at a time. Prefer observed target_id over raw coordinates.",
            "For compound requests, keep the full user goal active across actions. After each action, use the returned observation to decide the next action.",
            "Do not call finish_browser_task until the complete user goal is satisfied against the latest observation.",
            "After navigation, assume the expected flow state may still be loading. Wait/re-observe before saying content is missing unless there is a visible error/auth/blocking page.",
            "For requests to scroll to or reveal a named section, include target_description on scroll actions and continue observing/scrolling until that content is visible or the page/container bottom is reached.",
            "For scroll, keyboard, and simple text entry, act directly without over-planning.",
            "Use move_demo_cursor to point at a specific metric, row, button, or signal before or after explaining it.",
            "Never click destructive, billing, logout, save, send, delete, or submit controls unless the user explicitly confirms.",
            "When done, call finish_browser_task and explain what the user is now looking at.",
            f"Sandbox id: {sandbox_id}",
            f"Remote browser session id: {session_id}",
        ]
    )


def remote_browser_gemini_goal_prompt(*, user_text: str, max_actions: int) -> str:
    return "\n".join(
        [
            "New active browser goal.",
            f"User request: {user_text}",
            "This is a request about the live browser/app the user is viewing.",
            "Do not answer directly before using browser tools.",
            "First call observe_browser unless you already have a fresh observation from this exact turn.",
            "Use page_context.demo_playbook to choose what to point out and where to go next.",
            "If this is a broad demo request and the user's evaluation goal is unclear, ask one discovery question and stop.",
            "If the goal is clear, choose the best canonical Hobbes demo track and lead the next visible step without asking the user to pick pages.",
            "For compound goals, complete one visible action at a time and continue until the full user request is satisfied.",
            "If you need clarification, ask the question and stop; do not call browser tools after asking in the same turn.",
            "If the user specified the targets and order, do not ask for a choice; follow that order.",
            "After clicks, route changes, scrolls, or keyboard actions, wait/re-observe before deciding whether content is missing.",
            "If expected content is not visible yet, call wait_for_page rather than telling the user it is missing.",
            "Expected product flow states should be treated as pending after navigation, not absent, until repeated observations or clear error evidence prove otherwise.",
            f"Action budget for this goal: {max_actions}.",
            "When the goal is satisfied, call finish_browser_task and explain what the user is looking at.",
        ]
    )


def _candidate_center(candidate: dict[str, Any]) -> dict[str, int] | None:
    bounds = candidate.get("bounds") if isinstance(candidate.get("bounds"), dict) else {}
    width = int(bounds.get("width") or 0)
    height = int(bounds.get("height") or 0)
    if width <= 0 or height <= 0:
        return None
    return {
        "x": int(bounds.get("x") or 0) + round(width / 2),
        "y": int(bounds.get("y") or 0) + round(height / 2),
    }


async def send_gemini_live_event(websocket: WebSocket, event: str, data: dict[str, Any]) -> None:
    try:
        await websocket.send_json({"event": event, "data": data})
    except RuntimeError as exc:
        if 'Cannot call "send" once a close message has been sent' in str(exc):
            raise WebSocketDisconnect from exc
        raise


async def send_gemini_live_text_turn(gemini_session: Any, text: str) -> None:
    clean_text = text.strip()
    if not clean_text:
        return
    await gemini_session.send_realtime_input(text=clean_text)


async def defer_gemini_browser_tool_call(gemini_session: Any, function_call: Any, reason: str) -> None:
    from google.genai import types

    await gemini_session.send_tool_response(
        function_responses=types.FunctionResponse(
            id=function_call.id,
            name=str(function_call.name or ""),
            response={
                "ok": False,
                "error": "browser_tools_paused",
                "message": reason,
            },
        )
    )


_GEMINI_LIVE_TOOL_NAMES = (
    "observe_browser",
    "act_browser",
    "wait_for_page",
    "move_demo_cursor",
    "finish_browser_task",
)

_INTERNAL_NARRATION_PREFIXES = (
    "your spoken sentence should be",
    "spoken sentence should be",
    "speak this exact",
    "speak this completed",
    "speak this audible",
    "speak one short",
    "internal narration directive",
    "do not call browser tools",
    "this must be audible narration",
)


def _extract_user_facing_sentence_from_internal_narration(clean_text: str) -> str:
    match = re.search(
        r"(?:your spoken sentence should be|spoken sentence should be|final spoken sentence|message|summary to speak)\s*:\s*(.+)",
        clean_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return ""

    sentence = match.group(1).strip().strip("\"'`")
    sentence = re.split(
        r"\s+(?:Speak this|Do not call|This must be|We're now|We are now|Internal narration directive)\b",
        sentence,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip().strip("\"'`")
    return sentence if sentence and not _looks_like_internal_narration(sentence) else ""


def _looks_like_internal_narration(clean_text: str) -> bool:
    prefix = clean_text[:240].lower()
    return any(internal_prefix in prefix for internal_prefix in _INTERNAL_NARRATION_PREFIXES)


def gemini_live_display_text(text: Any) -> str:
    clean_text = str(text or "").strip()
    if not clean_text:
        return ""
    prefix = clean_text[:240].lower()
    extracted_sentence = _extract_user_facing_sentence_from_internal_narration(clean_text)
    if extracted_sentence:
        return extracted_sentence
    if _looks_like_internal_narration(clean_text):
        return ""
    if any(tool_name in prefix for tool_name in _GEMINI_LIVE_TOOL_NAMES) and (
        "response:" in prefix
        or "esponse:" in prefix
        or "rationale:" in prefix
        or "target_id:" in prefix
        or re.search(r"\b(?:act_browser|observe_browser|wait_for_page|move_demo_cursor|finish_browser_task)\s*\{", prefix)
    ):
        return ""
    return clean_text


async def _send_gemini_browser_frame(gemini_session: Any, browser_session: Any, *, reason: str) -> None:
    from google.genai import types

    frame = await browser_session.screenshot_jpeg_bytes(quality=74)
    await gemini_session.send_realtime_input(
        video=types.Blob(
            data=frame,
            mimeType="image/jpeg",
        )
    )
    await gemini_session.send_realtime_input(text=f"Fresh browser frame: {reason}")


async def _gemini_wait_for_page(
    *,
    browser_session: Any,
    target_description: str,
    timeout_ms: int,
    min_wait_ms: int = 1200,
    max_candidates: int = 50,
    baseline_signature: tuple[str, str, int, int, int] | None = None,
) -> dict[str, Any]:
    timeout_seconds = max(0.5, min(10.0, timeout_ms / 1000))
    min_wait_seconds = max(0.0, min(timeout_seconds, min_wait_ms / 1000))
    started_at = time.perf_counter()
    polls = 0
    stable_samples = 0
    previous_signature: tuple[str, str, int, int, int] | None = None
    latest_observation: dict[str, Any] = {}
    target_visible = False
    changed_from_baseline = baseline_signature is None

    while time.perf_counter() - started_at < timeout_seconds:
        latest_observation = await _gemini_browser_observation(
            browser_session,
            max_candidates=max_candidates,
        )
        polls += 1
        elapsed_seconds = time.perf_counter() - started_at
        target_visible = _gemini_target_visible(latest_observation, target_description)
        loading_count = int(latest_observation.get("loading_count") or 0)
        signature = _gemini_observation_signature(latest_observation)
        changed_from_baseline = baseline_signature is None or signature != baseline_signature
        if previous_signature == signature:
            stable_samples += 1
        else:
            stable_samples = 0
        previous_signature = signature

        if target_visible and changed_from_baseline and elapsed_seconds >= min_wait_seconds:
            break
        if (
            not target_description
            and loading_count == 0
            and polls >= 3
            and stable_samples >= 1
            and changed_from_baseline
            and elapsed_seconds >= min_wait_seconds
        ):
            break
        await asyncio.sleep(0.45)

    elapsed_ms = round((time.perf_counter() - started_at) * 1000)
    return {
        "ok": True,
        "elapsed_ms": elapsed_ms,
        "polls": polls,
        "stable": stable_samples >= 1,
        "changed_from_baseline": changed_from_baseline,
        "target_visible": target_visible,
        "target_description": target_description or None,
        "loading_count": int(latest_observation.get("loading_count") or 0) if latest_observation else 0,
        "observation": latest_observation,
    }


def _gemini_continuation_prompt(
    *,
    active_goal: str,
    action_history: list[dict[str, Any]],
    observation: dict[str, Any],
    max_actions: int,
) -> str:
    action_lines: list[str] = []
    for index, action in enumerate(action_history[-8:], start=max(1, len(action_history) - 7)):
        action_type = str(action.get("type") or "action")
        rationale = str(action.get("rationale") or "")
        target_id = str(action.get("target_id") or "")
        result = action.get("result") if isinstance(action.get("result"), dict) else {}
        ok = result.get("ok") if isinstance(result, dict) else None
        action_lines.append(
            f"{index}. {action_type}"
            f"{f' target_id={target_id}' if target_id else ''}"
            f"{f' rationale={rationale}' if rationale else ''}"
            f"{f' ok={ok}' if ok is not None else ''}"
        )

    remaining = max(0, max_actions - len(action_history))
    return "\n".join(
        [
            "Continue the active browser task.",
            f"Original user goal: {active_goal}",
            f"Actions completed so far ({len(action_history)}/{max_actions}):",
            "\n".join(action_lines) or "(none)",
            f"Remaining action budget: {remaining}",
            "Latest browser observation after the previous action:",
            _gemini_compact_observation_for_prompt(observation),
            "If the full original goal is complete, call finish_browser_task with a concise explanation of what the user is now seeing.",
            "If the goal is not complete, call exactly one next tool now: wait_for_page if page state is uncertain/loading or expected content has not appeared yet, otherwise act_browser for the next visible action.",
            "If the user asked to reveal a section and it is still not visible, keep scrolling with target_description set to the requested section. Use larger deltas when far away and smaller deltas when near.",
            "Do not stop after a partial step such as only navigating to a view if the user also asked to click an item, open a detail, or scroll.",
        ]
    )


class GeminiLiveNarrationGate:
    def __init__(self, websocket: WebSocket) -> None:
        self.websocket = websocket
        self.pending_continuation: str | None = None
        self.saw_narration_output = False
        self.token = 0
        self.pending_speech_event: asyncio.Event | None = None
        self.pending_playback_event: asyncio.Event | None = None
        self.pending_speech_id: str | None = None
        self.saw_speech_output = False
        self.speech_generation_finished_sent = False
        self.speech_token = 0
        self.fallback_task: asyncio.Task[None] | None = None
        self.lock = asyncio.Lock()
        self.speech_sequence_lock = asyncio.Lock()

    async def speak_then_continue(
        self,
        gemini_session: Any,
        *,
        narration_prompt: str,
        continuation_prompt: str,
    ) -> None:
        speech_id = str(uuid4())
        async with self.lock:
            self.token += 1
            token = self.token
            self.pending_continuation = continuation_prompt
            self.pending_playback_event = asyncio.Event()
            self.pending_speech_id = speech_id
            self.saw_narration_output = False
            self.saw_speech_output = False
            self.speech_generation_finished_sent = False
            if self.fallback_task:
                self.fallback_task.cancel()
            await send_gemini_live_text_turn(gemini_session, narration_prompt)
            self.fallback_task = asyncio.create_task(
                self._fallback_after_missing_completion(gemini_session, token)
            )

    async def speak_and_wait(
        self,
        gemini_session: Any,
        *,
        narration_prompt: str,
        narration_id: str | None = None,
        timeout_seconds: float | None = None,
        playback_timeout_seconds: float | None = None,
        post_wait_seconds: float = 0.35,
    ) -> None:
        async with self.speech_sequence_lock:
            await self._speak_and_wait_once(
                gemini_session,
                narration_prompt=narration_prompt,
                narration_id=narration_id,
                timeout_seconds=timeout_seconds,
                playback_timeout_seconds=playback_timeout_seconds,
                post_wait_seconds=post_wait_seconds,
            )

    async def _speak_and_wait_once(
        self,
        gemini_session: Any,
        *,
        narration_prompt: str,
        narration_id: str | None = None,
        timeout_seconds: float | None = None,
        playback_timeout_seconds: float | None = None,
        post_wait_seconds: float = 0.35,
    ) -> None:
        speech_id = narration_id or str(uuid4())
        async with self.lock:
            self.speech_token += 1
            token = self.speech_token
            generation_event = asyncio.Event()
            playback_event = asyncio.Event()
            self.pending_speech_event = generation_event
            self.pending_playback_event = playback_event
            self.pending_speech_id = speech_id
            self.saw_speech_output = False
            self.speech_generation_finished_sent = False
            await send_gemini_live_text_turn(gemini_session, narration_prompt)

        wait_seconds = timeout_seconds
        if wait_seconds is None:
            wait_seconds = float(os.getenv("GEMINI_LIVE_BACKEND_NARRATION_TIMEOUT_SECONDS", "12"))
        wait_seconds = max(3.0, min(20.0, wait_seconds))
        try:
            await asyncio.wait_for(generation_event.wait(), timeout=wait_seconds)
        except TimeoutError:
            logger.info("Gemini Live speech generation gate timed out after %.1fs", wait_seconds)
            async with self.lock:
                if self.speech_token == token:
                    self.speech_generation_finished_sent = True
            await send_gemini_live_event(
                self.websocket,
                "narration_generation_finished",
                {"narration_id": speech_id, "reason": "generation_timeout"},
            )

        playback_wait_seconds = playback_timeout_seconds
        if playback_wait_seconds is None:
            playback_wait_seconds = float(os.getenv("GEMINI_LIVE_PLAYBACK_ACK_TIMEOUT_SECONDS", "18"))
        playback_wait_seconds = max(2.0, min(30.0, playback_wait_seconds))
        try:
            await asyncio.wait_for(playback_event.wait(), timeout=playback_wait_seconds)
        except TimeoutError:
            logger.info(
                "Gemini Live playback gate timed out after %.1fs for narration_id=%s",
                playback_wait_seconds,
                speech_id,
            )
        finally:
            async with self.lock:
                if self.speech_token == token:
                    self.pending_speech_event = None
                    self.pending_playback_event = None
                    self.pending_speech_id = None
                    self.saw_speech_output = False
                    self.speech_generation_finished_sent = False

        if post_wait_seconds > 0:
            await asyncio.sleep(max(0.0, min(1.5, post_wait_seconds)))

    def current_speech_id(self) -> str | None:
        return self.pending_speech_id

    async def browser_tools_paused(self) -> bool:
        async with self.lock:
            return bool(
                self.pending_continuation
                or self.pending_speech_event
                or self.pending_playback_event
            )

    async def cancel(self, *, reason: str) -> None:
        async with self.lock:
            speech_id = self.pending_speech_id
            if self.fallback_task:
                self.fallback_task.cancel()
            self.fallback_task = None
            if self.pending_speech_event:
                self.pending_speech_event.set()
            if self.pending_playback_event:
                self.pending_playback_event.set()
            self.pending_continuation = None
            self.pending_speech_event = None
            self.pending_playback_event = None
            self.pending_speech_id = None
            self.saw_narration_output = False
            self.saw_speech_output = False
            self.speech_generation_finished_sent = False
            self.token += 1
            self.speech_token += 1
        if speech_id:
            logger.info("Gemini Live narration interrupted: reason=%s narration_id=%s", reason, speech_id)
            await send_gemini_live_event(
                self.websocket,
                "narration_interrupted",
                {"narration_id": speech_id, "reason": reason},
            )

    async def note_playback_finished(self, narration_id: str) -> None:
        async with self.lock:
            if narration_id and narration_id == self.pending_speech_id and self.pending_playback_event:
                self.pending_playback_event.set()
                logger.info("Gemini Live playback gate released: narration_id=%s", narration_id)

    def note_model_output(self) -> None:
        if self.pending_continuation:
            self.saw_narration_output = True
        if self.pending_speech_event:
            self.saw_speech_output = True

    async def note_server_content(self, gemini_session: Any, content: Any) -> None:
        if not self.pending_continuation and not self.pending_speech_event:
            return
        if content.output_transcription and getattr(content.output_transcription, "text", None):
            self.note_model_output()
        model_turn = content.model_turn
        for part in model_turn.parts if model_turn and model_turn.parts else []:
            if part.text or (part.inline_data and part.inline_data.data):
                self.note_model_output()
        turn_finished = (
            getattr(content, "turn_complete", False)
            or getattr(content, "generation_complete", False)
            or getattr(content, "waiting_for_input", False)
        )
        if (
            (self.saw_speech_output or self.saw_narration_output)
            and self.pending_speech_id
            and self.pending_playback_event
            and turn_finished
            and not self.speech_generation_finished_sent
        ):
            self.speech_generation_finished_sent = True
            await send_gemini_live_event(
                self.websocket,
                "narration_generation_finished",
                {"narration_id": self.pending_speech_id, "reason": "turn_complete"},
            )
        if self.saw_speech_output and self.pending_speech_event and turn_finished:
            self.pending_speech_event.set()
        if (
            self.saw_narration_output
            and turn_finished
        ):
            await self.release(gemini_session, reason="narration_turn_complete")

    async def release(self, gemini_session: Any, *, reason: str) -> None:
        async with self.lock:
            continuation_prompt = self.pending_continuation
            if not continuation_prompt:
                return
            self.pending_continuation = None
            self.saw_narration_output = False
            playback_event = self.pending_playback_event
            speech_id = self.pending_speech_id
            current_task = asyncio.current_task()
            if self.fallback_task and self.fallback_task is not current_task:
                self.fallback_task.cancel()
            self.fallback_task = None
        logger.info("Gemini Live narration gate released: reason=%s", reason)
        if playback_event and speech_id:
            playback_wait_seconds = float(os.getenv("GEMINI_LIVE_PLAYBACK_ACK_TIMEOUT_SECONDS", "18"))
            playback_wait_seconds = max(2.0, min(30.0, playback_wait_seconds))
            try:
                await asyncio.wait_for(playback_event.wait(), timeout=playback_wait_seconds)
            except TimeoutError:
                logger.info(
                    "Gemini Live playback gate timed out after %.1fs for narration_id=%s before continuation",
                    playback_wait_seconds,
                    speech_id,
                )
            async with self.lock:
                if self.pending_speech_id != speech_id:
                    logger.info("Gemini Live narration continuation skipped after interruption: narration_id=%s", speech_id)
                    return
                self.pending_playback_event = None
                self.pending_speech_id = None
                self.saw_speech_output = False
                self.speech_generation_finished_sent = False
        await send_gemini_live_event(
            self.websocket,
            "status",
            {
                "kind": "working",
                "phase": "planning_next_step",
                "message": "Narration finished; deciding the next browser step.",
            },
        )
        await send_gemini_live_text_turn(gemini_session, continuation_prompt)

    async def _fallback_after_missing_completion(self, gemini_session: Any, token: int) -> None:
        timeout_seconds = float(os.getenv("GEMINI_LIVE_NARRATION_GATE_TIMEOUT_SECONDS", "10"))
        await asyncio.sleep(max(5.0, min(18.0, timeout_seconds)))
        if token != self.token or not self.pending_continuation:
            return
        await self.release(
            gemini_session,
            reason="narration_gate_timeout_after_output" if self.saw_narration_output else "narration_gate_timeout_no_output",
        )


async def handle_gemini_browser_tool_call(
    *,
    websocket: WebSocket,
    gemini_session: Any,
    browser_session: Any,
    function_call: Any,
    active_goal: str,
    action_history: list[dict[str, Any]],
    max_actions: int,
    narration_gate: GeminiLiveNarrationGate | None = None,
) -> None:
    from google.genai import types

    name = str(function_call.name or "")
    args = function_call.args if isinstance(function_call.args, dict) else {}
    response: dict[str, Any]

    continuation_prompt: str | None = None
    continuation_delay_seconds = 0.0
    narration_prompt: str | None = None
    logger.info(
        "Gemini Live tool call: name=%s args=%s active_goal=%s actions=%s/%s",
        name,
        json.dumps(args, default=str)[:1000],
        active_goal[:160],
        len(action_history),
        max_actions,
    )

    if name == "observe_browser":
        reason = str(args.get("reason") or "The model requested a fresh browser observation.")
        max_candidates = int(args.get("max_candidates") or 40)
        max_candidates = max(1, min(60, max_candidates))
        await send_gemini_live_event(
            websocket,
            "status",
            {"kind": "working", "phase": "observing", "message": reason},
        )
        observation = await _gemini_browser_observation(browser_session, max_candidates=max_candidates)
        response = {"ok": True, "observation": observation}
        if active_goal and len(action_history) < max_actions:
            continuation_prompt = _gemini_continuation_prompt(
                active_goal=active_goal,
                action_history=action_history,
                observation=observation,
                max_actions=max_actions,
            )
            continuation_prompt = "\n".join(
                [
                    "You have only observed the browser so far for this user request.",
                    "Do not wait for another user message before choosing the next step.",
                    (
                        "Continue now with exactly one next step: call act_browser or wait_for_page if the product "
                        "needs to change, or call finish_browser_task if the current screen already satisfies the request."
                    ),
                    continuation_prompt,
                ]
            )
            # Gemini Live can occasionally ignore a same-tick text nudge sent
            # immediately after a tool response. A short delay makes the
            # observe -> act continuation reliable without slowing actions.
            continuation_delay_seconds = float(
                os.getenv("GEMINI_LIVE_OBSERVE_CONTINUATION_DELAY_SECONDS", "0.9")
            )
    elif name == "wait_for_page":
        reason = str(args.get("reason") or "Waiting for the page to finish loading.")
        target_description = str(args.get("target_description") or "").strip()
        timeout_ms = max(500, min(10000, int(args.get("timeout_ms") or 6000)))
        await send_gemini_live_event(
            websocket,
            "status",
            {
                "kind": "working",
                "phase": "waiting",
                "message": reason,
                "target_description": target_description or None,
                "timeout_ms": timeout_ms,
            },
        )
        response = await _gemini_wait_for_page(
            browser_session=browser_session,
            target_description=target_description,
            timeout_ms=timeout_ms,
        )
        logger.info(
            "Gemini Live wait_for_page result: elapsed_ms=%s polls=%s stable=%s changed=%s target_visible=%s loading_count=%s",
            response.get("elapsed_ms"),
            response.get("polls"),
            response.get("stable"),
            response.get("changed_from_baseline"),
            response.get("target_visible"),
            response.get("loading_count"),
        )
        await send_gemini_live_event(
            websocket,
            "status",
            {
                "kind": "working",
                "phase": "waiting",
                "message": (
                    f"Waited {response['elapsed_ms']}ms; "
                    f"{'target is visible' if response['target_visible'] else 'using latest page state'}."
                ),
                "target_visible": response["target_visible"],
                "stable": response["stable"],
                "changed_from_baseline": response["changed_from_baseline"],
                "polls": response["polls"],
            },
        )
        if active_goal:
            continuation_prompt = _gemini_continuation_prompt(
                active_goal=active_goal,
                action_history=action_history,
                observation=response["observation"],
                max_actions=max_actions,
            )
    elif name == "act_browser":
        action_type = str(args.get("type") or "")
        rationale = str(args.get("rationale") or "Gemini is controlling the browser.")
        observation = await _gemini_browser_observation(browser_session, max_candidates=60)
        target_id = str(args.get("target_id") or "").strip()
        target = next(
            (
                candidate
                for candidate in observation["interactive_elements"]
                if candidate.get("element_id") == target_id
            ),
            None,
        )
        target_center = _candidate_center(target) if target else None
        center = {
            "x": round(int(browser_session.width) / 2),
            "y": round(int(browser_session.height) / 2),
        }
        x = target_center["x"] if target_center else int(args.get("x") or center["x"])
        y = target_center["y"] if target_center else int(args.get("y") or center["y"])
        target_description = str(args.get("target_description") or "").strip()
        default_scroll_delta = max(900, min(1600, round(int(browser_session.height) * 0.82)))
        delta_y = max(-8000, min(8000, int(args.get("delta_y") or default_scroll_delta)))
        await send_gemini_live_event(
            websocket,
            "action_started",
            {
                "phase": "acting",
                "type": action_type,
                "x": x,
                "y": y,
                "target_id": target_id or None,
                "target": target,
                "target_description": target_description or None,
                "rationale": rationale,
            },
        )
        if target:
            await send_gemini_live_event(
                websocket,
                "browser_cursor",
                {
                    "x": x,
                    "y": y,
                    "target_id": target_id,
                    "target": target,
                    "label": target.get("text") or target.get("aria_label") or target_description or rationale,
                },
            )
        if action_type == "click":
            result = await browser_session.smart_click(x, y)
        elif action_type == "hover":
            result = await browser_session.hover(x, y)
        elif action_type == "scroll":
            result = await browser_session.scroll(
                x,
                y,
                delta_y,
                target_description=target_description or None,
            )
        elif action_type == "key":
            result = await browser_session.key(str(args.get("key") or ""), args.get("text"))
        else:
            result = {"ok": False, "error": f"Unsupported action type: {action_type}"}
        wait_result: dict[str, Any] | None = None
        if action_type in {"click", "scroll", "key"}:
            wait_timeout_ms = 5200 if action_type == "click" else 2600 if action_type == "scroll" else 3200
            baseline_signature = _gemini_observation_signature(observation)
            await send_gemini_live_event(
                websocket,
                "status",
                {
                    "kind": "working",
                    "phase": "waiting",
                    "message": "Waiting for the page to settle after the browser action.",
                    "target_description": target_description or None,
                    "timeout_ms": wait_timeout_ms,
                },
            )
            wait_result = await _gemini_wait_for_page(
                browser_session=browser_session,
                target_description=target_description,
                timeout_ms=wait_timeout_ms,
                min_wait_ms=1400 if action_type == "click" else 900,
                max_candidates=40,
                baseline_signature=baseline_signature,
            )
            logger.info(
                "Gemini Live post-action wait: action=%s elapsed_ms=%s polls=%s stable=%s changed=%s target_visible=%s loading_count=%s",
                action_type,
                wait_result.get("elapsed_ms"),
                wait_result.get("polls"),
                wait_result.get("stable"),
                wait_result.get("changed_from_baseline"),
                wait_result.get("target_visible"),
                wait_result.get("loading_count"),
            )
            post_observation = wait_result["observation"]
        else:
            post_observation = await _gemini_browser_observation(browser_session, max_candidates=40)
        await send_gemini_live_event(
            websocket,
            "action_completed",
            {
                "phase": "acting",
                "type": action_type,
                "x": x,
                "y": y,
                "target_id": target_id or None,
                "target_description": target_description or None,
                "result": result,
                "wait": {
                    "elapsed_ms": wait_result.get("elapsed_ms"),
                    "polls": wait_result.get("polls"),
                    "stable": wait_result.get("stable"),
                    "target_visible": wait_result.get("target_visible"),
                    "loading_count": wait_result.get("loading_count"),
                } if wait_result else None,
            },
        )
        response = {
            "ok": bool(result.get("ok", True)) if isinstance(result, dict) else True,
            "action": {
                "type": action_type,
                "x": x,
                "y": y,
                "target_id": target_id or None,
                "target_description": target_description or None,
                "rationale": rationale,
                "resolved_target": target,
            },
            "result": result,
            "wait": wait_result,
            "observation": post_observation,
        }
        action_history.append(
            {
                "type": action_type,
                "x": x,
                "y": y,
                "target_id": target_id or None,
                "target_description": target_description or None,
                "rationale": rationale,
                "result": result,
            }
        )
        if active_goal and len(action_history) < max_actions:
            continuation_prompt = _gemini_continuation_prompt(
                active_goal=active_goal,
                action_history=action_history,
                observation=post_observation,
                max_actions=max_actions,
            )
            narration_prompt = "\n".join(
                [
                    INTERNAL_NARRATION_DIRECTIVE_GUARD,
                    "You are guiding a live product demo like a concise account executive.",
                    "Speak one short transition sentence about the browser action you just completed and why it helps the user's request.",
                    "This must be audible narration before the next browser action, not text-only planning.",
                    "Do not call any browser tools in this response.",
                    f"Completed action: {rationale}",
                    f"Original user goal: {active_goal}",
                    "Keep the spoken sentence under 14 words.",
                ]
            )
        elif active_goal:
            continuation_prompt = "\n".join(
                [
                    "The active browser task has reached its action budget.",
                    f"Original user goal: {active_goal}",
                    "Call finish_browser_task now with status completed if the latest state satisfies the goal, otherwise status blocked and explain what remains.",
                ]
            )
    elif name == "move_demo_cursor":
        rationale = str(args.get("rationale") or "Pointing out a relevant part of the product.")
        label = str(args.get("label") or "").strip()
        target_id = str(args.get("target_id") or "").strip()
        observation = await _gemini_browser_observation(browser_session, max_candidates=60)
        target = next(
            (
                candidate
                for candidate in observation["interactive_elements"]
                if candidate.get("element_id") == target_id
            ),
            None,
        )
        center = _candidate_center(target) if target else None
        x = center["x"] if center else int(args.get("x") or round(int(browser_session.width) / 2))
        y = center["y"] if center else int(args.get("y") or round(int(browser_session.height) / 2))
        await send_gemini_live_event(
            websocket,
            "browser_cursor",
            {
                "x": x,
                "y": y,
                "target_id": target_id or None,
                "target": target,
                "label": label or (target or {}).get("text") or (target or {}).get("aria_label") or rationale,
                "rationale": rationale,
            },
        )
        response = {
            "ok": True,
            "cursor": {
                "x": x,
                "y": y,
                "target_id": target_id or None,
                "target": target,
                "label": label or None,
                "rationale": rationale,
            },
            "observation": observation,
        }
        narration_prompt = "\n".join(
            [
                INTERNAL_NARRATION_DIRECTIVE_GUARD,
                "You just moved the visible demo cursor in the shared browser.",
                "Briefly explain why it matters in the demo. Use one concise sentence.",
                f"Cursor target: {label or target_id or 'screen area'}",
                f"Reason: {rationale}",
            ]
        )
    elif name == "finish_browser_task":
        summary = str(args.get("summary") or "Gemini finished the browser task.")
        task_status = str(args.get("status") or "completed")
        await send_gemini_live_event(
            websocket,
            "task_finished",
            {"phase": "wrapping_up", "status": task_status, "summary": summary},
        )
        action_history.clear()
        response = {"ok": True, "status": task_status, "summary": summary}
        narration_prompt = "\n".join(
            [
                INTERNAL_NARRATION_DIRECTIVE_GUARD,
                "Speak this completed product demo result to the user now.",
                "Sound like a sharp account executive wrapping a live demo step.",
                "Use one or two concise sentences. Do not call another browser tool unless the user asks for a next step.",
                f"Task status: {task_status}",
                f"Summary to speak: {summary}",
            ]
        )
    else:
        response = {"ok": False, "error": f"Unknown tool: {name}"}

    await gemini_session.send_tool_response(
        function_responses=types.FunctionResponse(
            id=function_call.id,
            name=name,
            response=response,
        )
    )
    if narration_prompt and continuation_prompt and narration_gate:
        await narration_gate.speak_then_continue(
            gemini_session,
            narration_prompt=narration_prompt,
            continuation_prompt=continuation_prompt,
        )
        return
    if narration_prompt:
        await send_gemini_live_text_turn(gemini_session, narration_prompt)
    if continuation_prompt:
        if narration_prompt:
            async def _continue_after_narration() -> None:
                delay_seconds = float(os.getenv("GEMINI_LIVE_NARRATION_GATE_TIMEOUT_SECONDS", "10"))
                await asyncio.sleep(max(5.0, min(18.0, delay_seconds)))
                with contextlib.suppress(Exception):
                    await send_gemini_live_text_turn(gemini_session, continuation_prompt)

            asyncio.create_task(_continue_after_narration())
        else:
            if continuation_delay_seconds > 0:
                await asyncio.sleep(max(0.05, min(2.0, continuation_delay_seconds)))
            logger.info(
                "Gemini Live continuation prompt: tool=%s delay_seconds=%.2f active_goal=%s actions=%s/%s",
                name,
                continuation_delay_seconds,
                active_goal[:160],
                len(action_history),
                max_actions,
            )
            await send_gemini_live_text_turn(gemini_session, continuation_prompt)
