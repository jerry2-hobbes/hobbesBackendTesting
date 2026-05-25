"""Pipecat voice agent backed by OpenAI Realtime speech-to-speech."""
from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any, Awaitable, Callable, Optional

from loguru import logger

from pipecat.audio.utils import create_stream_resampler
from pipecat.frames.frames import (
    Frame,
    InputAudioRawFrame,
    LLMTextFrame,
    LLMFullResponseStartFrame,
    TTSTextFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.processors.idle_frame_processor import IdleFrameProcessor
from pipecat.services.openai.realtime import events
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.transports.websocket.fastapi import FastAPIWebsocketTransport

from voice_pipeline.config import phone_config
from voice_pipeline.audio.pipecat.helpers import _append_bounded_history
from voice_pipeline.audio.pipecat_voice_agent import PipecatVoiceAgent


OPENAI_REALTIME_AUDIO_SAMPLE_RATE = 24000
CONTENT_DISPLAY_TOOLS = frozenset(
    {
        "fetch_video_segment",
        "replay_video",
        "show_documentation",
        "show_presentation_slide",
    }
)
CONTENT_DISPLAY_WIDGET_EVENT_TYPES = frozenset(
    {
        "api_documentation",
        "dom_segment",
        "presentation_slide",
        "segment_playlist",
        "video_segment",
    }
)


class _InputAudioResampler(FrameProcessor):
    """Resample browser PCM frames to the OpenAI Realtime PCM rate."""

    def __init__(self, *, target_sample_rate: int) -> None:
        super().__init__()
        self._target_sample_rate = target_sample_rate
        self._resamplers: dict[tuple[int, int], Any] = {}

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, InputAudioRawFrame) and frame.sample_rate != self._target_sample_rate:
            key = (frame.sample_rate, self._target_sample_rate)
            resampler = self._resamplers.get(key)
            if resampler is None:
                resampler = create_stream_resampler()
                self._resamplers[key] = resampler
            audio = await resampler.resample(
                frame.audio,
                frame.sample_rate,
                self._target_sample_rate,
            )
            frame = InputAudioRawFrame(
                audio=audio,
                sample_rate=self._target_sample_rate,
                num_channels=frame.num_channels,
            )

        await self.push_frame(frame, direction)


