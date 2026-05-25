from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Awaitable, Callable, Optional

from fastapi import WebSocket
from loguru import logger
from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    EndFrame,
    Frame,
    FunctionCallInProgressFrame,
    FunctionCallResultFrame,
    InputTextRawFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    MetricsFrame,
    TextFrame,
    TranscriptionFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.metrics.metrics import (
    LLMUsageMetricsData,
    ProcessingMetricsData,
    TTFBMetricsData,
    TTSUsageMetricsData,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from db.postgres.postgres_session import get_postgres_session
from db.repositories.session_transcript_repository import SessionTranscriptRepository
from db.repositories.session_widget_event_repository import SessionWidgetEventRepository
from voice_pipeline.audio.playlist_frames import PlaylistNarrationFrame
from voice_pipeline.conversation_control import (
    CONVERSATION_CONTROL_MODE_DIRECTIVE,
    CONVERSATION_CONTROL_MODE_EXPLORATORY,
    DEFAULT_CONVERSATION_CONTROL_MODE,
    normalize_conversation_control_mode,
)
from voice_pipeline.core.models import PhoneCallSession

from .helpers import (
    _PLAYLIST_SEGMENT_CONTEXT_METADATA_KEY,
    _PLAYLIST_SEGMENT_LABEL_METADATA_KEY,
    _append_bounded_history,
    _build_messages_append_frame,
    _dispatch_callback,
    _fallback_nonfinal_playlist_narration,
    _strip_playlist_narration_prefix,
    _strip_playlist_prompt_scaffolding,
    _strip_tool_call_tokens,
    _strip_trailing_follow_up_question,
)


NOISE_PREFIXES = ("-", "...", "—", "–")


def _summarize_company_prompt_body(prompt_body: str) -> str:
    """Extract a short plain-text summary from the editable company block."""
    for raw_line in (prompt_body or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("- ") or line.startswith("* "):
            line = line[2:].strip()
        if line.startswith("**") and line.endswith("**") and len(line) > 4:
            continue
        return line[:240]
    return ""


class _TranscriptNoiseFilter(FrameProcessor):
    """Filter out transcriptions that start with noise artifacts."""

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, TranscriptionFrame):
            text = frame.text.strip()
            if any(text.startswith(prefix) for prefix in NOISE_PREFIXES):
                logger.info("[NoiseFilter] Discarding: '{}'", text)
                return

        await self.push_frame(frame, direction)


class _TextInputFrameAdapter(FrameProcessor):
    """Convert text chat frames into a VAD-like speaking sequence."""

    FRAME_DELAY_SECONDS = 0.01

    async def _emit_text_as_speech(
        self,
        *,
        text: str,
        user_id: str,
        direction: FrameDirection,
    ) -> None:
        await self.push_frame(InterruptionFrame(), direction)
        await asyncio.sleep(self.FRAME_DELAY_SECONDS)

        await self.push_frame(UserStartedSpeakingFrame(), direction)
        await asyncio.sleep(self.FRAME_DELAY_SECONDS)

        await self.push_frame(
            TranscriptionFrame(text=text, user_id=user_id, timestamp=""),
            direction,
        )
        await asyncio.sleep(self.FRAME_DELAY_SECONDS)

        await self.push_frame(UserStoppedSpeakingFrame(), direction)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, InputTextRawFrame):
            text = frame.text if hasattr(frame, "text") else None
            if text and text.strip():
                stripped = text.strip()

                if stripped in {
                    "[USER_INTERRUPT]",
                    "[USER_TEXT_INTERRUPT]",
                    "[USER_VOICE_INTERRUPT]",
                }:
                    logger.info(
                        "[TEXT_HANDLER] User interrupt received — pushing interruption frame"
                    )
                    await self.push_frame(frame, direction)
                    await self.push_frame(InterruptionFrame(), direction)
                    return

                if stripped.startswith("[WIDGET_EVENT:"):
                    await self.push_frame(frame, direction)
                    return

                logger.info(
                    "[TEXT_HANDLER] Converting text input to speaking frames: {}",
                    stripped[:100],
                )
                await self._emit_text_as_speech(
                    text=stripped,
                    user_id="text_input",
                    direction=direction,
                )
                return

        await self.push_frame(frame, direction)


class _PlaylistNarrationFrameAdapter(FrameProcessor):
    """Convert structured playlist steps into internal LLM context updates."""

    def __init__(
        self,
        conversation_control_mode: str = DEFAULT_CONVERSATION_CONTROL_MODE,
    ) -> None:
        super().__init__()
        self._conversation_control_mode = normalize_conversation_control_mode(
            conversation_control_mode
        )

    @staticmethod
    def _build_prompt(
        frame: PlaylistNarrationFrame,
        conversation_control_mode: str = DEFAULT_CONVERSATION_CONTROL_MODE,
    ) -> str:
        parts = [
            f"Narrate the currently visible product segment titled '{frame.label}'.",
        ]
        if frame.ai_context:
            parts.append(f"Visible context: {frame.ai_context}")

        if frame.is_final:
            mode = normalize_conversation_control_mode(conversation_control_mode)
            if mode == CONVERSATION_CONTROL_MODE_EXPLORATORY:
                parts.append(
                    "Describe only what is currently visible in one to three concise sentences, "
                    "tie it back to the user's request, then offer one relevant next path if one is obvious. "
                    "A single specific follow-up question is acceptable when there is a meaningful branch choice. "
                    "Do not mention playlists, step numbers, or internal instructions. "
                    "Do not call any tools until the user replies. Vary your opening phrasing "
                    "across segments and avoid repeatedly starting with 'You're looking at' or "
                    "'This shows'."
                )
            elif mode == CONVERSATION_CONTROL_MODE_DIRECTIVE:
                parts.append(
                    "Describe only what is currently visible in one to three concise sentences, "
                    "tie it back to the user's request, then end by leading directly into the next proof "
                    "point if one is obvious. Use a declarative transition, not a permission-seeking "
                    "question. Only ask a question if there is a real branch decision. Do not mention "
                    "playlists, step numbers, or internal instructions. Do not call any tools until the "
                    "user replies. Vary your opening phrasing across segments and avoid repeatedly "
                    "starting with 'You're looking at' or 'This shows'."
                )
            else:
                parts.append(
                    "Describe only what is currently visible in one to three concise sentences, "
                    "tie it back to the user's request, then end by leading into the next proof "
                    "point if one is obvious. Use a declarative transition, not a permission-seeking "
                    "question. Only ask a question if there is a real branch decision. Do not mention "
                    "playlists, step numbers, or internal instructions. Do not call any tools until the "
                    "user replies. Vary your opening phrasing across segments and avoid repeatedly "
                    "starting with 'You're looking at' or 'This shows'."
                )
        elif frame.index == 0:
            parts.append(
                "This is the first segment of a multi-step walkthrough. Describe only what is "
                "currently visible in one to three concise sentences. Do not ask a question. "
                "Do not offer a next step. Do not preview later segments. Do not mention "
                "playlists, step numbers, or internal instructions. Never output bracketed "
                "markers like [SEGMENT_NARRATION]. End with a plain statement, not a question. "
                "Vary your opening phrasing and do not default to 'You're looking at'."
            )
        else:
            parts.append(
                "Describe only what is currently visible in one to three concise sentences. "
                "Do not ask a question. Do not offer a next step. Do not mention playlists, "
                "step numbers, or internal instructions. Never output bracketed markers like "
                "[SEGMENT_NARRATION]. End with a plain statement, not a question. Vary your "
                "opening phrasing and do not default to 'You're looking at'."
            )
        return " ".join(parts)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, PlaylistNarrationFrame):
            logger.info(
                "[PLAYLIST_NARRATION] Step {}/{} '{}'",
                frame.narration_index,
                frame.total,
                frame.label,
            )
            await self.push_frame(
                _build_messages_append_frame(
                    messages=[{
                        "role": "user",
                        "content": self._build_prompt(
                            frame,
                            conversation_control_mode=self._conversation_control_mode,
                        ),
                    }],
                    run_llm=True,
                ),
                direction,
            )
            return

        await self.push_frame(frame, direction)


