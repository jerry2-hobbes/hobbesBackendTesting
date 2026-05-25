"""Background jobs used by the segmentation router."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Callable, Optional
from uuid import UUID

from voice_pipeline.services.prompt_review_service import (
    PromptReviewRecommendationService,
    merge_prompt_review,
)


async def background_manual_segment(
    *,
    video_id: UUID,
    organization_id: UUID,
    segmentation_id: UUID,
    segments_data: list[dict[str, Any]],
    auto_generate_metadata: bool,
    metadata_instructions: Optional[str],
    logger: Any,
    get_postgres_session_factory: Callable[[], Any],
    organization_video_repository_cls: Any,
    video_segmentation_repository_cls: Any,
    video_segment_repository_cls: Any,
    local_segmentation_service_cls: Any,
    thumbnail_service_cls: Any,
    segment_clip_service_factory: Callable[[], Any],
    storage_service_factory: Callable[[], Any],
    describe_exception_func: Callable[[Exception], str],
) -> None:
    """Create manual segments and generate their supporting assets."""
    logger.info(
        "[BG_MANUAL_SEG] Starting for segmentation %s on video %s (%d segments)",
        segmentation_id,
        video_id,
        len(segments_data),
    )

    try:
        async with get_postgres_session_factory() as session:
            video_repo = organization_video_repository_cls(session)
            segmentation_repo = video_segmentation_repository_cls(session)
            segment_repo = video_segment_repository_cls(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                logger.error("[BG_MANUAL_SEG] Video %s not found", video_id)
                return

            created_segments = []
            for index, segment_data in enumerate(segments_data):
                segment = await segment_repo.create_segment(
                    organization_video_id=video_id,
                    video_segmentation_id=segmentation_id,
                    start_time_seconds=segment_data["start_time"],
                    end_time_seconds=segment_data["end_time"],
                    segment_order=index,
                    label=segment_data.get("label"),
                    segment_type="manual",
                )
                created_segments.append(segment)

            logger.info("[BG_MANUAL_SEG] Created %d segment records", len(created_segments))

            try:
                thumbnail_service = thumbnail_service_cls(storage_service=storage_service_factory())
                local_service = local_segmentation_service_cls(
                    session=session,
                    thumbnail_service=thumbnail_service,
                    clip_service=segment_clip_service_factory(),
                )
                await local_service._generate_thumbnails_for_segments(
                    video=video,
                    segments=created_segments,
                )
            except Exception as exc:
                logger.warning("[BG_MANUAL_SEG] Thumbnail generation failed: %s", exc)

            try:
                local_service = local_segmentation_service_cls(
                    session=session,
                    clip_service=segment_clip_service_factory(),
                )
                await local_service._generate_clips_for_segments(
                    video=video,
                    segments=created_segments,
                )
            except Exception as exc:
                logger.warning("[BG_MANUAL_SEG] Clip generation failed: %s", exc)

            if auto_generate_metadata:
                try:
                    local_service = local_segmentation_service_cls(session=session)
                    await local_service._generate_metadata_for_segments(
                        video=video,
                        segments=created_segments,
                        metadata_instructions=metadata_instructions,
                    )
                except Exception as exc:
                    logger.warning("[BG_MANUAL_SEG] Metadata generation failed: %s", exc)

            if video.source_dom_recording_path or video.source_dom_recording_url:
                try:
                    local_service = local_segmentation_service_cls(session=session)
                    await local_service._generate_dom_segments(
                        video=video,
                        segments=created_segments,
                    )
                except Exception as exc:
                    logger.warning("[BG_MANUAL_SEG] DOM segment generation failed: %s", exc)

            try:
                existing_segments = await segment_repo.get_all_for_organization(organization_id)
                review_updates = await PromptReviewRecommendationService().build_review_updates(
                    new_segments=created_segments,
                    existing_segments=existing_segments,
                )
                for segment in created_segments:
                    review_payload = review_updates.get(str(segment.id))
                    if not review_payload:
                        continue
                    await segment_repo.update_segment(
                        segment.id,
                        commit=False,
                        custom_metadata=merge_prompt_review(
                            segment.custom_metadata,
                            review_payload,
                        ),
                    )
                await session.commit()
            except Exception as exc:
                logger.warning("[BG_MANUAL_SEG] Prompt review recommendation generation failed: %s", exc)

            await segmentation_repo.update_status(segmentation_id, "completed")

            from sqlalchemy import update as sql_update
            from db.models.video_segmentation import VideoSegmentation as VSModel

            await session.execute(
                sql_update(VSModel)
                .where(VSModel.id == segmentation_id)
                .values(name=f"Custom ({len(created_segments)} segments)")
            )
            await session.commit()

            logger.info(
                "[BG_MANUAL_SEG] Completed segmentation %s with %d segments",
                segmentation_id,
                len(created_segments),
            )
            logger.info("[PROMPT_REVIEW] Deferred prompt sync until manual segments are reviewed")
    except Exception as exc:
        logger.error("[BG_MANUAL_SEG] Error: %s", str(exc), exc_info=True)
        try:
            async with get_postgres_session_factory() as session:
                segmentation_repo = video_segmentation_repository_cls(session)
                await segmentation_repo.update_status(segmentation_id, "failed", str(exc))
                await session.commit()
        except Exception:
            pass


async def background_generate_video_clips(
    *,
    video_id: UUID,
    overwrite: bool,
    logger: Any,
    get_postgres_session_factory: Callable[[], Any],
    organization_video_repository_cls: Any,
    video_segment_repository_cls: Any,
    local_segmentation_service_cls: Any,
    segment_clip_service_factory: Callable[[], Any],
) -> None:
    """Generate missing per-segment MP4 clip assets for an existing video."""
    logger.info(
        "[BG_GENERATE_CLIPS] Starting for video %s (overwrite=%s)",
        video_id,
        overwrite,
    )

    try:
        async with get_postgres_session_factory() as session:
            video_repo = organization_video_repository_cls(session)
            segment_repo = video_segment_repository_cls(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                logger.error("[BG_GENERATE_CLIPS] Video %s not found", video_id)
                return

            segments = await segment_repo.get_all_for_video(video_id)
            target_segments = segments if overwrite else [
                segment for segment in segments if not segment.clip_storage_path
            ]

            if not target_segments:
                logger.info("[BG_GENERATE_CLIPS] No segments need clips for video %s", video_id)
                return

            video = SimpleNamespace(
                id=video.id,
                organization_id=video.organization_id,
                supabase_storage_path=video.supabase_storage_path,
                supabase_bucket_name=video.supabase_bucket_name,
            )
            target_segments = [
                SimpleNamespace(
                    id=segment.id,
                    start_time_seconds=segment.start_time_seconds,
                    end_time_seconds=segment.end_time_seconds,
                    clip_storage_path=segment.clip_storage_path,
                )
                for segment in target_segments
            ]

        local_service = local_segmentation_service_cls(
            session=None,
            clip_service=segment_clip_service_factory(),
        )
        await local_service._generate_clips_for_segments(
            video=video,
            segments=target_segments,
            overwrite=overwrite,
        )

        logger.info(
            "[BG_GENERATE_CLIPS] Completed for video %s (%d targeted of %d total)",
            video_id,
            len(target_segments),
            len(segments),
        )
    except Exception as exc:
        logger.error(
            "[BG_GENERATE_CLIPS] Error for video %s: %s",
            video_id,
            exc,
            exc_info=True,
        )


__all__ = ["background_generate_video_clips", "background_manual_segment"]
