from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("pipecat", reason="pipecat is an optional voice dependency")

from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    FunctionCallInProgressFrame,
    FunctionCallResultFrame,
    InputTextRawFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesAppendFrame,
    LLMTextFrame,
    MetricsFrame,
    TTSTextFrame,
    TranscriptionFrame,
)
from pipecat.metrics.metrics import (
    LLMTokenUsage,
    LLMUsageMetricsData,
    ProcessingMetricsData,
    TTFBMetricsData,
    TTSUsageMetricsData,
)
from pipecat.processors.frame_processor import FrameDirection

from voice_pipeline.audio.pipecat_voice_agent import (
    _ContentToolTextGate,
    _MetricsCollector,
    _PlaylistNarrationQuestionGuard,
    _SpeechCompletionDetector,
    _TextStreamer,
    _TranscriptNoiseFilter,
    _UserInputCapture,
    _dispatch_callback,
)
from voice_pipeline.audio.pipecat import _PlaylistNarrationFrameAdapter
from voice_pipeline.audio.pipecat import _TextInputFrameAdapter
from voice_pipeline.audio.playlist_frames import PlaylistNarrationFrame
from voice_pipeline.core.models import ActivePlaylist, PhoneCallSession, PhoneCallStatus

pytestmark = pytest.mark.unit


def test_playlist_narration_frame_adapter_final_prompt_prefers_declarative_next_step_by_default() -> None:
    prompt = _PlaylistNarrationFrameAdapter._build_prompt(
        PlaylistNarrationFrame(
            index=2,
            total=3,
            label="Reports Menu Navigation",
            ai_context="Shows the reports sidebar with salon performance views.",
        )
    )

    assert "end by leading into the next proof point if one is obvious" in prompt
    assert "Only ask a question if there is a real branch decision" in prompt
    assert "ask exactly one specific follow-up question" not in prompt


def test_playlist_narration_frame_adapter_final_prompt_supports_exploratory_mode() -> None:
    prompt = _PlaylistNarrationFrameAdapter._build_prompt(
        PlaylistNarrationFrame(
            index=2,
            total=3,
            label="Reports Menu Navigation",
        ),
        conversation_control_mode="exploratory",
    )

    assert "offer one relevant next path if one is obvious" in prompt
    assert "A single specific follow-up question is acceptable" in prompt


def test_playlist_narration_frame_adapter_final_prompt_supports_directive_mode() -> None:
    prompt = _PlaylistNarrationFrameAdapter._build_prompt(
        PlaylistNarrationFrame(
            index=2,
            total=3,
            label="Reports Menu Navigation",
        ),
        conversation_control_mode="directive",
    )

    assert "end by leading directly into the next proof point if one is obvious" in prompt
    assert "Use a declarative transition, not a permission-seeking question" in prompt


@pytest.mark.asyncio
async def test_dispatch_callback_supports_sync_async_and_errors() -> None:
    calls: list[tuple[str, tuple]] = []

    def _sync_callback(*args):
        calls.append(("sync", args))

    async def _async_callback(*args):
        calls.append(("async", args))

    def _raising_callback(*_args):
        raise RuntimeError("callback failed")

    await _dispatch_callback(_sync_callback, 1, 2)
    await _dispatch_callback(_async_callback, 3, 4)
    await _dispatch_callback(_raising_callback, 5, 6)

    assert ("sync", (1, 2)) in calls
    assert ("async", (3, 4)) in calls


@pytest.mark.asyncio
async def test_transcript_noise_filter_discards_noise_prefix() -> None:
    noise_filter = _TranscriptNoiseFilter()
    noise_filter.push_frame = AsyncMock()

    await noise_filter.process_frame(
        TranscriptionFrame(text="- background noise", user_id="user", timestamp=""),
        FrameDirection.DOWNSTREAM,
    )
    await noise_filter.process_frame(
        TranscriptionFrame(text="real transcript", user_id="user", timestamp=""),
        FrameDirection.DOWNSTREAM,
    )

    assert noise_filter.push_frame.await_count == 1
    pushed_frame = noise_filter.push_frame.await_args_list[0].args[0]
    assert isinstance(pushed_frame, TranscriptionFrame)
    assert pushed_frame.text == "real transcript"