class _ContentToolTextGate(FrameProcessor):
    """Drop LLM preamble text that arrives before a content-tool call."""

    CONTENT_TOOLS = frozenset(
        {
            "fetch_video_segment",
            "show_documentation",
            "show_presentation_slide",
        }
    )
    HOLDBACK_SECONDS = 8.0
    RESPONSE_END_GRACE_SECONDS = 0.5

    def __init__(self) -> None:
        super().__init__()
        self._buffer: list[tuple[Frame, FrameDirection]] = []
        self._deferred_end_frame: tuple[Frame, FrameDirection] | None = None
        self._holding = False
        self._suppressing = False
        self._content_tool_call_active = False
        self._new_response_started_during_content_tool = False
        self._flush_task: asyncio.Task | None = None

    async def _cancel_flush(self) -> None:
        if self._flush_task and not self._flush_task.done():
            self._flush_task.cancel()
            try:
                await self._flush_task
            except asyncio.CancelledError:
                pass
        self._flush_task = None

    async def _schedule_flush(self, delay: float | None = None) -> None:
        await self._cancel_flush()
        self._flush_task = asyncio.create_task(
            self._delayed_flush(delay if delay is not None else self.HOLDBACK_SECONDS)
        )

    async def _delayed_flush(self, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            if self._suppressing:
                return
            await self._release_buffer()
        except asyncio.CancelledError:
            raise

    async def _release_buffer(self) -> None:
        if self._buffer and not self._suppressing:
            count = len(self._buffer)
            logger.debug(
                "[ContentToolTextGate] Releasing {} buffered frame(s) to TTS",
                count,
            )
            frames = self._buffer
            self._buffer = []
            self._holding = False
            for buffered_frame, buffered_direction in frames:
                await self.push_frame(buffered_frame, buffered_direction)

        if self._deferred_end_frame:
            end_frame, end_direction = self._deferred_end_frame
            self._deferred_end_frame = None
            self._holding = False
            self._suppressing = False
            await self.push_frame(end_frame, end_direction)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, LLMFullResponseStartFrame):
            await self._cancel_flush()
            self._buffer = []
            self._deferred_end_frame = None
            if self._content_tool_call_active:
                self._new_response_started_during_content_tool = True
            self._holding = True
            self._suppressing = False
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, FunctionCallInProgressFrame):
            if frame.function_name in self.CONTENT_TOOLS:
                self._content_tool_call_active = True
                self._new_response_started_during_content_tool = False
                dropped = len(self._buffer)
                if dropped:
                    dropped_text = " ".join(
                        getattr(buffered_frame, "text", "")[:60]
                        for buffered_frame, _ in self._buffer
                    )
                    logger.debug(
                        "[ContentToolTextGate] Dropping {} buffered text frame(s) before {}: '{}'",
                        dropped,
                        frame.function_name,
                        dropped_text,
                    )
                self._buffer = []
                self._holding = False
                self._suppressing = True
                await self._cancel_flush()
                if self._deferred_end_frame:
                    logger.debug(
                        "[ContentToolTextGate] Dropping deferred LLMFullResponseEndFrame"
                    )
                    self._deferred_end_frame = None
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, FunctionCallResultFrame):
            release_buffer_after_result = False
            if frame.function_name in self.CONTENT_TOOLS:
                result = getattr(frame, "result", None)
                is_playlist_control_result = (
                    frame.function_name == "fetch_video_segment"
                    and isinstance(result, dict)
                    and bool(result.get("playlist") or result.get("guard_active"))
                )
                release_buffer_after_result = (
                    is_playlist_control_result
                    and self._new_response_started_during_content_tool
                    and bool(self._buffer or self._deferred_end_frame)
                )
                should_keep_suppressed = (
                    is_playlist_control_result
                    and not self._new_response_started_during_content_tool
                )
                self._holding = False
                if should_keep_suppressed:
                    self._suppressing = True
                    logger.debug(
                        "[ContentToolTextGate] Tool {} result — keeping gate closed for playlist control",
                        frame.function_name,
                    )
                else:
                    self._suppressing = False
                    logger.debug(
                        "[ContentToolTextGate] Tool {} result — gate open for narration",
                        frame.function_name,
                    )
                    if release_buffer_after_result:
                        logger.debug(
                            "[ContentToolTextGate] Releasing buffered narration after late {} result",
                            frame.function_name,
                        )
                        await self._cancel_flush()
                self._content_tool_call_active = False
                self._new_response_started_during_content_tool = False
            await self.push_frame(frame, direction)
            if release_buffer_after_result:
                await self._release_buffer()
            return

        if isinstance(frame, (LLMTextFrame, TextFrame)):
            if self._suppressing:
                logger.debug(
                    "[ContentToolTextGate] Suppressed mid-tool text: {}",
                    getattr(frame, "text", "")[:80],
                )
                return

            if self._holding:
                self._buffer.append((frame, direction))
                if not self._flush_task or self._flush_task.done():
                    await self._schedule_flush()
                return

        if isinstance(frame, LLMFullResponseEndFrame):
            if self._buffer:
                await self._cancel_flush()
                self._deferred_end_frame = (frame, direction)
                await self._schedule_flush(self.RESPONSE_END_GRACE_SECONDS)
                logger.debug(
                    "[ContentToolTextGate] Deferring response-end flush ({}ms grace, {} buffered)",
                    int(self.RESPONSE_END_GRACE_SECONDS * 1000),
                    len(self._buffer),
                )
                return
            self._holding = False
            self._suppressing = False
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, InterruptionFrame):
            await self._cancel_flush()
            self._buffer = []
            self._deferred_end_frame = None
            self._holding = False
            self._suppressing = False
            self._content_tool_call_active = False
            self._new_response_started_during_content_tool = False
            await self.push_frame(frame, direction)
            return

        await self.push_frame(frame, direction)


