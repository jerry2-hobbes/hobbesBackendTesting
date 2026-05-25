"""
Step 2: Call Gemini to suggest segment boundaries.

Downloads the video, extracts audio, transcribes, and runs the
two-pass Gemini analysis to produce segment suggestions.
"""

import logging
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from video_segmentation.workflow_steps.base import SegmentationStepResult

logger = logging.getLogger(__name__)


async def execute(
    session: AsyncSession,
    organization_id: str,
    video_id: Optional[str],
    config: dict[str, Any],
    user_id: Optional[str],
    step_data: dict[str, Any],
) -> SegmentationStepResult:
    """Call Gemini to suggest segment boundaries."""
    segmentation_id = step_data.get("segmentation_id")
    video_url = step_data.get("video_url")
    video_metadata = step_data.get("video_metadata", {})

    logger.info(
        "[SFN_SEG] SuggestSegments: video=%s segmentation=%s",
        video_id, segmentation_id,
    )

    from video_segmentation.services.gemini_segment_suggestion_service import (
        GeminiSegmentSuggestionService,
    )
    from video_segmentation.services.action_boundary_service import (
        ActionBoundaryService,
    )

    # Extract action context if available
    action_context = None
    source_action_timeline_path = video_metadata.get("source_action_timeline_path")
    if source_action_timeline_path:
        try:
            action_context = await ActionBoundaryService().build_context_from_storage_path(
                source_action_timeline_path
            )
            logger.info(
                "[SFN_SEG] Loaded action context from %s (%d events, %d hard boundaries)",
                source_action_timeline_path,
                action_context.get("event_count", 0),
                len(action_context.get("hard_boundaries", [])),
            )
        except Exception as action_error:
            logger.warning(
                "[SFN_SEG] Failed to load action context from %s: %s",
                source_action_timeline_path,
                action_error,
            )

    # Extract narration timing
    recording_source = video_metadata.get("recording_source")
    narration_audio_url = video_metadata.get("narration_audio_url")
    recording_timing = video_metadata.get("recording_timing") or {}
    narration_start_offset_seconds = 0.0
    narration_offset_ms = recording_timing.get("narration_offset_from_visible_ms")
    if narration_offset_ms is None:
        narration_offset_ms = recording_timing.get("narration_start_ms")
    if narration_offset_ms is not None:
        try:
            narration_start_offset_seconds = float(narration_offset_ms) / 1000.0
        except (TypeError, ValueError):
            narration_start_offset_seconds = 0.0

    suggestion_service = GeminiSegmentSuggestionService()
    suggestion_result = await suggestion_service.suggest_segments(
        video_url=video_url,
        min_segment_duration=config.get("min_segment_duration", 6),
        max_segment_duration=config.get("max_segment_duration", 15),
        target_segment_duration=config.get("target_segment_duration", 13),
        custom_instructions=config.get("custom_instructions"),
        action_context=action_context,
        narration_audio_url=narration_audio_url,
        narration_start_offset_seconds=narration_start_offset_seconds,
        prefer_external_narration=recording_source == "demo_studio",
    )

    suggested_segments = suggestion_result.get("segments", [])
    video_duration = suggestion_result.get("video_duration", 0)

    logger.info(
        "[SFN_SEG] Gemini suggested %d segments (duration: %.1fs)",
        len(suggested_segments),
        video_duration,
    )

    if not suggested_segments:
        return SegmentationStepResult(
            status="failed",
            video_id=video_id,
            segmentation_id=segmentation_id,
            error="Gemini returned no segments",
        )

    # Validate and normalize segments
    validated_segments = []
    for index, segment in enumerate(suggested_segments):
        start_time = segment.get("start_time")
        end_time = segment.get("end_time")

        if start_time is None or end_time is None:
            raise ValueError(
                f"Gemini returned malformed segment at index {index}: "
                "missing start_time or end_time"
            )
        if not isinstance(start_time, (int, float)) or not isinstance(end_time, (int, float)):
            raise ValueError(
                f"Gemini returned malformed segment at index {index}: "
                "non-numeric time bounds"
            )
        if end_time <= start_time:
            raise ValueError(
                f"Gemini returned malformed segment at index {index}: "
                "end_time must be greater than start_time"
            )

        validated_segments.append({
            "start_time": float(start_time),
            "end_time": float(end_time),
            "label": segment.get("label"),
            "description": segment.get("description"),
            "key_topics": segment.get("key_topics", []),
            "speech_transcript": segment.get("speech_transcript", ""),
            "action_summary": segment.get("action_summary"),
            "boundary_evidence": segment.get("boundary_evidence", []),
        })

    return SegmentationStepResult(
        status="continue",
        video_id=video_id,
        segmentation_id=segmentation_id,
        step_data={
            **step_data,
            "suggested_segments": validated_segments,
            "video_duration": video_duration,
        },
    )
