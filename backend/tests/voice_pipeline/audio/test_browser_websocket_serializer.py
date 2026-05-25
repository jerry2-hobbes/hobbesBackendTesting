from __future__ import annotations

import base64
import json

import pytest

pytest.importorskip("pipecat", reason="pipecat is an optional voice dependency")

from pipecat.frames.frames import EndFrame, InputAudioRawFrame, InputTextRawFrame, OutputAudioRawFrame

from voice_pipeline.audio.browser_websocket_serializer import BrowserWebsocketAudioSerializer
from voice_pipeline.audio.playlist_frames import PlaylistNarrationFrame

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_serialize_output_audio_frame_to_json_audio_event() -> None:
    serializer = BrowserWebsocketAudioSerializer()

    frame = OutputAudioRawFrame(
        audio=b"\x01\x02\x03\x04",
        sample_rate=44100,
        num_channels=1,
    )
    raw = await serializer.serialize(frame)
    payload = json.loads(raw)

    assert payload["event"] == "audio"
    assert payload["sampleRate"] == 44100
    assert payload["numChannels"] == 1
    assert base64.b64decode(payload["audio"]) == b"\x01\x02\x03\x04"


@pytest.mark.asyncio
async def test_serialize_end_frame_to_stop_event() -> None:
    serializer = BrowserWebsocketAudioSerializer()

    raw = await serializer.serialize(EndFrame())
    payload = json.loads(raw)

    assert payload == {"event": "stop"}


@pytest.mark.asyncio
async def test_deserialize_audio_event_to_input_audio_frame() -> None:
    serializer = BrowserWebsocketAudioSerializer()
    audio = base64.b64encode(b"\x00\x01\x02").decode("ascii")

    frame = await serializer.deserialize(
        json.dumps(
            {
                "event": "audio",
                "audio": audio,
                "sampleRate": 16000,
                "numChannels": 1,
            }
        )
    )

    assert isinstance(frame, InputAudioRawFrame)
    assert frame.audio == b"\x00\x01\x02"
    assert frame.sample_rate == 16000
    assert frame.num_channels == 1


@pytest.mark.asyncio
async def test_deserialize_text_event_to_input_text_frame() -> None:
    serializer = BrowserWebsocketAudioSerializer()

    frame = await serializer.deserialize(
        json.dumps({"event": "text", "text": "   hello world   "})
    )

    assert isinstance(frame, InputTextRawFrame)
    assert frame.text == "hello world"


@pytest.mark.asyncio
async def test_deserialize_text_interrupt_event_to_input_text_frame() -> None:
    serializer = BrowserWebsocketAudioSerializer()

    frame = await serializer.deserialize(json.dumps({"event": "text_interrupt"}))

    assert isinstance(frame, InputTextRawFrame)
    assert frame.text == "[USER_TEXT_INTERRUPT]"


@pytest.mark.asyncio
async def test_deserialize_voice_interrupt_event_to_input_text_frame() -> None:
    serializer = BrowserWebsocketAudioSerializer()

    frame = await serializer.deserialize(json.dumps({"event": "voice_interrupt"}))

    assert isinstance(frame, InputTextRawFrame)
    assert frame.text == "[USER_VOICE_INTERRUPT]"


@pytest.mark.asyncio
async def test_deserialize_last_segment_narration_appends_completion_instructions() -> None:
    serializer = BrowserWebsocketAudioSerializer()

    frame = await serializer.deserialize(
        json.dumps(
            {
                "event": "segment_narration",
                "index": 1,
                "total": 2,
                "label": "Final step",
                "ai_context": "User is seeing the final checkout screen.",
            }
        )
    )

    assert isinstance(frame, PlaylistNarrationFrame)
    assert frame.index == 1
    assert frame.total == 2
    assert frame.label == "Final step"
    assert frame.ai_context == "User is seeing the final checkout screen."
    assert frame.is_final is True


@pytest.mark.asyncio
async def test_deserialize_nonfinal_segment_narration_requests_brief_narration() -> None:
    serializer = BrowserWebsocketAudioSerializer()

    frame = await serializer.deserialize(
        json.dumps(
            {
                "event": "segment_narration",
                "index": 0,
                "total": 3,
                "label": "Step one",
                "ai_context": "The user sees setup details.",
            }
        )
    )

    assert isinstance(frame, PlaylistNarrationFrame)
    assert frame.index == 0
    assert frame.total == 3
    assert frame.label == "Step one"
    assert frame.ai_context == "The user sees setup details."
    assert frame.is_final is False


@pytest.mark.asyncio
async def test_deserialize_invalid_json_returns_none() -> None:
    serializer = BrowserWebsocketAudioSerializer()

    frame = await serializer.deserialize("{not-json")

    assert frame is None


@pytest.mark.asyncio
async def test_deserialize_widget_event_returns_tagged_input_text_frame() -> None:
    serializer = BrowserWebsocketAudioSerializer()

    frame = await serializer.deserialize(
        json.dumps(
            {
                "event": "widget_event",
                "event_type": "mic_muted",
                "metadata": {"call_duration": 42},
            }
        )
    )

    assert isinstance(frame, InputTextRawFrame)
    assert frame.text == '[WIDGET_EVENT:mic_muted:{"call_duration": 42}]'


@pytest.mark.asyncio
async def test_deserialize_widget_event_without_metadata_uses_empty_dict() -> None:
    serializer = BrowserWebsocketAudioSerializer()

    frame = await serializer.deserialize(
        json.dumps({"event": "widget_event", "event_type": "chat_opened"})
    )

    assert isinstance(frame, InputTextRawFrame)
    assert frame.text == "[WIDGET_EVENT:chat_opened:{}]"


@pytest.mark.asyncio
async def test_deserialize_widget_event_without_event_type_returns_none() -> None:
    """Empty event_type means nothing to track — falls through to None."""
    serializer = BrowserWebsocketAudioSerializer()

    frame = await serializer.deserialize(
        json.dumps({"event": "widget_event", "event_type": ""})
    )

    assert frame is None