class _PlaylistNarrationQuestionGuard(FrameProcessor):
    """Strip stray follow-up questions from non-final playlist narration."""

    def __init__(self, session: PhoneCallSession) -> None:
        super().__init__()
        self._session = session
        self._buffering_response = False
        self._buffer: list[tuple[Frame, FrameDirection]] = []

    def _should_buffer_response(self) -> bool:
        playlist = self._session.active_playlist
        if not playlist:
            return False
        narrated_count = getattr(playlist, "narrated_count", 0) or 0
        total = getattr(playlist, "total", 0) or 0
        return 0 < narrated_count <= total

    def _is_final_playlist_segment(self) -> bool:
        playlist = self._session.active_playlist
        if not playlist:
            return False
        narrated_count = getattr(playlist, "narrated_count", 0) or 0
        total = getattr(playlist, "total", 0) or 0
        return total > 0 and narrated_count >= total

    async def _flush_buffer(self) -> None:
        if not self._buffer:
            return

        original_text = "".join(
            getattr(frame, "text", "")
            for frame, _ in self._buffer
            if getattr(frame, "text", "")
        ).strip()
        prefix_stripped_text = _strip_playlist_narration_prefix(original_text)
        scaffolding_stripped_text = _strip_playlist_prompt_scaffolding(
            prefix_stripped_text,
            self._session,
        )
        is_final_segment = self._is_final_playlist_segment()
        sanitized_text = (
            scaffolding_stripped_text
            if is_final_segment
            else _strip_trailing_follow_up_question(scaffolding_stripped_text)
        )

        if sanitized_text:
            frame_cls = self._buffer[0][0].__class__
            if prefix_stripped_text != original_text:
                logger.info(
                    "[PLAYLIST_NARRATION] Stripped leaked playlist marker from narration"
                )
            if scaffolding_stripped_text != prefix_stripped_text:
                logger.info(
                    "[PLAYLIST_NARRATION] Stripped leaked playlist prompt scaffolding from narration"
                )
            if not is_final_segment and sanitized_text != scaffolding_stripped_text:
                logger.info(
                    "[PLAYLIST_NARRATION] Stripped trailing follow-up question from non-final segment"
                )
            await self.push_frame(frame_cls(text=sanitized_text), self._buffer[0][1])
        elif not is_final_segment and scaffolding_stripped_text and "?" in scaffolding_stripped_text:
            frame_cls = self._buffer[0][0].__class__
            fallback_text = _fallback_nonfinal_playlist_narration(self._session)
            logger.info(
                "[PLAYLIST_NARRATION] Replaced question-only non-final narration with fallback"
            )
            await self.push_frame(frame_cls(text=fallback_text), self._buffer[0][1])
        else:
            for buffered_frame, buffered_direction in self._buffer:
                await self.push_frame(buffered_frame, buffered_direction)

        self._buffer = []

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, InterruptionFrame):
            self._buffer = []
            self._buffering_response = False
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, LLMFullResponseStartFrame):
            self._buffer = []
            self._buffering_response = self._should_buffer_response()
            await self.push_frame(frame, direction)
            return

        if self._buffering_response and isinstance(frame, (LLMTextFrame, TextFrame)):
            self._buffer.append((frame, direction))
            return

        if self._buffering_response and isinstance(frame, LLMFullResponseEndFrame):
            await self._flush_buffer()
            self._buffering_response = False
            await self.push_frame(frame, direction)
            return

        await self.push_frame(frame, direction)


class _TextStreamer(FrameProcessor):
    """Capture text output from the LLM and stream it to the browser."""

    def __init__(
        self,
        websocket: WebSocket,
        mode: str,
        session: PhoneCallSession,
        on_response_complete=None,
        on_llm_start=None,
    ) -> None:
        super().__init__()
        self._websocket = websocket
        self._mode = mode
        self._session = session
        self._current_response_text = ""
        self._response_history: list[str] = []
        self._on_response_complete = on_response_complete
        self._on_llm_start = on_llm_start

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, InterruptionFrame):
            logger.debug(
                "[TextStreamer] Interruption detected - clearing accumulated text"
            )
            self._current_response_text = ""
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, LLMFullResponseStartFrame):
            self._current_response_text = ""
            if self._on_llm_start:
                self._on_llm_start()

            if self._mode == "browser":
                try:
                    await self._websocket.send_json(
                        {
                            "type": "llm_generation_start",
                            "timestamp": asyncio.get_event_loop().time(),
                        }
                    )
                except Exception as exc:
                    logger.debug(
                        "Failed to send llm_generation_start to browser: {}",
                        exc,
                    )
            else:
                logger.debug("[phone][llm_generation_start]")
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, LLMFullResponseEndFrame):
            if self._current_response_text.strip():
                response_text = self._current_response_text.strip()
                await self._persist_assistant_transcript(response_text)
                _append_bounded_history(
                    self._response_history,
                    response_text,
                    max_entries=10,
                )
                if self._on_response_complete:
                    self._on_response_complete(response_text)

            if self._mode == "browser":
                try:
                    await self._websocket.send_json(
                        {
                            "type": "llm_generation_end",
                            "timestamp": asyncio.get_event_loop().time(),
                        }
                    )
                except Exception as exc:
                    logger.debug(
                        "Failed to send llm_generation_end to browser: {}",
                        exc,
                    )
            else:
                logger.debug("[phone][llm_generation_end]")
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, TTSTextFrame):
            text = frame.text if hasattr(frame, "text") else None
            if text:
                text = _strip_tool_call_tokens(text)
                if not text:
                    return

                # Replace the frame so downstream processors (e.g. context
                # aggregator) never see the raw tool-call tokens.
                if text != frame.text:
                    includes_inter_frame_spaces = bool(
                        getattr(frame, "includes_inter_frame_spaces", False)
                    )
                    response_id = getattr(frame, "response_id", None)
                    frame = TTSTextFrame(
                        text=text,
                        aggregated_by=getattr(frame, "aggregated_by", "chunk"),
                        context_id=getattr(frame, "context_id", None),
                    )
                    frame.includes_inter_frame_spaces = includes_inter_frame_spaces
                    if response_id:
                        frame.response_id = response_id
                includes_inter_frame_spaces = bool(
                    getattr(frame, "includes_inter_frame_spaces", False)
                )
                frame.append_to_context = False

                if includes_inter_frame_spaces:
                    self._current_response_text += text
                elif (
                    self._current_response_text
                    and not self._current_response_text[-1].isspace()
                    and not text[0].isspace()
                ):
                    self._current_response_text += " " + text
                else:
                    self._current_response_text += text

                if self._mode == "browser":
                    try:
                        display_text = (
                            text.replace("\r\n", " ")
                            .replace("\n", " ")
                            .replace("\r", " ")
                        )
                        if (
                            not includes_inter_frame_spaces
                            and display_text
                            and not display_text[-1].isspace()
                        ):
                            display_text = display_text + " "

                        message = {
                            "type": "tts_text",
                            "text": display_text,
                            "timestamp": asyncio.get_event_loop().time(),
                        }
                        response_id = getattr(frame, "response_id", None)
                        if response_id:
                            message["responseId"] = response_id
                        await self._websocket.send_json(message)
                    except Exception as exc:
                        logger.debug(
                            "Failed to send tts_text frame to browser: {}",
                            exc,
                        )
                else:
                    logger.debug("[phone][tts_text] {}", text)

        elif isinstance(frame, LLMTextFrame):
            text = frame.text if hasattr(frame, "text") else None
            if text and self._mode != "browser":
                logger.debug("[phone][llm_text_filtered] {}", text)
        elif isinstance(frame, TextFrame):
            text = frame.text if hasattr(frame, "text") else None
            if text and self._mode != "browser":
                logger.debug("[phone][text_filtered] {}", text)

        await self.push_frame(frame, direction)

    async def _persist_assistant_transcript(self, text: str) -> None:
        if not self._session.session_recording_id:
            logger.warning(
                "Cannot persist assistant transcript - no session_recording_id available. Text preview: '{}...'",
                text[:50],
            )
            return

        try:
            async with get_postgres_session() as db_session:
                repo = SessionTranscriptRepository(db_session)
                transcript_data = {
                    "speaker": "copilot",
                    "text": text,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "has_snapshot": False,
                }

                await repo.add_transcript_entry(
                    session_id=str(self._session.session_recording_id),
                    transcript_data=transcript_data,
                )
                await db_session.commit()

                logger.info(
                    "✓ Persisted assistant transcript for session {} (length={} chars)",
                    self._session.session_recording_id,
                    len(text),
                )

        except Exception as exc:
            error_msg = str(exc).lower()
            if "connection was closed" in error_msg or "connection is closed" in error_msg:
                logger.debug(
                    "Transcript persistence interrupted by shutdown - this is normal"
                )
            else:
                logger.error(
                    "Failed to persist assistant transcript: {}",
                    exc,
                    exc_info=True,
                )


