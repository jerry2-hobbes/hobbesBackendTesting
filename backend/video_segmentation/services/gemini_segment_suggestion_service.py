"""
Gemini video segmentation service.

The pipeline is evidence-guided rather than transcript-only:
  Pass 1: Gemini proposes boundary candidates from narration plus action hints.
  Pass 2: Gemini watches the actual video to label and assess the pre-cut clips.

Timestamps still originate from Cartesia (audio signal) or ffprobe. Gemini is
responsible for semantic boundary selection and segment labeling, while local
code enforces duration constraints and preserves strong interaction boundaries.
"""

import asyncio
import json
import logging
import os
import shutil
from typing import Any, Dict, List, Optional

import google.genai as genai
from google.genai import types
import httpx
import tempfile
from services.langfuse_service import trace_generation
from video_segmentation.services.video_frame_service import (
    get_video_duration,
    get_audio_video_offset,
    extract_audio,
    transcribe_audio,
    NoAudioStreamError,
)

logger = logging.getLogger(__name__)


SEGMENT_DEFINITION_TEXT = """
A segment is one reusable product moment: a single coherent user intent, feature flow,
or outcome that would make sense as a standalone clip. A good segment starts after the
previous moment has clearly ended and ends before the next distinct moment begins.
""".strip()

EVIDENCE_PRIORITY_TEXT = """
1. Narration/transcript identifies what the speaker says the viewer should understand.
2. Interaction events identify where user intent or surface context actually changes.
3. Video confirms whether the visible UI state changed meaningfully or stayed in the same flow.
""".strip()

BOUNDARY_RULES_TEXT = """
- Split when the demo clearly moves to a different feature, page, panel, result state, or user goal.
- Split when a hard interaction boundary marks a real workflow change, even if the narration wording is smooth.
- Treat large scrolls, delayed clicks, and interaction episodes as soft evidence; use them when they expose a materially different area or task.
- Keep setup -> action -> immediate result together when it is one coherent feature moment.
- Do not split just because the speaker pauses, rephrases, or continues describing the same workflow.
- Do not split on minor cursor movement, minor scrolling, or micro-interactions that stay inside one feature flow.
- Avoid cuts that start or end mid-action unless the hard maximum duration forces it.
""".strip()

CONFLICT_RULES_TEXT = """
- If narration sounds continuous but the actions and visible UI move to a different surface, prefer a split.
- If the narration wording changes but the UI and interactions remain in the same task, keep it together.
- If the transcript calls out a new capability but the visible UI has not meaningfully transitioned yet, wait for the visible/action boundary.
- If evidence is mixed, prefer fewer but cleaner feature moments over brittle micro-segments.
""".strip()


def _seconds_to_mmss(seconds: float) -> str:
    """Convert seconds to M:SS display format."""
    m = int(seconds) // 60
    s = int(seconds) % 60
    return f"{m}:{s:02d}"


def _format_time_range(start_seconds: float, end_seconds: float) -> str:
    return (
        f"{start_seconds:.1f}s - {end_seconds:.1f}s "
        f"({_seconds_to_mmss(start_seconds)} - {_seconds_to_mmss(end_seconds)})"
    )


def _apply_transcript_offset(
    words: List[Dict[str, Any]],
    transcript_segments: List[Dict[str, Any]],
    offset_seconds: float,
) -> None:
    if abs(offset_seconds) <= 0.01:
        return

    for word in words:
        word["start"] += offset_seconds
        word["end"] += offset_seconds
    for segment in transcript_segments:
        segment["start"] += offset_seconds
        segment["end"] += offset_seconds