@pytest.mark.asyncio
async def test_text_streamer_streams_tts_and_persists_response(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    completed: list[str] = []
    streamer = _TextStreamer(
        websocket=fake_websocket,
        mode="browser",
        session=session,
        on_response_complete=lambda text: completed.append(text),
    )
    streamer.push_frame = AsyncMock()
    streamer._persist_assistant_transcript = AsyncMock()

    await streamer.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await streamer.process_frame(TTSTextFrame(text="Hello", aggregated_by="chunk"), FrameDirection.DOWNSTREAM)
    await streamer.process_frame(TTSTextFrame(text="world", aggregated_by="chunk"), FrameDirection.DOWNSTREAM)
    await streamer.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

    assert streamer._persist_assistant_transcript.await_count == 1
    assert streamer._persist_assistant_transcript.await_args.args[0] == "Hello world"
    assert completed == ["Hello world"]
    pushed_tts_frames = [
        call.args[0]
        for call in streamer.push_frame.await_args_list
        if isinstance(call.args[0], TTSTextFrame)
    ]
    assert len(pushed_tts_frames) == 2
    assert all(frame.append_to_context is False for frame in pushed_tts_frames)
    assert [msg["type"] for msg in fake_websocket.sent_json] == [
        "llm_generation_start",
        "tts_text",
        "tts_text",
        "llm_generation_end",
    ]


@pytest.mark.asyncio
async def test_text_streamer_clears_response_on_interruption(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    streamer = _TextStreamer(websocket=fake_websocket, mode="browser", session=session)
    streamer.push_frame = AsyncMock()
    streamer._start_interruption = AsyncMock()
    streamer._current_response_text = "partial response"

    await streamer.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)

    assert streamer._current_response_text == ""
    assert streamer.push_frame.await_count >= 1


@pytest.mark.asyncio
async def test_text_streamer_forwards_realtime_response_id(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    streamer = _TextStreamer(websocket=fake_websocket, mode="browser", session=session)
    streamer.push_frame = AsyncMock()

    frame = TTSTextFrame(text="Hello", aggregated_by="chunk")
    frame.response_id = "resp-123"
    await streamer.process_frame(frame, FrameDirection.DOWNSTREAM)

    assert fake_websocket.sent_json[-1]["type"] == "tts_text"
    assert fake_websocket.sent_json[-1]["responseId"] == "resp-123"


@pytest.mark.asyncio
async def test_text_input_adapter_emits_interrupt_for_text_interrupt_marker() -> None:
    adapter = _TextInputFrameAdapter()
    adapter.push_frame = AsyncMock()

    frame = InputTextRawFrame(text="[USER_TEXT_INTERRUPT]")
    await adapter.process_frame(frame, FrameDirection.DOWNSTREAM)

    pushed_frames = [call.args[0] for call in adapter.push_frame.await_args_list]
    assert pushed_frames[0] is frame
    assert any(isinstance(pushed_frame, InterruptionFrame) for pushed_frame in pushed_frames)
    assert not any(isinstance(pushed_frame, TranscriptionFrame) for pushed_frame in pushed_frames)


@pytest.mark.asyncio
async def test_text_input_adapter_emits_interrupt_for_voice_interrupt_marker() -> None:
    adapter = _TextInputFrameAdapter()
    adapter.push_frame = AsyncMock()

    frame = InputTextRawFrame(text="[USER_VOICE_INTERRUPT]")
    await adapter.process_frame(frame, FrameDirection.DOWNSTREAM)

    pushed_frames = [call.args[0] for call in adapter.push_frame.await_args_list]
    assert pushed_frames[0] is frame
    assert any(isinstance(pushed_frame, InterruptionFrame) for pushed_frame in pushed_frames)
    assert not any(isinstance(pushed_frame, TranscriptionFrame) for pushed_frame in pushed_frames)


@pytest.mark.asyncio
async def test_playlist_narration_question_guard_strips_trailing_question_for_nonfinal_segment() -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    session.active_playlist = ActivePlaylist(
        segment_ids=["seg-1", "seg-2", "seg-3"],
        total=3,
        narrated_count=1,
    )
    guard = _PlaylistNarrationQuestionGuard(session=session)
    guard.push_frame = AsyncMock()

    await guard.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await guard.process_frame(
        LLMTextFrame(text="Here is the first segment. Want to dig into integrations next?"),
        FrameDirection.DOWNSTREAM,
    )
    await guard.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

    pushed_frames = [call.args[0] for call in guard.push_frame.await_args_list]
    assert isinstance(pushed_frames[0], LLMFullResponseStartFrame)
    assert isinstance(pushed_frames[1], LLMTextFrame)
    assert pushed_frames[1].text == "Here is the first segment."
    assert isinstance(pushed_frames[2], LLMFullResponseEndFrame)


@pytest.mark.asyncio
async def test_playlist_narration_question_guard_preserves_chunk_boundaries_without_inserting_spaces() -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    session.active_playlist = ActivePlaylist(
        segment_ids=["seg-1", "seg-2", "seg-3"],
        total=3,
        narrated_count=1,
    )
    guard = _PlaylistNarrationQuestionGuard(session=session)
    guard.push_frame = AsyncMock()

    await guard.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await guard.process_frame(LLMTextFrame(text="Here"), FrameDirection.DOWNSTREAM)
    await guard.process_frame(LLMTextFrame(text="'s the integ"), FrameDirection.DOWNSTREAM)
    await guard.process_frame(
        LLMTextFrame(text="rations page. Want to dig into integrations next?"),
        FrameDirection.DOWNSTREAM,
    )
    await guard.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

    pushed_frames = [call.args[0] for call in guard.push_frame.await_args_list]
    assert isinstance(pushed_frames[1], LLMTextFrame)
    assert pushed_frames[1].text == "Here's the integrations page."


@pytest.mark.asyncio
async def test_playlist_narration_question_guard_strips_leaked_playlist_marker() -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    session.active_playlist = ActivePlaylist(
        segment_ids=["seg-1", "seg-2", "seg-3"],
        total=3,
        narrated_count=1,
    )
    guard = _PlaylistNarrationQuestionGuard(session=session)
    guard.push_frame = AsyncMock()

    await guard.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await guard.process_frame(
        LLMTextFrame(
            text=(
                "[SEGMENT_NARRATION - Narrate the NEXT segment in the playlist now]. "
                "You're seeing the home dashboard. Want to see how email sync feeds into this automatically?"
            )
        ),
        FrameDirection.DOWNSTREAM,
    )
    await guard.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

    pushed_frames = [call.args[0] for call in guard.push_frame.await_args_list]
    assert isinstance(pushed_frames[1], LLMTextFrame)
    assert pushed_frames[1].text == "You're seeing the home dashboard."


@pytest.mark.asyncio
async def test_playlist_narration_question_guard_strips_leaked_system_marker() -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    session.active_playlist = ActivePlaylist(
        segment_ids=["seg-1", "seg-2", "seg-3"],
        total=3,
        narrated_count=1,
    )
    guard = _PlaylistNarrationQuestionGuard(session=session)
    guard.push_frame = AsyncMock()

    await guard.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await guard.process_frame(
        LLMTextFrame(
            text=(
                "[SYSTEM: PLAYLIST LOCK ACTIVE - the playlist is still running.] "
                "You're seeing the pricing controls now. Want to walk through billing next?"
            )
        ),
        FrameDirection.DOWNSTREAM,
    )
    await guard.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

    pushed_frames = [call.args[0] for call in guard.push_frame.await_args_list]
    assert isinstance(pushed_frames[1], LLMTextFrame)
    assert pushed_frames[1].text == "You're seeing the pricing controls now."


@pytest.mark.asyncio
async def test_playlist_narration_question_guard_strips_leaked_prompt_scaffolding() -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={
            "channel": "browser",
            "current_playlist_segment_label": "Reports Menu Navigation",
            "current_playlist_segment_ai_context": (
                "Shows the various reporting options available under the Reports tab in the "
                "main sidebar navigation. Covers the expanded list containing Back Bar & "
                "Services (Color Lines, Unused Color, Color Tab, Color waste, Addons, "
                "Extensions, Services) and Stylists reports. Mentions navigating to reports "
                "and lists the breakdowns available. Highlights the Business Center Reporting "
                "feature that owners use to identify profit gaps and monitor backbar usage. "
                "Agents should show this to emphasize the \"checks and balances\" the platform "
                "provides for salon management."
            ),
        },
    )
    session.active_playlist = ActivePlaylist(
        segment_ids=["seg-1", "seg-2", "seg-3"],
        total=3,
        narrated_count=1,
    )
    guard = _PlaylistNarrationQuestionGuard(session=session)
    guard.push_frame = AsyncMock()

    await guard.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await guard.process_frame(
        LLMTextFrame(
            text=(
                "Narrate the currently visible product segment titled 'Reports Menu Navigation'. "
                "Visible context: Shows the various reporting options available under the "
                "Reports tab in the main sidebar navigation. Covers the expanded list "
                "containing Back Bar & Services (Color Lines, Unused Color, Color Tab, "
                "Color waste, Addons, Extensions, Services) and Stylists reports. Mentions "
                "navigating to reports and lists the breakdowns available. Highlights the "
                "Business Center Reporting feature that owners use to identify profit gaps "
                "and monitor backbar usage. Agents should show this to emphasize the "
                "\"checks and balances\" the platform provides for salon management. "
                "The Reports section is where you really dig in — you can see breakdowns "
                "by color line, waste, add-ons, extensions, and full stylist performance. "
                "It gives you the checks and balances to spot exactly where profit is leaking. "
                "Want to explore any of those specific reports?"
            )
        ),
        FrameDirection.DOWNSTREAM,
    )
    await guard.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

    pushed_frames = [call.args[0] for call in guard.push_frame.await_args_list]
    assert isinstance(pushed_frames[1], LLMTextFrame)
    assert pushed_frames[1].text == (
        "The Reports section is where you really dig in — you can see breakdowns "
        "by color line, waste, add-ons, extensions, and full stylist performance. "
        "It gives you the checks and balances to spot exactly where profit is leaking."
    )


@pytest.mark.asyncio
async def test_playlist_narration_question_guard_replaces_question_only_turn_with_fallback() -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={
            "channel": "browser",
            "current_playlist_segment_label": "Integrations Overview",
        },
    )
    session.active_playlist = ActivePlaylist(
        segment_ids=["seg-1", "seg-2", "seg-3"],
        total=3,
        narrated_count=1,
    )
    guard = _PlaylistNarrationQuestionGuard(session=session)
    guard.push_frame = AsyncMock()

    await guard.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await guard.process_frame(
        LLMTextFrame(text="Want to dig into integrations next?"),
        FrameDirection.DOWNSTREAM,
    )
    await guard.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

    pushed_frames = [call.args[0] for call in guard.push_frame.await_args_list]
    assert isinstance(pushed_frames[1], LLMTextFrame)
    assert pushed_frames[1].text == "This section focuses on Integrations Overview."