class _MetricsCollector(FrameProcessor):
    """Collect metrics emitted by the Pipecat pipeline."""

    def __init__(
        self,
        *,
        on_llm_usage: Callable[[int, int], Awaitable[None] | None],
        on_ttfb: Callable[[str, float], Awaitable[None] | None],
        on_processing: Callable[[str, float], Awaitable[None] | None],
        on_tts_usage: Callable[[str, int], Awaitable[None] | None],
    ) -> None:
        super().__init__()
        self._on_llm_usage = on_llm_usage
        self._on_ttfb = on_ttfb
        self._on_processing = on_processing
        self._on_tts_usage = on_tts_usage

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, MetricsFrame):
            for data in frame.data:
                if isinstance(data, LLMUsageMetricsData):
                    tokens = data.value
                    prompt = getattr(tokens, "prompt_tokens", 0) or 0
                    completion = getattr(tokens, "completion_tokens", 0) or 0
                    if prompt or completion:
                        await _dispatch_callback(
                            self._on_llm_usage,
                            prompt,
                            completion,
                        )
                elif isinstance(data, TTFBMetricsData):
                    await _dispatch_callback(
                        self._on_ttfb,
                        getattr(data, "service_name", ""),
                        data.value,
                    )
                elif isinstance(data, ProcessingMetricsData):
                    await _dispatch_callback(
                        self._on_processing,
                        getattr(data, "service_name", ""),
                        data.value,
                    )
                elif isinstance(data, TTSUsageMetricsData):
                    await _dispatch_callback(
                        self._on_tts_usage,
                        getattr(data, "service_name", ""),
                        data.value,
                    )

        await self.push_frame(frame, direction)


