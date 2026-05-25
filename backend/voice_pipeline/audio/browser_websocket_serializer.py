"""Serializer for direct browser WebSocket audio streaming."""
from __future__ import annotations

import base64
import json
from typing import Optional, Union

from pipecat.frames.frames import (
    CancelFrame,
    EndFrame,
    Frame,
    InputAudioRawFrame,
    InputTextRawFrame,
    InterruptionFrame,
    OutputAudioRawFrame,
    OutputTransportMessageFrame,
    OutputTransportMessageUrgentFrame,
    StartFrame,
)
from pipecat.serializers.base_serializer import FrameSerializer

from voice_pipeline.audio.playlist_frames import PlaylistNarrationFrame


class BrowserWebsocketAudioSerializer(FrameSerializer):
    """
    Simple JSON-based serializer for browser WebSocket audio streams.

    Messages follow the structure:
    {
        "event": "media" | "audio" | "stop" | "control",
        "audio": "<base64 PCM>",
        "sampleRate": 44100,
        "numChannels": 1,
        ...additional metadata...
    }
    """

    def __init__(self) -> None:
        super().__init__()
        self._input_sample_rate = 16000
        self._output_sample_rate = 44100
        self._num_channels = 1

    async def setup(self, frame: StartFrame) -> None:
        """Capture pipeline audio settings."""
        self._input_sample_rate = frame.audio_in_sample_rate
        self._output_sample_rate = frame.audio_out_sample_rate
        self._num_channels = getattr(frame, "audio_in_channels", None) or 1

    async def serialize(self, frame: Frame) -> Optional[Union[str, bytes]]:
        """Convert outbound frames to browser-friendly JSON messages."""
        if isinstance(frame, OutputAudioRawFrame):
            payload = base64.b64encode(frame.audio).decode("ascii")
            message = {
                "event": "audio",
                "audio": payload,
                "sampleRate": frame.sample_rate,
                "numChannels": frame.num_channels,
            }
            return json.dumps(message)

        if isinstance(frame, (OutputTransportMessageFrame, OutputTransportMessageUrgentFrame)):
            message = dict(frame.message)
            message.setdefault("event", "control")
            return json.dumps(message)

        if isinstance(frame, (EndFrame, CancelFrame, InterruptionFrame)):
            return json.dumps({"event": "stop"})

        return None

    async def deserialize(self, message: Union[str, bytes]) -> Optional[Frame]:
        """Parse inbound browser messages into Pipecat frames."""
        if isinstance(message, bytes):
            message = message.decode("utf-8")

        try:
            payload = json.loads(message)
        except json.JSONDecodeError:
            return None

        event = payload.get("event") or payload.get("type")
        if event in {"media", "audio"} and payload.get("audio"):
            audio_bytes = base64.b64decode(payload["audio"])
            sample_rate = int(payload.get("sampleRate", self._input_sample_rate))
            num_channels = int(payload.get("numChannels", self._num_channels))
            return InputAudioRawFrame(
                audio=audio_bytes,
                sample_rate=sample_rate,
                num_channels=num_channels,
            )

        # Plain chat text from the browser widget
        if event == "text":
            text = payload.get("text") or payload.get("message")
            if isinstance(text, str) and text.strip():
                return InputTextRawFrame(text=text.strip())

        # Segment narration: widget signals that the next playlist segment is now visible
        if event == "segment_narration":
            index = int(payload.get("index", 0))   # 0-indexed from widget
            total = int(payload.get("total", 1))
            label = payload.get("label", "")
            ai_context = payload.get("ai_context", "")
            return PlaylistNarrationFrame(
                index=index,
                total=total,
                label=label,
                ai_context=ai_context,
            )

        # Widget interaction events (tracking only, not sent to LLM)
        if event == "widget_event":
            event_type = payload.get("event_type", "")
            metadata = payload.get("metadata")
            if event_type:
                return InputTextRawFrame(text=f"[WIDGET_EVENT:{event_type}:{json.dumps(metadata or {})}]")

        # User clicked the "Interrupt" button in the widget
        if event == "interrupt":
            return InputTextRawFrame(text="[USER_INTERRUPT]")

        # User began speaking while agent audio was playing.
        if event == "voice_interrupt":
            return InputTextRawFrame(text="[USER_VOICE_INTERRUPT]")

        # A typed/chat message is about to arrive. Cancel the current response
        # without running the manual interrupt-button suggestion behavior.
        if event == "text_interrupt":
            return InputTextRawFrame(text="[USER_TEXT_INTERRUPT]")

        if event in {"stop", "end"}:
            return EndFrame()

        return None