@pytest.mark.asyncio
async def test_playlist_narration_question_guard_preserves_final_segment_follow_up() -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    session.active_playlist = ActivePlaylist(
        segment_ids=["seg-1", "seg-2", "seg-3"],
        total=3,
        narrated_count=3,
    )
    guard = _PlaylistNarrationQuestionGuard(session=session)
    guard.push_frame = AsyncMock()

    await guard.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await guard.process_frame(
        LLMTextFrame(text="This is the final segment. Want to dive into integrations next?"),
        FrameDirection.DOWNSTREAM,
    )
    await guard.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

    pushed_frames = [call.args[0] for call in guard.push_frame.await_args_list]
    assert isinstance(pushed_frames[1], LLMTextFrame)
    assert pushed_frames[1].text == "This is the final segment. Want to dive into integrations next?"


@pytest.mark.asyncio
async def test_playlist_narration_question_guard_adds_follow_up_to_final_segment_when_missing() -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={
            "channel": "browser",
            "current_playlist_segment_label": "People View",
        },
    )
    session.active_playlist = ActivePlaylist(
        segment_ids=["seg-1", "seg-2", "seg-3"],
        total=3,
        narrated_count=3,
    )
    guard = _PlaylistNarrationQuestionGuard(session=session)
    guard.push_frame = AsyncMock()

    await guard.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await guard.process_frame(
        LLMTextFrame(text="This final view highlights the people list and relationship context."),
        FrameDirection.DOWNSTREAM,
    )
    await guard.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

    pushed_frames = [call.args[0] for call in guard.push_frame.await_args_list]
    assert isinstance(pushed_frames[1], LLMTextFrame)
    assert pushed_frames[1].text == "This final view highlights the people list and relationship context."