class _SpeechCompletionDetector(FrameProcessor):
    """Detect when bot finishes speaking for welcome, goodbye, and suggestions."""

    def __init__(
        self,
        agent: Optional["PipecatVoiceAgent"] = None,
        websocket: Optional[WebSocket] = None,
        mode: str = "browser",
        user_input_capture: Optional["_UserInputCapture"] = None,
    ) -> None:
        super().__init__()
        self._agent = agent
        self._websocket = websocket
        self._mode = mode
        self._user_input_capture = user_input_capture
        self._first_speech_completed = False
        self._first_llm_response_ended = False
        self._suggestions_enabled = True
        self._agent_response_complete = False
        self._function_in_progress = False

    async def _trigger_suggestions_if_ready(self, reason: str) -> None:
        if not (self._mode == "browser" and self._user_input_capture and self._websocket):
            return

        user_input_capture = self._user_input_capture
        playlist = (
            user_input_capture._session.active_playlist
            if hasattr(user_input_capture, "_session")
            and user_input_capture._session
            else None
        )
        playlist_still_playing = playlist and playlist.narrated_count < playlist.total
        if playlist_still_playing or not user_input_capture._pending_suggestion_generation:
            return

        if getattr(user_input_capture, "_content_tool_suggestion_pending", False):
            current_response = ""
            if (
                self._agent
                and hasattr(self._agent, "_text_streamer")
                and self._agent._text_streamer
            ):
                current_response = (
                    getattr(self._agent._text_streamer, "_current_response_text", "")
                    or ""
                ).strip()
            baseline_response = (
                getattr(
                    user_input_capture,
                    "_content_tool_suggestion_baseline",
                    "",
                )
                or ""
            ).strip()
            if not current_response or current_response == baseline_response:
                logger.debug(
                    "[SUGGESTIONS] Deferring content-tool suggestions at {} until post-tool narration completes",
                    reason,
                )
                return
            user_input_capture._content_tool_suggestion_pending = False
            user_input_capture._content_tool_suggestion_baseline = ""

        user_input_capture._pending_suggestion_generation = False
        self._agent_response_complete = False
        request_id = user_input_capture._suggestion_request_id
        asyncio.create_task(
            user_input_capture._generate_suggestions_async(
                user_input_capture._last_user_message,
                request_id=request_id,
            )
        )
        logger.info("[SUGGESTIONS] Triggered suggestion generation at {}", reason)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, InterruptionFrame):
            if self._function_in_progress:
                logger.debug(
                    "[SpeechCompletion] Clearing stale function-in-progress state on interruption"
                )
            self._function_in_progress = False
            self._agent_response_complete = False
            clear_deferred_content = getattr(
                self._agent,
                "clear_deferred_content_messages",
                None,
            )
            if callable(clear_deferred_content):
                await clear_deferred_content("interruption")

        if isinstance(frame, LLMFullResponseStartFrame):
            if self._function_in_progress:
                logger.debug(
                    "[SpeechCompletion] Clearing stale function-in-progress state at new LLM turn start"
                )
            self._function_in_progress = False
            self._agent_response_complete = False

        if isinstance(frame, FunctionCallInProgressFrame):
            self._function_in_progress = True
            self._agent_response_complete = False
            logger.debug(
                "[SpeechCompletion] Function call started - waiting for completion before suggestions"
            )

        if isinstance(frame, FunctionCallResultFrame):
            function_name = getattr(frame, "function_name", "")
            self._function_in_progress = False
            logger.debug("[SpeechCompletion] Function call completed: {}", function_name)
            sanitize_chat_context = getattr(
                self._agent,
                "_sanitize_chat_context_messages",
                None,
            )
            if callable(sanitize_chat_context):
                sanitize_chat_context()

            if function_name in (
                "fetch_video_segment",
                "show_documentation",
                "show_presentation_slide",
            ):
                logger.info("[SUGGESTIONS] Content tool completed: {}", function_name)
                result = getattr(frame, "result", None)
                is_deferred_playlist_result = (
                    function_name == "fetch_video_segment"
                    and isinstance(result, dict)
                    and bool(result.get("playlist") or result.get("guard_active"))
                )
                if (
                    self._user_input_capture
                    and not is_deferred_playlist_result
                    and getattr(self._user_input_capture, "_last_user_message", "")
                ):
                    baseline_response = ""
                    if (
                        self._agent
                        and hasattr(self._agent, "_text_streamer")
                        and self._agent._text_streamer
                    ):
                        baseline_response = (
                            getattr(
                                self._agent._text_streamer,
                                "_current_response_text",
                                "",
                            )
                            or ""
                        )
                    self._user_input_capture._content_tool_suggestion_pending = True
                    self._user_input_capture._content_tool_suggestion_baseline = (
                        baseline_response.strip()
                    )
                    self._user_input_capture._pending_suggestion_generation = True
                    logger.debug(
                        "[SUGGESTIONS] Armed post-tool suggestions for {}",
                        function_name,
                    )

        if isinstance(frame, LLMFullResponseEndFrame):
            sanitize_chat_context = getattr(
                self._agent,
                "_sanitize_chat_context_messages",
                None,
            )
            if callable(sanitize_chat_context):
                sanitize_chat_context()
            flush_deferred_if_no_speech = getattr(
                self._agent,
                "flush_deferred_content_messages_if_no_speech",
                None,
            )
            if callable(flush_deferred_if_no_speech):
                await flush_deferred_if_no_speech("llm_response_complete_no_speech")
            if not self._first_llm_response_ended:
                self._first_llm_response_ended = True
                logger.info(
                    "[SpeechCompletion] First LLM response finished generating, waiting for audio to finish..."
                )
            if not self._function_in_progress:
                self._agent_response_complete = True
                logger.debug(
                    "[SpeechCompletion] LLM response complete (no pending function call)"
                )
                await self._trigger_suggestions_if_ready("LLM end (text complete)")
            else:
                logger.debug(
                    "[SpeechCompletion] LLM response ended but function in progress - waiting for continuation"
                )

        if isinstance(frame, BotStoppedSpeakingFrame):
            flush_deferred_content = getattr(
                self._agent,
                "flush_deferred_content_messages",
                None,
            )
            if callable(flush_deferred_content):
                await flush_deferred_content("bot_stopped_speaking")

            await self._trigger_suggestions_if_ready("bot speech complete")

            is_goodbye = False
            if self._agent:
                async with self._agent._idle_state_lock:
                    is_goodbye = self._agent._goodbye_in_progress
                    if is_goodbye:
                        self._agent._goodbye_in_progress = False

            if is_goodbye:
                logger.info(
                    "[SpeechCompletion] Goodbye speech finished, sending system_timeout and ending call"
                )

                if self._websocket:
                    try:
                        await self._websocket.send_json({"type": "system_timeout"})
                        logger.info(
                            "[SpeechCompletion] Sent system_timeout notification to widget"
                        )
                    except Exception as exc:
                        logger.warning(
                            "[SpeechCompletion] Failed to send system_timeout notification: {}",
                            exc,
                        )

                if self._agent and self._agent._pipeline_task:
                    await self._agent._pipeline_task.queue_frames([EndFrame()])
                    logger.info(
                        "[SpeechCompletion] Sent EndFrame to close connection"
                    )

            elif self._first_llm_response_ended and not self._first_speech_completed:
                self._first_speech_completed = True

                if self._mode == "browser" and self._websocket:
                    try:
                        await self._websocket.send_json(
                            {"type": "show_mic_permission"}
                        )
                        logger.info(
                            "[SpeechCompletion] Sent show_mic_permission message to widget after welcome speech finished"
                        )
                    except Exception as exc:
                        logger.warning(
                            "[SpeechCompletion] Failed to send mic permission message: {}",
                            exc,
                        )

            if self._agent_response_complete:
                self._agent_response_complete = False

        await self.push_frame(frame, direction)


