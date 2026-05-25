from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

pytest.importorskip("pipecat", reason="pipecat is an optional voice dependency")

from pipecat.adapters.schemas.tools_schema import ToolsSchema
from pipecat.adapters.schemas.function_schema import FunctionSchema
from pipecat.frames.frames import (
    InterruptionFrame,
    InputTextRawFrame,
    LLMMessagesAppendFrame,
    TranscriptionFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.adapters.services.open_ai_responses_adapter import OpenAIResponsesLLMAdapter
from pipecat.services.openai.responses.llm import OpenAIResponsesLLMService

from voice_pipeline.audio.pipecat_voice_agent import (
    PipecatVoiceAgent,
    _PlaylistNarrationFrameAdapter,
    _RunBootstrap,
    _TextInputFrameAdapter,
    _append_bounded_history,
    _sanitize_context_messages,
)
from voice_pipeline.audio.playlist_frames import PlaylistNarrationFrame
from voice_pipeline.core.models import PhoneCallSession, PhoneCallStatus

pytestmark = pytest.mark.unit


class _FakeAgentManager:
    def __init__(self) -> None:
        self.register_media_agent = AsyncMock()
        self.unregister_media_agent = AsyncMock()


def _build_agent(*, mode: str = "browser") -> PipecatVoiceAgent:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": mode},
    )
    return PipecatVoiceAgent(
        websocket=SimpleNamespace(close=AsyncMock(), send_json=AsyncMock()),
        session=session,
        agent_manager=_FakeAgentManager(),
        serializer=None,
    )


@pytest.mark.asyncio
async def test_append_bounded_history_keeps_latest_entries() -> None:
    history: list[str] = []
    for i in range(5):
        _append_bounded_history(history, f"entry-{i}", max_entries=3)

    assert history == ["entry-2", "entry-3", "entry-4"]


@pytest.mark.asyncio
async def test_sanitize_context_messages_replaces_none_content() -> None:
    messages = [
        {"role": "assistant", "tool_calls": [{"id": "call-1"}], "content": None},
        {"role": "tool", "tool_call_id": "call-1", "content": None},
    ]

    sanitized = _sanitize_context_messages(messages)

    assert sanitized[0]["content"] == ""
    assert sanitized[1]["content"] == ""


@pytest.mark.asyncio
async def test_agent_sanitize_chat_context_messages_replaces_none_content() -> None:
    agent = _build_agent()

    class _FakeContext:
        def __init__(self):
            self._messages = [
                {"role": "assistant", "tool_calls": [{"id": "call-1"}], "content": None},
                {"role": "tool", "tool_call_id": "call-1", "content": None},
            ]

        def get_messages(self):
            return self._messages

        def set_messages(self, messages):
            self._messages = messages

    agent._chat_context = _FakeContext()

    agent._sanitize_chat_context_messages()

    assert agent._chat_context.get_messages()[0]["content"] == ""
    assert agent._chat_context.get_messages()[1]["content"] == ""


def test_agent_appends_assistant_response_to_chat_context() -> None:
    agent = _build_agent()

    class _FakeContext:
        def __init__(self):
            self._messages = [{"role": "system", "content": "SYSTEM"}]

        def get_messages(self):
            return self._messages

        def add_message(self, message):
            self._messages.append(message)

    agent._chat_context = _FakeContext()

    agent._append_assistant_response_to_chat_context("Hello there")

    assert agent._chat_context.get_messages()[-1] == {
        "role": "assistant",
        "content": "Hello there",
    }


def test_agent_skips_duplicate_assistant_response_in_chat_context() -> None:
    agent = _build_agent()

    class _FakeContext:
        def __init__(self):
            self.messages = [{"role": "assistant", "content": "Already said"}]

    agent._chat_context = _FakeContext()

    agent._append_assistant_response_to_chat_context("Already said")

    assert agent._chat_context.messages == [
        {"role": "assistant", "content": "Already said"}
    ]


