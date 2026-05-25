from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Protocol

from loguru import logger
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.processors.idle_frame_processor import IdleFrameProcessor
from pipecat.transports.websocket.fastapi import FastAPIWebsocketTransport


@dataclass(frozen=True)
class _RunBootstrap:
    """Precomputed state required to initialize the runtime pipeline."""

    llm_api_key: str
    cartesia_api_key: str
    transport: FastAPIWebsocketTransport
    system_instruction: str
    include_schedule_meeting: bool
    tools: list[Any]


@dataclass(frozen=True)
class _ConversationProcessors:
    """Concrete frame processors used to assemble the conversation pipeline."""

    context_aggregator: Any
    user_idle_processor: IdleFrameProcessor
    text_input_handler: FrameProcessor
    playlist_narration_handler: FrameProcessor
    speech_detector: FrameProcessor
    transcript_noise_filter: FrameProcessor


class _RunStartupProtocol(Protocol):
    _pipeline_task: object | None
    _welcome_prompt_sent: bool

    async def _resolve_required_api_keys(self) -> Optional[tuple[str, str]]: ...
    def _build_serializer(self): ...
    def _build_transport(self, serializer): ...
    async def _create_session_recording(self) -> None: ...
    async def _load_sales_agent(self) -> None: ...
    async def _prepare_instruction_and_tools(self) -> tuple[str, bool, list]: ...
    def _initialize_services(self, *, llm_api_key: str, cartesia_api_key: str, system_instruction: str, tools: list) -> None: ...
    def _register_tool_handlers(self, *, include_schedule_meeting: bool) -> None: ...
    def _build_pipeline_task(
        self,
        *,
        transport,
        context_aggregator,
        user_idle_processor: IdleFrameProcessor,
        text_input_handler: FrameProcessor,
        playlist_narration_handler: FrameProcessor,
        speech_detector: FrameProcessor,
        transcript_noise_filter: FrameProcessor,
    ): ...
    def _register_event_handlers(self, *, transport) -> None: ...
    async def _run_pipeline(self) -> None: ...
    def _initialize_context_aggregator(self): ...
    def _build_user_idle_processor(self) -> IdleFrameProcessor: ...
    def _create_user_input_capture(self): ...
    def _create_speech_detector(self, *, user_input_capture): ...
    def _create_audio_recorder(self): ...
    def _create_text_input_handler(self) -> FrameProcessor: ...
    def _create_playlist_narration_handler(self) -> FrameProcessor: ...
    def _create_transcript_noise_filter(self) -> FrameProcessor: ...


class PipecatRunStartupMixin:
    """Startup/runtime orchestration split out from PipecatVoiceAgent."""

    async def run(self: _RunStartupProtocol) -> None:
        """Start the Pipecat pipeline with modular STT/LLM/TTS."""
        bootstrap = await self._prepare_run_bootstrap()
        if bootstrap is None:
            return
        try:
            self._initialize_pipeline_runtime(bootstrap=bootstrap)
        except Exception as exc:
            logger.error("Voice pipeline initialization failed: {}", exc, exc_info=True)
            await self._close_startup_error("Failed to initialize voice services.")
            return
        await self._run_pipeline()

    async def _prepare_run_bootstrap(self: _RunStartupProtocol) -> Optional[_RunBootstrap]:
        """Load startup prerequisites and return initialization inputs."""
        api_keys = await self._resolve_required_api_keys()
        if not api_keys:
            return None
        llm_api_key, cartesia_api_key = api_keys

        serializer = self._build_serializer()
        transport = self._build_transport(serializer)

        await self._create_session_recording()
        await self._load_sales_agent()
        system_instruction, include_schedule_meeting, tools = await self._prepare_instruction_and_tools()

        return _RunBootstrap(
            llm_api_key=llm_api_key,
            cartesia_api_key=cartesia_api_key,
            transport=transport,
            system_instruction=system_instruction,
            include_schedule_meeting=include_schedule_meeting,
            tools=tools,
        )

    def _build_conversation_processors(self: _RunStartupProtocol) -> _ConversationProcessors:
        """Create frame processors and bind agent state used by the pipeline."""
        context_aggregator = self._initialize_context_aggregator()
        user_idle_processor = self._build_user_idle_processor()
        user_input_capture = self._create_user_input_capture()
        speech_detector = self._create_speech_detector(user_input_capture=user_input_capture)
        self._create_audio_recorder()

        return _ConversationProcessors(
            context_aggregator=context_aggregator,
            user_idle_processor=user_idle_processor,
            text_input_handler=self._create_text_input_handler(),
            playlist_narration_handler=self._create_playlist_narration_handler(),
            speech_detector=speech_detector,
            transcript_noise_filter=self._create_transcript_noise_filter(),
        )

    def _initialize_pipeline_runtime(self: _RunStartupProtocol, *, bootstrap: _RunBootstrap) -> None:
        """Initialize services + processors and assemble the pipeline task."""
        self._initialize_services(
            llm_api_key=bootstrap.llm_api_key,
            cartesia_api_key=bootstrap.cartesia_api_key,
            system_instruction=bootstrap.system_instruction,
            tools=bootstrap.tools,
        )
        self._register_tool_handlers(include_schedule_meeting=bootstrap.include_schedule_meeting)

        processors = self._build_conversation_processors()
        self._pipeline_task = self._build_pipeline_task(
            transport=bootstrap.transport,
            context_aggregator=processors.context_aggregator,
            user_idle_processor=processors.user_idle_processor,
            text_input_handler=processors.text_input_handler,
            playlist_narration_handler=processors.playlist_narration_handler,
            speech_detector=processors.speech_detector,
            transcript_noise_filter=processors.transcript_noise_filter,
        )
        self._welcome_prompt_sent = False
        self._register_event_handlers(transport=bootstrap.transport)