class GeminiSegmentSuggestionService:
    """Service for suggesting video segments using transcript, actions, and video evidence."""

    def __init__(self, api_key: str = None):
        self.api_key = api_key or os.getenv("GEMINI_API_KEY")
        if not self.api_key:
            raise ValueError("GEMINI_API_KEY not found in environment variables")
        self.client = genai.Client(
            api_key=self.api_key,
            http_options={'api_version': 'v1alpha'}
        )

    async def suggest_segments(
        self,
        video_url: str,
        min_segment_duration: int = 6,
        max_segment_duration: int = 15,
        target_segment_duration: int = 13,
        custom_instructions: str = None,
        action_context: Optional[dict[str, Any]] = None,
        narration_audio_url: Optional[str] = None,
        narration_start_offset_seconds: float = 0.0,
        prefer_external_narration: bool = False,
    ) -> Dict[str, Any]:
        """
        Analyze a video and suggest optimal segment boundaries.

        Pass 1: Cartesia transcription → Gemini reads transcript text → topic boundaries
        Pass 2: Extract frames at boundaries → Gemini labels each segment

        Args:
            video_url: URL to the video file
            min_segment_duration: Minimum segment length in seconds (default: 6)
            max_segment_duration: Maximum segment length in seconds (default: 15)
            target_segment_duration: Preferred segment length in seconds (default: 13)
            custom_instructions: Optional user instructions to guide segmentation

        Returns:
            Dict with segments, video_duration, and analysis_summary.
        """
        logger.info(
            "[GEMINI_SEGMENTS] Starting segment suggestion (min=%ds, target=%ds, max=%ds, instructions=%s, action_context=%s)",
            min_segment_duration,
            target_segment_duration,
            max_segment_duration,
            "yes" if custom_instructions else "none",
            "yes" if action_context else "none",
        )

        temp_video_path = None
        temp_dir = None

        try:
            # --- Download video ---
            logger.info("[GEMINI_SEGMENTS] Downloading video from URL: %s", video_url)
            async with httpx.AsyncClient(timeout=300.0) as client:
                response = await client.get(video_url)
                response.raise_for_status()

            with tempfile.NamedTemporaryFile(delete=False, suffix='.mp4') as temp_file:
                temp_file.write(response.content)
                temp_video_path = temp_file.name

            temp_dir = tempfile.mkdtemp(prefix="hobbes_segments_")
            logger.info("[GEMINI_SEGMENTS] Downloaded video to: %s", temp_video_path)

            # --- Get duration + transcript + stream offset in parallel ---
            duration_task = get_video_duration(temp_video_path)
            offset_task = get_audio_video_offset(temp_video_path)

            if prefer_external_narration and narration_audio_url:
                logger.info(
                    "[GEMINI_SEGMENTS] Demo Studio recording detected; using external narration track as the primary transcript source"
                )
                video_duration, av_offset = await asyncio.gather(
                    duration_task,
                    offset_task,
                )
                transcript_data = await self._download_and_transcribe_media(
                    narration_audio_url,
                    temp_dir,
                    filename_hint="narration_source.webm",
                )
            else:
                transcript_task = self._extract_and_transcribe(temp_video_path, temp_dir)
                video_duration, transcript_data, av_offset = await asyncio.gather(
                    duration_task, transcript_task, offset_task
                )

            words = transcript_data["words"]
            transcript_segments = transcript_data["segments"]

            if prefer_external_narration and narration_audio_url and words and abs(narration_start_offset_seconds) > 0.01:
                logger.info(
                    "[GEMINI_SEGMENTS] Applying external narration offset of %.3fs to %d words",
                    narration_start_offset_seconds,
                    len(words),
                )
                _apply_transcript_offset(words, transcript_segments, narration_start_offset_seconds)

            if not words and narration_audio_url:
                logger.info(
                    "[GEMINI_SEGMENTS] No transcript in video audio; trying stored narration track (offset=%.3fs)",
                    narration_start_offset_seconds,
                )
                transcript_data = await self._download_and_transcribe_media(
                    narration_audio_url,
                    temp_dir,
                    filename_hint="narration_source.webm",
                )
                words = transcript_data["words"]
                transcript_segments = transcript_data["segments"]
                if words and abs(narration_start_offset_seconds) > 0.01:
                    logger.info(
                        "[GEMINI_SEGMENTS] Applying narration offset of %.3fs to %d words",
                        narration_start_offset_seconds,
                        len(words),
                    )
                    _apply_transcript_offset(words, transcript_segments, narration_start_offset_seconds)

            # Apply audio→video offset if streams are misaligned
            if abs(av_offset) > 0.01 and not prefer_external_narration:
                logger.info(
                    "[GEMINI_SEGMENTS] Applying audio→video offset of %.3fs to %d words",
                    av_offset, len(words),
                )
                _apply_transcript_offset(words, transcript_segments, av_offset)

            transcript_segments = _build_pass1_transcript_windows(
                words,
                action_context=action_context,
                target_duration=target_segment_duration,
            )

            logger.info(
                "[GEMINI_SEGMENTS] Duration: %.1fs, words: %d, transcript_segs: %d, av_offset: %.3fs",
                video_duration, len(words), len(transcript_segments), av_offset,
            )

            # --- Pass 1: Topic boundary detection (index-based, text-only) ---
            # Use the coarse transcript segments (natural speech groups from
            # Cartesia pause detection). Small enough for Gemini to reason
            # about content meaningfully (~17 items vs ~78).
            raw_boundaries = await self._detect_topic_boundaries(
                transcript_segments, video_duration,
                min_segment_duration, max_segment_duration,
                target_segment_duration,
                custom_instructions,
                action_context=action_context,
            )

            merged_boundaries = _merge_boundary_candidates(
                raw_boundaries,
                action_context,
                video_duration=video_duration,
                min_duration=min_segment_duration,
                target_duration=target_segment_duration,
            )

            # Boundaries are exact Cartesia timestamps (transcript segment starts).
            # Build the full boundary list: 0.0 + boundaries + video_duration
            all_boundaries = [0.0] + [t for t in merged_boundaries if t > 0] + [video_duration]

            # Build initial segment list
            raw_segments = []
            for i in range(len(all_boundaries) - 1):
                seg_start = all_boundaries[i]
                seg_end = all_boundaries[i + 1]
                if seg_end - seg_start >= 1.0:
                    raw_segments.append({"start": seg_start, "end": seg_end})

            logger.info(
                "[GEMINI_SEGMENTS] Pass 1: %d topic boundaries -> %d raw segments",
                len(merged_boundaries), len(raw_segments),
            )

            # --- Post-process: enforce duration constraints ---
            # Split segments longer than max_duration at word-level pauses.
            # Merge segments shorter than min_duration with neighbors.
            segments = _enforce_duration_constraints(
                raw_segments,
                words,
                min_segment_duration,
                max_segment_duration,
                target_dur=target_segment_duration,
                action_context=action_context,
            )

            logger.info(
                "[GEMINI_SEGMENTS] After duration enforcement: %d segments (from %d raw)",
                len(segments), len(raw_segments),
            )

            # --- Pass 2: Upload video + label segments with Gemini ---
            transcript_slices = _slice_transcript_by_words(segments, words)

            # Diagnostic: log each segment's inputs
            for i, seg in enumerate(segments):
                dur = seg["end"] - seg["start"]
                transcript_preview = (transcript_slices[i][:80] + "...") if len(transcript_slices[i]) > 80 else transcript_slices[i]
                logger.info(
                    "[GEMINI_SEGMENTS] Seg %d: %.1f-%.1fs (%.1fs), words=%d, transcript='%s'",
                    i + 1, seg["start"], seg["end"], dur,
                    len(transcript_slices[i].split()),
                    transcript_preview,
                )

            labels = await self._label_segments_with_video(
                temp_video_path, segments, transcript_slices,
                video_duration,
                min_segment_duration,
                target_segment_duration,
                max_segment_duration,
                custom_instructions,
                action_context=action_context,
            )

            # Merge labels onto segments
            result_segments = []
            for i, seg in enumerate(segments):
                label_data = labels[i] if i < len(labels) else {}
                result_segments.append({
                    "start_time": seg["start"],
                    "end_time": seg["end"],
                    "label": label_data.get("label", f"Segment {i + 1}"),
                    "description": label_data.get("description", ""),
                    "reason": label_data.get("reason", ""),
                    "key_topics": label_data.get("key_topics", []),
                    "speech_transcript": transcript_slices[i] if i < len(transcript_slices) else "",
                    "action_summary": _summarize_segment_actions(seg, action_context),
                    "boundary_evidence": _summarize_boundary_evidence(seg, action_context),
                    "boundary_quality": label_data.get("boundary_quality", "unknown"),
                    "boundary_notes": label_data.get("boundary_notes", ""),
                })

            result = {
                "video_duration": video_duration,
                "analysis_summary": labels[0].get("_summary", "") if labels else "",
                "segments": result_segments,
            }

            logger.info("[GEMINI_SEGMENTS] Successfully produced %d segments", len(result_segments))
            return result

        except httpx.HTTPStatusError as e:
            logger.error("[GEMINI_SEGMENTS] Error downloading video: %s", e)
            trace_generation(
                name="video-segment-suggestion", model="gemini-3-flash-preview",
                input={"video_url": video_url[:100]},
                output={"error": f"Failed to download video: {str(e)}"},
                level="ERROR",
            )
            raise Exception(f"Failed to download video: {str(e)}")
        except Exception as e:
            logger.error("[GEMINI_SEGMENTS] Error suggesting segments: %s", e, exc_info=True)
            trace_generation(
                name="video-segment-suggestion", model="gemini-3-flash-preview",
                input={"video_url": video_url[:100] if video_url else "unknown"},
                output={"error": str(e)},
                level="ERROR",
            )
            raise
        finally:
            if temp_video_path and os.path.exists(temp_video_path):
                try:
                    os.unlink(temp_video_path)
                except Exception:
                    pass
            if temp_dir and os.path.exists(temp_dir):
                try:
                    shutil.rmtree(temp_dir)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _extract_and_transcribe(self, video_path: str, temp_dir: str) -> Dict:
        """Extract audio then transcribe. Returns {"words": [...], "segments": [...]}."""
        try:
            audio_path = os.path.join(temp_dir, "audio.wav")
            await extract_audio(video_path, audio_path)
            return await transcribe_audio(audio_path)
        except NoAudioStreamError:
            logger.info(
                "[GEMINI_SEGMENTS] Video has no audio stream, returning empty transcript"
            )
            return {"words": [], "segments": []}
        except Exception as e:
            logger.warning(
                "[GEMINI_SEGMENTS] Audio extraction/transcription failed: %s", e
            )
            return {"words": [], "segments": []}

    async def _download_and_transcribe_media(
        self,
        media_url: str,
        temp_dir: str,
        *,
        filename_hint: str,
    ) -> Dict:
        temp_media_path = os.path.join(temp_dir, filename_hint)
        try:
            async with httpx.AsyncClient(timeout=300.0, follow_redirects=True) as client:
                response = await client.get(media_url)
                response.raise_for_status()
            with open(temp_media_path, "wb") as media_file:
                media_file.write(response.content)
        except Exception as exc:
            logger.warning(
                "[GEMINI_SEGMENTS] Failed to download fallback narration media: %s",
                exc,
            )
            return {"words": [], "segments": []}

        return await self._extract_and_transcribe(temp_media_path, temp_dir)

    # ------------------------------------------------------------------
    # Pass 1: Topic boundary detection (text-only)
    # ------------------------------------------------------------------

    async def _detect_topic_boundaries(
        self,
        transcript_segments: List[Dict],
        video_duration: float,
        min_duration: int,
        max_duration: int,
        target_duration: int,
        custom_instructions: str = None,
        action_context: Optional[dict[str, Any]] = None,
    ) -> List[float]:
        """
        Send numbered transcript chunks to Gemini and ask which ones start
        a new topic. Gemini returns indices (integers), never timestamps.

        Returns a list of boundary timestamps (seconds) derived from the
        start times of the identified transcript segments.
        """
        if not transcript_segments:
            fallback_boundaries = _fallback_boundaries_without_transcript(
                action_context=action_context,
                video_duration=video_duration,
                min_duration=min_duration,
                target_duration=target_duration,
                max_duration=max_duration,
            )
            if action_context:
                logger.warning(
                    "[GEMINI_SEGMENTS] No transcript available, using action-driven boundaries (%d candidates)",
                    len(fallback_boundaries),
                )
            else:
                logger.warning(
                    "[GEMINI_SEGMENTS] No transcript or action context, using last-resort time boundaries (%d candidates)",
                    len(fallback_boundaries),
                )
            return fallback_boundaries

        # Build numbered transcript (no timestamps shown to Gemini)
        numbered_lines = []
        for i, seg in enumerate(transcript_segments):
            numbered_lines.append(f"[{i + 1}] {seg['text']}")
        transcript_text = "\n".join(numbered_lines)

        prompt = _build_boundary_detection_prompt(
            transcript_text=transcript_text,
            transcript_chunk_count=len(transcript_segments),
            min_duration=min_duration,
            target_duration=target_duration,
            max_duration=max_duration,
            custom_instructions=custom_instructions,
            action_context=action_context,
        )

        logger.info(
            "[GEMINI_SEGMENTS] Pass 1: Sending %d transcript chunks to Gemini for topic detection...",
            len(transcript_segments),
        )

        try:
            response = await asyncio.to_thread(
                self.client.models.generate_content,
                model="gemini-3-flash-preview",
                contents=[prompt],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                ),
            )

            raw_text = response.text.strip() if response.text else ""
            logger.info("[GEMINI_SEGMENTS] Pass 1: Raw response length=%d", len(raw_text))

            if not raw_text:
                raise ValueError("Gemini returned empty response")

            result = json.loads(raw_text)
            raw_indices = result.get("boundaries", [])

            # Convert indices to timestamps using transcript segment start times
            # Indices are 1-based from the prompt
            boundaries = []
            for idx in raw_indices:
                i = int(idx) - 1  # Convert to 0-based
                if 0 < i < len(transcript_segments):
                    boundaries.append(transcript_segments[i]["start"])

            boundaries.sort()

            logger.info(
                "[GEMINI_SEGMENTS] Pass 1: Gemini identified %d topic boundaries from %d chunks: indices=%s",
                len(boundaries), len(transcript_segments), raw_indices,
            )

            # Trace
            usage = None
            if hasattr(response, 'usage_metadata') and response.usage_metadata:
                usage = {
                    "input_tokens": getattr(response.usage_metadata, 'prompt_token_count', None),
                    "output_tokens": getattr(response.usage_metadata, 'candidates_token_count', None),
                    "total_tokens": getattr(response.usage_metadata, 'total_token_count', None),
                }
            trace_generation(
                name="video-topic-boundaries", model="gemini-3-flash-preview",
                input={"num_transcript_segments": len(transcript_segments), "duration": video_duration},
                output={"num_boundaries": len(boundaries), "indices": raw_indices},
                usage=usage,
            )

            return boundaries

        except Exception as e:
            logger.error("[GEMINI_SEGMENTS] Pass 1 failed: %s", e, exc_info=True)
            return _fallback_boundaries_without_transcript(
                action_context=action_context,
                video_duration=video_duration,
                min_duration=min_duration,
                target_duration=target_duration,
                max_duration=max_duration,
            )

    # ------------------------------------------------------------------
    # Pass 2: Video-based labeling (upload video, Gemini watches each range)
    # ------------------------------------------------------------------

    async def _label_segments_with_video(
        self,
        video_path: str,
        segments: List[Dict],
        transcript_slices: List[str],
        video_duration: float,
        min_duration: int,
        target_duration: int,
        max_duration: int,
        custom_instructions: str = None,
        action_context: Optional[dict[str, Any]] = None,
    ) -> List[Dict]:
        """
        Upload video to Gemini and label pre-cut segments by having Gemini
        watch the actual video at each time range. More accurate than static
        frames since Gemini sees the full visual context and transitions.

        Returns list of dicts with label/description/reason/key_topics per segment.
        """
        logger.info("[GEMINI_SEGMENTS] Pass 2: Uploading video to Gemini for labeling...")

        uploaded_file = None
        try:
            uploaded_file = await asyncio.to_thread(
                self.client.files.upload, file=video_path,
            )
            logger.info("[GEMINI_SEGMENTS] Pass 2: Uploaded file: %s", uploaded_file.name)
            # Wait for file to become active
            max_wait = 300
            waited = 0
            while waited < max_wait:
                file_info = await asyncio.to_thread(
                    self.client.files.get, name=uploaded_file.name,
                )
                logger.info("[GEMINI_SEGMENTS] Pass 2: File state: %s", file_info.state)
                if file_info.state == "ACTIVE":
                    break
                elif file_info.state == "FAILED":
                    raise Exception("Video upload processing failed")
                await asyncio.sleep(10)
                waited += 10

            if waited >= max_wait:
                raise Exception("Video upload did not become active within timeout")

            # Build segment descriptions with time ranges and transcripts
            first_narrated_segment_index = next(
                (index for index, text in enumerate(transcript_slices) if text.strip()),
                None,
            )
            segment_lines = []
            for i, seg in enumerate(segments):
                time_range = _format_time_range(seg["start"], seg["end"])
                narration = transcript_slices[i] if i < len(transcript_slices) else ""
                narration_line = (
                    f'Narration: "{narration}"'
                    if narration
                    else "Narration: (no speech in this segment)"
                )
                pre_narration_line = ""
                if (
                    not narration
                    and first_narrated_segment_index is not None
                    and i < first_narrated_segment_index
                ):
                    pre_narration_line = (
                        "\nPhase: pre-narration setup. This segment occurs before any narration begins. "
                        "Do not use later narration to label it."
                    )
                action_line = ""
                segment_action_summary = _summarize_segment_actions(seg, action_context)
                if segment_action_summary:
                    action_line = (
                        f"\nInteraction summary: {segment_action_summary.get('primary_action', 'unknown')} "
                        f"on {segment_action_summary.get('page_url') or 'current page'} "
                        f"({segment_action_summary.get('action_count', 0)} actions)"
                    )
                segment_lines.append(
                    f"Segment {i + 1} ({time_range}):\n"
                    f"{narration_line}{pre_narration_line}{action_line}"
                )

            segments_block = "\n\n".join(segment_lines)

            prompt = _build_segment_labeling_prompt(
                video_duration=video_duration,
                segment_count=len(segments),
                segments_block=segments_block,
                min_duration=min_duration,
                target_duration=target_duration,
                max_duration=max_duration,
                custom_instructions=custom_instructions,
            )

            logger.info(
                "[GEMINI_SEGMENTS] Pass 2: Sending video + %d segment descriptions to Gemini...",
                len(segments),
            )

            # Try HIGH resolution first; fall back to MEDIUM if the video
            # exceeds Gemini's token limit at high resolution.
            resolutions = [
                ("HIGH", types.MediaResolution.MEDIA_RESOLUTION_HIGH),
                ("MEDIUM", types.MediaResolution.MEDIA_RESOLUTION_MEDIUM),
            ]
            response = None
            for res_label, res_value in resolutions:
                try:
                    response = await asyncio.to_thread(
                        self.client.models.generate_content,
                        model="gemini-3.1-pro-preview",
                        contents=[uploaded_file, prompt],
                        config=types.GenerateContentConfig(
                            media_resolution=res_value,
                            response_mime_type="application/json",
                        ),
                    )
                    break
                except Exception as res_err:
                    if "token count exceeds" in str(res_err) and res_label == "HIGH":
                        logger.warning(
                            "[GEMINI_SEGMENTS] Pass 2: Video too large for %s resolution, retrying with MEDIUM...",
                            res_label,
                        )
                        continue
                    raise

            if response is None:
                raise Exception("Failed to get response from Gemini at any resolution")

            raw_text = response.text.strip() if response.text else ""
            logger.info("[GEMINI_SEGMENTS] Pass 2: Response length=%d", len(raw_text))

            if not raw_text:
                raise ValueError("Gemini returned empty response for video labeling")

            result = json.loads(raw_text)

            # Handle both dict {"labels": [...]} and bare array [...] formats
            if isinstance(result, list):
                labels = result
                summary = ""
            else:
                labels = result.get("labels", [])
                summary = result.get("analysis_summary", "")

            if labels:
                labels[0]["_summary"] = summary

            # Trace
            usage = None
            if hasattr(response, 'usage_metadata') and response.usage_metadata:
                usage = {
                    "input_tokens": getattr(response.usage_metadata, 'prompt_token_count', None),
                    "output_tokens": getattr(response.usage_metadata, 'candidates_token_count', None),
                    "total_tokens": getattr(response.usage_metadata, 'total_token_count', None),
                }
            trace_generation(
                name="video-segment-labeling-video",
                model="gemini-3.1-pro-preview",
                input={"num_segments": len(segments), "duration": video_duration},
                output={"num_labels": len(labels)},
                usage=usage,
            )

            logger.info(
                "[GEMINI_SEGMENTS] Pass 2: Video labeling returned %d labels for %d segments",
                len(labels), len(segments),
            )
            return labels

        except Exception as e:
            logger.error("[GEMINI_SEGMENTS] Pass 2 video labeling failed: %s", e, exc_info=True)
            return _fallback_labels(len(segments))

        finally:
            # Clean up uploaded file from Gemini
            if uploaded_file:
                try:
                    await asyncio.to_thread(
                        self.client.files.delete, name=uploaded_file.name,
                    )
                    logger.info("[GEMINI_SEGMENTS] Pass 2: Deleted uploaded file from Gemini")
                except Exception as e:
                    logger.warning("[GEMINI_SEGMENTS] Could not delete uploaded file: %s", e)