def test_build_transport_uses_interrupt_friendly_browser_vad(monkeypatch) -> None:
    agent = _build_agent()
    captured: dict = {}

    class _FakeVADParams:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _FakeSileroVADAnalyzer:
        def __init__(self, *, params):
            self.params = params

    class _FakeFastAPIWebsocketParams:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _FakeFastAPIWebsocketTransport:
        def __init__(self, *, websocket, params):
            captured["websocket"] = websocket
            captured["params"] = params

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.VADParams", _FakeVADParams)
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.SileroVADAnalyzer",
        _FakeSileroVADAnalyzer,
    )
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.FastAPIWebsocketParams",
        _FakeFastAPIWebsocketParams,
    )
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.FastAPIWebsocketTransport",
        _FakeFastAPIWebsocketTransport,
    )

    serializer = object()
    agent._build_transport(serializer)

    params = captured["params"].kwargs
    analyzer = params["vad_analyzer"]

    assert params["vad_enabled"] is True
    assert params["vad_audio_passthrough"] is True
    assert params["serializer"] is serializer
    assert analyzer.params.kwargs == {
        "confidence": PipecatVoiceAgent.BROWSER_VAD_CONFIDENCE,
        "start_secs": PipecatVoiceAgent.BROWSER_VAD_START_SECS,
        "stop_secs": PipecatVoiceAgent.BROWSER_VAD_STOP_SECS,
        "min_volume": PipecatVoiceAgent.BROWSER_VAD_MIN_VOLUME,
    }


@pytest.mark.asyncio
async def test_text_input_frame_adapter_converts_text_to_speaking_frames(monkeypatch) -> None:
    async def _fast_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.asyncio.sleep", _fast_sleep)

    adapter = _TextInputFrameAdapter()
    adapter.push_frame = AsyncMock()

    await adapter.process_frame(InputTextRawFrame(text="hello there"), FrameDirection.DOWNSTREAM)

    frames = [call.args[0] for call in adapter.push_frame.await_args_list]
    assert isinstance(frames[0], InterruptionFrame)
    assert isinstance(frames[1], UserStartedSpeakingFrame)
    assert isinstance(frames[2], TranscriptionFrame)
    assert frames[2].text == "hello there"
    assert frames[2].user_id == "text_input"
    assert isinstance(frames[3], UserStoppedSpeakingFrame)


@pytest.mark.asyncio
async def test_playlist_narration_adapter_converts_frame_to_llm_append() -> None:
    adapter = _PlaylistNarrationFrameAdapter()
    adapter.push_frame = AsyncMock()

    await adapter.process_frame(
        PlaylistNarrationFrame(
            index=0,
            total=3,
            label="Step one",
            ai_context="User is seeing setup details.",
        ),
        FrameDirection.DOWNSTREAM,
    )

    frames = [call.args[0] for call in adapter.push_frame.await_args_list]
    assert len(frames) == 1
    assert isinstance(frames[0], LLMMessagesAppendFrame)
    assert frames[0].run_llm is True
    content = frames[0].messages[0]["content"]
    assert "Step one" in content
    assert "Do not ask a question" in content
    assert "End with a plain statement, not a question" in content
    assert "do not default to 'You're looking at'" in content


@pytest.mark.asyncio
async def test_resolve_required_api_keys_success(monkeypatch) -> None:
    agent = _build_agent()

    def _fake_getenv(key: str, default=None):
        if key == "OPENAI_API_KEY":
            return "openai-key"
        if key == "CARTESIA_API_KEY":
            return "cartesia-key"
        return default

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.os.getenv", _fake_getenv)

    keys = await agent._resolve_required_api_keys()

    assert keys == ("openai-key", "cartesia-key")


@pytest.mark.asyncio
async def test_resolve_required_api_keys_handles_missing_openai(monkeypatch) -> None:
    agent = _build_agent()
    agent._close_startup_error = AsyncMock()

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.os.getenv", lambda *_args, **_kwargs: None)

    keys = await agent._resolve_required_api_keys()

    assert keys is None
    agent._close_startup_error.assert_awaited_once()


def test_get_voice_model_defaults_to_gpt_55(monkeypatch) -> None:
    agent = _build_agent()
    monkeypatch.delenv("PIPECAT_VOICE_MODEL", raising=False)

    assert agent._get_voice_model() == "gpt-5.5"


