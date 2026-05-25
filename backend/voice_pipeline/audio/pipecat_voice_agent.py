"""
Pipecat-based voice agent using modular STT/LLM/TTS architecture.

Architecture:
- STT: Cartesia Ink-Whisper (high-accuracy speech recognition)
- LLM: GPT-5.5 via OpenAI Responses API
- TTS: Cartesia Sonic 3.5

This modular pipeline provides:
- Low-latency TTS
- Better control over token limits
- Natural, engaging voice quality
- Seamless interruption handling
"""
from __future__ import annotations

import asyncio
import os
import re
import time
import warnings
from typing import Any, Optional

from fastapi import WebSocket
from loguru import logger

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    EndFrame,
    Frame,
    FunctionCallInProgressFrame,
    FunctionCallResultFrame,
    InputAudioRawFrame,
    InputTextRawFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesAppendFrame,
    LLMTextFrame,
    MetricsFrame,
    OutputAudioRawFrame,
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
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.processors.idle_frame_processor import IdleFrameProcessor
from pipecat.serializers.base_serializer import FrameSerializer
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.services.cartesia.stt import CartesiaSTTService
from pipecat.services.cartesia.tts import CartesiaTTSService, GenerationConfig

# Import ElevenLabs TTS (commented out - can switch back)
# from pipecat.services.elevenlabs import ElevenLabsTTSService

from pipecat.transcriptions.language import Language

from pipecat.services.openai.responses.llm import OpenAIResponsesLLMService
from voice_pipeline.audio.pipecat_pipeline_lifecycle import PipecatPipelineLifecycleMixin
from voice_pipeline.audio.pipecat_run_startup import (
    PipecatRunStartupMixin,
    _RunBootstrap,
)

try:
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair

    OpenAILLMContext = None
    _HAS_UNIVERSAL_LLM_CONTEXT = True
except ImportError:
    from pipecat.processors.aggregators.openai_llm_context import OpenAILLMContext

    LLMContext = None
    LLMContextAggregatorPair = None
    _HAS_UNIVERSAL_LLM_CONTEXT = False

    warnings.filterwarnings(
        "ignore",
        message=r".*OpenAILLMContext.*deprecated.*",
        category=DeprecationWarning,
    )

__all__ = ["PipecatVoiceAgent", "_RunBootstrap"]

from voice_pipeline.audio.pipecat import (
    ResolvedTTSSettings,
    TimestampedAudioRecorder,
    _ContentToolTextGate,
    _MetricsCollector,
    _PLAYLIST_SEGMENT_CONTEXT_METADATA_KEY,
    _PLAYLIST_SEGMENT_LABEL_METADATA_KEY,
    _PlaylistNarrationFrameAdapter,
    _PlaylistNarrationQuestionGuard,
    _SpeechCompletionDetector,
    _TextInputFrameAdapter,
    _TextStreamer,
    _TranscriptNoiseFilter,
    _UserInputCapture,
    _append_bounded_history,
    _build_messages_append_frame,
    _build_standard_tools_schema,
    _dispatch_callback,
    _sanitize_context_messages,
)

# Import existing modules
from voice_pipeline import notifier
from voice_pipeline.conversation_control import DEFAULT_CONVERSATION_CONTROL_MODE
from voice_pipeline.core.models import PhoneCallSession
from voice_pipeline.config import phone_config, DEFAULT_CARTESIA_VOICE_ID
from voice_pipeline.audio.browser_websocket_serializer import BrowserWebsocketAudioSerializer
from voice_pipeline.audio.playlist_frames import PlaylistNarrationFrame

# Import tool definitions
from voice_pipeline.tools import get_all_tools

# Import Pipecat-specific tool handlers (separate from Gemini Live handlers)
from voice_pipeline.tools.pipecat_tool_handlers import (
    create_replay_video_handler,
    create_show_presentation_slide_handler,
    create_schedule_meeting_handler,
    create_fetch_video_segment_handler,
    create_show_documentation_handler,
)


# Session recording imports
from db.postgres.postgres_session import get_postgres_session
from db.repositories.session_recording_repository import SessionRecordingRepository
from db.repositories.session_diagnostics_repository import SessionDiagnosticsRepository
from db.repositories.session_transcript_repository import SessionTranscriptRepository
from db.repositories.session_token_usage_repository import SessionTokenUsageRepository
from db.repositories.session_tool_call_repository import SessionToolCallRepository
from db.repositories.session_widget_event_repository import SessionWidgetEventRepository
from voice_pipeline.services.analytics.phone_session_analytics_service import PhoneSessionAnalyticsService
from datetime import datetime, timezone
from services.langfuse_service import (
    trace_generation,
    flush_async as langfuse_flush_async,
    start_conversation_trace,
    end_conversation_trace,
    ConversationTrace,
    is_org_sales_agent_prompt_name,
)
from voice_pipeline.prompts import (
    render_decks_for_prompt,
)
from voice_pipeline.services.sales_agent_service import (
    get_sales_agent_for_org,
    get_org_pronunciation_state,
    get_organization_name_for_org,
    build_prompt_from_langfuse_or_local,
    build_prompt_config,
    get_content_strategy_note,
    build_visitor_company_section,
)
from voice_pipeline.services.localization import build_localization_terminology_section
from voice_pipeline.services.search.local_video_search_service import LocalVideoSearchService
from uuid import UUID


_PIPECAT_VOICE_REASONING_EFFORT_ENV = "PIPECAT_VOICE_REASONING_EFFORT"
_PIPECAT_VOICE_RESPONSES_REASONING_EFFORT_VALUES = {
    "none",
    "low",
    "medium",
    "high",
    "xhigh",
}
_PIPECAT_VOICE_VERBOSITY_ENV = "PIPECAT_VOICE_VERBOSITY"
_PIPECAT_VOICE_VERBOSITY_VALUES = {"low", "medium", "high"}
_CARTESIA_TTS_MODEL = "sonic-3.5"


# =============================================================================
# Helper Frame Processors
# =============================================================================
# =============================================================================
# Main Voice Agent
# =============================================================================


