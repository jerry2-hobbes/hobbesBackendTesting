"""
Video Frame Service.

Provides deterministic video analysis utilities:
- ffprobe duration detection
- ffmpeg frame extraction
- Cartesia ink-whisper transcription (word-level timestamps)

Used by GeminiSegmentSuggestionService. All timestamps come from
ffprobe or Cartesia — never from an LLM.
"""

import asyncio
import logging
import os
import subprocess
from typing import Any, Dict, List

try:
    from cartesia import Cartesia
except ModuleNotFoundError:
    Cartesia = None

logger = logging.getLogger(__name__)

# Pause longer than this (seconds) between words starts a new transcript segment.
_SEGMENT_GAP_THRESHOLD = 0.8


class NoAudioStreamError(Exception):
    """Raised when a video file contains no audio stream."""
    pass


# ------------------------------------------------------------------
# ffprobe / ffmpeg utilities
# ------------------------------------------------------------------

async def get_video_duration(video_path: str) -> float:
    """Get exact video duration in seconds using ffprobe."""
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        video_path,
    ]
    try:
        result = await asyncio.to_thread(
            subprocess.run, cmd,
            check=True, capture_output=True, text=True, timeout=30,
        )
        duration = float(result.stdout.strip())
        logger.info("[VIDEO_FRAMES] Video duration: %.2fs", duration)
        return duration
    except subprocess.CalledProcessError as e:
        logger.error("[VIDEO_FRAMES] ffprobe failed (rc=%d): %s", e.returncode, e.stderr)
        raise
    except subprocess.TimeoutExpired:
        logger.error("[VIDEO_FRAMES] ffprobe timed out")
        raise


async def get_audio_video_offset(video_path: str) -> float:
    """
    Detect the start_time difference between audio and video streams.

    Returns the offset in seconds to ADD to audio timestamps to align
    them with video timestamps. Returns 0.0 if streams are aligned.
    """
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "stream=codec_type,start_time",
        "-of", "json",
        video_path,
    ]
    try:
        result = await asyncio.to_thread(
            subprocess.run, cmd,
            check=True, capture_output=True, text=True, timeout=30,
        )
        import json
        data = json.loads(result.stdout)
        video_start = 0.0
        audio_start = 0.0
        for stream in data.get("streams", []):
            st = float(stream.get("start_time", 0))
            if stream.get("codec_type") == "video":
                video_start = st
            elif stream.get("codec_type") == "audio":
                audio_start = st

        offset = video_start - audio_start
        logger.info(
            "[VIDEO_FRAMES] Stream start times: video=%.3fs, audio=%.3fs, offset=%.3fs",
            video_start, audio_start, offset,
        )
        return offset
    except Exception as e:
        logger.warning("[VIDEO_FRAMES] Could not detect stream offset: %s", e)
        return 0.0


# ------------------------------------------------------------------
# Audio / transcription
# ------------------------------------------------------------------

async def extract_audio(video_path: str, output_path: str) -> str:
    """Extract audio from video as mono 16kHz WAV (optimal for Cartesia ink-whisper)."""
    # Check if the video has an audio stream before attempting extraction
    probe_cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "a",
        "-show_entries", "stream=codec_type",
        "-of", "csv=p=0",
        video_path,
    ]
    probe_result = await asyncio.to_thread(
        subprocess.run, probe_cmd,
        capture_output=True, timeout=30, text=True,
    )
    if probe_result.returncode != 0:
        logger.warning("[VIDEO_FRAMES] ffprobe audio stream check failed (rc=%d): %s", probe_result.returncode, probe_result.stderr)
        raise NoAudioStreamError(f"No audio stream in {video_path}")
    if not probe_result.stdout.strip():
        logger.warning("[VIDEO_FRAMES] No audio stream found in %s, skipping extraction", video_path)
        raise NoAudioStreamError(f"No audio stream in {video_path}")

    cmd = [
        "ffmpeg",
        "-i", video_path,
        "-vn",
        "-acodec", "pcm_s16le",
        "-ar", "16000",
        "-ac", "1",
        "-y",
        output_path,
    ]
    try:
        await asyncio.to_thread(
            subprocess.run, cmd,
            check=True, capture_output=True, timeout=120,
        )
        logger.info("[VIDEO_FRAMES] Extracted audio to %s", output_path)
        return output_path
    except subprocess.CalledProcessError as e:
        logger.error("[VIDEO_FRAMES] Audio extraction failed (rc=%d): %s", e.returncode, e.stderr)
        raise
    except subprocess.TimeoutExpired:
        logger.error("[VIDEO_FRAMES] Audio extraction timed out")
        raise


async def transcribe_audio(audio_path: str) -> Dict:
    """
    Transcribe audio using Cartesia ink-whisper with word-level timestamps.

    Returns dict with:
        "words": list of {"word": str, "start": float, "end": float}
        "segments": list of {"start": float, "end": float, "text": str}
            (grouped by pauses for display)
    """
    api_key = os.getenv("CARTESIA_API_KEY")
    if not api_key:
        logger.warning("[VIDEO_FRAMES] CARTESIA_API_KEY not set, skipping transcription")
        return {"words": [], "segments": []}

    if Cartesia is None:
        logger.error("[VIDEO_FRAMES] cartesia package is not installed, skipping transcription")
        return {"words": [], "segments": []}

    client = Cartesia(api_key=api_key)

    try:
        with open(audio_path, "rb") as audio_file:
            response = await asyncio.to_thread(
                client.stt.transcribe,
                file=audio_file,
                model="ink-whisper",
                language="en",
                timestamp_granularities=["word"],
                encoding="pcm_s16le",
                sample_rate=16000,
            )

        raw_words = getattr(response, "words", []) or []
        if not raw_words:
            logger.info("[VIDEO_FRAMES] No words returned from transcription")
            return {"words": [], "segments": []}

        # Normalize word objects to dicts
        words = []
        for w in raw_words:
            words.append({
                "word": w.word if hasattr(w, "word") else w.get("word", ""),
                "start": float(w.start if hasattr(w, "start") else w.get("start", 0)),
                "end": float(w.end if hasattr(w, "end") else w.get("end", 0)),
            })

        segments = _group_words_into_segments(words)
        logger.info("[VIDEO_FRAMES] Transcribed %d words -> %d segments", len(words), len(segments))
        return {"words": words, "segments": segments}
    except Exception as e:
        logger.error("[VIDEO_FRAMES] Cartesia transcription failed: %s", e, exc_info=True)
        return {"words": [], "segments": []}


def _group_words_into_segments(words: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Group word-level timestamps into segments by splitting on pauses."""
    segments: List[Dict] = []
    current_words: list = []
    current_start: float = 0.0
    current_end: float = 0.0

    for w in words:
        if not current_words:
            current_start = w["start"]
            current_end = w["end"]
            current_words.append(w["word"])
            continue

        gap = w["start"] - current_end
        if gap > _SEGMENT_GAP_THRESHOLD:
            segments.append({
                "start": current_start,
                "end": current_end,
                "text": " ".join(current_words).strip(),
            })
            current_words = [w["word"]]
            current_start = w["start"]
            current_end = w["end"]
        else:
            current_words.append(w["word"])
            current_end = w["end"]

    if current_words:
        segments.append({
            "start": current_start,
            "end": current_end,
            "text": " ".join(current_words).strip(),
        })

    return segments