@pytest.mark.asyncio
async def test_prepare_instruction_and_tools_uses_base_instruction_without_legacy_guidance_append(monkeypatch) -> None:
    agent = _build_agent()
    agent._build_system_instruction = AsyncMock(return_value="BASE")
    agent._sales_agent = SimpleNamespace(
        use_all_videos=False,
        use_active_deck=False,
        use_documentation=True,
        agent_name="Ava",
        company_name="Acme",
        contact_email="team@acme.com",
    )
    agent._session.metadata["organization_name"] = "Acme"

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.get_all_tools", lambda **_kwargs: [{"name": "tool"}])

    instruction, include_schedule, tools = await agent._prepare_instruction_and_tools()

    assert instruction == "BASE"
    assert include_schedule is False
    assert tools == [{"name": "tool"}]
    assert agent._system_instruction == instruction
    assert isinstance(agent._standard_tools_schema, ToolsSchema)


@pytest.mark.asyncio
async def test_prepare_instruction_and_tools_passes_conversation_control_mode_to_runtime(monkeypatch) -> None:
    agent = _build_agent()
    agent._build_system_instruction = AsyncMock(return_value="BASE")
    agent._sales_agent = SimpleNamespace(
        use_all_videos=True,
        use_active_deck=True,
        use_documentation=False,
        conversation_control_mode="directive",
        agent_name="Ava",
        company_name="Acme",
        contact_email="team@acme.com",
    )
    agent._session.metadata["organization_name"] = "Acme"

    captured: dict[str, object] = {}

    def _fake_get_all_tools(**kwargs):
        captured.update(kwargs)
        return [{"name": "tool"}]

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.get_all_tools", _fake_get_all_tools)

    await agent._prepare_instruction_and_tools()

    assert captured["conversation_control_mode"] == "directive"
    assert agent._conversation_control_mode == "directive"


@pytest.mark.asyncio
async def test_initialize_services_uses_openai_responses_llm(monkeypatch) -> None:
    agent = _build_agent()
    responses_calls: list[dict] = []
    tts_calls: list[dict] = []

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.CartesiaSTTService", lambda **_kwargs: object())

    class _FakeCartesiaTTSService:
        class InputParams:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        def __init__(self, **kwargs):
            self.kwargs = kwargs
            tts_calls.append(kwargs)

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.CartesiaTTSService", _FakeCartesiaTTSService)

    class _FakeResponsesLLM:
        class Settings:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        def __init__(self, **kwargs):
            responses_calls.append(kwargs)

    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.OpenAIResponsesLLMService",
        _FakeResponsesLLM,
    )
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.os.getenv",
        lambda key, default=None: {
            "PIPECAT_VOICE_MODEL": "gpt-5.5",
        }.get(key, default),
    )

    agent._initialize_services(
        llm_api_key="openai-key",
        cartesia_api_key="cartesia-key",
        system_instruction="SYSTEM",
        tools=[{"name": "tool"}],
    )

    assert len(responses_calls) == 1
    assert responses_calls[0]["api_key"] == "openai-key"
    assert responses_calls[0]["tools"] == [{"name": "tool"}]
    settings = responses_calls[0]["settings"]
    assert settings.kwargs["model"] == "gpt-5.5"
    assert settings.kwargs["extra"] == {
        "reasoning": {"effort": "low"},
        "text": {"verbosity": "low"},
    }
    assert agent._llm_model_name == "gpt-5.5"
    assert tts_calls[0]["model"] == "sonic-3.5"
    assert tts_calls[0]["voice_id"] == "9626c31c-bec5-4cca-baa8-f8ba9e84c8bc"
    generation_config = tts_calls[0]["params"].kwargs["generation_config"]
    assert generation_config.speed == 0.9
    assert generation_config.emotion == "confident"


@pytest.mark.asyncio
async def test_initialize_services_uses_tts_settings_when_available(monkeypatch) -> None:
    agent = _build_agent()
    tts_calls: list[dict] = []

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.CartesiaSTTService", lambda **_kwargs: object())

    class _FakeCartesiaTTSService:
        class Settings:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        def __init__(self, **kwargs):
            self.kwargs = kwargs
            tts_calls.append(kwargs)

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.CartesiaTTSService", _FakeCartesiaTTSService)
    class _FakeResponsesLLM:
        class Settings:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        def __init__(self, **_kwargs):
            pass

    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.OpenAIResponsesLLMService",
        _FakeResponsesLLM,
    )
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.os.getenv",
        lambda key, default=None: "gpt-5.5" if key == "PIPECAT_VOICE_MODEL" else default,
    )

    agent._org_pronunciation_dict_id = "dict-123"
    agent._initialize_services(
        llm_api_key="openai-key",
        cartesia_api_key="cartesia-key",
        system_instruction="SYSTEM",
        tools=[{"name": "tool"}],
    )

    assert "settings" in tts_calls[0]
    assert "params" not in tts_calls[0]
    assert tts_calls[0]["settings"].kwargs["pronunciation_dict_id"] == "dict-123"


