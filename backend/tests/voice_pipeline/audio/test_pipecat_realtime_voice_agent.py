from __future__ import annotations

import asyncio
import json
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("pipecat", reason="pipecat is an optional voice dependency")

from pipecat.frames.frames import LLMFullResponseStartFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService

from voice_pipeline.audio.pipecat.helpers import _build_standard_tools_schema
from voice_pipeline.audio.pipecat_realtime_voice_agent import (
    _HobbesOpenAIRealtimeLLMService,
    _RealtimeContentEventBuffer,
    PipecatRealtimeVoiceAgent,
)
from voice_pipeline.tools.tool_definitions import get_fetch_video_segment_tool

pytestmark = pytest.mark.unit


class _FakeWidgetWebSocket:
    def __init__(self) -> None:
        self.sent_json: list[dict] = []

    async def send_json(self, message: dict) -> None:
        self.sent_json.append(message)


@pytest.mark.asyncio
async def test_realtime_service_sends_appended_user_messages_to_openai() -> None:
    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    sent_events = []
    response_creates = 0

    async def fake_send_client_event(_self, event):
        sent_events.append(event.model_dump(exclude_none=True))

    async def fake_create_response(_self):
        nonlocal response_creates
        response_creates += 1

    async def fake_process_completed_function_calls(_self, send_new_results: bool):
        return None

    service.send_client_event = MethodType(fake_send_client_event, service)
    service._create_response = MethodType(fake_create_response, service)
    service._process_completed_function_calls = MethodType(
        fake_process_completed_function_calls,
        service,
    )

    context = LLMContext(
        messages=[
            {"role": "system", "content": "You are helpful."},
        ]
    )
    await service._handle_context(context)

    assert response_creates == 0
    assert sent_events == []

    context.add_message({"role": "user", "content": "Show the integrations clip."})
    await service._handle_context(context)

    assert response_creates == 1
    assert len(sent_events) == 1
    sent_item = sent_events[0]["item"]
    assert sent_item["type"] == "message"
    assert sent_item["role"] == "user"
    assert sent_item["content"][0]["type"] == "input_text"
    assert sent_item["content"][0]["text"] == "Show the integrations clip."


@pytest.mark.asyncio
async def test_realtime_service_forwards_input_audio_transcription_once(monkeypatch) -> None:
    base_calls = []

    async def fake_base_handler(_self, evt):
        base_calls.append(evt)

    monkeypatch.setattr(
        OpenAIRealtimeLLMService,
        "handle_evt_input_audio_transcription_completed",
        fake_base_handler,
    )

    forwarded = []

    async def on_user_transcription_completed(text: str, evt) -> None:
        forwarded.append((text, evt))

    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
        on_user_transcription_completed=on_user_transcription_completed,
    )
    evt = SimpleNamespace(item_id="item-1", transcript="  just browsing  ")

    await service.handle_evt_input_audio_transcription_completed(evt)
    await service.handle_evt_input_audio_transcription_completed(evt)

    assert base_calls == []
    assert forwarded == [("just browsing", evt)]


@pytest.mark.asyncio
async def test_realtime_service_forwards_input_audio_transcription_deltas() -> None:
    forwarded = []

    async def on_user_transcription_delta(text: str, evt) -> None:
        forwarded.append((text, evt))

    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
        on_user_transcription_delta=on_user_transcription_delta,
    )

    first = SimpleNamespace(item_id="item-1", delta="just ")
    second = SimpleNamespace(item_id="item-1", delta="browsing")

    await service._handle_evt_input_audio_transcription_delta(first)
    await service._handle_evt_input_audio_transcription_delta(second)

    assert forwarded == [
        ("just", first),
        ("just browsing", second),
    ]


@pytest.mark.asyncio
async def test_realtime_service_adds_interruption_context_marker(monkeypatch) -> None:
    base_calls = []

    async def fake_base_speech_started(_self, evt):
        base_calls.append(evt)

    monkeypatch.setattr(
        OpenAIRealtimeLLMService,
        "_handle_evt_speech_started",
        fake_base_speech_started,
    )

    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    sent_events = []

    async def fake_send_client_event(_self, event):
        sent_events.append(event.model_dump(exclude_none=True))

    service.send_client_event = MethodType(fake_send_client_event, service)
    service._bot_speech_active = True

    evt = SimpleNamespace()
    await service._handle_evt_speech_started(evt)

    assert base_calls == [evt]
    assert len(sent_events) == 1
    item = sent_events[0]["item"]
    assert item["role"] == "system"
    assert "interrupted" in item["content"][0]["text"]
    assert "Do not say" in item["content"][0]["text"]