@pytest.mark.asyncio
async def test_content_tool_text_gate_suppresses_playlist_follow_up_after_tool_result() -> None:
    gate = _ContentToolTextGate()
    gate.push_frame = AsyncMock()

    start = LLMFullResponseStartFrame()
    call = FunctionCallInProgressFrame(
        function_name="fetch_video_segment",
        tool_call_id="tool-1",
        arguments={"segment_ids": ["seg-1", "seg-2"]},
    )
    result = FunctionCallResultFrame(
        function_name="fetch_video_segment",
        tool_call_id="tool-1",
        arguments={"segment_ids": ["seg-1", "seg-2"]},
        result={"ok": True, "playlist": True},
    )

    await gate.process_frame(start, FrameDirection.DOWNSTREAM)
    await gate.process_frame(call, FrameDirection.DOWNSTREAM)
    await gate.process_frame(result, FrameDirection.DOWNSTREAM)
    await gate.process_frame(
        LLMTextFrame(text="[SYSTEM: PLAYLIST LOCK ACTIVE - the playlist is still running.]"),
        FrameDirection.DOWNSTREAM,
    )

    pushed_frames = [call.args[0] for call in gate.push_frame.await_args_list]
    assert pushed_frames == [start, call, result]


@pytest.mark.asyncio
async def test_content_tool_text_gate_does_not_suppress_late_playlist_result_narration() -> None:
    gate = _ContentToolTextGate()
    gate.push_frame = AsyncMock()

    initial_start = LLMFullResponseStartFrame()
    narration_start = LLMFullResponseStartFrame()
    call = FunctionCallInProgressFrame(
        function_name="fetch_video_segment",
        tool_call_id="tool-1",
        arguments={"segment_ids": ["seg-1", "seg-2"]},
    )
    result = FunctionCallResultFrame(
        function_name="fetch_video_segment",
        tool_call_id="tool-1",
        arguments={"segment_ids": ["seg-1", "seg-2"]},
        result={"ok": True, "playlist": True},
    )
    narration = LLMTextFrame(text="This view shows how lead qualification is summarized.")

    await gate.process_frame(initial_start, FrameDirection.DOWNSTREAM)
    await gate.process_frame(call, FrameDirection.DOWNSTREAM)
    await gate.process_frame(narration_start, FrameDirection.DOWNSTREAM)
    await gate.process_frame(result, FrameDirection.DOWNSTREAM)
    await gate.process_frame(narration, FrameDirection.DOWNSTREAM)

    pushed_frames = [call.args[0] for call in gate.push_frame.await_args_list]
    assert pushed_frames == [initial_start, call, narration_start, result, narration]


@pytest.mark.asyncio
async def test_content_tool_text_gate_releases_first_playlist_narration_text() -> None:
    gate = _ContentToolTextGate()
    gate.push_frame = AsyncMock()

    initial_start = LLMFullResponseStartFrame()
    narration_start = LLMFullResponseStartFrame()
    call = FunctionCallInProgressFrame(
        function_name="fetch_video_segment",
        tool_call_id="tool-1",
        arguments={"segment_ids": ["seg-1", "seg-2"]},
    )
    result = FunctionCallResultFrame(
        function_name="fetch_video_segment",
        tool_call_id="tool-1",
        arguments={"segment_ids": ["seg-1", "seg-2"]},
        result={"ok": True, "playlist": True},
    )
    first_chunk = LLMTextFrame(text="This view tracks total sessions")
    next_chunk = LLMTextFrame(text=", qualification rate, and average session length.")

    await gate.process_frame(initial_start, FrameDirection.DOWNSTREAM)
    await gate.process_frame(call, FrameDirection.DOWNSTREAM)
    await gate.process_frame(narration_start, FrameDirection.DOWNSTREAM)
    await gate.process_frame(first_chunk, FrameDirection.DOWNSTREAM)
    await gate.process_frame(result, FrameDirection.DOWNSTREAM)
    await gate.process_frame(next_chunk, FrameDirection.DOWNSTREAM)

    pushed_frames = [call.args[0] for call in gate.push_frame.await_args_list]
    assert pushed_frames == [
        initial_start,
        call,
        narration_start,
        result,
        first_chunk,
        next_chunk,
    ]


@pytest.mark.asyncio
async def test_content_tool_text_gate_uses_fixed_response_end_grace() -> None:
    gate = _ContentToolTextGate()
    gate.push_frame = AsyncMock()
    scheduled_delays: list[float] = []

    async def _fake_schedule_flush(delay: float | None = None) -> None:
        scheduled_delays.append(delay if delay is not None else gate.HOLDBACK_SECONDS)

    gate._schedule_flush = _fake_schedule_flush  # type: ignore[method-assign]
    gate._cancel_flush = AsyncMock()

    await gate.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await gate.process_frame(
        LLMTextFrame(text="Perfect. Let me show you what that looks like in the app."),
        FrameDirection.DOWNSTREAM,
    )
    await gate.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

    assert scheduled_delays[0] == gate.HOLDBACK_SECONDS
    assert scheduled_delays[1] == gate.RESPONSE_END_GRACE_SECONDS


@pytest.mark.asyncio
async def test_metrics_collector_dispatches_all_metric_types() -> None:
    on_llm_usage = AsyncMock()
    on_ttfb = AsyncMock()
    on_processing = AsyncMock()
    on_tts_usage = AsyncMock()
    collector = _MetricsCollector(
        on_llm_usage=on_llm_usage,
        on_ttfb=on_ttfb,
        on_processing=on_processing,
        on_tts_usage=on_tts_usage,
    )
    collector.push_frame = AsyncMock()

    frame = MetricsFrame(
        data=[
            LLMUsageMetricsData(
                processor="llm",
                value=LLMTokenUsage(prompt_tokens=7, completion_tokens=11, total_tokens=18),
            ),
            TTFBMetricsData(processor="tts", value=0.12),
            ProcessingMetricsData(processor="llm", value=0.34),
            TTSUsageMetricsData(processor="tts", value=42),
        ]
    )

    await collector.process_frame(frame, FrameDirection.DOWNSTREAM)

    on_llm_usage.assert_awaited_once_with(7, 11)
    on_ttfb.assert_awaited_once_with("", 0.12)
    on_processing.assert_awaited_once_with("", 0.34)
    on_tts_usage.assert_awaited_once_with("", 42)
    assert collector.push_frame.await_count == 1