def _slice_transcript_by_words(segments: List[Dict], words: List[Dict]) -> List[str]:
    """
    For each segment, collect only the words whose timestamps fall within
    the segment's time range. Uses word-level precision instead of coarse
    transcript segments to avoid bleeding text from adjacent segments.
    """
    slices = []
    for seg in segments:
        seg_words = [
            w["word"] for w in words
            if seg["start"] <= w["start"] < seg["end"]
        ]
        slices.append(" ".join(seg_words).strip())
    return slices


def _enforce_duration_constraints(
    segments: List[Dict],
    words: List[Dict],
    min_dur: int,
    max_dur: int,
    *,
    target_dur: Optional[int] = None,
    action_context: Optional[dict[str, Any]] = None,
) -> List[Dict]:
    """
    Split segments longer than max_dur at the best word-level pause.
    Merge short segments with the neighbor that best preserves a coherent clip
    without crossing strong action boundaries.
    """
    if not segments:
        return segments

    target_duration = target_dur or max_dur

    # --- Phase 1: Split long segments ---
    split_result = []
    for seg in segments:
        dur = seg["end"] - seg["start"]
        if dur <= max_dur:
            split_result.append(seg)
        else:
            split_result.extend(_split_segment(seg, words, max_dur))

    # --- Phase 1b: Split long silent lead-ins before narration starts ---
    split_result = _split_segments_on_leading_silence(split_result, words)

    # --- Phase 2: Merge short segments intelligently ---
    merged = [dict(seg) for seg in split_result]
    i = 0
    while i < len(merged):
        seg = merged[i]
        dur = seg["end"] - seg["start"]
        if dur >= min_dur or len(merged) == 1:
            i += 1
            continue

        if _should_preserve_short_silent_setup_segment(seg, merged, i, words):
            i += 1
            continue

        prev_seg = merged[i - 1] if i > 0 else None
        next_seg = merged[i + 1] if i + 1 < len(merged) else None

        prev_allowed = prev_seg is not None and not _has_hard_boundary_at(
            seg["start"], action_context
        )
        next_allowed = next_seg is not None and not _has_hard_boundary_at(
            seg["end"], action_context
        )

        prev_score = float("inf")
        next_score = float("inf")
        if prev_allowed and prev_seg:
            prev_score = abs((seg["end"] - prev_seg["start"]) - target_duration)
        if next_allowed and next_seg:
            next_score = abs((next_seg["end"] - seg["start"]) - target_duration)

        if prev_allowed and (not next_allowed or prev_score <= next_score):
            prev_seg["end"] = seg["end"]
            merged.pop(i)
            i = max(i - 1, 0)
            continue

        if next_allowed and next_seg:
            next_seg["start"] = seg["start"]
            merged.pop(i)
            continue

        # Keep the short segment intact if action evidence marks both edges as
        # meaningful transitions. A slightly short but coherent segment is
        # better than smearing two product moments together.
        i += 1

    return merged


