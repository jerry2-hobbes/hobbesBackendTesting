"""
Step 4d (parallel): Generate DOM segment slices for rrweb recordings.

Runs inside the ParallelAssetGeneration branch.  Only relevant for
videos created from DOM recordings.  Failures are tolerated.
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
    """Generate DOM segment slices for videos from rrweb recordings."""
    segmentation_id = step_data.get("segmentation_id")
    created_segment_ids = step_data.get("created_segment_ids", [])
    has_dom_recording = step_data.get("has_dom_recording", False)

    if not has_dom_recording:
        logger.info("[SFN_SEG] GenerateDomSegments: skipped (no DOM recording)")
        return SegmentationStepResult(
            status="continue",
            video_id=video_id,
            segmentation_id=segmentation_id,
            step_data=step_data,
        )

    logger.info(
        "[SFN_SEG] GenerateDomSegments: video=%s segments=%d",
        video_id, len(created_segment_ids),
    )

    from db.repositories.video_segment_repository import VideoSegmentRepository
    from video_segmentation.services.local_segmentation_service import (
        LocalSegmentationService,
    )

    video = await load_video(session, video_id)

    segment_repo = VideoSegmentRepository(session)
    segments_by_id = await segment_repo.get_by_segment_ids(created_segment_ids)
    segments = [segments_by_id[sid] for sid in created_segment_ids if sid in segments_by_id]

    try:
        local_service = LocalSegmentationService(session=None)
        await local_service._generate_dom_segments(
            video=video,
            segments=segments,
        )
        logger.info("[SFN_SEG] GenerateDomSegments: completed for %d segments", len(segments))
    except Exception as exc:
        logger.warning("[SFN_SEG] GenerateDomSegments failed: %s", exc)

    return SegmentationStepResult(
        status="continue",
        video_id=video_id,
        segmentation_id=segmentation_id,
        step_data=step_data,
    )