@pytest.mark.asyncio
async def test_realtime_service_does_not_auto_continue_after_playlist_tool_result() -> None:
    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    sent_events = []
    response_creates = 0

    async def fake_send_client_event(_self, event):
        sent_events.append(event.model_dump(exclude_none=True))

    async def fake_create_response(_self):
        nonlocal response_creates
        response_creates += 1

    service.send_client_event = MethodType(fake_send_client_event, service)
    service._create_response = MethodType(fake_create_response, service)
    service._context = LLMContext(
        messages=[
            {
                "role": "tool",
                "tool_call_id": "call-fetch-video",
                "content": {"ok": True, "playlist": True, "speakable": False},
            }
        ]
    )
    service._function_call_names_by_call_id["call-fetch-video"] = "fetch_video_segment"

    await service._process_completed_function_calls(send_new_results=True)

    assert len(sent_events) == 1
    assert sent_events[0]["item"]["type"] == "function_call_output"
    assert sent_events[0]["item"]["call_id"] == "call-fetch-video"
    assert response_creates == 0


@pytest.mark.asyncio
async def test_realtime_service_does_not_auto_continue_after_serialized_playlist_tool_result() -> None:
    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    sent_events = []
    response_creates = 0

    async def fake_send_client_event(_self, event):
        sent_events.append(event.model_dump(exclude_none=True))

    async def fake_create_response(_self):
        nonlocal response_creates
        response_creates += 1

    service.send_client_event = MethodType(fake_send_client_event, service)
    service._create_response = MethodType(fake_create_response, service)
    service._context = LLMContext(
        messages=[
            {
                "role": "tool",
                "tool_call_id": "call-fetch-video",
                "content": json.dumps({"ok": True, "playlist": True, "speakable": False}),
            }
        ]
    )
    service._function_call_names_by_call_id["call-fetch-video"] = "fetch_video_segment"

    await service._process_completed_function_calls(send_new_results=True)

    assert len(sent_events) == 1
    assert sent_events[0]["item"]["type"] == "function_call_output"
    assert sent_events[0]["item"]["call_id"] == "call-fetch-video"
    assert response_creates == 0


@pytest.mark.asyncio
async def test_realtime_service_auto_continues_after_single_segment_tool_result() -> None:
    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    sent_events = []
    response_creates = 0

    async def fake_send_client_event(_self, event):
        sent_events.append(event.model_dump(exclude_none=True))

    async def fake_create_response(_self):
        nonlocal response_creates
        response_creates += 1

    service.send_client_event = MethodType(fake_send_client_event, service)
    service._create_response = MethodType(fake_create_response, service)
    service._context = LLMContext(
        messages=[
            {
                "role": "tool",
                "tool_call_id": "call-fetch-video",
                "content": {
                    "ok": True,
                    "widget_visible": True,
                    "segment": {"label": "Platform navigation"},
                },
            }
        ]
    )
    service._function_call_names_by_call_id["call-fetch-video"] = "fetch_video_segment"

    await service._process_completed_function_calls(send_new_results=True)

    assert len(sent_events) == 1
    assert sent_events[0]["item"]["type"] == "function_call_output"
    assert sent_events[0]["item"]["call_id"] == "call-fetch-video"
    assert response_creates == 1