def _split_segments_on_leading_silence(
    segments: List[Dict],
    words: List[Dict],
) -> List[Dict]:
    if not segments or not words:
        return [dict(seg) for seg in segments]

    result: List[Dict] = []
    for seg in segments:
        seg_words = [w for w in words if seg["start"] <= w["start"] < seg["end"]]
        if not seg_words:
            result.append(dict(seg))
            continue

        first_word_start = float(seg_words[0]["start"])
        leading_silence = first_word_start - float(seg["start"])
        if 4.0 <= leading_silence <= 12.0:
            left = {"start": seg["start"], "end": first_word_start}
            right = {"start": first_word_start, "end": seg["end"]}
            if (left["end"] - left["start"]) >= 3.0 and (right["end"] - right["start"]) >= 3.0:
                result.append(left)
                result.append(right)
                continue

        result.append(dict(seg))

    return result


def _should_preserve_short_silent_setup_segment(
    seg: Dict,
    merged: List[Dict],
    index: int,
    words: List[Dict],
) -> bool:
    seg_duration = float(seg["end"]) - float(seg["start"])
    if seg_duration < 4.0:
        return False

    seg_words = [w for w in words if seg["start"] <= w["start"] < seg["end"]]
    if seg_words:
        return False

    next_seg = merged[index + 1] if index + 1 < len(merged) else None
    if not next_seg:
        return False

    next_words = [w for w in words if next_seg["start"] <= w["start"] < next_seg["end"]]
    return bool(next_words)


