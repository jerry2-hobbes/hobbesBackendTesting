"""
Step 4c-batch: Generate Gemini metadata for a batch of segments.

Used by the Step Functions Map state to fan out metadata generation across
multiple Lambda invocations.  Each invocation processes a subset of
segment IDs (``batch_segment_ids`` in step_data) and persists label /
description / tags / ai_context / content_type / visual_description /
speech_transcript / scene_text to the database — but NOT the overview
tour position.  The overview position is computed once across all
segments after the Map state completes by
``step_finalize_metadata.py``.

Failures are tolerated: a batch that fails to produce metadata does not
fail the overall pipeline.  The legacy single-invocation
``step_generate_metadata.py`` is still used by the background-task
fallback path in ``segmentation_router_jobs.py``.
"""

import asyncio
import logging
import os
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from video_segmentation.workflow_steps.base import SegmentationStepResult, load_video

logger = logging.getLogger(__name__)


async def execute(
    session: AsyncSession,
    organization_id: str,
    video_id: Optional[str],
    config: dict[str, Any],
    user_id: Optional[str],
    step_data: dict[str, Any],
) -> SegmentationStepResult:
    """Generate Gemini metadata for a batch of segment IDs."""
    segmentation_id = step_data.get("segmentation_id")
    batch_segment_ids = step_data.get("batch_segment_ids", [])

    logger.info(
        "[SFN_SEG] GenerateMetadataBatch: video=%s batch_size=%d",
        video_id, len(batch_segment_ids),
    )

    if not batch_segment_ids:
        logger.warning("[SFN_SEG] GenerateMetadataBatch: empty batch, skipping")
        return SegmentationStepResult(
            status="continue",
            video_id=video_id,
            segmentation_id=segmentation_id,
            step_data=step_data,
        )

    from db.postgres.postgres_session import get_postgres_session
    from db.repositories.video_segment_repository import VideoSegmentRepository
    from db.utils import is_connection_closed_error
    from video_segmentation.services.gemini_metadata_service import GeminiMetadataService
    from video_segmentation.services.local_segmentation_service import LocalSegmentationService

    video = await load_video(session, video_id)

    segment_repo = VideoSegmentRepository(session)
    segments_by_id = await segment_repo.get_by_segment_ids(batch_segment_ids)
    segments = [segments_by_id[sid] for sid in batch_segment_ids if sid in segments_by_id]

    if not segments:
        logger.warning(
            "[SFN_SEG] GenerateMetadataBatch: no segments found for batch of %d IDs",
            len(batch_segment_ids),
        )
        return SegmentationStepResult(
            status="continue",
            video_id=video_id,
            segmentation_id=segmentation_id,
            step_data=step_data,
        )

    try:
        local_service = LocalSegmentationService(session=None)
        video_url = local_service._get_video_url(video)
        if not video_url:
            logger.warning("[SFN_SEG] GenerateMetadataBatch: could not get video URL, skipping")
            return SegmentationStepResult(
                status="continue",
                video_id=video_id,
                segmentation_id=segmentation_id,
                step_data=step_data,
            )

        segment_inputs = [
            {
                "segment_id": str(seg.id),
                "start_time": seg.start_time_seconds,
                "end_time": seg.end_time_seconds,
                "speech_transcript": seg.speech_transcript or "",
            }
            for seg in segments
        ]

        gemini_service = GeminiMetadataService()
        generated_metadata = await gemini_service.generate_batch_metadata(
            video_url=video_url,
            segments=segment_inputs,
            metadata_instructions=config.get("metadata_instructions"),
        )

        metadata_by_id = {
            meta.get("segment_id"): meta
            for meta in generated_metadata
            if meta.get("segment_id")
        }

        max_concurrent_writes = int(
            os.getenv("SEGMENT_METADATA_MAX_CONCURRENT_DB_WRITES", "10")
        )
        write_semaphore = asyncio.Semaphore(max(1, max_concurrent_writes))

        async def _write_segment(segment) -> None:
            meta = metadata_by_id.get(str(segment.id))
            if not meta:
                logger.warning(
                    "[SFN_SEG] GenerateMetadataBatch: no metadata for segment %s",
                    segment.id,
                )
                return

            async with write_semaphore:
                for attempt in range(2):
                    try:
                        async with get_postgres_session() as update_session:
                            update_repo = VideoSegmentRepository(update_session)
                            await update_repo.update_segment(
                                segment_id=segment.id,
                                label=meta.get("label") or segment.label,
                                description=meta.get("description") or segment.description,
                                tags=meta.get("tags") or segment.tags,
                                ai_context=meta.get("ai_context") or segment.ai_context,
                                content_type=meta.get("content_type") or segment.content_type,
                                visual_description=meta.get("visual_description"),
                                speech_transcript=meta.get("speech_transcript"),
                                scene_text=meta.get("scene_text"),
                            )
                            await update_session.commit()
                        return
                    except Exception as db_err:
                        if attempt == 0 and is_connection_closed_error(db_err):
                            logger.warning(
                                "[SFN_SEG] Connection closed during metadata batch update for %s, retrying...",
                                segment.id,
                            )
                            continue
                        logger.error(
                            "[SFN_SEG] Failed to persist metadata for segment %s: %s",
                            segment.id, db_err, exc_info=True,
                        )
                        return

        await asyncio.gather(*(_write_segment(seg) for seg in segments))

        logger.info(
            "[SFN_SEG] GenerateMetadataBatch: completed for %d segments",
            len(segments),
        )
    except Exception as exc:
        logger.warning("[SFN_SEG] GenerateMetadataBatch failed: %s", exc, exc_info=True)

    return SegmentationStepResult(
        status="continue",
        video_id=video_id,
        segmentation_id=segmentation_id,
        step_data=step_data,
    )