@pytest.mark.asyncio
async def test_realtime_service_delays_content_tool_continuation_until_speech_finishes() -> None:
    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    sent_events = []
    response_creates = 0

    async def fake_send_client_event(_self, event):
        sent_events.append(event.model_dump(exclude_none=True))

    async def fake_create_response(_self):
        nonlocal response_creates
        response_creates += 1

    service.send_client_event = MethodType(fake_send_client_event, service)
    service._create_response = MethodType(fake_create_response, service)
    service._current_response_has_output = True
    service._context = LLMContext(
        messages=[
            {
                "role": "tool",
                "tool_call_id": "call-fetch-video",
                "content": {"ok": True, "playlist": False, "speakable": True},
            }
        ]
    )
    service._function_call_names_by_call_id["call-fetch-video"] = "fetch_video_segment"

    await service._process_completed_function_calls(send_new_results=True)

    assert len(sent_events) == 1
    assert response_creates == 0
    assert service._pending_response_create_after_speech is True

    await service.create_deferred_response_after_speech()

    assert response_creates == 1
    assert service._pending_response_create_after_speech is False


@pytest.mark.asyncio
async def test_realtime_service_delays_content_tool_continuation_while_response_open_before_audio() -> None:
    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    sent_events = []
    response_creates = 0

    async def fake_send_client_event(_self, event):
        sent_events.append(event.model_dump(exclude_none=True))

    async def fake_create_response(_self):
        nonlocal response_creates
        response_creates += 1

    service.send_client_event = MethodType(fake_send_client_event, service)
    service._create_response = MethodType(fake_create_response, service)
    service._response_active = True
    service._local_response_frame_open = True
    service._context = LLMContext(
        messages=[
            {
                "role": "tool",
                "tool_call_id": "call-fetch-video",
                "content": {"ok": True, "playlist": False, "speakable": True},
            }
        ]
    )
    service._function_call_names_by_call_id["call-fetch-video"] = "fetch_video_segment"

    await service._process_completed_function_calls(send_new_results=True)

    assert len(sent_events) == 1
    assert response_creates == 0
    assert service._pending_response_create_after_speech is True


@pytest.mark.asyncio
async def test_realtime_service_delays_new_response_while_bot_speech_is_draining() -> None:
    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    sent_events = []

    async def fake_send_client_event(_self, event):
        sent_events.append(event.model_dump(exclude_none=True))

    service.send_client_event = MethodType(fake_send_client_event, service)
    service._api_session_ready = True
    service._context = LLMContext(messages=[{"role": "user", "content": "next turn"}])
    service._bot_speech_active = True

    await service._create_response()

    assert sent_events == []
    assert service._pending_response_create_after_speech is True
    assert service._response_active is False


@pytest.mark.asyncio
async def test_realtime_service_delays_queued_response_after_response_done_until_speech_finishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    response_creates = 0

    async def fake_super_response_done(_self, _evt):
        return None

    async def fake_create_response(_self):
        nonlocal response_creates
        response_creates += 1

    monkeypatch.setattr(
        OpenAIRealtimeLLMService,
        "_handle_evt_response_done",
        fake_super_response_done,
    )
    service._create_response = MethodType(fake_create_response, service)
    service._response_active = True
    service._pending_response_create = True
    service._bot_speech_active = True

    await service._handle_evt_response_done(SimpleNamespace())

    assert response_creates == 0
    assert service._response_active is False
    assert service._pending_response_create is False
    assert service._pending_response_create_after_speech is True


@pytest.mark.asyncio
async def test_realtime_service_suppresses_duplicate_assistant_start_for_local_response() -> None:
    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    pushed_frames = []

    async def fake_push_frame(_self, frame, *_args, **_kwargs):
        pushed_frames.append(frame)

    service.push_frame = MethodType(fake_push_frame, service)
    service._call_event_handler = AsyncMock()
    service._sent_local_response_start = True
    service._local_response_frame_open = True

    item = SimpleNamespace(id="assistant-item-1", role="assistant", type="message")
    await service._handle_evt_conversation_item_added(SimpleNamespace(item=item))

    assert service._current_assistant_response is item
    assert not any(isinstance(frame, LLMFullResponseStartFrame) for frame in pushed_frames)


@pytest.mark.asyncio
async def test_realtime_service_suppresses_late_assistant_start_after_response_done() -> None:
    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    pushed_frames = []

    async def fake_push_frame(_self, frame, *_args, **_kwargs):
        pushed_frames.append(frame)

    service.push_frame = MethodType(fake_push_frame, service)
    service._call_event_handler = AsyncMock()
    service._completed_response_item_ids.add("assistant-item-1")

    item = SimpleNamespace(id="assistant-item-1", role="assistant", type="message")
    await service._handle_evt_conversation_item_added(SimpleNamespace(item=item))

    assert service._current_assistant_response is item
    assert not any(isinstance(frame, LLMFullResponseStartFrame) for frame in pushed_frames)