def _split_segment(seg: Dict, words: List[Dict], max_dur: float, depth: int = 0) -> List[Dict]:
    """
    Split a segment at the largest speech pause near its midpoint.
    Returns a list of sub-segments, each <= max_dur (best effort).
    """
    dur = seg["end"] - seg["start"]
    if dur <= max_dur or depth > 10:
        return [seg]

    # Find words within this segment
    seg_words = [w for w in words if w["start"] >= seg["start"] and w["end"] <= seg["end"]]
    if len(seg_words) < 2:
        return [seg]  # Can't split — no word boundaries

    # Find the best split point: largest gap between consecutive words,
    # preferring gaps near the midpoint.
    midpoint = seg["start"] + dur / 2.0
    best_split = None
    best_score = -1.0

    for i in range(len(seg_words) - 1):
        gap_start = seg_words[i]["end"]
        gap_end = seg_words[i + 1]["start"]
        gap_size = gap_end - gap_start
        dist_from_mid = abs(gap_start - midpoint)
        score = gap_size - (dist_from_mid / (dur / 2.0)) * 0.3
        if score > best_score:
            best_score = score
            best_split = gap_end

    if best_split is None:
        return [seg]

    # Guard: split must produce two meaningful sub-segments
    left_dur = best_split - seg["start"]
    right_dur = seg["end"] - best_split
    if left_dur < 1.0 or right_dur < 1.0:
        return [seg]

    left = {"start": seg["start"], "end": best_split}
    right = {"start": best_split, "end": seg["end"]}

    return _split_segment(left, words, max_dur, depth + 1) + _split_segment(right, words, max_dur, depth + 1)