class _UserInputCapture(FrameProcessor):
    """Capture user input for persistence, interruptions, and suggestions."""

    def __init__(
        self,
        session: PhoneCallSession,
        agent: Optional["PipecatVoiceAgent"] = None,
        websocket: Optional[WebSocket] = None,
        mode: str = "browser",
    ) -> None:
        super().__init__()
        self._session = session
        self._agent = agent
        self._websocket = websocket
        self._mode = mode
        self._pending_suggestion_generation: bool = False
        self._last_user_message: str = ""
        self._suggestion_request_id: int = 0
        self._last_tool_action: str = ""
        self._shown_content: list[dict] = []
        self._current_content: dict = None
        self._was_interrupted: bool = False
        self._button_interrupt_pending: bool = False
        self._content_tool_suggestion_pending: bool = False
        self._content_tool_suggestion_baseline: str = ""

    async def _cancel_active_playlist(self, *, reason: str) -> None:
        if not (self._session and self._session.active_playlist):
            return

        if self._agent and hasattr(self._agent, "_playlist_trace_user_text"):
            self._agent._playlist_trace_user_text = None

        self._session.active_playlist = None
        self._session.metadata.pop("awaiting_initial_playlist_narration", None)
        self._session.metadata.pop(_PLAYLIST_SEGMENT_LABEL_METADATA_KEY, None)
        self._session.metadata.pop(_PLAYLIST_SEGMENT_CONTEXT_METADATA_KEY, None)

        if self._mode == "browser" and self._websocket:
            try:
                await self._websocket.send_json({"type": "playlist_cancel"})
                logger.info("[UserInputCapture] Sent playlist_cancel on {}", reason)
            except Exception as exc:
                logger.debug("Failed to send playlist_cancel on {}: {}", reason, exc)

    async def _handle_playlist_narration_frame(
        self,
        frame: PlaylistNarrationFrame,
        direction: FrameDirection,
    ) -> None:
        if self._session.active_playlist:
            self._session.active_playlist.narrated_count = frame.narration_index
            logger.info(
                "[UserInputCapture] Playlist narration progress: {}/{}",
                frame.narration_index,
                frame.total,
            )
            if frame.is_final and self._mode == "browser" and self._websocket:
                self._content_tool_suggestion_pending = False
                self._content_tool_suggestion_baseline = ""
                self._pending_suggestion_generation = True
                self._suggestion_request_id += 1
                if not self._last_user_message:
                    self._last_user_message = "(playlist completed)"
                logger.info(
                    "[SUGGESTIONS] Last narration segment — enabling suggestion generation"
                )

            title = frame.label.strip()
            self._session.metadata[_PLAYLIST_SEGMENT_CONTEXT_METADATA_KEY] = (
                frame.ai_context or ""
            )
            if title:
                playlist_group = self._session.metadata.get("playlist_group")
                self._session.metadata[_PLAYLIST_SEGMENT_LABEL_METADATA_KEY] = title
                content_info = {
                    "type": "video_segment",
                    "title": title,
                    "label": title,
                }
                if playlist_group:
                    content_info["playlist_group"] = str(playlist_group)
                if (
                    not self._shown_content
                    or self._shown_content[-1].get("title") != title
                ):
                    self._shown_content.append(content_info)
                    from voice_pipeline.services.suggestions.suggestion_generator_service import (
                        SuggestionConfig,
                    )

                    if len(self._shown_content) > SuggestionConfig.MAX_SHOWN_CONTENT_HISTORY:
                        self._shown_content = self._shown_content[
                            -SuggestionConfig.MAX_SHOWN_CONTENT_HISTORY :
                        ]
                self._current_content = content_info
                self._last_tool_action = f"[Showed video_segment: {title}]"
                logger.debug("[SUGGESTIONS] Tracked playlist segment: '{}'", title)

        await self.push_frame(frame, direction)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, InputTextRawFrame) and frame.text.startswith("[WIDGET_EVENT:"):
            try:
                inner = frame.text[len("[WIDGET_EVENT:") : -1]
                colon_idx = inner.index(":")
                event_type = inner[:colon_idx]
                metadata = json.loads(inner[colon_idx + 1 :])
                asyncio.create_task(
                    self._persist_widget_event(event_type, metadata or None)
                )
            except Exception as exc:
                logger.warning("Failed to parse widget event frame: {}", exc)
            return

        if isinstance(frame, InputTextRawFrame) and frame.text in {
            "[USER_INTERRUPT]",
            "[USER_TEXT_INTERRUPT]",
            "[USER_VOICE_INTERRUPT]",
        }:
            self._button_interrupt_pending = frame.text == "[USER_INTERRUPT]"
            return

        if isinstance(frame, InterruptionFrame):
            self._was_interrupted = True
            self._suggestion_request_id += 1
            self._pending_suggestion_generation = False
            self._content_tool_suggestion_pending = False
            self._content_tool_suggestion_baseline = ""
            if self._mode == "browser" and self._websocket:
                await self._cancel_active_playlist(
                    reason=(
                        "button interrupt"
                        if self._button_interrupt_pending
                        else "voice interrupt"
                    )
                )

            if self._button_interrupt_pending and self._mode == "browser" and self._websocket:
                self._button_interrupt_pending = False

                partial_response = ""
                if self._agent and hasattr(self._agent, "_text_streamer"):
                    partial_response = (
                        getattr(self._agent._text_streamer, "_current_response_text", "")
                        or ""
                    )
                self._suggestion_request_id += 1
                request_id = self._suggestion_request_id
                logger.info(
                    "[SUGGESTIONS] Button interrupt — generating suggestions (partial response: {} chars)",
                    len(partial_response),
                )
                asyncio.create_task(
                    self._generate_suggestions_async(
                        self._last_user_message,
                        request_id=request_id,
                        agent_response_override=partial_response.strip() or None,
                    )
                )

                await self.push_frame(
                    _build_messages_append_frame(
                        messages=[
                            {
                                "role": "user",
                                "content": (
                                    "[System: The user pressed the interrupt button. "
                                    "STOP speaking completely. Do NOT continue, summarize, "
                                    "or reference what you were saying. "
                                    "Wait silently for the user to speak or type next.]"
                                ),
                            }
                        ]
                    ),
                    direction,
                )
                self._was_interrupted = False

            await self.push_frame(frame, direction)
            return

        if isinstance(frame, PlaylistNarrationFrame):
            await self._handle_playlist_narration_frame(frame, direction)
            return

        if isinstance(frame, FunctionCallResultFrame):
            function_name = getattr(frame, "function_name", "")
            content_tools = (
                "fetch_video_segment",
                "show_documentation",
                "show_presentation_slide",
            )
            result = getattr(frame, "result", None)
            if function_name in content_tools and result and isinstance(result, dict):
                is_deferred_playlist_result = (
                    function_name == "fetch_video_segment"
                    and bool(result.get("playlist") or result.get("guard_active"))
                )
                if not is_deferred_playlist_result and self._last_user_message:
                    baseline_response = ""
                    if (
                        self._agent
                        and hasattr(self._agent, "_text_streamer")
                        and self._agent._text_streamer
                    ):
                        baseline_response = (
                            getattr(
                                self._agent._text_streamer,
                                "_current_response_text",
                                "",
                            )
                            or ""
                        )
                    self._content_tool_suggestion_pending = True
                    self._content_tool_suggestion_baseline = baseline_response.strip()
                    self._pending_suggestion_generation = True
                    logger.debug(
                        "[SUGGESTIONS] Armed post-tool suggestions for {}",
                        function_name,
                    )

                title = ""
                segment_payload = {}
                if function_name == "fetch_video_segment":
                    is_playlist = bool(result.get("playlist"))
                    top_segment = result.get("top_segment", {})
                    title = top_segment.get("label", "") if isinstance(top_segment, dict) else ""
                    if not title and not is_playlist:
                        segment_payload = result.get("segment", {})
                        title = (
                            segment_payload.get("label", "")
                            if isinstance(segment_payload, dict)
                            else ""
                        )
                elif function_name == "show_presentation_slide":
                    title = result.get("title", "")
                elif function_name == "show_documentation":
                    title = result.get("page_title", "")
                else:
                    title = result.get("title", result.get("label", ""))

                if title:
                    content_type = function_name.replace("fetch_", "").replace(
                        "show_",
                        "",
                    )
                    content_info = {
                        "type": content_type,
                        "title": title,
                        "label": title,
                    }
                    if (
                        function_name == "fetch_video_segment"
                        and isinstance(segment_payload, dict)
                    ):
                        playlist_group = segment_payload.get("playlist_group")
                        if playlist_group:
                            content_info["playlist_group"] = str(playlist_group)
                        overview_position = segment_payload.get("overview_position")
                        if overview_position is not None:
                            content_info["overview_position"] = overview_position

                    if function_name == "show_documentation":
                        doc_content = result.get("content", "")
                        if doc_content:
                            content_info["doc_content"] = doc_content
                            logger.debug(
                                "[SUGGESTIONS] Captured doc content: {} chars",
                                len(doc_content),
                            )

                    self._shown_content.append(content_info)
                    self._current_content = content_info
                    from voice_pipeline.services.suggestions.suggestion_generator_service import (
                        SuggestionConfig,
                    )

                    if len(self._shown_content) > SuggestionConfig.MAX_SHOWN_CONTENT_HISTORY:
                        self._shown_content = self._shown_content[
                            -SuggestionConfig.MAX_SHOWN_CONTENT_HISTORY :
                        ]
                    logger.debug(
                        "[SUGGESTIONS] Tracked: '{}' ({})",
                        title,
                        content_type,
                    )
                    self._last_tool_action = f"[Showed {content_type}: {title}]"

        if isinstance(frame, TranscriptionFrame):
            text = getattr(frame, "text", None)
            user_id = getattr(frame, "user_id", "")
            is_text_input = user_id == "text_input"

            if text and text.strip():
                source = "text input" if is_text_input else "STT"
                logger.debug(
                    "[UserInputCapture] Captured {} transcription: '{}'",
                    source,
                    text,
                )
                is_system_message = text.strip().startswith("[System:")
                stripped = text.strip()

                if self._agent and hasattr(self._agent, "_conversation_history"):
                    _append_bounded_history(
                        self._agent._conversation_history,
                        f"User: {stripped}",
                        max_entries=20,
                    )
                    if not hasattr(self._agent, "_pending_user_message_segments"):
                        self._agent._pending_user_message_segments = []
                    self._agent._pending_user_message_segments.append(stripped)
                    logger.debug(
                        "[UserInputCapture] Added to pending segments: '{}...' (total: {})",
                        stripped[:50],
                        len(self._agent._pending_user_message_segments),
                    )

                if self._mode == "browser" and self._websocket and not is_system_message:
                    self._last_user_message = stripped
                    self._suggestion_request_id += 1
                    self._pending_suggestion_generation = True

                if not is_system_message and self._session.active_playlist:
                    logger.debug("[UserInputCapture] Real user input — clearing playlist guard")
                    if self._agent and hasattr(self._agent, "_playlist_trace_user_text"):
                        self._agent._playlist_trace_user_text = None
                    self._session.active_playlist = None
                    self._session.metadata.pop(
                        "awaiting_initial_playlist_narration",
                        None,
                    )
                    self._session.metadata.pop(
                        _PLAYLIST_SEGMENT_LABEL_METADATA_KEY,
                        None,
                    )
                    self._session.metadata.pop(
                        _PLAYLIST_SEGMENT_CONTEXT_METADATA_KEY,
                        None,
                    )
                    if self._mode == "browser" and self._websocket:
                        try:
                            await self._websocket.send_json({"type": "playlist_cancel"})
                        except Exception as exc:
                            logger.debug(
                                "Failed to send playlist_cancel to browser: {}",
                                exc,
                            )

                if self._agent and not is_system_message:
                    async with self._agent._idle_state_lock:
                        if self._agent._idle_warning_active:
                            try:
                                logger.debug(
                                    "[UserInputCapture] User input detected - dismissing idle warning"
                                )
                                await self._websocket.send_json(
                                    {"type": "idle_dismissed"}
                                )
                                self._agent._idle_warning_active = False
                                self._agent._idle_warning_sent_at = None
                            except Exception as exc:
                                logger.warning(
                                    "[UserInputCapture] Failed to send idle_dismissed: {}",
                                    exc,
                                )

                if self._mode == "browser" and self._websocket and not is_text_input:
                    try:
                        await self._websocket.send_json(
                            {
                                "type": "transcription",
                                "text": text,
                                "userId": "user",
                                "timestamp": asyncio.get_event_loop().time(),
                                "isFinal": True,
                            }
                        )
                        logger.debug(
                            "[UserInputCapture] Sent STT transcription to browser"
                        )
                    except Exception as exc:
                        logger.error(
                            "Failed to send transcription to browser: {}",
                            exc,
                        )
                elif not is_text_input:
                    logger.debug("[voice][user_transcription] {}", text)

                if self._was_interrupted and not is_system_message:
                    logger.debug(
                        "[UserInputCapture] Injecting interruption context marker into LLM"
                    )
                    await self.push_frame(
                        _build_messages_append_frame(
                            messages=[
                                {
                                    "role": "user",
                                    "content": (
                                        "[System: The user just interrupted you. "
                                        "STOP your previous thought entirely. "
                                        "Do NOT continue, summarize, or reference what you were saying. "
                                        "Respond ONLY to the user's next message.]"
                                    ),
                                }
                            ]
                        ),
                        direction,
                    )
                    self._was_interrupted = False

                asyncio.create_task(
                    self._persist_transcript(speaker="user", text=text.strip())
                )
                if not is_text_input and not is_system_message:
                    asyncio.create_task(
                        self._persist_widget_event(
                            "message_sent_voice",
                            {"text_preview": text.strip()[:100]},
                        )
                    )
                await asyncio.sleep(0)

        await self.push_frame(frame, direction)

    async def _persist_transcript(self, speaker: str, text: str) -> None:
        if not self._session.session_recording_id:
            logger.warning(
                "Cannot persist {} transcript - no session_recording_id available. Text preview: '{}...'",
                speaker,
                text[:50],
            )
            return

        try:
            async with get_postgres_session() as db_session:
                repo = SessionTranscriptRepository(db_session)
                transcript_data = {
                    "speaker": speaker,
                    "text": text,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "has_snapshot": False,
                }

                await repo.add_transcript_entry(
                    session_id=str(self._session.session_recording_id),
                    transcript_data=transcript_data,
                )
                await db_session.commit()

                logger.info(
                    "✓ Persisted {} transcript for session {} (length={} chars)",
                    speaker,
                    self._session.session_recording_id,
                    len(text),
                )

        except Exception as exc:
            logger.error(
                "Failed to persist {} transcript: {}",
                speaker,
                exc,
                exc_info=True,
            )

    async def _persist_widget_event(
        self,
        event_type: str,
        metadata: dict | None = None,
    ) -> None:
        try:
            async with get_postgres_session() as db_session:
                repo = SessionWidgetEventRepository(db_session)
                await repo.add_event(
                    session_id=(
                        str(self._session.session_recording_id)
                        if self._session.session_recording_id
                        else None
                    ),
                    call_id=str(self._session.call_id),
                    event_data={
                        "event_type": event_type,
                        "metadata_json": metadata,
                    },
                )
                await db_session.commit()
        except Exception as exc:
            logger.error(
                "Failed to persist widget event {}: {}",
                event_type,
                exc,
            )

    async def _generate_suggestions_async(
        self,
        user_message: str,
        request_id: Optional[int] = None,
        agent_response_override: str = None,
    ) -> None:
        try:
            # Check if auto-suggestions are disabled for this org
            if (
                self._agent
                and hasattr(self._agent, "_sales_agent")
                and self._agent._sales_agent
                and not getattr(self._agent._sales_agent, "auto_suggestions_enabled", True)
            ):
                logger.debug("[SUGGESTIONS] Auto-suggestions disabled for this org, skipping")
                return

            logger.debug(
                "[SUGGESTIONS] Starting generation for: '{}...'",
                (user_message or "")[:30],
            )

            from voice_pipeline.services.suggestions.suggestion_generator_service import (
                get_suggestion_service,
            )

            service = get_suggestion_service()
            if not service.client:
                logger.warning("[SUGGESTIONS] No Gemini client available")
                return
            if request_id is not None and request_id != self._suggestion_request_id:
                logger.debug(
                    "[SUGGESTIONS] Skipping stale generation before request (request_id={}, latest={})",
                    request_id,
                    self._suggestion_request_id,
                )
                return

            available_content = await self._extract_available_content()

            agent_response = agent_response_override or ""
            if not agent_response:
                if (
                    self._agent
                    and hasattr(self._agent, "_text_streamer")
                    and self._agent._text_streamer
                ):
                    agent_response = (
                        getattr(self._agent._text_streamer, "_current_response_text", "")
                        or ""
                    )

                if not agent_response and self._last_tool_action:
                    agent_response = self._last_tool_action

            logger.debug(
                "[SUGGESTIONS] Agent response for context: '{}' (len={})",
                agent_response[:120] if agent_response else "(empty)",
                len(agent_response),
            )

            conversation_history = []
            if self._agent and hasattr(self._agent, "_conversation_history"):
                conversation_history = self._agent._conversation_history

            logger.debug(
                "[SUGGESTIONS] Conversation history: {} entries",
                len(conversation_history),
            )
            recent_context = "\n".join(conversation_history) if conversation_history else ""

            suggestions = await service.generate_suggestions(
                user_message=user_message,
                agent_response=agent_response,
                recent_transcript=recent_context,
                available_content=available_content,
            )

            if request_id is not None and request_id != self._suggestion_request_id:
                logger.debug(
                    "[SUGGESTIONS] Dropping stale suggestions after generation (request_id={}, latest={})",
                    request_id,
                    self._suggestion_request_id,
                )
                return

            if suggestions and self._websocket:
                try:
                    await self._websocket.send_json(
                        {
                            "type": "follow_up_suggestions",
                            "suggestions": suggestions,
                        }
                    )
                    logger.info(
                        "[SUGGESTIONS] Sent {} suggestions to widget",
                        len(suggestions),
                    )
                except Exception as ws_error:
                    logger.warning(
                        "[SUGGESTIONS] Failed to send suggestions (WebSocket may be closed): {}",
                        ws_error,
                    )

        except Exception as exc:
            logger.error(
                "[SUGGESTIONS] Failed to generate suggestions: {}",
                exc,
                exc_info=True,
            )

    async def _extract_available_content(self) -> dict:
        content = {
            "slides": [],
            "videos": [],
            "documentation": [],
            "actions": ["book a demo", "schedule a meeting", "get pricing info"],
            "shown_content": self._shown_content,
            "current_content": self._current_content,
            "company_name": "",
            "company_summary": "",
            "product_description": "",
            "suggestion_instructions": "",
        }

        try:
            if self._session.presentation_slides:
                for slide in self._session.presentation_slides:
                    content["slides"].append(
                        {
                            "title": slide.title,
                            "topics": slide.topics if hasattr(slide, "topics") else [],
                            "use_case": (
                                slide.use_case if hasattr(slide, "use_case") else ""
                            ),
                        }
                    )

            if self._agent and hasattr(self._agent, "_video_segments"):
                for seg in self._agent._video_segments or []:
                    ai_context = seg.get("ai_context", "") or ""
                    content["videos"].append(
                        {
                            "label": seg.get("label", ""),
                            "description": seg.get("description", ""),
                            "tags": seg.get("tags", []),
                            "content_type": seg.get("content_type", ""),
                            "ai_context": ai_context[:150] if ai_context else "",
                            "playlist_group": seg.get("playlist_group", ""),
                            "overview_position": seg.get("overview_position"),
                        }
                    )

            if self._agent and hasattr(self._agent, "_documentation_pages"):
                for page in self._agent._documentation_pages or []:
                    sections = page.get("sections", [])
                    section_headings = [
                        section.get("heading", "")
                        for section in sections
                        if section.get("heading")
                    ]
                    content["documentation"].append(
                        {
                            "title": page.get("title", ""),
                            "path": page.get("path", ""),
                            "category": page.get("category", ""),
                            "description": page.get("description", ""),
                            "section_headings": section_headings[:6],
                        }
                    )

            if self._agent and hasattr(self._agent, "_sales_agent") and self._agent._sales_agent:
                content["company_name"] = self._agent._sales_agent.company_name or ""
                content["company_summary"] = _summarize_company_prompt_body(
                    getattr(self._agent._sales_agent, "company_prompt_body", "") or ""
                )
                content["product_description"] = content["company_summary"]
                content["suggestion_instructions"] = (
                    self._agent._sales_agent.suggestion_instructions or ""
                )
            if self._session and hasattr(self._session, "visitor_company_context") and self._session.visitor_company_context:
                visitor_company_context = self._session.visitor_company_context
                content["visitor_company"] = visitor_company_context.company_name or ""
                content["visitor_industry"] = (
                    getattr(visitor_company_context, "industry", "") or ""
                )
                content["visitor_what_they_do"] = (
                    getattr(visitor_company_context, "what_they_do", "") or ""
                )
                content["visitor_who_they_sell_to"] = (
                    getattr(visitor_company_context, "who_they_sell_to", "") or ""
                )

        except Exception as exc:
            logger.debug("[SUGGESTIONS] Failed to extract content: {}", exc)

        logger.debug(
            "[SUGGESTIONS] Available content: {} slides, {} videos, {} docs, {} shown",
            len(content["slides"]),
            len(content["videos"]),
            len(content["documentation"]),
            len(content["shown_content"]),
        )
        return content