@pytest.mark.asyncio
async def test_realtime_service_continues_after_non_content_tool_result() -> None:
    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    sent_events = []
    response_creates = 0

    async def fake_send_client_event(_self, event):
        sent_events.append(event.model_dump(exclude_none=True))

    async def fake_create_response(_self):
        nonlocal response_creates
        response_creates += 1

    service.send_client_event = MethodType(fake_send_client_event, service)
    service._create_response = MethodType(fake_create_response, service)
    service._context = LLMContext(
        messages=[
            {
                "role": "tool",
                "tool_call_id": "call-schedule-meeting",
                "content": {"available": True},
            }
        ]
    )
    service._function_call_names_by_call_id["call-schedule-meeting"] = "schedule_meeting"

    await service._process_completed_function_calls(send_new_results=True)

    assert len(sent_events) == 1
    assert sent_events[0]["item"]["type"] == "function_call_output"
    assert sent_events[0]["item"]["call_id"] == "call-schedule-meeting"
    assert response_creates == 1


@pytest.mark.asyncio
async def test_realtime_service_sends_session_tool_choice_auto() -> None:
    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    sent_events = []

    async def fake_send_client_event(_self, event):
        sent_events.append(event.model_dump(exclude_none=True))

    service.send_client_event = MethodType(fake_send_client_event, service)
    service._settings.session_properties.tool_choice = "auto"
    service._context = LLMContext(
        messages=[{"role": "system", "content": "Use tools."}],
        tools=_build_standard_tools_schema([get_fetch_video_segment_tool()]),
    )

    await service._send_session_update()

    session = sent_events[-1]["session"]
    assert session["tool_choice"] == "auto"
    assert [tool["name"] for tool in session["tools"]] == ["fetch_video_segment"]


@pytest.mark.asyncio
async def test_realtime_service_streams_audio_transcript_on_word_boundaries() -> None:
    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    chunks = []

    async def fake_push_output_transcript_text_frames(_self, text: str, response_id=None):
        chunks.append(text)

    service._push_output_transcript_text_frames = MethodType(
        fake_push_output_transcript_text_frames,
        service,
    )

    await service._handle_evt_audio_transcript_delta(
        SimpleNamespace(response_id="response-1", delta="Hey")
    )
    await service._handle_evt_audio_transcript_delta(
        SimpleNamespace(response_id="response-1", delta=" there! ")
    )
    await service._handle_evt_audio_transcript_delta(
        SimpleNamespace(response_id="response-1", delta="I'm Hob")
    )
    await service._handle_evt_audio_transcript_delta(
        SimpleNamespace(response_id="response-1", delta="bes, ")
    )
    await service._handle_evt_audio_transcript_done(
        SimpleNamespace(response_id="response-1", transcript="Hey there! I'm Hobbes, ")
    )

    assert "".join(chunks) == "Hey there! I'm Hobbes, "
    assert "Hob bes" not in "".join(chunks)


@pytest.mark.asyncio
async def test_realtime_service_suppresses_interrupted_transcript_tail(monkeypatch) -> None:
    async def fake_base_interruption(_self):
        return None

    monkeypatch.setattr(
        OpenAIRealtimeLLMService,
        "_handle_interruption",
        fake_base_interruption,
    )

    service = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    chunks = []

    async def fake_push_output_transcript_text_frames(_self, text: str, response_id=None):
        chunks.append((text, response_id))

    service._push_output_transcript_text_frames = MethodType(
        fake_push_output_transcript_text_frames,
        service,
    )

    await service._handle_evt_audio_transcript_delta(
        SimpleNamespace(response_id="response-1", delta="Act")
    )
    await service._handle_interruption()
    await service._handle_evt_audio_transcript_done(
        SimpleNamespace(response_id="response-1", transcript="Activities.")
    )

    assert chunks == []
    assert service._audio_transcript_stream_buffers == {}
    assert "response-1" not in service._cancelled_audio_transcript_response_ids