def _fallback_labels(count: int) -> List[Dict]:
    """Generic labels when Gemini fails."""
    return [{"label": f"Segment {i + 1}", "description": "", "reason": "", "key_topics": [],
             "boundary_quality": "unknown", "boundary_notes": ""}
            for i in range(count)]


def _build_pass1_transcript_windows(
    words: List[Dict[str, Any]],
    *,
    action_context: Optional[dict[str, Any]],
    target_duration: int,
) -> List[Dict[str, Any]]:
    if not words:
        return []

    target_window_seconds = min(max(float(target_duration) * 0.7, 7.0), 10.0)
    max_window_seconds = max(target_window_seconds + 2.0, 11.5)
    target_word_count = 36
    max_word_count = 52
    min_word_count = 12
    soft_pause_threshold = 0.35
    strong_pause_threshold = 0.85

    action_boundary_times = sorted(
        float(boundary["time_seconds"])
        for boundary in (action_context or {}).get("hard_boundaries", [])
    )

    segments: List[Dict[str, Any]] = []
    current_words: List[str] = []
    current_start = float(words[0]["start"])
    current_end = float(words[0]["end"])
    action_boundary_index = 0

    for index, word in enumerate(words):
        current_words.append(str(word["word"]).strip())
        current_end = float(word["end"])

        next_word = words[index + 1] if index + 1 < len(words) else None
        next_start = float(next_word["start"]) if next_word else None
        gap_to_next = (next_start - current_end) if next_start is not None else None
        current_duration = current_end - current_start
        current_count = len(current_words)

        while (
            action_boundary_index < len(action_boundary_times)
            and action_boundary_times[action_boundary_index] < current_start
        ):
            action_boundary_index += 1

        boundary_between_words = False
        if next_start is not None and action_boundary_index < len(action_boundary_times):
            boundary_time = action_boundary_times[action_boundary_index]
            boundary_between_words = current_end <= boundary_time <= next_start + 0.35

        should_split = False
        if next_word is None:
            should_split = True
        elif (
            boundary_between_words
            and (current_duration >= 4.0 or current_count >= min_word_count)
        ):
            should_split = True
            action_boundary_index += 1
        elif (
            gap_to_next is not None
            and gap_to_next >= strong_pause_threshold
            and (current_duration >= 4.0 or current_count >= min_word_count)
        ):
            should_split = True
        elif (
            gap_to_next is not None
            and gap_to_next >= soft_pause_threshold
            and (current_duration >= target_window_seconds or current_count >= target_word_count)
        ):
            should_split = True
        elif current_duration >= max_window_seconds or current_count >= max_word_count:
            should_split = True

        if not should_split:
            continue

        segments.append(
            {
                "start": current_start,
                "end": current_end,
                "text": " ".join(token for token in current_words if token).strip(),
            }
        )
        if next_word is not None:
            current_words = []
            current_start = float(next_word["start"])
            current_end = float(next_word["end"])

    return [segment for segment in segments if segment["text"]]


