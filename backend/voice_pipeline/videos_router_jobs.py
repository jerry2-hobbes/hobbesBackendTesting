"""Background jobs used by the videos router."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional
from uuid import UUID

from voice_pipeline.content_variants import build_segment_playlist_metadata
from voice_pipeline.services.prompt_review_service import (
    PromptReviewRecommendationService,
    merge_prompt_review,
)
from video_segmentation.services.action_boundary_service import ActionBoundaryService


async def background_auto_segment(
    *,
    video_id: UUID,
    organization_id: UUID,
    min_segment_duration: int,
    max_segment_duration: int,
    target_segment_duration: int,
    generate_thumbnails: bool,
    custom_instructions: Optional[str],
    metadata_instructions: Optional[str],
    logger: Any,
    get_postgres_session_factory: Callable[[], Any],
    organization_video_repository_cls: Any,
    video_segmentation_repository_cls: Any,
    video_segment_repository_cls: Any,
    gemini_segment_suggestion_service_cls: Any,
    local_segmentation_service_cls: Any,
    thumbnail_service_cls: Any,
    segment_clip_service_factory: Callable[[], Any],
    storage_service_factory: Callable[[], Any],
    update_video_status_func: Callable[..., Any],
    update_segmentation_status_func: Callable[..., Any],
    get_video_url_for_processing_func: Callable[[Any], Optional[str]],
    is_connection_closed_error_func: Callable[[Exception], bool],
    describe_exception_func: Callable[[Exception], str],
) -> None:
    """Auto-segment a video in the background after upload confirmation."""
    logger.info(
        "[BG_SEGMENT] Starting auto-segmentation for video %s (thumbnails=%s, segmentation_instructions=%s, metadata_instructions=%s)",
        video_id,
        generate_thumbnails,
        "yes" if custom_instructions else "none",
        "yes" if metadata_instructions else "none",
    )

    segmentation_id = None
    video = None
    video_url = None
    created_segments = []
    action_context = None

    try:
        async with get_postgres_session_factory() as session:
            video_repo = organization_video_repository_cls(session)
            segmentation_repo = video_segmentation_repository_cls(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                logger.error("[BG_SEGMENT] Video %s not found", video_id)
                return

            video_url = get_video_url_for_processing_func(video)
            if not video_url:
                logger.error("[BG_SEGMENT] Could not get video URL for %s", video_id)
                await update_video_status_func(
                    session,
                    video_id,
                    "failed",
                    error_message="Could not get video URL for processing",
                )
                await session.commit()
                return

            logger.info("[BG_SEGMENT] Video URL: %s", video_url)

            video_title = video.title or video.original_filename or "Video"
            segmentation = await segmentation_repo.create_segmentation(
                organization_video_id=video_id,
                name=f"{video_title} (processing...)",
                segmentation_type="auto",
                status="processing",
            )
            segmentation_id = segmentation.id
            logger.info("[BG_SEGMENT] Created segmentation %s with status=processing", segmentation_id)

        logger.info("[BG_SEGMENT] Calling Gemini to suggest segments...")
        suggestion_service = gemini_segment_suggestion_service_cls()
        recording_source = (video.video_metadata or {}).get("recording_source")
        source_action_timeline_path = (video.video_metadata or {}).get("source_action_timeline_path")
        narration_audio_url = (video.video_metadata or {}).get("narration_audio_url")
        recording_timing = (video.video_metadata or {}).get("recording_timing") or {}
        narration_start_offset_seconds = 0.0
        narration_offset_ms = recording_timing.get("narration_offset_from_visible_ms")
        if narration_offset_ms is None:
            narration_offset_ms = recording_timing.get("narration_start_ms")
        if narration_offset_ms is not None:
            try:
                narration_start_offset_seconds = float(narration_offset_ms) / 1000.0
            except (TypeError, ValueError):
                narration_start_offset_seconds = 0.0
        if source_action_timeline_path:
            try:
                action_context = await ActionBoundaryService().build_context_from_storage_path(
                    source_action_timeline_path
                )
                logger.info(
                    "[BG_SEGMENT] Loaded action context from %s (%d events, %d hard boundaries)",
                    source_action_timeline_path,
                    action_context.get("event_count", 0),
                    len(action_context.get("hard_boundaries", [])),
                )
            except Exception as action_error:
                logger.warning(
                    "[BG_SEGMENT] Failed to load action context from %s: %s",
                    source_action_timeline_path,
                    action_error,
                )
        suggestion_result = await suggestion_service.suggest_segments(
            video_url=video_url,
            min_segment_duration=min_segment_duration,
            max_segment_duration=max_segment_duration,
            target_segment_duration=target_segment_duration,
            custom_instructions=custom_instructions,
            action_context=action_context,
            narration_audio_url=narration_audio_url,
            narration_start_offset_seconds=narration_start_offset_seconds,
            prefer_external_narration=recording_source == "demo_studio",
        )

        suggested_segments = suggestion_result.get("segments", [])
        video_duration = suggestion_result.get("video_duration", 0)

        logger.info(
            "[BG_SEGMENT] Gemini suggested %d segments (duration: %.1fs)",
            len(suggested_segments),
            video_duration,
        )

        if not suggested_segments:
            logger.error("[BG_SEGMENT] Gemini returned no segments")
            async with get_postgres_session_factory() as session:
                await update_segmentation_status_func(
                    session,
                    segmentation_id,
                    "failed",
                    error_message="No segments suggested",
                )
                await update_video_status_func(
                    session,
                    video_id,
                    "failed",
                    error_message="No segments suggested",
                )
                await session.commit()
            return

        validated_segments = []
        for index, segment in enumerate(suggested_segments):
            start_time = segment.get("start_time")
            end_time = segment.get("end_time")

            if start_time is None or end_time is None:
                raise ValueError(
                    f"Gemini returned malformed segment at index {index}: missing start_time or end_time"
                )
            if not isinstance(start_time, (int, float)) or not isinstance(end_time, (int, float)):
                raise ValueError(
                    f"Gemini returned malformed segment at index {index}: non-numeric time bounds"
                )
            if end_time <= start_time:
                raise ValueError(
                    f"Gemini returned malformed segment at index {index}: end_time must be greater than start_time"
                )

            validated_segments.append(
                {
                    "start_time": float(start_time),
                    "end_time": float(end_time),
                    "label": segment.get("label"),
                    "description": segment.get("description"),
                    "key_topics": segment.get("key_topics", []),
                    "speech_transcript": segment.get("speech_transcript", ""),
                    "action_summary": segment.get("action_summary"),
                    "boundary_evidence": segment.get("boundary_evidence", []),
                }
            )

        segmentation_name = f"{video_title} ({len(validated_segments)} segments)"

        logger.info("[BG_SEGMENT] Creating %d segment records...", len(validated_segments))
        segments_data = [
            {
                "organization_video_id": video_id,
                "video_segmentation_id": segmentation_id,
                "start_time_seconds": segment["start_time"],
                "end_time_seconds": segment["end_time"],
                "segment_order": index,
                "label": segment["label"],
                "description": segment["description"],
                "tags": segment["key_topics"],
                "speech_transcript": segment["speech_transcript"],
                "content_type": "auto-detected",
                "segment_type": "auto",
                "custom_metadata": {
                    **build_segment_playlist_metadata(video.video_metadata),
                    **({"action_summary": segment["action_summary"]} if segment.get("action_summary") else {}),
                    **({"boundary_evidence": segment["boundary_evidence"]} if segment.get("boundary_evidence") else {}),
                },
            }
            for index, segment in enumerate(validated_segments)
        ]

        batch_size = 50
        for batch_start in range(0, len(segments_data), batch_size):
            batch = segments_data[batch_start:batch_start + batch_size]
            for attempt in range(2):
                try:
                    async with get_postgres_session_factory() as insert_session:
                        insert_segment_repo = video_segment_repository_cls(insert_session)
                        created = await insert_segment_repo.create_segments_batch(batch)
                        created_segments.extend(created)
                    break
                except Exception as exc:
                    if is_connection_closed_error_func(exc) and attempt == 0:
                        logger.warning(
                            "[BG_SEGMENT] Connection closed during batch insert (%d-%d), retrying...",
                            batch_start,
                            batch_start + len(batch) - 1,
                        )
                        continue
                    raise

        logger.info("[BG_SEGMENT] Created %d segments for segmentation %s", len(created_segments), segmentation_id)

        if generate_thumbnails:
            try:
                thumbnail_service = thumbnail_service_cls(storage_service=storage_service_factory())
                logger.info("[BG_SEGMENT] Generating thumbnails...")
                local_service = local_segmentation_service_cls(
                    session=None,
                    thumbnail_service=thumbnail_service,
                )
                await local_service._generate_thumbnails_for_segments(
                    video=video,
                    segments=created_segments,
                )
            except Exception as exc:
                logger.warning("[BG_SEGMENT] Thumbnail generation failed: %s", exc)

        try:
            logger.info("[BG_SEGMENT] Generating segment clips...")
            local_service = local_segmentation_service_cls(
                session=None,
                clip_service=segment_clip_service_factory(),
            )
            await local_service._generate_clips_for_segments(
                video=video,
                segments=created_segments,
            )
        except Exception as exc:
            logger.warning("[BG_SEGMENT] Clip generation failed: %s", exc)

        try:
            logger.info("[BG_SEGMENT] Generating metadata...")
            local_service = local_segmentation_service_cls(session=None)
            await local_service._generate_metadata_for_segments(
                video=video,
                segments=created_segments,
                metadata_instructions=metadata_instructions,
            )
        except Exception as exc:
            logger.warning("[BG_SEGMENT] Metadata generation failed: %s", exc)

        if video.source_dom_recording_path or video.source_dom_recording_url:
            try:
                logger.info("[BG_SEGMENT] Generating DOM segment slices...")
                local_service = local_segmentation_service_cls(session=None)
                await local_service._generate_dom_segments(
                    video=video,
                    segments=created_segments,
                )
            except Exception as exc:
                logger.warning("[BG_SEGMENT] DOM segment generation failed: %s", exc)

        try:
            logger.info("[BG_SEGMENT] Generating prompt review recommendations...")
            async with get_postgres_session_factory() as review_session:
                review_segment_repo = video_segment_repository_cls(review_session)
                refreshed_segments_by_id = await review_segment_repo.get_by_segment_ids(
                    [str(segment.id) for segment in created_segments]
                )
                refreshed_segments = [
                    refreshed_segments_by_id[str(segment.id)]
                    for segment in created_segments
                    if str(segment.id) in refreshed_segments_by_id
                ]
                existing_segments = await review_segment_repo.get_all_for_organization(organization_id)
                review_updates = await PromptReviewRecommendationService().build_review_updates(
                    new_segments=refreshed_segments,
                    existing_segments=existing_segments,
                )

                for segment in refreshed_segments:
                    review_payload = review_updates.get(str(segment.id))
                    if not review_payload:
                        continue
                    await review_segment_repo.update_segment(
                        segment.id,
                        commit=False,
                        custom_metadata=merge_prompt_review(
                            segment.custom_metadata,
                            review_payload,
                        ),
                    )
                await review_session.commit()
        except Exception as exc:
            logger.warning("[BG_SEGMENT] Prompt review recommendation generation failed: %s", exc)

        for attempt in range(2):
            try:
                async with get_postgres_session_factory() as session:
                    await update_segmentation_status_func(
                        session,
                        segmentation_id,
                        "completed",
                        error_message=None,
                        name=segmentation_name,
                    )
                    await update_video_status_func(
                        session,
                        video_id,
                        "ready",
                        error_message=None,
                    )
                    await session.commit()
                break
            except Exception as exc:
                if is_connection_closed_error_func(exc) and attempt == 0:
                    logger.warning("[BG_SEGMENT] Connection closed during final status update, retrying...")
                    continue
                raise

        logger.info(
            "[BG_SEGMENT] Completed: segmentation %s with %d segments",
            segmentation_id,
            len(created_segments),
        )
        logger.info("[PROMPT_REVIEW] Deferred prompt sync until segmented assets are reviewed")
    except Exception as exc:
        logger.error("[BG_SEGMENT] Error: %s", str(exc), exc_info=True)
        for attempt in range(3):
            try:
                async with get_postgres_session_factory() as session:
                    if segmentation_id:
                        await update_segmentation_status_func(
                            session,
                            segmentation_id,
                            "failed",
                            error_message=str(exc),
                        )
                    await update_video_status_func(
                        session,
                        video_id,
                        "failed",
                        error_message=str(exc),
                    )
                    await session.commit()
                    logger.info("[BG_SEGMENT] Updated status to failed for video %s", video_id)
                break
            except Exception as status_error:
                logger.warning(
                    "[BG_SEGMENT] Failed to update error status (attempt %d): %s",
                    attempt + 1,
                    status_error,
                )
                if attempt < 2:
                    await asyncio.sleep(1)


__all__ = ["background_auto_segment"]
