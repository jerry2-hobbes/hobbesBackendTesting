"""
Step 4b-batch: Generate trimmed MP4 clips for a batch of segments.

Used by the Step Functions Map state to fan out clip generation across
multiple Lambda invocations.  Each invocation processes a subset of
segment IDs (``batch_segment_ids`` in step_data).

The original single-invocation step (step_generate_clips.py) is still
used by the background-task fallback path in videos_router_jobs.py.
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
    """Generate trimmed MP4 clips for a batch of segment IDs."""
    segmentation_id = step_data.get("segmentation_id")
    batch_segment_ids = step_data.get("batch_segment_ids", [])

    logger.info(
        "[SFN_SEG] GenerateClipBatch: video=%s batch_size=%d",
        video_id, len(batch_segment_ids),
    )

    if not batch_segment_ids:
        logger.warning("[SFN_SEG] GenerateClipBatch: empty batch, skipping")
        return SegmentationStepResult(
            status="continue",
            video_id=video_id,
            segmentation_id=segmentation_id,
            step_data=step_data,
        )

    from db.repositories.video_segment_repository import VideoSegmentRepository
    from video_segmentation.services.local_segmentation_service import (
        LocalSegmentationService,
    )
    from video_segmentation.services.segment_clip_service import SegmentClipService

    video = await load_video(session, video_id)

    segment_repo = VideoSegmentRepository(session)
    segments_by_id = await segment_repo.get_by_segment_ids(batch_segment_ids)
    segments = [segments_by_id[sid] for sid in batch_segment_ids if sid in segments_by_id]

    try:
        local_service = LocalSegmentationService(
            session=None,
            clip_service=SegmentClipService(),
        )
        await local_service._generate_clips_for_segments(
            video=video,
            segments=segments,
        )
        logger.info("[SFN_SEG] GenerateClipBatch: completed for %d segments", len(segments))
    except Exception as exc:
        logger.warning("[SFN_SEG] GenerateClipBatch failed: %s", exc)

    return SegmentationStepResult(
        status="continue",
        video_id=video_id,
        segmentation_id=segmentation_id,
        step_data=step_data,
    )