class _HobbesOpenAIRealtimeLLMService(OpenAIRealtimeLLMService):
    """OpenAI Realtime bridge that supports Pipecat context append turns.

    Pipecat's stock OpenAIRealtimeLLMService currently handles the initial
    context setup and tool result continuation, but it does not send newly
    appended text-context turns to the Realtime session. Our widget uses text
    turns for chat input, initial greeting prompts, and playlist narration, so
    this bridge sends newly appended user messages as Realtime conversation
    items and then creates a response.
    """

    def __init__(
        self,
        *,
        on_user_transcription_delta: Callable[[str, Any], Awaitable[None]] | None = None,
        on_user_transcription_completed: Callable[[str, Any], Awaitable[None]] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._on_user_transcription_delta = on_user_transcription_delta
        self._on_user_transcription_completed = on_user_transcription_completed
        self._sent_context_message_count = 0
        self._sent_local_response_start = False
        self._local_response_frame_open = False
        self._response_active = False
        self._pending_response_create = False
        self._pending_response_create_after_speech = False
        self._function_call_names_by_call_id: dict[str, str] = {}
        self._completed_response_item_ids: set[str] = set()
        self._audio_transcript_deltas: dict[str, list[str]] = {}
        self._audio_transcript_stream_buffers: dict[str, str] = {}
        self._audio_transcript_emitted_text: dict[str, str] = {}
        self._completed_audio_transcript_responses: set[str] = set()
        self._cancelled_audio_transcript_response_ids: set[str] = set()
        self._input_transcript_stream_buffers: dict[str, str] = {}
        self._completed_input_audio_transcription_item_ids: set[str] = set()
        self._interruption_context_marker_pending = False
        self._current_response_has_output = False
        self._bot_speech_active = False

    @staticmethod
    def _message_text(message: dict[str, Any]) -> str:
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, dict):
                    text = item.get("text") or item.get("content")
                    if isinstance(text, str):
                        parts.append(text)
                elif isinstance(item, str):
                    parts.append(item)
            return " ".join(part for part in parts if part).strip()
        return str(content or "").strip()

    @staticmethod
    def _safe_transcript_boundary(text: str) -> int:
        if len(text) < 10:
            return -1

        boundary = -1
        for match in re.finditer(r"\s+", text):
            boundary = match.end()

        if boundary > 0:
            return boundary

        if len(text) >= 80:
            return len(text)

        return -1

    async def _send_context_user_message(self, message: dict[str, Any]) -> bool:
        if message.get("tool_call_id"):
            return False
        if message.get("role") != "user":
            return False

        text = self._message_text(message)
        if not text:
            return False

        item = events.ConversationItem(
            type="message",
            role="user",
            content=[events.ItemContent(type="input_text", text=text)],
        )
        await self.send_client_event(events.ConversationItemCreateEvent(item=item))
        return True

    async def _handle_context(self, context):
        messages = context.get_messages()
        previous_count = self._sent_context_message_count

        if not self._context:
            self._context = context
            await self._process_completed_function_calls(send_new_results=False)
            self._sent_context_message_count = len(messages)
            initial_user_messages = [
                message
                for message in messages
                if message.get("role") == "user" and self._message_text(message)
            ]
            if not initial_user_messages:
                self._llm_needs_conversation_setup = False
                if self._api_session_ready:
                    await self._send_session_update()
                return
            await self._create_response()
            return

        self._context = context
        sent_user_message = False
        for message in messages[previous_count:]:
            if await self._send_context_user_message(message):
                sent_user_message = True

        self._sent_context_message_count = len(messages)
        response_requested = await self._process_completed_function_calls(send_new_results=True)

        if sent_user_message and not response_requested:
            await self._create_response()

    async def _process_completed_function_calls(self, send_new_results: bool) -> bool:
        sent_new_response_worthy_result = False
        for message in self._context.get_messages():
            if not message.get("role") or message.get("content") == "IN_PROGRESS":
                continue

            tool_call_id = message.get("tool_call_id")
            if not tool_call_id or tool_call_id in self._completed_tool_calls:
                continue

            if send_new_results:
                tool_result = message.get("content")
                await self._send_tool_result(tool_call_id, tool_result)
                function_name = self._function_call_names_by_call_id.pop(tool_call_id, None)
                if function_name in CONTENT_DISPLAY_TOOLS:
                    if self._should_continue_after_content_tool_result(
                        function_name,
                        tool_result,
                    ):
                        if self.should_wait_for_response_speech():
                            self._pending_response_create_after_speech = True
                            logger.info(
                                "[PIPECAT_REALTIME] Sent {} tool result; delaying "
                                "narration continuation until bot speech completes",
                                function_name,
                            )
                        else:
                            sent_new_response_worthy_result = True
                            logger.info(
                                "[PIPECAT_REALTIME] Sent {} tool result with automatic "
                                "narration continuation",
                                function_name,
                            )
                    else:
                        logger.info(
                            "[PIPECAT_REALTIME] Sent {} tool result without automatic "
                            "response continuation",
                            function_name,
                        )
                else:
                    sent_new_response_worthy_result = True

            self._completed_tool_calls.add(tool_call_id)

        if sent_new_response_worthy_result:
            await self._create_response()
            return True

        return False

    def should_wait_for_response_speech(self) -> bool:
        return bool(
            self._response_active
            or self._local_response_frame_open
            or self._current_response_has_output
            or self._bot_speech_active
        )

    async def create_deferred_response_after_speech(self) -> None:
        if not self._pending_response_create_after_speech:
            return
        self._pending_response_create_after_speech = False
        await self._create_response()

    @staticmethod
    def _should_continue_after_content_tool_result(
        function_name: str | None,
        tool_result: Any,
    ) -> bool:
        normalized_result = _HobbesOpenAIRealtimeLLMService._normalize_tool_result(
            tool_result
        )
        if function_name == "fetch_video_segment" and isinstance(normalized_result, dict):
            return not bool(
                normalized_result.get("playlist")
                or normalized_result.get("guard_active")
            )
        return True

    @staticmethod
    def _normalize_tool_result(tool_result: Any) -> Any:
        if isinstance(tool_result, str):
            try:
                return json.loads(tool_result)
            except json.JSONDecodeError:
                return tool_result
        return tool_result

    async def _create_response(self):
        if self._response_active:
            self._pending_response_create = True
            logger.debug("[PIPECAT_REALTIME] Queued response.create until active response completes")
            return

        if self._bot_speech_active:
            self._pending_response_create_after_speech = True
            logger.debug(
                "[PIPECAT_REALTIME] Queued response.create until bot speech drains"
            )
            return

        if not self._api_session_ready:
            self._run_llm_when_api_session_ready = True
            return

        adapter = self.get_llm_adapter()
        llm_invocation_params = adapter.get_llm_invocation_params(self._context)

        if self._llm_needs_conversation_setup:
            logger.debug(
                "Setting up conversation on OpenAI Realtime LLM service with initial messages: {}",
                adapter.get_messages_for_logging(self._context),
            )

            for item in llm_invocation_params["messages"]:
                evt = events.ConversationItemCreateEvent(item=item)
                self._messages_added_manually[evt.item.id] = True
                await self.send_client_event(evt)

            await self._send_session_update()
            self._llm_needs_conversation_setup = False

        await self.push_frame(LLMFullResponseStartFrame())
        self._local_response_frame_open = True
        self._current_response_has_output = False
        await self.start_processing_metrics()
        await self.start_ttfb_metrics()
        await self.send_client_event(
            events.ResponseCreateEvent(
                response=events.ResponseProperties(
                    output_modalities=self._get_enabled_modalities(),
                )
            )
        )
        if self._api_session_ready:
            self._sent_local_response_start = True
            self._response_active = True

    async def _handle_evt_conversation_item_added(self, evt):
        if evt.item.type == "function_call":
            if evt.item.call_id not in self._pending_function_calls:
                self._pending_function_calls[evt.item.call_id] = evt.item
            else:
                logger.warning(f"Function call {evt.item.call_id} already tracked, skipping")

        await self._call_event_handler("on_conversation_item_created", evt.item.id, evt.item)

        if self._messages_added_manually.get(evt.item.id):
            del self._messages_added_manually[evt.item.id]
            return

        if evt.item.role == "assistant":
            self._current_assistant_response = evt.item
            if (
                self._sent_local_response_start
                or self._local_response_frame_open
                or evt.item.id in self._completed_response_item_ids
            ):
                self._sent_local_response_start = False
            else:
                await self.push_frame(LLMFullResponseStartFrame())
                self._local_response_frame_open = True

    async def _handle_evt_response_done(self, evt):
        response_items = getattr(getattr(evt, "response", None), "output", None) or []
        for item in response_items:
            item_id = getattr(item, "id", None)
            if item_id:
                self._completed_response_item_ids.add(item_id)

        try:
            await super()._handle_evt_response_done(evt)
        finally:
            self._response_active = False
            self._sent_local_response_start = False
            self._local_response_frame_open = False
            if self._pending_response_create:
                self._pending_response_create = False
                if self._bot_speech_active:
                    self._pending_response_create_after_speech = True
                    logger.info(
                        "[PIPECAT_REALTIME] Delaying queued response.create until "
                        "bot speech completes"
                    )
                else:
                    await self._create_response()

    async def _handle_interruption(self):
        cancelled_response_ids = set(self._audio_transcript_stream_buffers)
        cancelled_response_ids.update(self._audio_transcript_deltas)
        cancelled_response_ids.update(self._audio_transcript_emitted_text)
        if cancelled_response_ids:
            self._cancelled_audio_transcript_response_ids.update(cancelled_response_ids)
            self._audio_transcript_stream_buffers.clear()
            self._audio_transcript_deltas.clear()
            self._audio_transcript_emitted_text.clear()
            logger.debug(
                "[PIPECAT_REALTIME] Suppressing transcript tails for interrupted response(s): {}",
                sorted(cancelled_response_ids),
            )

        self._response_active = False
        self._pending_response_create = False
        self._pending_response_create_after_speech = False
        self._sent_local_response_start = False
        self._local_response_frame_open = False
        self._current_response_has_output = False
        self._bot_speech_active = False
        await super()._handle_interruption()

    async def _handle_evt_speech_started(self, evt):
        was_bot_active = self.should_wait_for_response_speech()
        await super()._handle_evt_speech_started(evt)
        if was_bot_active:
            self._interruption_context_marker_pending = True
            await self._send_interruption_context_marker()

    async def _send_interruption_context_marker(self) -> None:
        if not self._interruption_context_marker_pending:
            return

        self._interruption_context_marker_pending = False
        await self.send_client_event(
            events.ConversationItemCreateEvent(
                item=events.ConversationItem(
                    type="message",
                    role="system",
                    content=[
                        events.ItemContent(
                            type="input_text",
                            text=(
                                "The user just interrupted the current narration or "
                                "walkthrough. Treat any active playlist or segment "
                                "narration as cancelled. Stop the previous thought "
                                "entirely. Do not say the current segment, overview, "
                                "or walkthrough needs to finish. Respond only to the "
                                "user's latest request and switch content immediately "
                                "if useful."
                            ),
                        )
                    ],
                )
            )
        )
        logger.info("[PIPECAT_REALTIME] Added interruption context marker")

    async def _handle_evt_function_call_arguments_done(self, evt):
        function_call_item = self._pending_function_calls.get(evt.call_id)
        if function_call_item:
            self._function_call_names_by_call_id[evt.call_id] = function_call_item.name
        await super()._handle_evt_function_call_arguments_done(evt)

    async def _handle_evt_audio_delta(self, evt):
        self._current_response_has_output = True
        self._bot_speech_active = True
        await super()._handle_evt_audio_delta(evt)

    async def _handle_evt_text_delta(self, evt):
        if evt.delta:
            self._current_response_has_output = True
            self._bot_speech_active = True
        await super()._handle_evt_text_delta(evt)

    async def _handle_evt_audio_transcript_delta(self, evt):
        response_id = str(getattr(evt, "response_id", "") or "")
        if response_id and response_id in self._cancelled_audio_transcript_response_ids:
            return

        if evt.delta:
            self._current_response_has_output = True
            self._bot_speech_active = True
            buffer = self._audio_transcript_stream_buffers.get(response_id, "")
            buffer += evt.delta
            self._audio_transcript_deltas.setdefault(response_id, []).append(evt.delta)

            boundary = self._safe_transcript_boundary(buffer)
            if boundary > 0:
                chunk = buffer[:boundary]
                self._audio_transcript_stream_buffers[response_id] = buffer[boundary:]
                self._audio_transcript_emitted_text[response_id] = (
                    self._audio_transcript_emitted_text.get(response_id, "") + chunk
                )
                await self._push_output_transcript_text_frames(
                    chunk,
                    response_id=response_id or None,
                )
            else:
                self._audio_transcript_stream_buffers[response_id] = buffer

    async def _handle_evt_input_audio_transcription_delta(self, evt):
        item_id = self._input_transcription_item_id(evt)
        delta = str(getattr(evt, "delta", "") or "")
        if not delta:
            return

        transcript = self._input_transcript_stream_buffers.get(item_id, "") + delta
        self._input_transcript_stream_buffers[item_id] = transcript

        if self._on_user_transcription_delta:
            await self._on_user_transcription_delta(transcript.strip(), evt)

    @staticmethod
    def _input_transcription_item_id(evt: Any) -> str:
        return (
            str(getattr(evt, "item_id", "") or "").strip()
            or str(getattr(evt, "event_id", "") or "").strip()
            or "active-input"
        )

    async def handle_evt_input_audio_transcription_completed(self, evt):
        item_id = self._input_transcription_item_id(evt)
        await self._call_event_handler(
            "on_conversation_item_updated",
            item_id,
            None,
        )

        transcript = (
            str(getattr(evt, "transcript", "") or "").strip()
            or self._input_transcript_stream_buffers.get(item_id, "").strip()
        )
        self._input_transcript_stream_buffers.pop(item_id, None)
        if not transcript:
            return

        if item_id:
            if item_id in self._completed_input_audio_transcription_item_ids:
                return
            self._completed_input_audio_transcription_item_ids.add(item_id)

        if self._on_user_transcription_completed:
            await self._on_user_transcription_completed(transcript, evt)

    async def _handle_evt_audio_transcript_done(self, evt):
        response_id = str(getattr(evt, "response_id", "") or "")
        if response_id in self._completed_audio_transcript_responses:
            return
        self._completed_audio_transcript_responses.add(response_id)
        if response_id and response_id in self._cancelled_audio_transcript_response_ids:
            self._cancelled_audio_transcript_response_ids.discard(response_id)
            return

        parts = self._audio_transcript_deltas.pop(response_id, [])
        buffered_text = self._audio_transcript_stream_buffers.pop(response_id, "")
        emitted_text = self._audio_transcript_emitted_text.pop(response_id, "")

        if buffered_text:
            await self._push_output_transcript_text_frames(
                buffered_text,
                response_id=response_id or None,
            )
            return

        if not emitted_text:
            transcript = (evt.transcript or "".join(parts)).strip()
            if transcript:
                await self._push_output_transcript_text_frames(
                    transcript,
                    response_id=response_id or None,
                )

    async def _push_output_transcript_text_frames(
        self,
        text: str,
        response_id: str | None = None,
    ):
        llm_text_frame = LLMTextFrame(text)
        llm_text_frame.append_to_context = False
        if response_id:
            setattr(llm_text_frame, "response_id", response_id)
        await self.push_frame(llm_text_frame)

        tts_text_frame = TTSTextFrame(text, aggregated_by="sentence")
        tts_text_frame.includes_inter_frame_spaces = True
        if response_id:
            setattr(tts_text_frame, "response_id", response_id)
        await self.push_frame(tts_text_frame)

    async def _receive_task_handler(self):
        async for message in self._websocket:
            evt = events.parse_server_event(message)
            if evt.type == "session.created":
                await self._handle_evt_session_created(evt)
            elif evt.type == "session.updated":
                await self._handle_evt_session_updated(evt)
            elif evt.type == "response.output_audio.delta":
                await self._handle_evt_audio_delta(evt)
            elif evt.type == "response.output_audio.done":
                await self._handle_evt_audio_done(evt)
            elif evt.type == "conversation.item.added":
                await self._handle_evt_conversation_item_added(evt)
            elif evt.type == "conversation.item.done":
                await self._handle_evt_conversation_item_done(evt)
            elif evt.type == "conversation.item.input_audio_transcription.delta":
                await self._handle_evt_input_audio_transcription_delta(evt)
            elif evt.type == "conversation.item.input_audio_transcription.completed":
                await self.handle_evt_input_audio_transcription_completed(evt)
            elif evt.type == "conversation.item.retrieved":
                await self._handle_conversation_item_retrieved(evt)
            elif evt.type == "response.done":
                await self._handle_evt_response_done(evt)
            elif evt.type == "input_audio_buffer.speech_started":
                await self._handle_evt_speech_started(evt)
            elif evt.type == "input_audio_buffer.speech_stopped":
                await self._handle_evt_speech_stopped(evt)
            elif evt.type == "response.output_text.delta":
                await self._handle_evt_text_delta(evt)
            elif evt.type == "response.output_audio_transcript.delta":
                await self._handle_evt_audio_transcript_delta(evt)
            elif evt.type == "response.output_audio_transcript.done":
                await self._handle_evt_audio_transcript_done(evt)
            elif evt.type == "response.function_call_arguments.done":
                await self._handle_evt_function_call_arguments_done(evt)
            elif evt.type == "error":
                if not await self._maybe_handle_evt_retrieve_conversation_item_error(evt):
                    if evt.error.code == "response_cancel_not_active":
                        logger.debug(f"{self} {evt.error.message}")
                    elif evt.error.code == "conversation_already_has_active_response":
                        self._pending_response_create = True
                        logger.debug("[PIPECAT_REALTIME] Server still has active response; queued retry")
                    else:
                        await self._handle_evt_error(evt)
                        return