def test_build_openai_responses_llm_kwargs_uses_nested_reasoning_and_text(monkeypatch) -> None:
    agent = _build_agent()

    class _FakeResponsesLLM:
        class Settings:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

    monkeypatch.setenv("PIPECAT_VOICE_REASONING_EFFORT", "low")
    monkeypatch.setenv("PIPECAT_VOICE_VERBOSITY", "low")
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.OpenAIResponsesLLMService",
        _FakeResponsesLLM,
    )

    kwargs = agent._build_openai_responses_llm_kwargs(
        api_key="openai-key",
        model_name="gpt-5.5",
        tools=[{"name": "tool"}],
    )

    assert kwargs["api_key"] == "openai-key"
    assert kwargs["tools"] == [{"name": "tool"}]
    assert kwargs["settings"].kwargs == {
        "model": "gpt-5.5",
        "extra": {
            "reasoning": {"effort": "low"},
            "text": {"verbosity": "low"},
        },
    }


def test_build_openai_responses_llm_kwargs_accepts_xhigh_reasoning(monkeypatch) -> None:
    agent = _build_agent()

    class _FakeResponsesLLM:
        class Settings:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

    monkeypatch.setenv("PIPECAT_VOICE_REASONING_EFFORT", "xhigh")
    monkeypatch.delenv("PIPECAT_VOICE_VERBOSITY", raising=False)
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.OpenAIResponsesLLMService",
        _FakeResponsesLLM,
    )

    kwargs = agent._build_openai_responses_llm_kwargs(
        api_key="openai-key",
        model_name="gpt-5.5",
        tools=[],
    )

    assert kwargs["settings"].kwargs["extra"] == {
        "reasoning": {"effort": "xhigh"},
        "text": {"verbosity": "low"},
    }


def test_build_openai_responses_llm_kwargs_defaults_invalid_env_values(monkeypatch) -> None:
    agent = _build_agent()

    class _FakeResponsesLLM:
        class Settings:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

    monkeypatch.setenv("PIPECAT_VOICE_REASONING_EFFORT", "fastest")
    monkeypatch.setenv("PIPECAT_VOICE_VERBOSITY", "brief")
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.OpenAIResponsesLLMService",
        _FakeResponsesLLM,
    )

    kwargs = agent._build_openai_responses_llm_kwargs(
        api_key="openai-key",
        model_name="gpt-5.5",
        tools=[],
    )

    assert kwargs["settings"].kwargs["extra"] == {
        "reasoning": {"effort": "low"},
        "text": {"verbosity": "low"},
    }


def test_openai_responses_adapter_converts_context_for_responses_api() -> None:
    adapter = OpenAIResponsesLLMAdapter()
    context = LLMContext(
        messages=[
            {"role": "system", "content": "System prompt"},
            {"role": "user", "content": "show me the dashboard"},
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "call_123",
                        "type": "function",
                        "function": {
                            "name": "replay_video",
                            "arguments": '{"segment_id": "dashboard"}',
                        },
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_123", "content": '{"ok": true}'},
        ],
        tools=ToolsSchema([
            FunctionSchema(
                name="replay_video",
                description="Replay a video segment.",
                properties={"segment_id": {"type": "string"}},
                required=["segment_id"],
            )
        ]),
    )

    params = adapter.get_llm_invocation_params(context)

    assert params["input"] == [
        {"role": "developer", "content": "System prompt"},
        {"role": "user", "content": "show me the dashboard"},
        {
            "type": "function_call",
            "call_id": "call_123",
            "name": "replay_video",
            "arguments": '{"segment_id": "dashboard"}',
        },
        {
            "type": "function_call_output",
            "call_id": "call_123",
            "output": '{"ok": true}',
        },
    ]
    assert params["tools"] == [
        {
            "type": "function",
            "name": "replay_video",
            "parameters": {
                "type": "object",
                "properties": {"segment_id": {"type": "string"}},
                "required": ["segment_id"],
            },
            "strict": None,
            "description": "Replay a video segment.",
        }
    ]