class PipecatVoiceAgent(PipecatRunStartupMixin, PipecatPipelineLifecycleMixin):
    """Handle a single call using modular Pipecat STT/LLM/TTS pipeline."""

    # Browser mic audio is normalized before it reaches the backend. Keep the
    # volume gate low enough that normal barge-in speech triggers interruption.
    BROWSER_VAD_CONFIDENCE = 0.7
    BROWSER_VAD_START_SECS = 0.2
    BROWSER_VAD_STOP_SECS = 0.2
    BROWSER_VAD_MIN_VOLUME = 0.08

    def __init__(
        self,
        *,
        websocket: WebSocket,
        session: PhoneCallSession,
        agent_manager,
        serializer: Optional[FrameSerializer] = None,
    ) -> None:
        self._websocket = websocket
        self._session = session
        self._agent_manager = agent_manager
        self._mode = "browser"
        self._serializer_override = serializer

        self._pipeline_task: Optional[PipelineTask] = None
        self._runner: Optional[PipelineRunner] = None
        self._shutdown_event = asyncio.Event()

        # Services
        self._stt: Optional[CartesiaSTTService] = None  # Cartesia STT
        self._llm: Optional[Any] = None
        self._tts: Optional[CartesiaTTSService] = None  # TTS service (Cartesia Sonic 3.5)

        # Unified conversation history for suggestion context (shared between TextStreamer and UserInputCapture)
        self._conversation_history: list[str] = []
        # Store system instruction for Langfuse tracing
        self._system_instruction: Optional[str] = None
        # Track pending user message segments for per-turn pairing.
        self._pending_user_message_segments: list[str] = []
        self._current_turn_user_segments: list[str] = []
        self._playlist_trace_user_text: Optional[str] = None

        self._context_aggregator = None
        self._chat_context: Optional[Any] = None
        self._standard_tools_schema: Optional[ToolsSchema] = None
        self._llm_model_name: Optional[str] = None
        self._metrics_collector: Optional[_MetricsCollector] = None
        self._token_usage_prompt = 0
        self._token_usage_completion = 0
        self._ttfb_logged_services: set[str] = set()
        self._metrics_lock = asyncio.Lock()

        # Track idle warning state
        self._idle_warning_active = False
        self._idle_warning_sent_at = None
        self._goodbye_in_progress = False  # Track if we're waiting for goodbye to finish
        self._idle_state_lock = asyncio.Lock()  # Protect concurrent access to idle state

        # Sales agent configuration
        self._sales_agent = None
        self._org_pronunciation_dict_id: Optional[str] = None
        self._org_pronunciation_version: Optional[str] = None
        # Langfuse prompt object for tracing (set when using Langfuse prompts)
        self._langfuse_prompt = None
        self._using_org_prompt_snapshot = False
        self._conversation_control_mode = DEFAULT_CONVERSATION_CONTROL_MODE

        # Video segments for suggestion context
        self._video_segments: list = []
        # Documentation pages for suggestion context
        self._documentation_pages: list = []

        # Company context injection state
        self._waiting_for_context = False
        self._pending_research_domain = None
        self._welcome_prompt_sent = False
        self._context_injection_lock = asyncio.Lock()  # Protect concurrent inject/skip operations
        self._context_poll_task: Optional[asyncio.Task] = None  # Background DB poller
        self._pipeline_ready_sent = False  # Track whether pipeline_ready signal was sent to widget

        # Pipeline error tracking for Langfuse tracing
        self._pipeline_error: Optional[str] = None
        # Unified conversation trace for Langfuse.
        self._conversation_trace: Optional[ConversationTrace] = None

        # Audio recording state - using custom timestamp-based recorder
        self._audio_recorder: Optional[TimestampedAudioRecorder] = None
        self._text_streamer: Optional[_TextStreamer] = None
        self._content_tool_text_gate: Optional[_ContentToolTextGate] = None
        self._user_input_capture: Optional[_UserInputCapture] = None

    def _create_user_input_capture(self) -> "_UserInputCapture":
        self._user_input_capture = _UserInputCapture(
            session=self._session,
            agent=self,
            websocket=self._websocket,
            mode=self._mode,
        )
        return self._user_input_capture

    def _create_speech_detector(
        self,
        *,
        user_input_capture: "_UserInputCapture",
    ) -> "_SpeechCompletionDetector":
        return _SpeechCompletionDetector(
            agent=self,
            websocket=self._websocket,
            mode=self._mode,
            user_input_capture=user_input_capture,
        )

    def _create_audio_recorder(self) -> TimestampedAudioRecorder:
        self._audio_recorder = TimestampedAudioRecorder(target_sample_rate=44100)
        return self._audio_recorder

    def _create_text_input_handler(self) -> FrameProcessor:
        return _TextInputFrameAdapter()

    def _create_playlist_narration_handler(self) -> FrameProcessor:
        return _PlaylistNarrationFrameAdapter(
            conversation_control_mode=self._conversation_control_mode,
        )

    def _create_transcript_noise_filter(self) -> FrameProcessor:
        return _TranscriptNoiseFilter()

    async def run(self) -> None:
        """Start the voice pipeline and initialize unified call tracing."""
        self._conversation_trace = start_conversation_trace(
            session_id=str(self._session.call_id),
            name="pipecat-voice-call",
            user_id=self._session.email or self._session.widget_user_id,
            metadata={
                "organization_id": str(self._session.organization_id) if self._session.organization_id else None,
                "mode": self._mode,
                "call_id": str(self._session.call_id),
            },
        )
        await PipecatRunStartupMixin.run(self)

    async def _close_startup_error(self, message: str) -> None:
        logger.error(message)
        await self._websocket.close()

    def _get_voice_model(self) -> str:
        configured = os.getenv("PIPECAT_VOICE_MODEL")
        if configured:
            return configured
        return "gpt-5.5"

    def _get_openai_choice(
        self,
        *,
        env_name: str,
        allowed_values: set[str],
        default_value: str,
    ) -> str:
        configured = os.getenv(env_name)
        if not configured:
            return default_value

        normalized = configured.strip().lower()
        if normalized in allowed_values:
            return normalized

        logger.warning(
            "[PIPECAT] Ignoring invalid {}='{}'. Allowed values: {}. Using default '{}'",
            env_name,
            configured,
            ", ".join(sorted(allowed_values)),
            default_value,
        )
        return default_value

    def _build_openai_responses_llm_extra_params(self) -> dict[str, Any]:
        reasoning_effort = self._get_openai_choice(
            env_name=_PIPECAT_VOICE_REASONING_EFFORT_ENV,
            allowed_values=_PIPECAT_VOICE_RESPONSES_REASONING_EFFORT_VALUES,
            default_value="low",
        )
        verbosity = self._get_openai_choice(
            env_name=_PIPECAT_VOICE_VERBOSITY_ENV,
            allowed_values=_PIPECAT_VOICE_VERBOSITY_VALUES,
            default_value="low",
        )

        return {
            "reasoning": {"effort": reasoning_effort},
            "text": {"verbosity": verbosity},
        }

    def _build_openai_responses_llm_kwargs(
        self,
        *,
        api_key: str,
        model_name: str,
        tools: list,
    ) -> dict[str, Any]:
        extra = self._build_openai_responses_llm_extra_params()
        settings = OpenAIResponsesLLMService.Settings(
            model=model_name,
            extra=extra,
        )
        if extra:
            logger.info(
                "[PIPECAT] OpenAI Responses LLM extra params enabled: {}",
                sorted(extra.keys()),
            )
        return {
            "api_key": api_key,
            "settings": settings,
            "tools": tools,
        }

    def _resolve_tts_settings(self) -> ResolvedTTSSettings:
        voice_settings = getattr(self._sales_agent, "voice_settings", None) if self._sales_agent else None
        if not isinstance(voice_settings, dict):
            voice_settings = {}

        voice_id = voice_settings.get("voice_id")
        if isinstance(voice_id, str):
            voice_id = voice_id.strip() or None
        else:
            voice_id = None

        raw_speed = voice_settings.get("speed")
        try:
            speed = float(raw_speed) if raw_speed is not None else 0.9
        except (TypeError, ValueError):
            speed = 0.9
        speed = min(max(speed, 0.6), 1.5)

        raw_emotion = voice_settings.get("emotion")
        emotion = raw_emotion.strip().lower() if isinstance(raw_emotion, str) and raw_emotion.strip() else "confident"

        return ResolvedTTSSettings(
            voice_id=voice_id or phone_config.default_voice_id or DEFAULT_CARTESIA_VOICE_ID,
            speed=speed,
            emotion=emotion,
            pronunciation_dict_id=self._org_pronunciation_dict_id,
        )

    def _build_cartesia_tts_kwargs(self, tts_settings: ResolvedTTSSettings) -> dict[str, Any]:
        generation_config = GenerationConfig(
            speed=tts_settings.speed,
            emotion=tts_settings.emotion,
        )

        settings_cls = getattr(CartesiaTTSService, "Settings", None)
        if settings_cls:
            settings_kwargs: dict[str, Any] = {
                "language": Language.EN,
                "generation_config": generation_config,
            }
            if tts_settings.pronunciation_dict_id:
                settings_kwargs["pronunciation_dict_id"] = tts_settings.pronunciation_dict_id

            try:
                return {"settings": settings_cls(**settings_kwargs)}
            except TypeError:
                settings_kwargs.pop("pronunciation_dict_id", None)
                try:
                    return {"settings": settings_cls(**settings_kwargs)}
                except TypeError:
                    pass

        input_params_cls = getattr(CartesiaTTSService, "InputParams", None)
        if input_params_cls:
            params_kwargs: dict[str, Any] = {
                "language": Language.EN,
                "generation_config": generation_config,
            }
            if tts_settings.pronunciation_dict_id:
                params_kwargs["pronunciation_dict_id"] = tts_settings.pronunciation_dict_id

            try:
                return {"params": input_params_cls(**params_kwargs)}
            except TypeError:
                params_kwargs.pop("pronunciation_dict_id", None)
                try:
                    return {"params": input_params_cls(**params_kwargs)}
                except TypeError:
                    pass

        return {}

    async def _resolve_required_api_keys(self) -> Optional[tuple[str, str]]:
        llm_api_key = os.getenv("OPENAI_API_KEY") or phone_config.openai_api_key
        if not llm_api_key:
            await self._close_startup_error(
                "Missing OPENAI_API_KEY environment variable for OpenAI voice LLM."
            )
            return None

        cartesia_api_key = os.getenv("CARTESIA_API_KEY")

        if not cartesia_api_key:
            await self._close_startup_error("Missing CARTESIA_API_KEY environment variable for Cartesia STT/TTS.")
            return None
        return llm_api_key, cartesia_api_key

    def _build_serializer(self) -> FrameSerializer:
        if self._serializer_override is not None:
            return self._serializer_override
        return BrowserWebsocketAudioSerializer()

    def _build_transport(self, serializer: FrameSerializer) -> FastAPIWebsocketTransport:
        return FastAPIWebsocketTransport(
            websocket=self._websocket,
            params=FastAPIWebsocketParams(
                audio_in_enabled=True,
                audio_out_enabled=True,
                add_wav_header=False,
                vad_enabled=True,
                vad_analyzer=SileroVADAnalyzer(params=VADParams(
                    confidence=self.BROWSER_VAD_CONFIDENCE,
                    start_secs=self.BROWSER_VAD_START_SECS,
                    stop_secs=self.BROWSER_VAD_STOP_SECS,
                    min_volume=self.BROWSER_VAD_MIN_VOLUME,
                )),
                vad_audio_passthrough=True,
                serializer=serializer,
            ),
        )

    async def _load_sales_agent(self) -> None:
        if self._session.organization_id:
            self._sales_agent = await get_sales_agent_for_org(self._session.organization_id)
            (
                self._org_pronunciation_dict_id,
                self._org_pronunciation_version,
            ) = await get_org_pronunciation_state(self._session.organization_id)
        else:
            self._sales_agent = None
            self._org_pronunciation_dict_id = None
            self._org_pronunciation_version = None

    async def _prepare_instruction_and_tools(self) -> tuple[str, bool, list]:
        system_instruction = await self._build_system_instruction()
        include_schedule_meeting = bool(phone_config.cal_com_link or self._session.calendar_link)
        include_video_tools = bool(getattr(self._sales_agent, "use_all_videos", True)) if self._sales_agent else True
        include_slides = bool(getattr(self._sales_agent, "use_active_deck", True)) if self._sales_agent else True
        include_documentation = bool(getattr(self._sales_agent, "use_documentation", True)) if self._sales_agent else True
        prompt_config = build_prompt_config(
            self._sales_agent,
            self._session.metadata.get("organization_name")
            or self._session.metadata.get("company_name"),
        )
        self._conversation_control_mode = prompt_config.conversation_control_mode
        tools = get_all_tools(
            include_schedule_meeting=include_schedule_meeting,
            include_memory_lookup=False,
            include_video_tools=include_video_tools,
            include_slides=include_slides,
            include_documentation=include_documentation,
            conversation_control_mode=prompt_config.conversation_control_mode,
        )
        self._system_instruction = system_instruction

        logger.info(
            "[SYSTEM_SETUP] System instruction length: {} chars, Tools count: {}, Tools JSON size: {} chars",
            len(system_instruction),
            len(tools),
            len(str(tools)),
        )
        self._standard_tools_schema = _build_standard_tools_schema(tools)
        return system_instruction, include_schedule_meeting, tools

    def _initialize_services(
        self,
        *,
        llm_api_key: str,
        cartesia_api_key: str,
        system_instruction: str,
        tools: list,
    ) -> None:
        self._llm_model_name = self._get_voice_model()

        logger.info("[PIPECAT] Initializing Cartesia STT service...")
        self._stt = CartesiaSTTService(
            api_key=cartesia_api_key,
            model="ink-whisper",
        )

        logger.info(
            "[PIPECAT] Initializing OpenAI Responses LLM service with model {}...",
            self._llm_model_name,
        )
        self._llm = OpenAIResponsesLLMService(
            **self._build_openai_responses_llm_kwargs(
                api_key=llm_api_key,
                model_name=self._llm_model_name,
                tools=tools,
            )
        )

        logger.info("[PIPECAT] Initializing Cartesia {} TTS service...", _CARTESIA_TTS_MODEL)
        tts_settings = self._resolve_tts_settings()
        cartesia_tts_kwargs = self._build_cartesia_tts_kwargs(tts_settings)
        self._tts = CartesiaTTSService(
            api_key=cartesia_api_key,
            voice_id=tts_settings.voice_id,
            model=_CARTESIA_TTS_MODEL,
            encoding="pcm_s16le",
            sample_rate=44100,
            **cartesia_tts_kwargs,
        )

    def _register_tool_handlers(self, *, include_schedule_meeting: bool) -> None:
        if not self._llm:
            return

        include_video_tools = bool(getattr(self._sales_agent, "use_all_videos", True)) if self._sales_agent else True
        include_slides = bool(getattr(self._sales_agent, "use_active_deck", True)) if self._sales_agent else True
        include_documentation = bool(getattr(self._sales_agent, "use_documentation", True)) if self._sales_agent else True

        try:
            logger.info("[TOOL_REGISTRATION] Registering tool handlers on voice LLM...")
            registered_count = 0

            if include_video_tools:
                replay_video_handler = create_replay_video_handler(
                    self._session,
                    self._websocket,
                    conversation_trace=self._conversation_trace,
                )
                self._llm.register_function("replay_video", replay_video_handler)
                registered_count += 1

            if include_slides:
                show_presentation_slide_handler = create_show_presentation_slide_handler(
                    self._session,
                    self._websocket,
                    conversation_trace=self._conversation_trace,
                )
                self._llm.register_function("show_presentation_slide", show_presentation_slide_handler)
                registered_count += 1

            if include_video_tools:
                fetch_video_segment_handler = create_fetch_video_segment_handler(
                    self._session,
                    self._websocket,
                    conversation_trace=self._conversation_trace,
                )
                self._llm.register_function("fetch_video_segment", fetch_video_segment_handler)
                registered_count += 1

            if include_documentation:
                show_documentation_handler = create_show_documentation_handler(
                    self._session,
                    self._websocket,
                    conversation_trace=self._conversation_trace,
                )
                self._llm.register_function("show_documentation", show_documentation_handler)
                registered_count += 1

            if include_schedule_meeting:
                schedule_meeting_handler = create_schedule_meeting_handler(
                    self._session,
                    self._websocket,
                    conversation_trace=self._conversation_trace,
                )
                self._llm.register_function("schedule_meeting", schedule_meeting_handler)
                registered_count += 1

            logger.info(
                "[TOOL_REGISTRATION] Successfully registered {} tool handlers (videos={}, slides={}, docs={}, meeting={})",
                registered_count,
                include_video_tools,
                include_slides,
                include_documentation,
                include_schedule_meeting,
            )
        except Exception as exc:
            logger.error("Failed to register tools: {}", exc, exc_info=True)

    def _sanitize_chat_context_messages(self) -> None:
        if not self._chat_context:
            return

        get_messages = getattr(self._chat_context, "get_messages", None)
        if callable(get_messages):
            messages = get_messages()
        else:
            messages = getattr(self._chat_context, "messages", None)

        if not isinstance(messages, list):
            return

        sanitized_messages = _sanitize_context_messages(messages)
        if sanitized_messages == messages:
            return

        set_messages = getattr(self._chat_context, "set_messages", None)
        if callable(set_messages):
            set_messages(sanitized_messages)
        elif isinstance(getattr(self._chat_context, "messages", None), list):
            self._chat_context.messages[:] = sanitized_messages

    def _append_assistant_response_to_chat_context(self, response_text: str) -> None:
        if not self._chat_context:
            return

        content = (response_text or "").strip()
        if not content:
            return

        get_messages = getattr(self._chat_context, "get_messages", None)
        if callable(get_messages):
            messages = get_messages()
        else:
            messages = getattr(self._chat_context, "messages", None)

        assistant_message = {"role": "assistant", "content": content}

        if isinstance(messages, list):
            last_message = messages[-1] if messages else None
            if (
                isinstance(last_message, dict)
                and last_message.get("role") == "assistant"
                and isinstance(last_message.get("content"), str)
                and last_message["content"].strip() == content
            ):
                return

            add_message = getattr(self._chat_context, "add_message", None)
            if callable(add_message):
                add_message(assistant_message)
            else:
                messages.append(assistant_message)
                set_messages = getattr(self._chat_context, "set_messages", None)
                if callable(set_messages):
                    set_messages(messages)
            return

        add_message = getattr(self._chat_context, "add_message", None)
        if callable(add_message):
            add_message(assistant_message)

    def _initialize_context_aggregator(self):
        if not self._llm:
            raise RuntimeError("LLM must be initialized before context aggregator setup")

        messages: list[dict[str, Any]] = []
        if self._system_instruction:
            messages.append({"role": "system", "content": self._system_instruction})
        if _HAS_UNIVERSAL_LLM_CONTEXT and LLMContextAggregatorPair and LLMContext:
            context = LLMContext(messages=messages, tools=self._standard_tools_schema)
            context_aggregator = LLMContextAggregatorPair(context)
        else:
            context = OpenAILLMContext(messages, tools=self._standard_tools_schema)
            context_aggregator = self._llm.create_context_aggregator(context)
        self._chat_context = context
        self._sanitize_chat_context_messages()
        self._context_aggregator = context_aggregator

        self._metrics_collector = _MetricsCollector(
            on_llm_usage=self._handle_llm_usage,
            on_ttfb=self._handle_ttfb_metric,
            on_processing=self._handle_processing_metric,
            on_tts_usage=self._handle_tts_usage,
        )

        def on_agent_response(response_text: str):
            self._append_assistant_response_to_chat_context(response_text)
            _append_bounded_history(
                self._conversation_history,
                f"Agent: {response_text}",
                max_entries=20,
            )
            if (
                self._conversation_trace
                and (
                    self._current_turn_user_segments
                    or self._pending_user_message_segments
                )
            ):
                all_segments = self._current_turn_user_segments.copy()
                if self._pending_user_message_segments:
                    all_segments = self._current_turn_user_segments + self._pending_user_message_segments
                    logger.info(
                        "[TURN_PAIR] Merging {} late segments into current turn: {}",
                        len(self._pending_user_message_segments),
                        self._pending_user_message_segments,
                    )
                    self._pending_user_message_segments = []
                user_text = " ".join(all_segments)
                self._conversation_trace.add_conversation_turn(
                    user_text=user_text,
                    assistant_text=response_text,
                    model=self._llm_model_name or self._get_voice_model(),
                )
                if self._session.active_playlist:
                    self._playlist_trace_user_text = user_text
                else:
                    self._playlist_trace_user_text = None
                self._current_turn_user_segments = []
            elif (
                self._conversation_trace
                and self._playlist_trace_user_text
                and self._session.active_playlist
            ):
                self._conversation_trace.append_to_last_assistant_turn(response_text)

        def on_llm_start() -> None:
            """Snapshot user segments when LLM starts generating a response."""
            if self._pending_user_message_segments:
                self._current_turn_user_segments = self._pending_user_message_segments.copy()
                self._pending_user_message_segments = []
                logger.info(
                    "[LLM_START] Captured {} user segments: {}",
                    len(self._current_turn_user_segments),
                    self._current_turn_user_segments,
                )
            else:
                logger.info(
                    "[LLM_START] No new user segments (tool follow-up) - preserving existing: {}",
                    self._current_turn_user_segments[:1] if self._current_turn_user_segments else [],
                )

        self._text_streamer = _TextStreamer(
            websocket=self._websocket,
            mode=self._mode,
            session=self._session,
            on_response_complete=on_agent_response,
            on_llm_start=on_llm_start,
        )
        self._content_tool_text_gate = _ContentToolTextGate()
        return context_aggregator

    async def _handle_user_idle(self, _processor: IdleFrameProcessor, _retry_count: int = 0) -> bool:
        logger.info("[IDLE_DETECTION] User idle detected (warning_active={})", self._idle_warning_active)
        try:
            async with self._idle_state_lock:
                current_time = time.time()

                if self._idle_warning_active and self._idle_warning_sent_at:
                    time_since_warning = current_time - self._idle_warning_sent_at
                    logger.info("[IDLE_DETECTION] Warning active for {:.1f}s", time_since_warning)

                    if time_since_warning >= 120.0:
                        logger.info("[IDLE_DETECTION] User didn't respond - triggering goodbye")
                        self._idle_warning_active = False
                        self._idle_warning_sent_at = None
                        self._goodbye_in_progress = True

                        if self._pipeline_task:
                            await self._pipeline_task.queue_frames([
                                InputTextRawFrame(text="[System: User hasn't responded. Say goodbye briefly.]")
                            ])
                            logger.info("[IDLE_DETECTION] Queued goodbye message, waiting for BotStoppedSpeakingFrame")
                        return False
                    return True

                logger.info("[IDLE_DETECTION] First idle detection - checking in")
                self._idle_warning_active = True
                self._idle_warning_sent_at = current_time
                if self._pipeline_task:
                    await self._pipeline_task.queue_frames([
                        InputTextRawFrame(text="[System: User silent. Check if they're still there.]")
                    ])
                return True
        except Exception as exc:
            logger.error("[IDLE_DETECTION] Failed to handle idle: {}", exc, exc_info=True)
            return False

    def _build_user_idle_processor(self) -> IdleFrameProcessor:
        return IdleFrameProcessor(
            callback=self._handle_user_idle,
            timeout=180.0,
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
        if not self._stt or not self._llm or not self._tts:
            raise RuntimeError("Audio/LLM/TTS services must be initialized before building pipeline")
        if not self._user_input_capture or not self._text_streamer or not self._metrics_collector or not self._audio_recorder or not self._content_tool_text_gate:
            raise RuntimeError("Conversation processors must be initialized before building pipeline")
        playlist_narration_question_guard = _PlaylistNarrationQuestionGuard(session=self._session)

        pipeline = Pipeline(
            [
                transport.input(),
                self._stt,
                transcript_noise_filter,
                user_idle_processor,
                text_input_handler,
                self._user_input_capture,
                playlist_narration_handler,
                context_aggregator.user(),
                self._llm,
                self._content_tool_text_gate,
                playlist_narration_question_guard,
                self._tts,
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
                audio_out_sample_rate=44100,
                allow_interruptions=True,
                enable_metrics=True,
                enable_usage_metrics=True,
                report_only_initial_ttfb=True,
            ),
            idle_timeout_secs=600,
        )

    def _register_event_handlers(self, *, transport: FastAPIWebsocketTransport) -> None:
        if not self._pipeline_task:
            raise RuntimeError("Pipeline task must be initialized before registering event handlers")

        @self._pipeline_task.event_handler("on_pipeline_started")
        async def _on_pipeline_started(_task, _frame) -> None:
            await self._handle_pipeline_started()

        @transport.event_handler("on_client_connected")
        async def _on_client_connected(_transport, _client) -> None:
            await self._handle_client_connected()

        @transport.event_handler("on_client_disconnected")
        async def _on_client_disconnected(_transport, _client) -> None:
            logger.info("Stream disconnected for call {}", self._session.call_id)
            await self.shutdown()

    async def _queue_welcome_prompt(self, *, greeting_text: str, exact: bool) -> None:
        if not self._pipeline_task:
            return
        if exact:
            prompt = f'Say exactly this greeting, nothing more: "{greeting_text}"'
        else:
            prompt = f'Say this greeting: "{greeting_text}"'
        await self._pipeline_task.queue_frames([
            _build_messages_append_frame(
                messages=[{"role": "user", "content": prompt}],
                run_llm=True,
            )
        ])
        self._welcome_prompt_sent = True

    async def _handle_pipeline_started(self) -> None:
        logger.info(
            "[EVENT] on_pipeline_started triggered for call {} (_welcome_prompt_sent={})",
            self._session.call_id,
            self._welcome_prompt_sent,
        )

        if self._audio_recorder:
            self._audio_recorder.start_recording()
            logger.info("[AUDIO_RECORDING] Started recording for call {}", self._session.call_id)

        if self._mode == "browser" and self._websocket and not self._pipeline_ready_sent:
            try:
                await self._websocket.send_json({"type": "pipeline_ready"})
                self._pipeline_ready_sent = True
                logger.info("[EVENT] Sent pipeline_ready to widget for call {}", self._session.call_id)
            except Exception as exc:
                logger.warning("[EVENT] Failed to send pipeline_ready: {}", exc)

        if self._welcome_prompt_sent:
            logger.warning("[EVENT] Welcome prompt already sent, SKIPPING duplicate!")
            return

        if self._session.metadata.get("research_pending"):
            self._waiting_for_context = True
            self._pending_research_domain = self._session.metadata.get("research_domain")
            logger.info(
                "[EVENT] Research pending for domain '{}', WAITING for context before greeting",
                self._pending_research_domain or "unknown",
            )
            if not self._context_poll_task or self._context_poll_task.done():
                self._context_poll_task = asyncio.create_task(self._poll_for_context())
            return

        await self._send_welcome_greeting()

    async def _handle_client_connected(self) -> None:
        logger.info("[EVENT] on_client_connected triggered for call {} (mode=Browser)", self._session.call_id)

        if self._websocket and not self._pipeline_ready_sent:
            try:
                await self._websocket.send_json({"type": "pipeline_ready"})
                self._pipeline_ready_sent = True
                logger.info("[EVENT] Sent pipeline_ready (fallback) to widget for call {}", self._session.call_id)
            except Exception as exc:
                logger.warning("[EVENT] Failed to send pipeline_ready (fallback): {}", exc)

        if self._welcome_prompt_sent:
            logger.info("[EVENT] Browser mode - welcome already sent in on_pipeline_started, skipping")
            return

        if self._session.metadata.get("research_pending"):
            logger.info("[EVENT] Browser mode - research pending, WAITING for context before greeting")
            self._waiting_for_context = True
            self._pending_research_domain = self._session.metadata.get("research_domain")
            if not self._context_poll_task or self._context_poll_task.done():
                self._context_poll_task = asyncio.create_task(self._poll_for_context())
            return

        logger.warning("[EVENT] Browser mode - on_pipeline_started hasn't sent welcome yet, using standard greeting path")
        await self._send_welcome_greeting(company_context=self._session.visitor_company_context)

    async def shutdown(self) -> None:
        """Gracefully shutdown the pipeline."""
        if self._shutdown_event.is_set():
            return

        logger.info("[PIPECAT] Shutting down voice agent...")
        self._shutdown_event.set()
        self._cancel_context_poll()

        # Send EndFrame to start pipeline shutdown
        # This will stop accepting new input and let existing frames drain
        # NOTE: Recording continues! We stop it in run() finally block after pipeline fully drains
        if self._pipeline_task:
            try:
                await self._pipeline_task.queue_frames([EndFrame()])
            except Exception:
                pass

        # Log token usage summary
        if self._token_usage_prompt or self._token_usage_completion:
            logger.info(
                "Call {} token usage summary: prompt={}, completion={}",
                self._session.call_id,
                self._token_usage_prompt,
                self._token_usage_completion,
            )

        # NOTE: Audio upload and finalization moved to run() finally block
        # to ensure they happen AFTER the pipeline fully drains and recording stops

        # Unregister from agent manager and broadcast disconnected status
        await self._agent_manager.unregister_media_agent(self._session.call_id, self)
        await notifier.broadcast_status(str(self._session.call_id), "disconnected", self._session.metadata)

    def _cancel_context_poll(self) -> None:
        """Cancel the background DB polling task if running."""
        if self._context_poll_task and not self._context_poll_task.done():
            self._context_poll_task.cancel()
            self._context_poll_task = None

    async def inject_company_context(self, context: "VisitorCompanyContext") -> None:
        """
        Inject company context mid-session and trigger greeting.

        This is called when company research completes after the session has started.
        The agent waits silently until this is called, then sends the greeting with
        full personalization.

        Args:
            context: The visitor company context from research
        """
        async with self._context_injection_lock:
            # Check if still waiting (prevent double greeting if skip was already called)
            if not self._waiting_for_context:
                logger.warning(
                    "[CONTEXT_INJECTION] Context injection called but not waiting (already processed). Call: {}",
                    self._session.call_id
                )
                return

            self._cancel_context_poll()

            logger.info(
                "[CONTEXT_INJECTION] Injecting company context for {} into call {}",
                context.company_name,
                self._session.call_id
            )

            # Update session with context
            self._session.visitor_company_context = context

            # Clear waiting flag
            self._waiting_for_context = False

            # Send the welcome greeting with company context
            # Pass the updated company context directly to the greeting turn.
            await self._send_welcome_greeting(company_context=context)

            logger.info("[CONTEXT_INJECTION] Greeting sent with company context for {}", context.company_name)

    async def skip_research(self) -> None:
        """
        Skip company research and proceed with generic greeting.

        This is called when the user explicitly skips research. The agent will
        stop waiting for context and send a generic greeting immediately.
        """
        async with self._context_injection_lock:
            # Check if still waiting (prevent double greeting if inject was already called)
            if not self._waiting_for_context:
                logger.warning(
                    "[RESEARCH_SKIP] Skip called but not waiting (already processed). Call: {}",
                    self._session.call_id
                )
                return

            self._cancel_context_poll()

            logger.info(
                "[RESEARCH_SKIP] User skipped research for call {}, proceeding with generic greeting",
                self._session.call_id
            )

            # Clear waiting flag
            self._waiting_for_context = False

            # Send the welcome greeting without company context
            await self._send_welcome_greeting(company_context=None)

            logger.info("[RESEARCH_SKIP] Generic greeting sent for call {}", self._session.call_id)

    async def _poll_for_context(self) -> None:
        """Poll Postgres for context injection or research-skip written by another task."""
        from voice_pipeline.repository.postgres_call_session_repository import PostgresCallSessionRepository
        repo = PostgresCallSessionRepository()

        logger.info("[CONTEXT_POLL] Starting DB poll for call {}", self._session.call_id)
        try:
            while self._waiting_for_context and not self._shutdown_event.is_set():
                await asyncio.sleep(2)
                try:
                    db_session = await repo.get_by_call_id(self._session.call_id)
                    if db_session is None:
                        continue

                    if db_session.visitor_company_context is not None:
                        logger.info("[CONTEXT_POLL] Found company context in DB for call {}", self._session.call_id)
                        await self.inject_company_context(db_session.visitor_company_context)
                        return

                    if db_session.metadata.get("research_skipped"):
                        logger.info("[CONTEXT_POLL] Found research_skipped flag in DB for call {}", self._session.call_id)
                        await self.skip_research()
                        return
                except Exception as exc:
                    logger.debug("[CONTEXT_POLL] Poll error (will retry): {}", exc)
        except asyncio.CancelledError:
            logger.debug("[CONTEXT_POLL] Polling cancelled for call {}", self._session.call_id)
        finally:
            current_task = asyncio.current_task()
            if self._context_poll_task is current_task:
                self._context_poll_task = None

    async def _upload_audio_recording(self) -> None:
        """Upload timestamp-aligned audio recording to Supabase Storage."""
        if not self._audio_recorder:
            logger.info(f"[AUDIO_UPLOAD] No audio recorder for session {self._session.call_id}")
            return

        import tempfile
        import os

        temp_dir = None
        try:
            # Get properly aligned stereo audio using timestamps
            audio_data, sample_rate = self._audio_recorder.get_aligned_stereo_audio()

            if not audio_data:
                logger.info(f"[AUDIO_UPLOAD] No audio to upload for session {self._session.call_id}")
                return

            from services.storage_service import storage_service
            from voice_pipeline.services.recording.recording_processing_service import STORAGE_BUCKET

            # Create temp directory for processing
            temp_dir = tempfile.mkdtemp(prefix="hobbes_audio_")

            logger.info(f"[AUDIO_UPLOAD] Aligned stereo audio: {len(audio_data)} bytes, sample_rate={sample_rate}")

            # Write raw PCM and convert to MP3 with ffmpeg
            input_pcm = os.path.join(temp_dir, "input.pcm")
            output_mp3 = os.path.join(temp_dir, "output.mp3")

            with open(input_pcm, 'wb') as f:
                f.write(audio_data)

            # Convert PCM to MP3
            # -f s16le: signed 16-bit little-endian PCM
            # -ar: sample rate
            # -ac 2: stereo input
            ffmpeg_cmd = [
                "ffmpeg", "-y",
                "-f", "s16le", "-ar", str(sample_rate), "-ac", "2", "-i", input_pcm,
                "-c:a", "libmp3lame", "-b:a", "128k",
                output_mp3
            ]

            logger.info(f"[AUDIO_UPLOAD] Converting to MP3...")
            proc = await asyncio.create_subprocess_exec(
                *ffmpeg_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, stderr = await proc.communicate()

            if proc.returncode != 0:
                logger.error(f"[AUDIO_UPLOAD] ffmpeg failed: {stderr.decode()}")
                return

            # Read the MP3
            with open(output_mp3, 'rb') as f:
                mp3_audio = f.read()

            # Upload to storage
            storage_path = f"session_audio/{self._session.organization_id}/{self._session.call_id}.mp3"

            public_url = await storage_service.upload_bytes(
                bucket=STORAGE_BUCKET,
                file_path=storage_path,
                data=mp3_audio,
                content_type="audio/mpeg",
            )

            file_size = len(mp3_audio)

            # Calculate duration from raw audio length (stereo 16-bit)
            duration_seconds = len(audio_data) // (sample_rate * 2 * 2)

            # Update session recording in database
            from db.postgres.postgres_session import get_postgres_session
            from db.repositories.session_recording_repository import SessionRecordingRepository

            if not self._session.session_recording_id:
                logger.warning(f"[AUDIO_UPLOAD] Cannot update database - no session_recording_id available")
            else:
                async with get_postgres_session() as db_session:
                    repo = SessionRecordingRepository(db_session)
                    success = await repo.update_by_id(
                        session_id=str(self._session.session_recording_id),
                        update_data={
                            "audio_recording_url": public_url,
                            "audio_duration_seconds": duration_seconds,
                        }
                    )
                    if success:
                        logger.info(f"[AUDIO_UPLOAD] ✓ Database updated")
                    else:
                        logger.error(f"[AUDIO_UPLOAD] ✗ Session not found in database")

            logger.info(f"[AUDIO_UPLOAD] ✓ Uploaded: {public_url}, duration: {duration_seconds}s, size: {file_size} bytes")

        except Exception as e:
            logger.error(f"[AUDIO_UPLOAD] Failed to upload audio: {e}", exc_info=True)
            # Don't raise - we don't want to break shutdown if audio upload fails
        finally:
            # Cleanup temp directory
            if temp_dir and os.path.exists(temp_dir):
                import shutil
                try:
                    shutil.rmtree(temp_dir)
                except Exception as e:
                    logger.warning(f"[AUDIO_UPLOAD] Failed to cleanup temp dir: {e}")

    async def _send_welcome_greeting(self, company_context: "VisitorCompanyContext" = None) -> None:
        """Send welcome greeting to user.

        The system prompt is the single source of truth for the opening.
        The LLM is always instructed to follow the system prompt's guidance
        for the opening turn. Company context is appended for personalization
        when available.

        Args:
            company_context: Optional company context to include in greeting for personalization
        """
        if not self._pipeline_task:
            logger.warning("[GREETING] Cannot send greeting - pipeline task not available")
            return

        if self._welcome_prompt_sent:
            if company_context:
                logger.warning(
                    "[GREETING] Welcome prompt already sent, SKIPPING context injection for {}",
                    company_context.company_name
                )
            else:
                logger.warning("[GREETING] Welcome prompt already sent, skipping")
            return

        # Only include context if we have real data (not placeholder values).
        has_real_context = (
            company_context
            and company_context.company_name
            and company_context.company_name.lower() not in ("not specified", "unknown", "n/a", "")
        )

        # The prompt is the single source of truth for the opening.
        # We always tell the LLM to follow the system prompt's opening guidance.
        prompt = (
            "Open the conversation following the system prompt's opening guidance. "
            "Keep it to one short natural opening turn. "
            "Do not add extra setup beyond the opening turn."
        )

        if has_real_context:
            context_info = (
                f"\n\nImportant context about the visitor's company:\n"
                f"- Company: {company_context.company_name}\n"
                f"- What they do: {company_context.what_they_do}\n"
                f"- Who they sell to: {company_context.who_they_sell_to}\n"
                "Use this context to personalize the opening naturally."
            )
            prompt = (
                f"{prompt} "
                "If the visitor company context is relevant, lightly personalize the first turn without sounding like surveillance. "
                "Do not repeat the company profile back verbatim."
                f"{context_info}"
            )
            logger.info("[GREETING] Including company context for {} in prompt-driven greeting", company_context.company_name)
        elif company_context:
            logger.info("[GREETING] Skipping empty company context (company_name={})", company_context.company_name)

        logger.info(
            "[GREETING] Queueing prompt-driven welcome greeting for call {}",
            self._session.call_id,
        )

        try:
            # Set flag BEFORE await to prevent race with on_client_connected
            # (the await yields to the event loop, allowing the other handler to run)
            self._welcome_prompt_sent = True
            await self._pipeline_task.queue_frames([
                _build_messages_append_frame(
                    messages=[{"role": "user", "content": prompt}],
                    run_llm=True
                )
            ])
            if self._mode == "browser" and self._user_input_capture:
                self._user_input_capture._pending_suggestion_generation = True
                self._user_input_capture._suggestion_request_id += 1
                logger.info("[SUGGESTIONS] Enabled first-turn suggestion generation for welcome greeting")
            logger.info("[GREETING] Welcome greeting queued successfully")
        except Exception as e:
            self._welcome_prompt_sent = False  # Reset on failure so fallback can retry
            logger.error(f"[GREETING] Failed to queue greeting: {e}")

    async def _build_system_instruction(self) -> str:
        """Construct the instruction sent to LLM using modular sections."""
        org_id = (
            self._session.metadata.get("organization_id")
            or self._session.metadata.get("org_id")
            or self._session.metadata.get("organizationId")
            or self._session.organization_id
        )
        org_name = (
            self._session.metadata.get("organization_name")
            or self._session.metadata.get("company_name")
        )

        if not org_name and org_id:
            org_name = await get_organization_name_for_org(str(org_id))
            if org_name:
                self._session.metadata["organization_name"] = org_name

        # Use sales agent from instance
        sales_agent = self._sales_agent

        # Build base instruction - prefer the org-specific Langfuse snapshot and
        # otherwise compose from the block-based fallback path.
        prompt_label = self._session.metadata.get("prompt_label", "production")
        base_instruction, self._langfuse_prompt = build_prompt_from_langfuse_or_local(
            sales_agent,
            org_name,
            use_langfuse=True,
            langfuse_label=prompt_label,
            allow_generic_langfuse_prompt=False,
        )
        prompt_name = getattr(self._langfuse_prompt, "name", "") if self._langfuse_prompt else ""
        using_org_snapshot = is_org_sales_agent_prompt_name(prompt_name)
        self._using_org_prompt_snapshot = using_org_snapshot

        logger.info(
            "[PROMPT] Using %s prompt path '%s' without local legacy tool-section append",
            "org-specific Langfuse snapshot" if using_org_snapshot else "block-based fallback",
            prompt_name or "local-blocks",
        )
        # Add visitor company context if available (from frontend research)
        if self._session.visitor_company_context:
            visitor_section = build_visitor_company_section(self._session.visitor_company_context)
            if visitor_section:
                base_instruction += visitor_section
                logger.info(
                    f"[PROMPT] Added visitor company context for {self._session.visitor_company_context.company_name}"
                )

        # Add context pack context if available
        context_pack_context = self._session.metadata.get("context_pack_context")
        if context_pack_context:
            context_pack_name = self._session.metadata.get("context_pack_name", "Context Pack")
            base_instruction += f"\n\n## 📋 Additional Context ({context_pack_name})\n\n{context_pack_context}"
            logger.info("[PROMPT] Added context pack '%s' context (%d chars)", context_pack_name, len(context_pack_context))

        # Add session context (user information)
        session_context = "\n\n## 👤 Session Information\n"
        if self._session.name:
            session_context += f"\n- User's Name: {self._session.name}"
        if self._session.email:
            session_context += f"\n- User's Email: {self._session.email}"
            session_context += "\n  → This email is automatically used when scheduling meetings - you don't need to ask for it"
        if self._session.business:
            session_context += f"\n- User's Company: {self._session.business}"

        if self._session.name or self._session.email or self._session.business:
            base_instruction += session_context

        # Add regional terminology guidance if available
        terminology_bank = getattr(sales_agent, "terminology_bank", None) if sales_agent else None
        terminology_section = build_localization_terminology_section(
            geo_country=self._session.metadata.get("geo_country"),
            user_locale=self._session.metadata.get("user_locale"),
            terminology_bank=terminology_bank,
        )
        if terminology_section:
            base_instruction += terminology_section
            logger.info("[PROMPT] Added localization terminology section for country=%s",
                        self._session.metadata.get("geo_country") or self._session.metadata.get("user_locale"))

        # Add presentation deck information if available. Session state only
        # caches the "first active" deck's metadata plus a flat union of
        # slides; to render multi-deck correctly in the fallback prompt path
        # we re-fetch the full deck list (titles + slides) from the DB. This
        # path is only hit when no org-specific Langfuse snapshot exists, so
        # the extra read is acceptable.
        if (
            not using_org_snapshot
            and self._session.presentation_deck
            and self._session.presentation_slides
            and len(self._session.presentation_slides) > 0
        ):
            try:
                from db.postgres.postgres_session import get_postgres_read_session
                from db.repositories.presentation_repository import PresentationRepository

                org_identifier = (
                    self._session.organization_id
                    or self._session.metadata.get("organization_id")
                    or self._session.metadata.get("org_id")
                    or self._session.metadata.get("organizationId")
                )

                # The DB fetch lives inside its own try/except so a
                # transient DB failure falls through to the session-cache
                # fallback below, instead of dropping the presentation
                # section from the prompt entirely.
                active_decks: list = []
                if org_identifier:
                    try:
                        org_uuid = UUID(str(org_identifier))
                    except (ValueError, TypeError):
                        logger.warning(
                            "[PROMPT] Invalid organization_id for multi-deck fetch: %s",
                            org_identifier,
                        )
                    else:
                        try:
                            async with get_postgres_read_session() as pres_session:
                                pres_repo = PresentationRepository(pres_session)
                                active_decks = await pres_repo.get_active_decks_for_organization(
                                    organization_id=org_uuid,
                                    include_slides=True,
                                )
                        except Exception as db_exc:
                            logger.warning(
                                "[PROMPT] Multi-deck DB fetch failed; "
                                "falling back to session-cached deck: %s",
                                db_exc,
                            )
                            active_decks = []

                decks_with_slides = [
                    deck for deck in active_decks if getattr(deck, "slides", None)
                ]

                prompt_config = build_prompt_config(sales_agent, org_name)
                if decks_with_slides:
                    presentation_section = render_decks_for_prompt(
                        decks=decks_with_slides,
                        config=prompt_config,
                    )
                else:
                    # DB fetch returned nothing (race with deletion, missing
                    # org_identifier, or DB error). Fall back to the single
                    # deck cached on the session so we never emit an empty
                    # section when the session thinks a deck exists.
                    from types import SimpleNamespace

                    cached_deck = self._session.presentation_deck
                    fallback_deck = SimpleNamespace(
                        id=cached_deck.deck_id,
                        title=cached_deck.title,
                        total_slides=cached_deck.total_slides,
                        slides=list(self._session.presentation_slides),
                    )
                    presentation_section = render_decks_for_prompt(
                        decks=[fallback_deck],
                        config=prompt_config,
                    )

                base_instruction += presentation_section
            except Exception as exc:
                logger.warning(
                    "[PROMPT] Failed to build multi-deck presentation section: %s",
                    exc,
                    exc_info=True,
                )

        if using_org_snapshot:
            logger.info(
                "[PROMPT] Using org-specific Langfuse snapshot '{}'; skipping runtime catalog fetch",
                prompt_name,
            )
            await self._hydrate_runtime_catalogs_for_suggestions(sales_agent=sales_agent)
            if sales_agent:
                content_note = get_content_strategy_note(sales_agent)
                if content_note:
                    base_instruction += content_note
            return base_instruction

        # Add documentation catalog if available and enabled
        use_documentation = self._sales_agent.use_documentation if self._sales_agent else False
        documentation_instructions = self._sales_agent.documentation_instructions if self._sales_agent else None

        if not use_documentation:
            logger.info("[DOC_CATALOG] Documentation disabled for this sales agent")
        else:
            try:
                org_id = (
                    self._session.metadata.get("organization_id")
                    or self._session.metadata.get("org_id")
                    or self._session.metadata.get("organizationId")
                    or self._session.organization_id
                )

                if org_id:
                    try:
                        org_uuid = UUID(str(org_id))
                    except (ValueError, TypeError):
                        logger.warning(f"[DOC_CATALOG] Invalid organization_id format: {org_id}")
                        org_uuid = None

                    if org_uuid:
                        logger.info(f"[DOC_CATALOG] Loading documentation catalog for org {org_uuid}")

                        from voice_pipeline.services.documentation.service import get_documentation_service

                        docs_service = get_documentation_service()
                        doc_catalog = await docs_service.get_documentation_catalog_for_organization(org_uuid)

                        if doc_catalog:
                            # Store catalog for suggestion service access
                            self._documentation_pages = doc_catalog

                            # Catalog only - NO quick reference (save tokens, full content comes via tool)
                            catalog_text = docs_service.format_documentation_catalog_for_prompt(
                                doc_catalog,
                                include_quick_reference=False  # Full content loaded via tool call
                            )

                            # Add custom documentation instructions if provided
                            if documentation_instructions:
                                catalog_text += f"\n\n## Documentation Usage Instructions\n{documentation_instructions}"

                            base_instruction += f"\n\n{catalog_text}"
                            logger.info(
                                f"[DOC_CATALOG] Added {len(doc_catalog)} documentation pages catalog "
                                f"({len(catalog_text)} chars, has_instructions={bool(documentation_instructions)})"
                            )
                        else:
                            logger.info("[DOC_CATALOG] No documentation pages found for organization")
                    else:
                        logger.info("[DOC_CATALOG] No organization_id available")
            except Exception as e:
                logger.error(f"[DOC_CATALOG] Failed to load documentation catalog: {e}", exc_info=True)

        # Add video segment catalog from local database
        try:
            org_id = (
                self._session.metadata.get("organization_id")
                or self._session.metadata.get("org_id")
                or self._session.metadata.get("organizationId")
                or self._session.organization_id
            )

            if org_id:
                try:
                    org_uuid = UUID(str(org_id))
                except (ValueError, TypeError):
                    logger.warning(f"[SEGMENT_CATALOG] Invalid organization_id format: {org_id}")
                    org_uuid = None

                if org_uuid:
                    logger.info(f"[SEGMENT_CATALOG] Loading segment catalog for org {org_uuid}")

                    video_search_service = LocalVideoSearchService()

                    segment_catalog = await video_search_service.get_segment_catalog_for_organization(org_uuid)
                    if segment_catalog:
                        # Validate segments before adding to prompt
                        valid_segments = [
                            seg for seg in segment_catalog
                            if seg.get("segment_id") and seg.get("label")
                        ]

                        if valid_segments:
                            # Check for overview tour segments
                            overview_segments = [
                                seg for seg in valid_segments
                                if seg.get("overview_position") is not None
                            ]
                            overview_segments.sort(key=lambda x: x.get("overview_position", 999))

                            # Add overview tour section if available
                            if overview_segments:
                                logger.info(
                                    f"[SEGMENT_CATALOG] Found {len(overview_segments)} overview tour segments in positions: "
                                    f"{[s.get('overview_position') for s in overview_segments]}"
                                )
                                from voice_pipeline.prompts import get_overview_tour_section
                                prompt_config = build_prompt_config(sales_agent, org_name)
                                overview_section = get_overview_tour_section(overview_segments, config=prompt_config)
                                base_instruction += overview_section
                            else:
                                logger.info("[SEGMENT_CATALOG] No overview tour segments found")

                            # Add compact segment catalog
                            catalog_text = video_search_service.format_segment_catalog_for_prompt(valid_segments)
                            base_instruction += f"\n\n{catalog_text}"

                            # Store segments for suggestion context
                            self._video_segments = valid_segments
                            self._session.segment_ref_map = video_search_service.build_segment_reference_map(valid_segments)

                            logger.info(
                                f"[SEGMENT_CATALOG] Added {len(valid_segments)} valid segments ({len(catalog_text)} chars) "
                                f"(filtered {len(segment_catalog) - len(valid_segments)} invalid)"
                            )
                        else:
                            logger.warning(
                                f"[SEGMENT_CATALOG] All {len(segment_catalog)} segments invalid for org {org_uuid}"
                            )
                    else:
                        logger.info(f"[SEGMENT_CATALOG] No segments found for org {org_uuid}")
            else:
                logger.warning("[SEGMENT_CATALOG] No organization_id found in session")

        except Exception as e:
            logger.error(f"[SEGMENT_CATALOG] Failed to load segment catalog: {e}", exc_info=True)

        # Add content strategy note
        if sales_agent:
            content_note = get_content_strategy_note(sales_agent)
            if content_note:
                base_instruction += content_note


        return base_instruction

    async def _hydrate_runtime_catalogs_for_suggestions(
        self,
        *,
        sales_agent: Optional[SalesAgent],
    ) -> None:
        """Load catalogs for suggestion generation when prompt text comes from a snapshot."""
        self._video_segments = []
        self._session.segment_ref_map = {}
        self._documentation_pages = []

        org_id = (
            self._session.metadata.get("organization_id")
            or self._session.metadata.get("org_id")
            or self._session.metadata.get("organizationId")
            or self._session.organization_id
        )
        if not org_id:
            logger.info("[SUGGESTIONS] No organization_id available for runtime catalog hydration")
            return

        try:
            org_uuid = UUID(str(org_id))
        except (ValueError, TypeError):
            logger.warning("[SUGGESTIONS] Invalid organization_id format for runtime catalog hydration: {}", org_id)
            return

        use_documentation = bool(getattr(sales_agent, "use_documentation", False))
        if use_documentation:
            try:
                from voice_pipeline.services.documentation.service import get_documentation_service

                docs_service = get_documentation_service()
                doc_catalog = await docs_service.get_documentation_catalog_for_organization(org_uuid)
                if doc_catalog:
                    self._documentation_pages = doc_catalog
                    logger.info(
                        "[SUGGESTIONS] Hydrated {} documentation pages for org snapshot runtime",
                        len(doc_catalog),
                    )
            except Exception as exc:
                logger.warning("[SUGGESTIONS] Failed to hydrate documentation catalog: {}", exc)

        try:
            video_search_service = LocalVideoSearchService()
            segment_catalog = await video_search_service.get_segment_catalog_for_organization(org_uuid)
            valid_segments = [
                seg for seg in (segment_catalog or [])
                if seg.get("segment_id") and seg.get("label")
            ]
            if valid_segments:
                self._video_segments = valid_segments
                self._session.segment_ref_map = video_search_service.build_segment_reference_map(valid_segments)
                logger.info(
                    "[SUGGESTIONS] Hydrated {} video segments for org snapshot runtime",
                    len(valid_segments),
                )
        except Exception as exc:
            logger.warning("[SUGGESTIONS] Failed to hydrate video segment catalog: {}", exc)

    # Metrics handlers
    async def _handle_llm_usage(self, prompt_tokens: int, completion_tokens: int) -> None:
        """Track LLM token usage."""
        if not prompt_tokens and not completion_tokens:
            return
        async with self._metrics_lock:
            self._token_usage_prompt += prompt_tokens
            self._token_usage_completion += completion_tokens
            logger.debug(
                f"Call {self._session.call_id} LLM usage: "
                f"+{prompt_tokens} prompt, +{completion_tokens} completion "
                f"(total: {self._token_usage_prompt} prompt, {self._token_usage_completion} completion)"
            )

    async def _handle_ttfb_metric(self, service_name: str, value: float) -> None:
        """Track time-to-first-byte."""
        service = service_name or "unknown"
        if service in self._ttfb_logged_services:
            return
        self._ttfb_logged_services.add(service)
        logger.info(f"Call {self._session.call_id} {service} TTFB: {value:.3f}s")

    async def _handle_processing_metric(self, service_name: str, value: float) -> None:
        """Track processing latency."""
        logger.debug(f"Call {self._session.call_id} {service_name or 'unknown'} processing time: {value:.3f}s")

    async def _handle_tts_usage(self, service_name: str, characters: int) -> None:
        """Track TTS usage."""
        logger.debug(f"Call {self._session.call_id} {service_name or 'unknown'} TTS characters: {characters}")

    async def _create_session_recording(self) -> None:
        """Create a SessionRecording entry in PostgreSQL for this phone call."""
        try:
            logger.info(f"Creating session recording for call {self._session.call_id}")

            metadata = self._session.metadata or {}
            org_id = (
                metadata.get("organization_id")
                or metadata.get("org_id")
                or metadata.get("organizationId")
                or self._session.organization_id
            )

            if not org_id:
                logger.warning(f"No organization_id available for session recording creation (call {self._session.call_id})")
                return

            # Convert org_id to UUID
            try:
                org_uuid = UUID(str(org_id))
            except (ValueError, TypeError) as e:
                logger.warning(f"Invalid organization_id format for call {self._session.call_id}: {org_id} ({e})")
                return

            source_environment = (
                "staging"
                if str(metadata.get("prompt_label") or "").strip().lower() == "staging"
                else "production"
            )

            async with get_postgres_session() as db_session:
                repo = SessionRecordingRepository(db_session)

                session_data = {
                    "organization_id": org_uuid,
                    "session_type": "phone",
                    "status": "active",
                    "start_time": datetime.now(timezone.utc),
                    "display_id": self._session.widget_user_id,
                    "name": self._session.name or metadata.get("name"),
                    "email": self._session.email or metadata.get("email"),
                    "phone": self._session.phone or metadata.get("phone"),
                    "business": self._session.business or metadata.get("business"),
                    "send_recap_email": self._session.send_recap_email,
                    "source_environment": source_environment,
                }

                recording = await repo.create_session_recording(session_data)
                await db_session.commit()

                # Store the session_recording_id in the phone session ASAP
                self._session.session_recording_id = recording.id

                # Attach any tool calls that were persisted before the recording
                # row existed (they are initially keyed by call_id only).
                try:
                    tool_call_repo = SessionToolCallRepository(db_session)
                    await tool_call_repo.attach_session_to_call_records(
                        session_id=str(recording.id),
                        call_id=str(self._session.call_id),
                    )
                    await db_session.commit()
                except Exception as tool_call_exc:
                    logger.warning(
                        "[SESSION_TOOL_CALLS] Failed to backfill call {} to session {}: {}",
                        self._session.call_id,
                        recording.id,
                        tool_call_exc,
                    )

                # Attach any widget events that were persisted before the recording
                # row existed (they are initially keyed by call_id only).
                try:
                    widget_event_repo = SessionWidgetEventRepository(db_session)
                    await widget_event_repo.attach_session_to_call_records(
                        session_id=str(recording.id),
                        call_id=str(self._session.call_id),
                    )
                    await db_session.commit()
                except Exception as widget_evt_exc:
                    logger.warning(
                        "[SESSION_WIDGET_EVENTS] Failed to backfill call {} to session {}: {}",
                        self._session.call_id,
                        recording.id,
                        widget_evt_exc,
                    )

                diagnostics_repo = SessionDiagnosticsRepository(db_session)
                diagnostics_data = {
                    "utm_source": metadata.get("utm_source"),
                    "utm_medium": metadata.get("utm_medium"),
                    "utm_campaign": metadata.get("utm_campaign"),
                    "utm_term": metadata.get("utm_term"),
                    "utm_content": metadata.get("utm_content"),
                    "gclid": metadata.get("gclid"),
                    "fbclid": metadata.get("fbclid"),
                    "msclkid": metadata.get("msclkid"),
                    "ttclid": metadata.get("ttclid"),
                    "referrer_url": metadata.get("referrer_url"),
                    "landing_page_url": metadata.get("landing_page_url"),
                    "device": metadata.get("device"),
                    "browser": metadata.get("browser"),
                    "os": metadata.get("os"),
                    "user_agent": metadata.get("user_agent"),
                    "geo_country": metadata.get("geo_country"),
                    "geo_region": metadata.get("geo_region"),
                    "geo_city": metadata.get("geo_city"),
                }
                try:
                    await diagnostics_repo.create_or_update(
                        session_id=str(recording.id),
                        organization_id=str(org_uuid),
                        diagnostics_data=diagnostics_data,
                    )
                except Exception as diag_exc:
                    logger.warning(
                        "[SESSION_DIAGNOSTICS] Failed to persist diagnostics for session {}: {}",
                        recording.id,
                        diag_exc,
                    )

                logger.info(
                    f"✓ Created SessionRecording {recording.id} for phone call {self._session.call_id} "
                    f"(org={org_uuid}, display_id={self._session.widget_user_id})"
                )

        except Exception as e:
            logger.error(f"Failed to create SessionRecording for call {self._session.call_id}: {e}", exc_info=True)

    async def _finalize_session_recording(self) -> None:
        """Save token usage and update session recording status on call completion."""
        if not self._session.session_recording_id:
            logger.warning("Cannot finalize session recording - no session_recording_id available")
            return

        try:
            async with get_postgres_session() as db_session:
                # Save token usage
                if self._token_usage_prompt or self._token_usage_completion:
                    token_repo = SessionTokenUsageRepository(db_session)

                    total_tokens = self._token_usage_prompt + self._token_usage_completion

                    # Use create_token_usage to create a new record
                    await token_repo.create_token_usage(
                        session_id=str(self._session.session_recording_id),
                        initial_usage={
                            "totalTokenCount": total_tokens,
                            "promptTokenCount": self._token_usage_prompt,
                            "responseTokenCount": self._token_usage_completion,
                        }
                    )

                    logger.info(
                        f"Saved token usage for session {self._session.session_recording_id}: "
                        f"prompt={self._token_usage_prompt}, completion={self._token_usage_completion}"
                    )

                # Update session recording status to completed
                recording_repo = SessionRecordingRepository(db_session)
                await recording_repo.update_by_id(
                    session_id=str(self._session.session_recording_id),
                    update_data={
                        "status": "completed",
                        "end_time": datetime.now(timezone.utc),
                    }
                )

                await db_session.commit()

                logger.info(
                    f"Finalized SessionRecording {self._session.session_recording_id} for call {self._session.call_id}"
                )

            # Build content catalog for tracing (all content for full visibility)
            content_loaded = {
                "documentation_pages": [
                    {"page_id": str(p.get("page_id", "")), "title": p.get("title", ""), "path": p.get("path", ""), "category": p.get("category", "")}
                    for p in (self._documentation_pages or [])
                ],
                "video_segments": [
                    {"segment_id": str(s.get("segment_id", "")), "label": s.get("custom_label", s.get("label", "")), "content_type": s.get("content_type", "")}
                    for s in (self._video_segments or [])
                ],
                "presentation_slides": [
                    {"number": s.slide_number, "title": s.title}
                    for s in (self._session.presentation_slides or [])
                ] if self._session.presentation_slides else [],
                "videos_shown": [
                    {"segment_id": str(v.get("segment", {}).get("segment_id", "")), "label": v.get("segment", {}).get("custom_label", "")}
                    for v in (self._session.video_history or [])
                ],
            }

            # Sales agent config summary
            sales_agent_config = None
            if self._sales_agent:
                sales_agent_config = {
                    "agent_name": self._sales_agent.agent_name,
                    "company_name": self._sales_agent.company_name,
                    "tone": self._sales_agent.tone,
                    "use_documentation": self._sales_agent.use_documentation,
                    "use_active_deck": self._sales_agent.use_active_deck,
                    "use_all_videos": self._sales_agent.use_all_videos,
                }

            call_status = "error" if self._pipeline_error else "completed"

            if self._conversation_trace:
                remaining_segments = self._current_turn_user_segments + self._pending_user_message_segments
                if remaining_segments:
                    user_text = " ".join(remaining_segments)
                    self._conversation_trace.add_conversation_turn(
                        user_text=user_text,
                        assistant_text="[call ended]",
                        model=self._llm_model_name or self._get_voice_model(),
                    )
                    self._current_turn_user_segments = []
                    self._pending_user_message_segments = []
                    logger.info("[FINALIZE] Flushed {} orphaned user segments", len(remaining_segments))

                self._conversation_trace.update_token_usage(
                    input_tokens=self._token_usage_prompt,
                    output_tokens=self._token_usage_completion,
                )

                qualification_tags: list[str] = []
                transcript_text = self._conversation_trace.get_transcript_text()
                num_turns = len(self._conversation_trace.get_full_transcript())
                duration_secs = time.time() - self._conversation_trace._start_time

                if transcript_text and num_turns >= 2:
                    try:
                        from voice_pipeline.services.evaluation.lead_qualification_agent import LeadQualificationAgent

                        qual_agent = LeadQualificationAgent()
                        qual_result = await qual_agent.qualify(
                            transcript=transcript_text,
                            duration_seconds=duration_secs,
                            num_turns=num_turns,
                        )
                        qualification_tags.append(f"qualification:{qual_result.qualification_status}")
                        logger.info(
                            "Lead qualification for {}: {} ({})",
                            self._session.call_id,
                            qual_result.qualification_status,
                            qual_result.qualification_reason,
                        )
                    except Exception as e:
                        logger.warning("Lead qualification failed, defaulting to unknown: {}", e)
                        qualification_tags.append("qualification:unknown")
                else:
                    qualification_tags.append("qualification:unknown")

                # --- Trace quality grading ---
                if transcript_text and num_turns >= 2:
                    try:
                        from voice_pipeline.services.evaluation.trace_quality_agent import TraceQualityAgent

                        quality_agent = TraceQualityAgent()
                        quality_result = await quality_agent.grade(
                            transcript=transcript_text,
                            duration_seconds=duration_secs,
                            num_turns=num_turns,
                        )
                        qualification_tags.append(f"trace_quality:{quality_result.quality_tier}")
                        logger.info(
                            "Trace quality for {}: {} ({})",
                            self._session.call_id,
                            quality_result.quality_tier,
                            quality_result.quality_reason,
                        )
                    except Exception as e:
                        logger.warning("Trace quality grading failed, defaulting to bronze: {}", e)
                        qualification_tags.append("trace_quality:bronze")
                else:
                    qualification_tags.append("trace_quality:bronze")

                resolved_trace_id = end_conversation_trace(
                    trace=self._conversation_trace,
                    status=call_status,
                    error=self._pipeline_error,
                    system_instruction=self._system_instruction,
                    model=self._llm_model_name or self._get_voice_model(),
                    additional_metadata={
                        "call_id": str(self._session.call_id),
                        "session_recording_id": str(self._session.session_recording_id) if self._session.session_recording_id else None,
                        "organization_id": str(self._session.organization_id) if self._session.organization_id else None,
                        "prompt_name": getattr(self._langfuse_prompt, "name", None) if self._langfuse_prompt else None,
                        "prompt_version": getattr(self._langfuse_prompt, "version", None) if self._langfuse_prompt else None,
                        "mode": self._mode,
                        "has_sales_agent": bool(self._sales_agent),
                        "sales_agent_config": sales_agent_config,
                        "content_counts": {
                            "documentation_pages": len(self._documentation_pages or []),
                            "video_segments": len(self._video_segments or []),
                            "presentation_slides": len(self._session.presentation_slides or []) if self._session.presentation_slides else 0,
                            "videos_shown": len(self._session.video_history or []),
                        },
                        "content_loaded": content_loaded,
                        "prompt_tokens": self._token_usage_prompt,
                        "completion_tokens": self._token_usage_completion,
                    },
                    tags=qualification_tags,
                )
                if resolved_trace_id and self._session.session_recording_id:
                    try:
                        async with get_postgres_session() as trace_db_session:
                            recording_repo = SessionRecordingRepository(trace_db_session)
                            await recording_repo.update_by_id(
                                session_id=str(self._session.session_recording_id),
                                update_data={"langfuse_trace_id": resolved_trace_id},
                            )
                        logger.info(
                            "Linked session {} to Langfuse trace {}",
                            self._session.session_recording_id,
                            resolved_trace_id,
                        )
                    except Exception as trace_link_exc:
                        logger.warning(
                            "Failed to persist langfuse_trace_id for session {}: {}",
                            self._session.session_recording_id,
                            trace_link_exc,
                        )
                self._conversation_trace = None
            else:
                logger.warning("No conversation trace - falling back to standalone trace_generation")
                trace_generation(
                    name="pipecat-voice-call",
                    model=self._llm_model_name or self._get_voice_model(),
                    input={
                        "system_instruction": self._system_instruction,
                        "conversation": self._conversation_history,
                        "content_loaded": content_loaded,
                    },
                    output={
                        "conversation": self._conversation_history,
                        "videos_shown": content_loaded["videos_shown"],
                        "status": call_status,
                        "error": self._pipeline_error,
                    },
                    usage={
                        "input_tokens": self._token_usage_prompt,
                        "output_tokens": self._token_usage_completion,
                        "total_tokens": self._token_usage_prompt + self._token_usage_completion,
                    },
                    session_id=str(self._session.call_id),
                    level="ERROR" if self._pipeline_error else "DEFAULT",
                    trace_type="voice_conversation",
                    metadata={
                        "call_id": str(self._session.call_id),
                        "session_recording_id": str(self._session.session_recording_id) if self._session.session_recording_id else None,
                        "organization_id": str(self._session.organization_id) if self._session.organization_id else None,
                        "mode": self._mode,
                        "has_sales_agent": bool(self._sales_agent),
                        "sales_agent_config": sales_agent_config,
                    },
                )
                await langfuse_flush_async()

            # Trigger analytics generation asynchronously (don't block on it)
            # Note: This task may fail if the process shuts down before completion
            # The analytics service will handle database connection errors gracefully
            task = asyncio.create_task(self._generate_session_analytics())
            task.add_done_callback(lambda t: None if t.cancelled() else t.exception())

        except Exception as e:
            logger.error(f"Failed to finalize SessionRecording for call {self._session.call_id}: {e}", exc_info=True)

    async def _generate_session_analytics(self) -> None:
        """Generate AI-powered session insights for this phone call."""
        if not self._session.session_recording_id:
            logger.warning("Cannot generate analytics - no session_recording_id available")
            return

        try:
            logger.info(f"Starting analytics generation for session {self._session.session_recording_id}")

            analytics_service = PhoneSessionAnalyticsService()
            insights = await analytics_service.generate_session_insights(
                self._session.session_recording_id
            )

            if insights:
                logger.info(
                    f"Successfully generated analytics for session {self._session.session_recording_id}"
                )
            else:
                logger.warning(
                    f"Analytics generation returned no insights for session {self._session.session_recording_id}"
                )

        except Exception as e:
            logger.error(f"Failed to generate analytics for session {self._session.session_recording_id}: {e}", exc_info=True)


# NOTE: _FunctionCallContinuationProcessor is DISABLED for Google Gemini
# Gemini auto-continues after function calls, making this processor redundant.
# Keeping it here in case we support other LLM providers that need manual triggering.

# class _FunctionCallContinuationProcessor(FrameProcessor):
#     """Ensures LLM continues after function calls complete.
#
#     DEPRECATED: Only needed for LLM providers that don't auto-continue.
#     Google Gemini handles this automatically, so using this processor
#     causes DUPLICATE responses (race condition between auto + manual trigger).
#
#     When a function call completes (FunctionCallResultFrame), this processor
#     automatically triggers another LLM run to generate the follow-up response.
#
#     ONLY triggers continuation if NO text was generated before the function call.
#     If the LLM already said something like "Let me show you...", we don't trigger
#     another LLM call because the LLM will naturally continue.
#     """
#
#     def __init__(self) -> None:
#         super().__init__()
#         self._function_in_progress = False
#         self._text_before_function = False
#         self._pipeline_task = None
#
#     async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
#         await super().process_frame(frame, direction)
#
#         # Track when a function call starts
#         if isinstance(frame, FunctionCallInProgressFrame):
#             self._function_in_progress = True
#             self._text_before_function = False
#             logger.debug("[FunctionCallContinuation] Function call started")
#
#         # Track if text is generated before/during function call
#         # Check all text frame types that indicate the LLM generated text
#         elif isinstance(frame, (TTSTextFrame, LLMTextFrame)) and self._function_in_progress:
#             self._text_before_function = True
#             logger.debug("[FunctionCallContinuation] Text detected before function completion")
#
#         # When function call completes, trigger LLM ONLY if no text was generated before
#         elif isinstance(frame, FunctionCallResultFrame) and self._function_in_progress:
#             self._function_in_progress = False
#
#             if self._text_before_function:
#                 logger.info("[FunctionCallContinuation] Function completed after text generation - LLM will continue naturally")
#             else:
#                 # LLM called function without saying anything - trigger continuation
#                 logger.info("[FunctionCallContinuation] Function completed silently - triggering LLM continuation")
#                 if self._pipeline_task:
#                     await self._pipeline_task.queue_frames([LLMRunFrame()])
#                 else:
#                     logger.warning("[FunctionCallContinuation] Pipeline task not set - cannot trigger LLM")
#
#         await self.push_frame(frame, direction)