@pytest.mark.asyncio
async def test_speech_completion_detector_sends_mic_permission_after_first_response(fake_websocket) -> None:
    agent = SimpleNamespace(
        _idle_state_lock=asyncio.Lock(),
        _goodbye_in_progress=False,
        _pipeline_task=SimpleNamespace(queue_frames=AsyncMock()),
    )
    user_input_capture = SimpleNamespace(_pending_suggestion_generation=False)
    detector = _SpeechCompletionDetector(
        agent=agent,
        websocket=fake_websocket,
        mode="browser",
        user_input_capture=user_input_capture,
    )
    detector.push_frame = AsyncMock()

    await detector.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
    await detector.process_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

    assert {"type": "show_mic_permission"} in fake_websocket.sent_json


@pytest.mark.asyncio
async def test_speech_completion_detector_sends_system_timeout_on_goodbye(fake_websocket) -> None:
    queue_frames = AsyncMock()
    agent = SimpleNamespace(
        _idle_state_lock=asyncio.Lock(),
        _goodbye_in_progress=True,
        _pipeline_task=SimpleNamespace(queue_frames=queue_frames),
    )
    detector = _SpeechCompletionDetector(
        agent=agent,
        websocket=fake_websocket,
        mode="browser",
        user_input_capture=SimpleNamespace(_pending_suggestion_generation=False),
    )
    detector.push_frame = AsyncMock()

    await detector.process_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

    assert {"type": "system_timeout"} in fake_websocket.sent_json
    assert queue_frames.await_count == 1


@pytest.mark.asyncio
async def test_speech_completion_detector_flushes_deferred_content_on_bot_stopped(fake_websocket) -> None:
    flush_deferred = AsyncMock()
    agent = SimpleNamespace(
        _idle_state_lock=asyncio.Lock(),
        _goodbye_in_progress=False,
        _pipeline_task=SimpleNamespace(queue_frames=AsyncMock()),
        flush_deferred_content_messages=flush_deferred,
    )
    detector = _SpeechCompletionDetector(
        agent=agent,
        websocket=fake_websocket,
        mode="browser",
        user_input_capture=SimpleNamespace(_pending_suggestion_generation=False),
    )
    detector.push_frame = AsyncMock()

    await detector.process_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

    flush_deferred.assert_awaited_once_with("bot_stopped_speaking")


@pytest.mark.asyncio
async def test_speech_completion_detector_triggers_pending_suggestions_on_bot_stopped(fake_websocket) -> None:
    captured_requests: list[tuple[str, int | None]] = []

    async def _generate_suggestions_async(user_message: str, request_id: int | None = None) -> None:
        captured_requests.append((user_message, request_id))

    user_input_capture = SimpleNamespace(
        _pending_suggestion_generation=True,
        _suggestion_request_id=11,
        _last_user_message="is there slack",
        _generate_suggestions_async=_generate_suggestions_async,
        _session=SimpleNamespace(active_playlist=None),
    )
    agent = SimpleNamespace(
        _idle_state_lock=asyncio.Lock(),
        _goodbye_in_progress=False,
        _pipeline_task=SimpleNamespace(queue_frames=AsyncMock()),
    )
    detector = _SpeechCompletionDetector(
        agent=agent,
        websocket=fake_websocket,
        mode="browser",
        user_input_capture=user_input_capture,
    )
    detector.push_frame = AsyncMock()

    await detector.process_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
    await asyncio.sleep(0)

    assert user_input_capture._pending_suggestion_generation is False
    assert captured_requests == [("is there slack", 11)]


@pytest.mark.asyncio
async def test_speech_completion_detector_waits_for_post_tool_narration_before_suggestions(fake_websocket) -> None:
    captured_requests: list[tuple[str, int | None]] = []

    async def _generate_suggestions_async(user_message: str, request_id: int | None = None) -> None:
        captured_requests.append((user_message, request_id))

    text_streamer = SimpleNamespace(_current_response_text="Let me pull that up.")
    user_input_capture = SimpleNamespace(
        _pending_suggestion_generation=True,
        _suggestion_request_id=12,
        _last_user_message="is there slack",
        _generate_suggestions_async=_generate_suggestions_async,
        _session=SimpleNamespace(active_playlist=None),
        _content_tool_suggestion_pending=True,
        _content_tool_suggestion_baseline="Let me pull that up.",
    )
    agent = SimpleNamespace(
        _idle_state_lock=asyncio.Lock(),
        _goodbye_in_progress=False,
        _pipeline_task=SimpleNamespace(queue_frames=AsyncMock()),
        _text_streamer=text_streamer,
    )
    detector = _SpeechCompletionDetector(
        agent=agent,
        websocket=fake_websocket,
        mode="browser",
        user_input_capture=user_input_capture,
    )
    detector.push_frame = AsyncMock()

    await detector.process_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
    await asyncio.sleep(0)

    assert user_input_capture._pending_suggestion_generation is True
    assert user_input_capture._content_tool_suggestion_pending is True
    assert captured_requests == []

    text_streamer._current_response_text = "Slack is available under Communication."
    await detector.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
    await asyncio.sleep(0)

    assert user_input_capture._pending_suggestion_generation is False
    assert user_input_capture._content_tool_suggestion_pending is False
    assert captured_requests == [("is there slack", 12)]


@pytest.mark.asyncio
async def test_speech_completion_detector_clears_deferred_content_on_interruption() -> None:
    clear_deferred = AsyncMock()
    agent = SimpleNamespace(clear_deferred_content_messages=clear_deferred)
    detector = _SpeechCompletionDetector(
        agent=agent,
        websocket=None,
        mode="browser",
        user_input_capture=SimpleNamespace(_pending_suggestion_generation=False),
    )
    detector.push_frame = AsyncMock()

    await detector.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)

    clear_deferred.assert_awaited_once_with("interruption")