def test_openai_responses_service_builds_nested_reasoning_params() -> None:
    service = OpenAIResponsesLLMService(
        api_key="test-key",
        settings=OpenAIResponsesLLMService.Settings(
            model="gpt-5.5",
            extra={
                "reasoning": {"effort": "low"},
                "text": {"verbosity": "low"},
            },
        ),
    )

    service._settings.validate_complete()
    params = service._build_response_params({
        "input": [{"role": "user", "content": "hello"}],
        "tools": [{"type": "function", "name": "lookup", "parameters": {"type": "object"}}],
    })

    assert params == {
        "model": "gpt-5.5",
        "stream": True,
        "store": False,
        "input": [{"role": "user", "content": "hello"}],
        "tools": [{"type": "function", "name": "lookup", "parameters": {"type": "object"}}],
        "reasoning": {"effort": "low"},
        "text": {"verbosity": "low"},
    }


@pytest.mark.asyncio
async def test_resolve_tts_settings_prefers_agent_voice_config() -> None:
    agent = _build_agent()
    agent._sales_agent = SimpleNamespace(
        voice_settings={
            "voice_id": "voice-123",
            "speed": 1.2,
            "emotion": "calm",
        }
    )

    settings = agent._resolve_tts_settings()

    assert settings.voice_id == "voice-123"
    assert settings.speed == 1.2
    assert settings.emotion == "calm"
    assert settings.pronunciation_dict_id is None


@pytest.mark.asyncio
async def test_resolve_tts_settings_falls_back_to_default_when_missing() -> None:
    agent = _build_agent()
    agent._sales_agent = SimpleNamespace(voice_settings=None)

    settings = agent._resolve_tts_settings()

    assert settings.voice_id == "9626c31c-bec5-4cca-baa8-f8ba9e84c8bc"
    assert settings.speed == 0.9
    assert settings.emotion == "confident"
    assert settings.pronunciation_dict_id is None


@pytest.mark.asyncio
async def test_resolve_tts_settings_includes_org_pronunciation_dict() -> None:
    agent = _build_agent()
    agent._sales_agent = SimpleNamespace(voice_settings={"voice_id": "voice-123"})
    agent._org_pronunciation_dict_id = "dict-xyz"

    settings = agent._resolve_tts_settings()

    assert settings.pronunciation_dict_id == "dict-xyz"


@pytest.mark.asyncio
async def test_handle_user_idle_first_warning_then_timeout() -> None:
    agent = _build_agent()
    task = SimpleNamespace(queue_frames=AsyncMock())
    agent._pipeline_task = task

    keep_running = await agent._handle_user_idle(None, 0)

    assert keep_running is True
    assert agent._idle_warning_active is True
    assert task.queue_frames.await_count == 1

    agent._idle_warning_sent_at = 1.0

    import voice_pipeline.audio.pipecat_voice_agent as voice_agent_module

    original_time = voice_agent_module.time.time
    voice_agent_module.time.time = lambda: 200.0
    try:
        keep_running = await agent._handle_user_idle(None, 1)
    finally:
        voice_agent_module.time.time = original_time

    assert keep_running is False
    assert agent._goodbye_in_progress is True
    assert task.queue_frames.await_count == 2


@pytest.mark.asyncio
async def test_register_tool_handlers_registers_schedule_when_enabled(monkeypatch) -> None:
    agent = _build_agent()
    registered: list[str] = []
    trace = object()
    agent._conversation_trace = trace
    handler_calls: list[tuple[str, tuple, dict]] = []

    class _FakeLLM:
        def register_function(self, name: str, _handler) -> None:
            registered.append(name)

    agent._llm = _FakeLLM()

    def _record(name):
        def _factory(*args, **kwargs):
            handler_calls.append((name, args, kwargs))
            return object()
        return _factory

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.create_replay_video_handler", _record("replay"))
    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.create_show_presentation_slide_handler", _record("slide"))
    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.create_schedule_meeting_handler", _record("schedule"))
    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.create_fetch_video_segment_handler", _record("video"))
    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.create_show_documentation_handler", _record("docs"))

    agent._register_tool_handlers(include_schedule_meeting=True)

    assert registered == [
        "replay_video",
        "show_presentation_slide",
        "fetch_video_segment",
        "show_documentation",
        "schedule_meeting",
    ]
    assert {name for name, *_ in handler_calls} == {"replay", "slide", "video", "docs", "schedule"}
    for _name, _args, kwargs in handler_calls:
        assert kwargs["conversation_trace"] is trace