class _RealtimeContentEventBuffer:
    """WebSocket shim that defers content reveal until pre-tool speech ends."""

    def __init__(self, agent: "PipecatRealtimeVoiceAgent") -> None:
        self._agent = agent

    async def send_json(self, message: Any) -> None:
        await self._agent.send_or_defer_content_widget_message(message)


class PipecatRealtimeVoiceAgent(PipecatVoiceAgent):
    """Handle a browser call using OpenAI Realtime inside the Pipecat pipeline."""

    def _get_content_event_buffer(self) -> _RealtimeContentEventBuffer:
        buffer = getattr(self, "_content_event_buffer", None)
        if buffer is None:
            buffer = _RealtimeContentEventBuffer(self)
            self._content_event_buffer = buffer
        return buffer

    def _get_deferred_content_lock(self) -> asyncio.Lock:
        lock = getattr(self, "_deferred_content_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._deferred_content_lock = lock
        return lock

    def _get_deferred_content_messages(self) -> list[Any]:
        messages = getattr(self, "_deferred_content_messages", None)
        if messages is None:
            messages = []
            self._deferred_content_messages = messages
        return messages

    @staticmethod
    def _is_content_widget_message(message: Any) -> bool:
        return (
            isinstance(message, dict)
            and message.get("type") in CONTENT_DISPLAY_WIDGET_EVENT_TYPES
        )

    def _should_defer_content_widget_message(self, message: Any) -> bool:
        if not self._is_content_widget_message(message):
            return False
        llm = getattr(self, "_llm", None)
        should_wait = getattr(llm, "should_wait_for_response_speech", None)
        if callable(should_wait):
            return bool(should_wait())
        return bool(getattr(llm, "_bot_speech_active", False))

    async def send_or_defer_content_widget_message(self, message: Any) -> None:
        if not self._should_defer_content_widget_message(message):
            await self._websocket.send_json(message)
            return

        async with self._get_deferred_content_lock():
            self._get_deferred_content_messages().append(message)
        logger.info(
            "[PIPECAT_REALTIME] Deferred {} widget event until bot speech completes",
            message.get("type") if isinstance(message, dict) else type(message).__name__,
        )

    async def flush_deferred_content_messages(self, reason: str = "speech_complete") -> None:
        async with self._get_deferred_content_lock():
            messages = list(self._get_deferred_content_messages())
            self._get_deferred_content_messages().clear()

        llm = getattr(self, "_llm", None)
        if llm is not None:
            setattr(llm, "_current_response_has_output", False)
            setattr(llm, "_bot_speech_active", False)

        if messages:
            for message in messages:
                await self._websocket.send_json(message)

        create_deferred_response = getattr(
            llm,
            "create_deferred_response_after_speech",
            None,
        )
        if callable(create_deferred_response):
            await create_deferred_response()

        if messages:
            logger.info(
                "[PIPECAT_REALTIME] Flushed {} deferred content widget event(s) after {}",
                len(messages),
                reason,
            )

    async def flush_deferred_content_messages_if_no_speech(
        self,
        reason: str = "response_complete_no_speech",
    ) -> None:
        llm = getattr(self, "_llm", None)
        if bool(getattr(llm, "_current_response_has_output", False)) or bool(
            getattr(llm, "_bot_speech_active", False)
        ):
            return
        await self.flush_deferred_content_messages(reason)

    async def clear_deferred_content_messages(self, reason: str = "interruption") -> None:
        async with self._get_deferred_content_lock():
            count = len(self._get_deferred_content_messages())
            self._get_deferred_content_messages().clear()
        if count:
            logger.info(
                "[PIPECAT_REALTIME] Cleared {} deferred content widget event(s) on {}",
                count,
                reason,
            )

    def _get_voice_model(self) -> str:
        return os.getenv("PIPECAT_REALTIME_MODEL") or "gpt-realtime-2"

    def _register_tool_handlers(self, *, include_schedule_meeting: bool) -> None:
        original_websocket = self._websocket
        self._websocket = self._get_content_event_buffer()
        try:
            super()._register_tool_handlers(include_schedule_meeting=include_schedule_meeting)
        finally:
            self._websocket = original_websocket

    async def _handle_realtime_user_transcription(self, text: str, evt: Any) -> None:
        stripped = str(text or "").strip()
        if not stripped:
            return

        item_id = _HobbesOpenAIRealtimeLLMService._input_transcription_item_id(evt)
        seen_item_ids = getattr(self, "_realtime_user_transcription_item_ids", None)
        if seen_item_ids is None:
            seen_item_ids = set()
            self._realtime_user_transcription_item_ids = seen_item_ids
        if item_id:
            if item_id in seen_item_ids:
                return
            seen_item_ids.add(item_id)

        _append_bounded_history(
            self._conversation_history,
            f"User: {stripped}",
            max_entries=20,
        )
        if not hasattr(self, "_pending_user_message_segments"):
            self._pending_user_message_segments = []
        self._pending_user_message_segments.append(stripped)

        user_input_capture = getattr(self, "_user_input_capture", None)
        if user_input_capture is not None:
            user_input_capture._last_user_message = stripped
            user_input_capture._suggestion_request_id += 1
            user_input_capture._pending_suggestion_generation = True

            if self._session.active_playlist:
                await user_input_capture._cancel_active_playlist(
                    reason="realtime voice input"
                )

            asyncio.create_task(
                user_input_capture._persist_transcript(
                    speaker="user",
                    text=stripped,
                )
            )
            asyncio.create_task(
                user_input_capture._persist_widget_event(
                    "message_sent_voice",
                    {"text_preview": stripped[:100]},
                )
            )

        if self._mode == "browser" and self._websocket:
            try:
                await self._websocket.send_json(
                    {
                        "type": "transcription",
                        "text": stripped,
                        "userId": "user",
                        "timestamp": asyncio.get_event_loop().time(),
                        "isFinal": True,
                        "transcriptId": item_id,
                    }
                )
                logger.info(
                    "[PIPECAT_REALTIME] Sent user transcription to widget (item_id={}, length={})",
                    item_id or "unknown",
                    len(stripped),
                )
            except Exception as exc:
                logger.error(
                    "[PIPECAT_REALTIME] Failed to send user transcription to widget: {}",
                    exc,
                )

        async with self._idle_state_lock:
            if self._idle_warning_active:
                self._idle_warning_active = False
                self._idle_warning_sent_at = None
                try:
                    await self._websocket.send_json({"type": "idle_dismissed"})
                except Exception as exc:
                    logger.debug(
                        "[PIPECAT_REALTIME] Failed to send idle_dismissed after user transcription: {}",
                        exc,
                    )

    async def _handle_realtime_user_transcription_delta(self, text: str, evt: Any) -> None:
        stripped = str(text or "").strip()
        if not stripped or self._mode != "browser" or not self._websocket:
            return

        item_id = _HobbesOpenAIRealtimeLLMService._input_transcription_item_id(evt)
        try:
            await self._websocket.send_json(
                {
                    "type": "transcription",
                    "text": stripped,
                    "userId": "user",
                    "timestamp": asyncio.get_event_loop().time(),
                    "isFinal": False,
                    "transcriptId": item_id,
                }
            )
        except Exception as exc:
            logger.debug(
                "[PIPECAT_REALTIME] Failed to send interim user transcription to widget: {}",
                exc,
            )

    async def _resolve_required_api_keys(self) -> Optional[tuple[str, str]]:
        llm_api_key = os.getenv("OPENAI_API_KEY") or phone_config.openai_api_key
        if not llm_api_key:
            await self._close_startup_error(
                "Missing OPENAI_API_KEY environment variable for OpenAI Realtime voice."
            )
            return None
        return llm_api_key, ""

    def _initialize_services(
        self,
        *,
        llm_api_key: str,
        cartesia_api_key: str,
        system_instruction: str,
        tools: list,
    ) -> None:
        self._llm_model_name = self._get_voice_model()
        self._stt = None
        self._tts = None

        logger.info(
            "[PIPECAT_REALTIME] Initializing OpenAI Realtime service with model {}...",
            self._llm_model_name,
        )
        self._llm = _HobbesOpenAIRealtimeLLMService(
            api_key=llm_api_key,
            model=self._llm_model_name,
            on_user_transcription_delta=self._handle_realtime_user_transcription_delta,
            on_user_transcription_completed=self._handle_realtime_user_transcription,
            session_properties=events.SessionProperties(
                output_modalities=["audio"],
                tool_choice="auto",
                audio=events.AudioConfiguration(
                    input=events.AudioInput(
                        format=events.PCMAudioFormat(),
                        transcription=events.InputAudioTranscription(
                            model=os.getenv(
                                "PIPECAT_REALTIME_TRANSCRIPTION_MODEL",
                                "gpt-4o-transcribe",
                            ),
                        ),
                        noise_reduction=events.InputAudioNoiseReduction(type="near_field"),
                        turn_detection=events.SemanticTurnDetection(
                            eagerness="auto",
                            create_response=True,
                            interrupt_response=True,
                        ),
                    ),
                    output=events.AudioOutput(
                        format=events.PCMAudioFormat(),
                    ),
                ),
            ),
        )

    def _build_pipeline_task(
        self,
        *,
        transport: FastAPIWebsocketTransport,
        context_aggregator,
        user_idle_processor: IdleFrameProcessor,
        text_input_handler: FrameProcessor,
        playlist_narration_handler: FrameProcessor,
        speech_detector: FrameProcessor,
        transcript_noise_filter: FrameProcessor,
    ) -> PipelineTask:
        if not self._llm:
            raise RuntimeError("Realtime LLM service must be initialized before building pipeline")
        if (
            not self._user_input_capture
            or not self._text_streamer
            or not self._metrics_collector
            or not self._audio_recorder
        ):
            raise RuntimeError("Conversation processors must be initialized before building pipeline")

        pipeline = Pipeline(
            [
                transport.input(),
                _InputAudioResampler(target_sample_rate=OPENAI_REALTIME_AUDIO_SAMPLE_RATE),
                transcript_noise_filter,
                user_idle_processor,
                text_input_handler,
                self._user_input_capture,
                playlist_narration_handler,
                context_aggregator.user(),
                self._llm,
                speech_detector,
                self._text_streamer,
                self._metrics_collector,
                transport.output(),
                self._audio_recorder,
                context_aggregator.assistant(),
            ]
        )

        return PipelineTask(
            pipeline,
            params=PipelineParams(
                audio_in_sample_rate=16000,
                audio_out_sample_rate=OPENAI_REALTIME_AUDIO_SAMPLE_RATE,
                allow_interruptions=True,
                enable_metrics=True,
                enable_usage_metrics=True,
                report_only_initial_ttfb=True,
            ),
            idle_timeout_secs=600,
        )