@pytest.mark.asyncio
async def test_user_input_capture_cancels_playlist_immediately_on_voice_interruption(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={
            "channel": "browser",
            "awaiting_initial_playlist_narration": True,
        },
    )
    session.active_playlist = ActivePlaylist(
        segment_ids=["seg-1", "seg-2"],
        total=2,
        narrated_count=1,
    )
    agent = SimpleNamespace(
        _idle_state_lock=asyncio.Lock(),
        _idle_warning_active=False,
        _idle_warning_sent_at=None,
        _conversation_history=[],
        _playlist_trace_user_text="Outbound demo links",
    )
    capture = _UserInputCapture(session=session, agent=agent, websocket=fake_websocket, mode="browser")
    capture.push_frame = AsyncMock()

    await capture.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)

    assert session.active_playlist is None
    assert session.metadata.get("awaiting_initial_playlist_narration") is None
    assert agent._playlist_trace_user_text is None
    assert any(msg["type"] == "playlist_cancel" for msg in fake_websocket.sent_json)


@pytest.mark.asyncio
async def test_user_input_capture_text_interrupt_does_not_generate_button_suggestions(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = SimpleNamespace(
        _idle_state_lock=asyncio.Lock(),
        _idle_warning_active=False,
        _idle_warning_sent_at=None,
        _conversation_history=[],
        _playlist_trace_user_text=None,
    )
    capture = _UserInputCapture(session=session, agent=agent, websocket=fake_websocket, mode="browser")
    capture._generate_suggestions_async = AsyncMock()
    capture.push_frame = AsyncMock()

    await capture.process_frame(
        InputTextRawFrame(text="[USER_TEXT_INTERRUPT]"),
        FrameDirection.DOWNSTREAM,
    )
    await capture.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)

    assert capture._button_interrupt_pending is False
    capture._generate_suggestions_async.assert_not_awaited()


@pytest.mark.asyncio
async def test_user_input_capture_updates_playlist_and_injects_interruption_context(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    session.active_playlist = ActivePlaylist(
        segment_ids=["seg-1", "seg-2"],
        total=2,
        narrated_count=1,
    )
    agent = SimpleNamespace(
        _idle_state_lock=asyncio.Lock(),
        _idle_warning_active=False,
        _idle_warning_sent_at=None,
        _conversation_history=[],
        _playlist_trace_user_text="Outbound demo links",
    )
    capture = _UserInputCapture(session=session, agent=agent, websocket=fake_websocket, mode="browser")
    capture._persist_transcript = AsyncMock()
    capture.push_frame = AsyncMock()

    await capture.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)
    await capture.process_frame(
        TranscriptionFrame(text="Show pricing options", user_id="speaker", timestamp="", result=None),
        FrameDirection.DOWNSTREAM,
    )

    assert session.active_playlist is None
    capture._persist_transcript.assert_awaited_once_with(speaker="user", text="Show pricing options")
    assert any(msg["type"] == "playlist_cancel" for msg in fake_websocket.sent_json)
    assert any(msg["type"] == "transcription" for msg in fake_websocket.sent_json)
    assert capture._pending_suggestion_generation is True
    assert agent._playlist_trace_user_text is None
    assert any(
        isinstance(call.args[0], LLMMessagesAppendFrame) for call in capture.push_frame.await_args_list
    )