@pytest.mark.asyncio
async def test_initialize_context_aggregator_initializes_processors(monkeypatch) -> None:
    agent = _build_agent()

    class _FakeOpenAILLMContext:
        def __init__(self, messages, tools=None):
            self.messages = messages
            self._tools = tools

    monkeypatch.setitem(
        agent._initialize_context_aggregator.__globals__,
        "_HAS_UNIVERSAL_LLM_CONTEXT",
        False,
    )
    monkeypatch.setitem(
        agent._initialize_context_aggregator.__globals__,
        "OpenAILLMContext",
        _FakeOpenAILLMContext,
    )

    class _FakeLLM:
        def create_context_aggregator(self, context):
            assert context is not None
            return SimpleNamespace(user=lambda: object(), assistant=lambda: object())

    agent._llm = _FakeLLM()

    context_aggregator = agent._initialize_context_aggregator()

    assert context_aggregator is not None
    assert agent._metrics_collector is not None
    assert agent._text_streamer is not None

    agent._text_streamer._on_response_complete("Answer")
    assert agent._conversation_history[-1] == "Agent: Answer"


@pytest.mark.asyncio
async def test_initialize_context_aggregator_appends_playlist_continuations_to_trace(monkeypatch) -> None:
    agent = _build_agent()
    agent._current_turn_user_segments = ["Outbound demo links"]
    agent._conversation_trace = SimpleNamespace(
        add_conversation_turn=Mock(),
        append_to_last_assistant_turn=Mock(),
    )
    agent._session.active_playlist = SimpleNamespace(segment_ids=["seg-1", "seg-2"], total=2, narrated_count=1)

    class _FakeOpenAILLMContext:
        def __init__(self, messages, tools=None):
            self.messages = messages
            self._tools = tools

    monkeypatch.setitem(
        agent._initialize_context_aggregator.__globals__,
        "_HAS_UNIVERSAL_LLM_CONTEXT",
        False,
    )
    monkeypatch.setitem(
        agent._initialize_context_aggregator.__globals__,
        "OpenAILLMContext",
        _FakeOpenAILLMContext,
    )

    class _FakeLLM:
        def create_context_aggregator(self, context):
            assert context is not None
            return SimpleNamespace(user=lambda: object(), assistant=lambda: object())

    agent._llm = _FakeLLM()

    agent._initialize_context_aggregator()

    agent._text_streamer._on_response_complete("First segment")
    agent._conversation_trace.add_conversation_turn.assert_called_once_with(
        user_text="Outbound demo links",
        assistant_text="First segment",
        model=agent._llm_model_name or agent._get_voice_model(),
    )
    assert agent._playlist_trace_user_text == "Outbound demo links"
    assert agent._current_turn_user_segments == []

    agent._text_streamer._on_response_complete("Second segment")
    agent._conversation_trace.append_to_last_assistant_turn.assert_called_once_with("Second segment")


@pytest.mark.asyncio
async def test_initialize_context_aggregator_uses_tools_schema(monkeypatch) -> None:
    agent = _build_agent()
    agent._system_instruction = "SYSTEM"
    agent._standard_tools_schema = ToolsSchema(standard_tools=[])

    class _FakeOpenAILLMContext:
        def __init__(self, messages, tools=None):
            self._messages = messages
            self._tools = tools

        def get_messages_for_initializing_history(self):
            return self._messages

    monkeypatch.setitem(
        agent._initialize_context_aggregator.__globals__,
        "_HAS_UNIVERSAL_LLM_CONTEXT",
        False,
    )
    monkeypatch.setitem(
        agent._initialize_context_aggregator.__globals__,
        "OpenAILLMContext",
        _FakeOpenAILLMContext,
    )

    class _FakeLLM:
        def create_context_aggregator(self, context):
            messages = context.get_messages_for_initializing_history()
            assert messages[0]["role"] == "system"
            assert messages[0]["content"] == "SYSTEM"
            assert getattr(context, "_tools", None) is agent._standard_tools_schema
            return SimpleNamespace(user=lambda: object(), assistant=lambda: object())

    agent._llm = _FakeLLM()

    context_aggregator = agent._initialize_context_aggregator()

    assert context_aggregator is not None