@pytest.mark.asyncio
async def test_realtime_content_events_wait_for_pre_tool_speech_to_finish() -> None:
    websocket = _FakeWidgetWebSocket()
    agent = object.__new__(PipecatRealtimeVoiceAgent)
    agent._websocket = websocket
    agent._llm = SimpleNamespace(
        _current_response_has_output=True,
        _bot_speech_active=True,
    )
    agent._deferred_content_lock = asyncio.Lock()
    agent._deferred_content_messages = []

    buffer = _RealtimeContentEventBuffer(agent)

    await buffer.send_json({"type": "segment_playlist", "segments": []})
    await buffer.send_json({"type": "show_mic_permission"})

    assert websocket.sent_json == [{"type": "show_mic_permission"}]
    assert agent._deferred_content_messages == [
        {"type": "segment_playlist", "segments": []}
    ]

    await agent.flush_deferred_content_messages("test")

    assert websocket.sent_json == [
        {"type": "show_mic_permission"},
        {"type": "segment_playlist", "segments": []},
    ]
    assert agent._deferred_content_messages == []
    assert agent._llm._current_response_has_output is False
    assert agent._llm._bot_speech_active is False


@pytest.mark.asyncio
async def test_realtime_content_events_send_immediately_without_pre_tool_speech() -> None:
    websocket = _FakeWidgetWebSocket()
    agent = object.__new__(PipecatRealtimeVoiceAgent)
    agent._websocket = websocket
    agent._llm = SimpleNamespace(
        _current_response_has_output=False,
        _bot_speech_active=False,
    )
    agent._deferred_content_lock = asyncio.Lock()
    agent._deferred_content_messages = []

    buffer = _RealtimeContentEventBuffer(agent)

    await buffer.send_json({"type": "video_segment", "video_url": "https://example.com/a.mp4"})

    assert websocket.sent_json == [
        {"type": "video_segment", "video_url": "https://example.com/a.mp4"}
    ]
    assert agent._deferred_content_messages == []


@pytest.mark.asyncio
async def test_realtime_content_events_wait_for_active_bot_speech_even_after_response_done() -> None:
    websocket = _FakeWidgetWebSocket()
    agent = object.__new__(PipecatRealtimeVoiceAgent)
    agent._websocket = websocket
    agent._llm = SimpleNamespace(
        _current_response_has_output=False,
        _bot_speech_active=True,
    )
    agent._deferred_content_lock = asyncio.Lock()
    agent._deferred_content_messages = []

    buffer = _RealtimeContentEventBuffer(agent)

    await buffer.send_json({"type": "video_segment", "video_url": "https://example.com/a.mp4"})

    assert websocket.sent_json == []
    assert agent._deferred_content_messages == [
        {"type": "video_segment", "video_url": "https://example.com/a.mp4"}
    ]


@pytest.mark.asyncio
async def test_realtime_content_events_wait_for_open_response_before_audio() -> None:
    websocket = _FakeWidgetWebSocket()
    agent = object.__new__(PipecatRealtimeVoiceAgent)
    agent._websocket = websocket
    agent._llm = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    agent._llm._response_active = True
    agent._llm._local_response_frame_open = True
    agent._deferred_content_lock = asyncio.Lock()
    agent._deferred_content_messages = []

    buffer = _RealtimeContentEventBuffer(agent)

    await buffer.send_json({"type": "segment_playlist", "segments": []})

    assert websocket.sent_json == []
    assert agent._deferred_content_messages == [
        {"type": "segment_playlist", "segments": []}
    ]


@pytest.mark.asyncio
async def test_realtime_content_events_flush_at_response_end_when_no_speech_arrived() -> None:
    websocket = _FakeWidgetWebSocket()
    agent = object.__new__(PipecatRealtimeVoiceAgent)
    agent._websocket = websocket
    agent._llm = _HobbesOpenAIRealtimeLLMService(
        api_key="test-key",
        model="gpt-realtime-2",
    )
    agent._deferred_content_lock = asyncio.Lock()
    agent._deferred_content_messages = [{"type": "video_segment"}]

    await agent.flush_deferred_content_messages_if_no_speech("test")

    assert websocket.sent_json == [{"type": "video_segment"}]
    assert agent._deferred_content_messages == []