@pytest.mark.asyncio
async def test_user_input_capture_tracks_narration_progress_without_persist(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    session.active_playlist = ActivePlaylist(
        segment_ids=["seg-1", "seg-2", "seg-3"],
        total=3,
        narrated_count=0,
    )
    capture = _UserInputCapture(
        session=session,
        agent=SimpleNamespace(
            _idle_state_lock=asyncio.Lock(),
            _idle_warning_active=False,
            _idle_warning_sent_at=None,
            _conversation_history=[],
        ),
        websocket=fake_websocket,
        mode="browser",
    )
    capture._persist_transcript = AsyncMock()
    capture.push_frame = AsyncMock()

    await capture.process_frame(
        PlaylistNarrationFrame(
            index=1,
            total=3,
            label="Workflow Status Progression",
            ai_context="The user sees workflow status moving left to right.",
        ),
        FrameDirection.DOWNSTREAM,
    )

    assert session.active_playlist.narrated_count == 2
    assert capture._current_content == {
        "type": "video_segment",
        "title": "Workflow Status Progression",
        "label": "Workflow Status Progression",
    }
    assert capture._shown_content[-1]["title"] == "Workflow Status Progression"
    capture._persist_transcript.assert_not_called()
    assert capture.push_frame.await_count == 1


@pytest.mark.asyncio
async def test_user_input_capture_tracks_single_segment_result_for_suggestions(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    capture = _UserInputCapture(
        session=session,
        agent=SimpleNamespace(
            _idle_state_lock=asyncio.Lock(),
            _idle_warning_active=False,
            _idle_warning_sent_at=None,
            _conversation_history=[],
        ),
        websocket=fake_websocket,
        mode="browser",
    )
    capture.push_frame = AsyncMock()

    result_frame = FunctionCallResultFrame(
        function_name="fetch_video_segment",
        tool_call_id="tool-1",
        arguments={"segment_id": "seg-people"},
        result={
            "ok": True,
            "widget_visible": True,
            "segment": {"label": "People View"},
        },
    )

    await capture.process_frame(result_frame, FrameDirection.DOWNSTREAM)

    assert capture._current_content == {
        "type": "video_segment",
        "title": "People View",
        "label": "People View",
    }
    assert capture._shown_content[-1]["title"] == "People View"
    assert capture._last_tool_action == "[Showed video_segment: People View]"
    assert capture.push_frame.await_count == 1


@pytest.mark.asyncio
async def test_user_input_capture_processes_first_playlist_step_immediately(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    session.active_playlist = ActivePlaylist(
        segment_ids=["seg-1", "seg-2", "seg-3", "seg-4"],
        total=4,
        narrated_count=0,
    )
    capture = _UserInputCapture(
        session=session,
        agent=SimpleNamespace(
            _idle_state_lock=asyncio.Lock(),
            _idle_warning_active=False,
            _idle_warning_sent_at=None,
            _conversation_history=[],
        ),
        websocket=fake_websocket,
        mode="browser",
    )
    capture.push_frame = AsyncMock()

    first_step = PlaylistNarrationFrame(
        index=0,
        total=4,
        label="Linear Platform Overview",
        ai_context="Shows the core Linear workspace.",
    )

    await capture.process_frame(first_step, FrameDirection.DOWNSTREAM)

    capture.push_frame.assert_awaited_once()
    assert capture.push_frame.await_args.args[0] == first_step
    assert session.active_playlist.narrated_count == 1


@pytest.mark.asyncio
async def test_speech_completion_detector_enables_suggestions_after_content_tool(fake_websocket) -> None:
    detector = _SpeechCompletionDetector(
        agent=SimpleNamespace(
            _idle_state_lock=asyncio.Lock(),
            _goodbye_in_progress=False,
            _pipeline_task=SimpleNamespace(queue_frames=AsyncMock()),
        ),
        websocket=fake_websocket,
        mode="browser",
        user_input_capture=SimpleNamespace(_pending_suggestion_generation=False),
    )
    detector.push_frame = AsyncMock()

    await detector.process_frame(
        FunctionCallResultFrame(
            function_name="fetch_video_segment",
            tool_call_id="tool-1",
            arguments={},
            result={},
        ),
        FrameDirection.DOWNSTREAM,
    )

    assert detector._suggestions_enabled is True


@pytest.mark.asyncio
async def test_speech_completion_detector_clears_stale_function_state_on_playlist_interrupt(fake_websocket) -> None:
    captured_requests: list[str] = []

    async def _generate_suggestions_async(user_message: str, request_id: int | None = None) -> None:
        captured_requests.append(user_message)

    user_input_capture = SimpleNamespace(
        _pending_suggestion_generation=True,
        _suggestion_request_id=7,
        _last_user_message="show me the board",
        _generate_suggestions_async=_generate_suggestions_async,
        _session=SimpleNamespace(active_playlist=SimpleNamespace(narrated_count=3, total=3)),
    )
    detector = _SpeechCompletionDetector(
        agent=SimpleNamespace(
            _idle_state_lock=asyncio.Lock(),
            _goodbye_in_progress=False,
            _pipeline_task=SimpleNamespace(queue_frames=AsyncMock()),
        ),
        websocket=fake_websocket,
        mode="browser",
        user_input_capture=user_input_capture,
    )
    detector.push_frame = AsyncMock()

    await detector.process_frame(
        FunctionCallInProgressFrame(function_name="fetch_video_segment", tool_call_id="tool-1", arguments={}),
        FrameDirection.DOWNSTREAM,
    )
    assert detector._function_in_progress is True

    await detector.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)
    assert detector._function_in_progress is False

    await detector.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await detector.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
    await asyncio.sleep(0)

    assert user_input_capture._pending_suggestion_generation is False
    assert captured_requests == ["show me the board"]


# ---------------------------------------------------------------------------
# _UserInputCapture – widget event handling
# ---------------------------------------------------------------------------


def _make_capture(fake_websocket):
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = SimpleNamespace(
        _idle_state_lock=asyncio.Lock(),
        _idle_warning_active=False,
        _idle_warning_sent_at=None,
        _conversation_history=[],
    )
    capture = _UserInputCapture(session=session, agent=agent, websocket=fake_websocket, mode="browser")
    capture._persist_widget_event = AsyncMock()
    capture.push_frame = AsyncMock()
    return capture


@pytest.mark.asyncio
async def test_user_input_capture_extract_available_content_includes_suggestion_instructions(fake_websocket) -> None:
    capture = _make_capture(fake_websocket)
    capture._agent._sales_agent = SimpleNamespace(
        company_name="Acme",
        company_prompt_body="## POSITIONING\n\nAI demo platform",
        suggestion_instructions="Keep one chip focused on proof points.",
    )

    content = await capture._extract_available_content()

    assert content["company_name"] == "Acme"
    assert content["product_description"] == "AI demo platform"
    assert content["suggestion_instructions"] == "Keep one chip focused on proof points."


@pytest.mark.asyncio
async def test_user_input_capture_extract_available_content_falls_back_to_company_prompt_body(fake_websocket) -> None:
    capture = _make_capture(fake_websocket)
    capture._agent._sales_agent = SimpleNamespace(
        company_name="Acme",
        company_prompt_body="## POSITIONING\n\nAcme automates interactive product demos for revenue teams.\n\n## OPENING\n\nUse a short opener.",
        suggestion_instructions="",
    )

    content = await capture._extract_available_content()

    assert content["product_description"] == "Acme automates interactive product demos for revenue teams."


@pytest.mark.asyncio
async def test_user_input_capture_drops_widget_event_frame(fake_websocket) -> None:
    """Widget event frames must not be pushed downstream to the LLM pipeline."""
    capture = _make_capture(fake_websocket)

    await capture.process_frame(
        InputTextRawFrame(text="[WIDGET_EVENT:mic_muted:{}]"),
        FrameDirection.DOWNSTREAM,
    )
    await asyncio.sleep(0)  # let create_task run

    capture.push_frame.assert_not_called()
    capture._persist_widget_event.assert_awaited_once_with("mic_muted", None)


@pytest.mark.asyncio
async def test_user_input_capture_persists_widget_event_with_metadata(fake_websocket) -> None:
    """Metadata is parsed from the frame text and forwarded to _persist_widget_event."""
    capture = _make_capture(fake_websocket)

    await capture.process_frame(
        InputTextRawFrame(text='[WIDGET_EVENT:message_sent_chat:{"src":"suggestion"}]'),
        FrameDirection.DOWNSTREAM,
    )
    await asyncio.sleep(0)

    capture.push_frame.assert_not_called()
    capture._persist_widget_event.assert_awaited_once_with(
        "message_sent_chat", {"src": "suggestion"}
    )


# ---------------------------------------------------------------------------
# _strip_tool_call_tokens helper
# ---------------------------------------------------------------------------

from voice_pipeline.audio.pipecat.helpers import _strip_tool_call_tokens


def test_strip_tool_call_tokens_removes_full_tool_call() -> None:
    raw = 'to=functions.fetch_video_segment {"url": "https://example.com/video.mp4", "start": 0}'
    assert _strip_tool_call_tokens(raw) == ""


def test_strip_tool_call_tokens_removes_tool_call_after_normal_text() -> None:
    raw = 'Sure, let me show you that. to=functions.fetch_video_segment {"url": "x"}'
    assert _strip_tool_call_tokens(raw) == "Sure, let me show you that."


def test_strip_tool_call_tokens_preserves_normal_text() -> None:
    raw = "Here is the dashboard overview for your team."
    assert _strip_tool_call_tokens(raw) == raw


def test_strip_tool_call_tokens_handles_empty_and_none() -> None:
    assert _strip_tool_call_tokens("") == ""
    assert _strip_tool_call_tokens(None) == ""


def test_strip_tool_call_tokens_handles_various_function_names() -> None:
    assert _strip_tool_call_tokens('to=functions.show_documentation {"id": "1"}') == ""
    assert _strip_tool_call_tokens('to=functions.show_presentation_slide {"idx": 3}') == ""
    assert _strip_tool_call_tokens('to=functions.schedule_meeting {"time": "10am"}') == ""


def test_strip_tool_call_tokens_handles_multiline_json() -> None:
    raw = 'to=functions.fetch_video_segment {\n  "url": "https://example.com",\n  "start": 0\n}'
    assert _strip_tool_call_tokens(raw) == ""


# ---------------------------------------------------------------------------
# _TextStreamer tool-call stripping integration
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_text_streamer_strips_tool_call_tokens_from_tts(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    streamer = _TextStreamer(websocket=fake_websocket, mode="browser", session=session)
    streamer.push_frame = AsyncMock()
    streamer._persist_assistant_transcript = AsyncMock()

    await streamer.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await streamer.process_frame(
        TTSTextFrame(
            text='to=functions.fetch_video_segment {"url": "https://example.com/video.mp4"}',
            aggregated_by="chunk",
        ),
        FrameDirection.DOWNSTREAM,
    )
    await streamer.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

    # Tool-call-only frame should be stripped — no tts_text sent, no transcript persisted
    tts_messages = [m for m in fake_websocket.sent_json if m["type"] == "tts_text"]
    assert tts_messages == []
    streamer._persist_assistant_transcript.assert_not_called()


@pytest.mark.asyncio
async def test_text_streamer_preserves_text_before_tool_call_token(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    completed: list[str] = []
    streamer = _TextStreamer(
        websocket=fake_websocket,
        mode="browser",
        session=session,
        on_response_complete=lambda text: completed.append(text),
    )
    streamer.push_frame = AsyncMock()
    streamer._persist_assistant_transcript = AsyncMock()

    tool_frame = TTSTextFrame(
        text='Sure, let me show you that. to=functions.fetch_video_segment {"url": "x"}',
        aggregated_by="chunk",
    )
    tool_frame.response_id = "resp-tool"

    await streamer.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await streamer.process_frame(tool_frame, FrameDirection.DOWNSTREAM)
    await streamer.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

    tts_messages = [m for m in fake_websocket.sent_json if m["type"] == "tts_text"]
    assert len(tts_messages) == 1
    assert "to=functions" not in tts_messages[0]["text"]
    assert "Sure, let me show you that." in tts_messages[0]["text"]
    assert tts_messages[0]["responseId"] == "resp-tool"
    pushed_tts_frame = next(
        call.args[0]
        for call in streamer.push_frame.await_args_list
        if isinstance(call.args[0], TTSTextFrame)
    )
    assert pushed_tts_frame.text == "Sure, let me show you that."
    assert pushed_tts_frame.response_id == "resp-tool"
    assert pushed_tts_frame.append_to_context is False
    assert completed == ["Sure, let me show you that."]


@pytest.mark.asyncio
async def test_text_streamer_preserves_realtime_transcript_delta_spacing(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    completed: list[str] = []
    streamer = _TextStreamer(
        websocket=fake_websocket,
        mode="browser",
        session=session,
        on_response_complete=lambda text: completed.append(text),
    )
    streamer.push_frame = AsyncMock()
    streamer._persist_assistant_transcript = AsyncMock()

    first = TTSTextFrame(text="Hob", aggregated_by="chunk")
    first.includes_inter_frame_spaces = True
    second = TTSTextFrame(text="bes is here.", aggregated_by="chunk")
    second.includes_inter_frame_spaces = True

    await streamer.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await streamer.process_frame(first, FrameDirection.DOWNSTREAM)
    await streamer.process_frame(second, FrameDirection.DOWNSTREAM)
    await streamer.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

    tts_messages = [m for m in fake_websocket.sent_json if m["type"] == "tts_text"]
    assert [message["text"] for message in tts_messages] == ["Hob", "bes is here."]
    assert completed == ["Hobbes is here."]
