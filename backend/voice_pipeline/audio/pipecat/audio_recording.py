from __future__ import annotations

import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

from loguru import logger
from pipecat.frames.frames import Frame, InputAudioRawFrame, OutputAudioRawFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor


@dataclass
class TimestampedAudioChunk:
    """Audio chunk with timestamp for proper alignment."""

    audio: bytes
    timestamp: float
    sample_rate: int


@dataclass(frozen=True)
class ResolvedTTSSettings:
    """Concrete voice parameters passed to Cartesia TTS."""

    voice_id: str
    speed: float
    emotion: str
    pronunciation_dict_id: Optional[str]


class TimestampedAudioRecorder(FrameProcessor):
    """
    Record user and bot audio using arrival timestamps for alignment.

    This avoids the ordering issues that happen when input audio reaches the
    pipeline before slower TTS output frames.
    """

    def __init__(self, target_sample_rate: int = 44100):
        super().__init__()
        self._target_sample_rate = target_sample_rate
        self._user_chunks: List[TimestampedAudioChunk] = []
        self._bot_chunks: List[TimestampedAudioChunk] = []
        self._recording_start_time: float = 0
        self._is_recording: bool = False

    def start_recording(self) -> None:
        self._recording_start_time = time.time()
        self._is_recording = True
        self._user_chunks = []
        self._bot_chunks = []
        logger.info("[TimestampedRecorder] Started recording")

    def stop_recording(self) -> None:
        self._is_recording = False
        logger.info(
            "[TimestampedRecorder] Stopped recording: {} user chunks, {} bot chunks",
            len(self._user_chunks),
            len(self._bot_chunks),
        )

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if self._is_recording:
            timestamp = time.time()

            if isinstance(frame, InputAudioRawFrame):
                self._user_chunks.append(
                    TimestampedAudioChunk(
                        audio=frame.audio,
                        timestamp=timestamp,
                        sample_rate=frame.sample_rate,
                    )
                )
            elif isinstance(frame, OutputAudioRawFrame):
                self._bot_chunks.append(
                    TimestampedAudioChunk(
                        audio=frame.audio,
                        timestamp=timestamp,
                        sample_rate=frame.sample_rate,
                    )
                )

        await self.push_frame(frame, direction)

    def get_aligned_stereo_audio(self) -> Tuple[bytes, int]:
        """Combine user and bot audio into aligned stereo bytes."""
        import numpy as np

        if not self._user_chunks and not self._bot_chunks:
            return b"", self._target_sample_rate

        def resample_chunk(audio: bytes, from_rate: int, to_rate: int) -> np.ndarray:
            audio_array = np.frombuffer(audio, dtype=np.int16).astype(np.float32)
            if from_rate == to_rate:
                return audio_array.astype(np.int16)

            old_length = len(audio_array)
            new_length = int(old_length * to_rate / from_rate)
            old_indices = np.arange(old_length)
            new_indices = np.linspace(0, old_length - 1, new_length)
            resampled = np.interp(new_indices, old_indices, audio_array)
            return resampled.astype(np.int16)

        def build_audio_with_gaps(
            chunks: List[TimestampedAudioChunk],
            start_time: float,
        ) -> np.ndarray:
            if not chunks:
                return np.array([], dtype=np.int16)

            resampled_chunks = []
            for chunk in chunks:
                resampled = resample_chunk(
                    chunk.audio,
                    chunk.sample_rate,
                    self._target_sample_rate,
                )
                duration = len(resampled) / self._target_sample_rate
                resampled_chunks.append((chunk.timestamp, resampled, duration))

            last_chunk_ts, _, last_chunk_dur = resampled_chunks[-1]
            total_duration = (last_chunk_ts - start_time) + last_chunk_dur + 0.1
            total_samples = int(total_duration * self._target_sample_rate)

            buffer = np.zeros(total_samples, dtype=np.int16)
            current_pos = 0

            for timestamp, audio, _duration in resampled_chunks:
                expected_pos = int((timestamp - start_time) * self._target_sample_rate)
                gap_threshold = int(0.05 * self._target_sample_rate)

                if expected_pos > current_pos + gap_threshold:
                    write_pos = expected_pos
                else:
                    write_pos = current_pos

                end_pos = min(write_pos + len(audio), total_samples)
                chunk_len = end_pos - write_pos
                if chunk_len > 0 and write_pos >= 0:
                    buffer[write_pos:end_pos] = audio[:chunk_len]
                    current_pos = end_pos

            return buffer

        all_timestamps = []
        if self._user_chunks:
            all_timestamps.append(self._user_chunks[0].timestamp)
        if self._bot_chunks:
            all_timestamps.append(self._bot_chunks[0].timestamp)

        global_start = min(all_timestamps)
        user_audio = build_audio_with_gaps(self._user_chunks, global_start)
        bot_audio = build_audio_with_gaps(self._bot_chunks, global_start)

        max_len = max(len(user_audio), len(bot_audio)) if len(user_audio) > 0 or len(bot_audio) > 0 else 0
        if max_len == 0:
            return b"", self._target_sample_rate

        if len(user_audio) < max_len:
            user_audio = np.concatenate(
                [user_audio, np.zeros(max_len - len(user_audio), dtype=np.int16)]
            )
        if len(bot_audio) < max_len:
            bot_audio = np.concatenate(
                [bot_audio, np.zeros(max_len - len(bot_audio), dtype=np.int16)]
            )

        stereo = np.empty(max_len * 2, dtype=np.int16)
        stereo[0::2] = user_audio
        stereo[1::2] = bot_audio

        duration = max_len / self._target_sample_rate
        logger.info(
            "[TimestampedRecorder] Generated {} bytes stereo audio ({:.1f}s)",
            len(stereo) * 2,
            duration,
        )
        return stereo.tobytes(), self._target_sample_rate
