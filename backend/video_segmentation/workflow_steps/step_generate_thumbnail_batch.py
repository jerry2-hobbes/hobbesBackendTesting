"""
Step 4a-batch: Generate thumbnails for a batch of segments.

Used by the Step Functions Map state to fan out thumbnail generation
across multiple Lambda invocations.  Each invocation processes a subset
of segment IDs (``batch_segment_ids`` in step_data).

The original single-invocation step (step_generate_thumbnails.py) is
still used by the background-task fallback path in videos_router_jobs.py.
"""

import logging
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
    """Generate thumbnails for a batch of segment IDs."""
    segmentation_id = step_data.get("segmentation_id")
    batch_segment_ids = step_data.get("batch_segment_ids", [])

    if not config.get("generate_thumbnails", True):
        logger.info("[SFN_SEG] GenerateThumbnailBatch: skipped (disabled in config)")
        return SegmentationStepResult(
            status="continue",
            video_id=video_id,
            segmentation_id=segmentation_id,
            step_data=step_data,
        )

    logger.info(
        "[SFN_SEG] GenerateThumbnailBatch: video=%s batch_size=%d",
        video_id, len(batch_segment_ids),
    )

    if not batch_segment_ids:
        logger.warning("[SFN_SEG] GenerateThumbnailBatch: empty batch, skipping")
        return SegmentationStepResult(
            status="continue",
            video_id=video_id,
            segmentation_id=segmentation_id,
            step_data=step_data,
        )

    from db.repositories.video_segment_repository import VideoSegmentRepository
    from services.storage_service import SupabaseStorageService
    from video_segmentation.services.local_segmentation_service import (
        LocalSegmentationService,
    )
    from video_segmentation.services.thumbnail_service import ThumbnailService

    video = await load_video(session, video_id)

    segment_repo = VideoSegmentRepository(session)
    segments_by_id = await segment_repo.get_by_segment_ids(batch_segment_ids)
    segments = [segments_by_id[sid] for sid in batch_segment_ids if sid in segments_by_id]

    try:
        thumbnail_service = ThumbnailService(storage_service=SupabaseStorageService())
        local_service = LocalSegmentationService(
            session=None,
            thumbnail_service=thumbnail_service,
        )
        await local_service._generate_thumbnails_for_segments(
            video=video,
            segments=segments,
        )
        logger.info("[SFN_SEG] GenerateThumbnailBatch: completed for %d segments", len(segments))
    except Exception as exc:
        logger.warning("[SFN_SEG] GenerateThumbnailBatch failed: %s", exc)

    return SegmentationStepResult(
        status="continue",
        video_id=video_id,
        segmentation_id=segmentation_id,
        step_data=step_data,
    )