@pytest.mark.asyncio
async def test_initialize_context_aggregator_uses_universal_context_when_available(monkeypatch) -> None:
    agent = _build_agent()
    agent._system_instruction = "SYSTEM"
    agent._standard_tools_schema = ToolsSchema(standard_tools=[])

    captured: dict[str, object] = {}

    class _FakeLLMContext:
        def __init__(self, *, messages, tools):
            captured["messages"] = messages
            captured["tools"] = tools

    class _FakeLLMContextAggregatorPair:
        def __init__(self, context):
            captured["context"] = context
            self._user = object()
            self._assistant = object()

        def user(self):
            return self._user

        def assistant(self):
            return self._assistant

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent._HAS_UNIVERSAL_LLM_CONTEXT", True)
    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.LLMContext", _FakeLLMContext)
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.LLMContextAggregatorPair",
        _FakeLLMContextAggregatorPair,
    )

    class _FakeLLM:
        def create_context_aggregator(self, _context):
            raise AssertionError("legacy create_context_aggregator should not be used")

    agent._llm = _FakeLLM()

    context_aggregator = agent._initialize_context_aggregator()

    assert context_aggregator is not None
    assert captured["messages"] == [{"role": "system", "content": "SYSTEM"}]
    assert captured["tools"] is agent._standard_tools_schema


@pytest.mark.asyncio
async def test_handle_client_connected_browser_queues_welcome_prompt(monkeypatch) -> None:
    agent = _build_agent(mode="browser")
    agent._welcome_prompt_sent = False
    agent._send_welcome_greeting = AsyncMock()

    await agent._handle_client_connected()

    agent._send_welcome_greeting.assert_awaited_once_with(company_context=agent._session.visitor_company_context)


@pytest.mark.asyncio
async def test_run_pipeline_captures_error_and_runs_finalize(monkeypatch) -> None:
    agent = _build_agent()
    agent._pipeline_task = object()
    agent._finalize_pipeline_run = AsyncMock()
    agent.shutdown = AsyncMock()

    class _FailingRunner:
        async def run(self, _pipeline_task):
            raise RuntimeError("runner failed")

    monkeypatch.setattr("voice_pipeline.audio.pipecat_pipeline_lifecycle.PipelineRunner", lambda: _FailingRunner())
    monkeypatch.setattr("voice_pipeline.audio.pipecat_pipeline_lifecycle.notifier.broadcast_status", AsyncMock())

    await agent._run_pipeline()

    assert agent._pipeline_error == "runner failed"
    agent._agent_manager.register_media_agent.assert_awaited_once()
    agent._finalize_pipeline_run.assert_awaited_once()
    agent.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_run_orchestrates_bootstrap_runtime_and_pipeline() -> None:
    agent = _build_agent()
    bootstrap = _RunBootstrap(
        llm_api_key="openai",
        cartesia_api_key="cartesia",
        transport=SimpleNamespace(),
        system_instruction="instruction",
        include_schedule_meeting=False,
        tools=[],
    )
    agent._prepare_run_bootstrap = AsyncMock(return_value=bootstrap)
    agent._initialize_pipeline_runtime = Mock()
    agent._run_pipeline = AsyncMock()

    await agent.run()

    agent._prepare_run_bootstrap.assert_awaited_once()
    agent._initialize_pipeline_runtime.assert_called_once_with(bootstrap=bootstrap)
    agent._run_pipeline.assert_awaited_once()


@pytest.mark.asyncio
async def test_run_stops_when_bootstrap_unavailable() -> None:
    agent = _build_agent()
    agent._prepare_run_bootstrap = AsyncMock(return_value=None)
    agent._initialize_pipeline_runtime = Mock()
    agent._run_pipeline = AsyncMock()

    await agent.run()

    agent._prepare_run_bootstrap.assert_awaited_once()
    agent._initialize_pipeline_runtime.assert_not_called()
    agent._run_pipeline.assert_not_awaited()