def _format_action_context_for_prompt(action_context: Optional[dict[str, Any]]) -> str:
    if not action_context:
        return ""

    timeline_summary = action_context.get("timeline_summary") or "No summary available."
    hard_boundaries = action_context.get("hard_boundaries", [])[:8]
    soft_boundaries = action_context.get("soft_boundaries", [])[:8]
    episodes = action_context.get("episodes", [])[:10]

    hard_boundary_lines = "\n".join(
        f"- {_seconds_to_mmss(boundary['time_seconds'])}: {boundary['reason']}"
        for boundary in hard_boundaries
    ) or "- none"
    soft_boundary_lines = "\n".join(
        f"- {_seconds_to_mmss(boundary['time_seconds'])}: {boundary['reason']}"
        for boundary in soft_boundaries
    ) or "- none"
    episode_lines = "\n".join(
        f"- {_seconds_to_mmss(episode['start_time'])}-{_seconds_to_mmss(episode['end_time'])}: {episode['summary']}"
        for episode in episodes
    ) or "- none"

    return f"""
## INTERACTION TIMELINE HINTS

These hints come from real browser actions captured during the demo. They are strong evidence for user intent and feature transitions, but they should be combined with transcript meaning and visible UI changes.

Timeline summary:
- {timeline_summary}

Hard boundaries:
{hard_boundary_lines}

Soft boundaries:
{soft_boundary_lines}

Interaction episodes:
{episode_lines}

Interpretation rules:
- Treat hard boundaries as strong evidence of a segment edge.
- Treat soft boundaries as supporting evidence only when they line up with a meaningful task or surface change.
- Episodes summarize the main interaction flow; they are more important than individual mouse moves.
"""


def _build_boundary_detection_prompt(
    *,
    transcript_text: str,
    transcript_chunk_count: int,
    min_duration: int,
    target_duration: int,
    max_duration: int,
    custom_instructions: Optional[str],
    action_context: Optional[dict[str, Any]],
) -> str:
    custom_section = ""
    if custom_instructions:
        custom_section = f"""
## USER INSTRUCTIONS

The user has specific priorities for this segmentation pass:

{custom_instructions}
"""

    action_section = _format_action_context_for_prompt(action_context)

    return f"""You are selecting segment boundaries for a product demo.

Your job is to find boundaries for reusable short clips, not just conversation topic shifts.

## SEGMENT DEFINITION

{SEGMENT_DEFINITION_TEXT}

## EVIDENCE PRIORITY

{EVIDENCE_PRIORITY_TEXT}

## BOUNDARY DECISION RULES

{BOUNDARY_RULES_TEXT}

## CONFLICT RESOLUTION

{CONFLICT_RULES_TEXT}

## DURATION GUIDANCE

- Preferred segment length is around {target_duration} seconds.
- Segments should usually stay between {min_duration} and {max_duration} seconds.
- Do not invent weak boundaries just to hit duration targets; the downstream system can repair long spans, but it cannot easily fix semantically wrong cuts.

The transcript has been split into {transcript_chunk_count} chunks by speech pauses. Each chunk is numbered.
{custom_section}
{action_section}
## TRANSCRIPT CHUNKS

{transcript_text}

## YOUR TASK

Return the chunk numbers that START a new reusable product moment.

Rules for the returned boundaries:
- Chunk 1 already starts the first segment, so do not include 1.
- Return only chunk numbers where a genuinely new feature moment begins.
- Be selective. Prefer fewer, cleaner boundaries over noisy micro-splits.
- Consecutive chunks about the same feature flow should stay together even if the speaker pauses.
- Use hard interaction boundaries aggressively when they indicate navigation, a new panel, a new results surface, or a new workflow.
- Use soft interaction boundaries only when they reinforce a meaningful change in task or content area.

Return valid JSON only:
{{
  "boundaries": [4, 7, 11, 15]
}}"""


def _build_segment_labeling_prompt(
    *,
    video_duration: float,
    segment_count: int,
    segments_block: str,
    min_duration: int,
    target_duration: int,
    max_duration: int,
    custom_instructions: Optional[str],
) -> str:
    custom_section = ""
    if custom_instructions:
        custom_section = f"""
## USER INSTRUCTIONS

Follow these instructions carefully while labeling and evaluating segment cohesion:

{custom_instructions}
"""

    return f"""You are labeling pre-cut segments from a product demo video ({_seconds_to_mmss(video_duration)} long).

Your job is to describe each segment as a reusable product moment and assess whether the current cut feels visually and interactively coherent.

## SEGMENT DEFINITION

{SEGMENT_DEFINITION_TEXT}

## EVIDENCE PRIORITY

{EVIDENCE_PRIORITY_TEXT}

## CONFLICT RESOLUTION

{CONFLICT_RULES_TEXT}

## QUALITY BAR

- A good segment feels like one feature moment, not two stitched together.
- A good segment starts cleanly, shows the action/result, and ends before the next distinct workflow begins.
- Preferred duration is around {target_duration} seconds, with most segments between {min_duration} and {max_duration} seconds.
- A slightly short segment is acceptable if it captures a clean, meaningful moment.
- If a cut begins or ends awkwardly in the middle of a transition, call that out in boundary_notes.
{custom_section}
## SEGMENTS TO LABEL

{segments_block}

## OUTPUT FORMAT

Return a JSON object:

{{
  "analysis_summary": "<2-3 sentence overview of the full video>",
  "labels": [
    {{
      "label": "Navigating to Engagements",
      "description": "Opening the Engagements page and viewing recent conversations.",
      "reason": "This stays within one coherent workflow and ends before the next feature transition.",
      "key_topics": ["engagements-list", "navigation"],
      "boundary_quality": "clean",
      "boundary_notes": "Starts immediately after the previous page ends and finishes before the next navigation."
    }}
  ]
}}

Rules:
- Return exactly {segment_count} entries in "labels", one per segment, in order.
- label: 3-8 words, clear and descriptive.
- description: 1-2 sentences describing what the viewer sees and what is being demonstrated.
- reason: 1-2 sentences explaining why this is one cohesive reusable product moment.
- key_topics: 2-5 lowercase hyphenated identifiers.
- boundary_quality: one of "clean", "acceptable", or "rough".
- boundary_notes: short explanation of whether the current cut starts/ends cleanly.
- Use narration to name the user intent, use interaction evidence to understand the workflow, and use the video to verify what is actually on screen.
- If a segment has no narration, rely on the video and interaction summary instead.
- Do not project narration from a later segment backward onto an earlier silent segment.
- If a segment is marked as pre-narration setup, label only what is visibly happening in that time range; startup, login, and loading segments should stay startup, login, or loading.
- Treat the provided time ranges as strict. Labels must match the actual visible content inside that segment, not what happens later.
- Return valid JSON only.
"""


def _merge_boundary_candidates(
    transcript_boundaries: List[float],
    action_context: Optional[dict[str, Any]],
    *,
    video_duration: float,
    min_duration: int,
    target_duration: int,
) -> List[float]:
    boundaries = {round(float(boundary), 3) for boundary in transcript_boundaries if 0 < boundary < video_duration}

    if not action_context:
        return sorted(boundaries)

    for boundary in action_context.get("hard_boundaries", []):
        timestamp = float(boundary["time_seconds"])
        if 0 < timestamp < video_duration:
            boundaries.add(round(timestamp, 3))

    for boundary in action_context.get("soft_boundaries", []):
        timestamp = float(boundary["time_seconds"])
        if timestamp <= 0 or timestamp >= video_duration:
            continue
        if _nearest_boundary_distance(boundaries, timestamp) >= min_duration * 0.75:
            boundaries.add(round(timestamp, 3))

    merged = sorted(boundaries)

    # Prevent very long spans when both transcript and action sources are sparse.
    repaired = []
    previous = 0.0
    for boundary in merged:
        while boundary - previous > target_duration * 1.8:
            previous += float(target_duration)
            repaired.append(round(previous, 3))
        repaired.append(boundary)
        previous = boundary

    return repaired


def _fallback_boundaries_without_transcript(
    *,
    action_context: Optional[dict[str, Any]],
    video_duration: float,
    min_duration: int,
    target_duration: int,
    max_duration: int,
) -> List[float]:
    if action_context:
        return _merge_boundary_candidates(
            [],
            action_context,
            video_duration=video_duration,
            min_duration=min_duration,
            target_duration=target_duration,
        )

    boundaries = []
    t = float(max_duration)
    while t < video_duration - min_duration:
        boundaries.append(t)
        t += max_duration
    return boundaries


def _nearest_boundary_distance(boundaries: set[float], timestamp: float) -> float:
    if not boundaries:
        return float("inf")
    return min(abs(boundary - timestamp) for boundary in boundaries)


def _has_hard_boundary_at(
    boundary_time: float,
    action_context: Optional[dict[str, Any]],
) -> bool:
    if not action_context:
        return False
    for boundary in action_context.get("hard_boundaries", []):
        if abs(float(boundary["time_seconds"]) - boundary_time) <= 0.6:
            return True
    return False


def _summarize_segment_actions(
    seg: Dict[str, Any],
    action_context: Optional[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    if not action_context:
        return None

    overlapping = []
    for episode in action_context.get("episodes", []):
        if episode["end_time"] <= seg["start"] or episode["start_time"] >= seg["end"]:
            continue
        overlapping.append(episode)

    if not overlapping:
        return None

    actions = []
    page_url = None
    for episode in overlapping:
        actions.extend(episode.get("actions", []))
        if page_url is None and episode.get("page_url"):
            page_url = episode["page_url"]

    primary_action = _select_primary_action(actions) or overlapping[0].get("primary_action", "unknown")

    return {
        "primary_action": primary_action,
        "page_url": page_url,
        "action_count": len(actions),
        "episodes": [
            {
                "start_time": episode["start_time"],
                "end_time": episode["end_time"],
                "summary": episode["summary"],
            }
            for episode in overlapping
        ],
    }


def _summarize_boundary_evidence(
    seg: Dict[str, Any],
    action_context: Optional[dict[str, Any]],
) -> List[dict[str, Any]]:
    if not action_context:
        return []

    evidence = []
    for boundary in action_context.get("hard_boundaries", []):
        timestamp = float(boundary["time_seconds"])
        if abs(timestamp - seg["start"]) <= 0.75 or abs(timestamp - seg["end"]) <= 0.75:
            evidence.append(
                {
                    "time_seconds": timestamp,
                    "type": "hard_boundary",
                    "reason": boundary["reason"],
                }
            )
    for boundary in action_context.get("soft_boundaries", []):
        timestamp = float(boundary["time_seconds"])
        if abs(timestamp - seg["start"]) <= 0.75 or abs(timestamp - seg["end"]) <= 0.75:
            evidence.append(
                {
                    "time_seconds": timestamp,
                    "type": "soft_boundary",
                    "reason": boundary["reason"],
                }
            )
    return evidence


def _select_primary_action(actions: List[str]) -> Optional[str]:
    if not actions:
        return None

    low_signal_actions = {"mousemove"}
    for action in actions:
        if action not in low_signal_actions:
            return action
    return actions[0]
