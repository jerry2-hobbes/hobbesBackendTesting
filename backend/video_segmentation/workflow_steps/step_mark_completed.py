"""
Step 6: Mark segmentation as completed and video as ready.

Final step in the happy path — updates the segmentation and video
status in the database.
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
    """Mark segmentation as completed and video as ready."""
    segmentation_id = step_data.get("segmentation_id")
    segmentation_name = step_data.get("segmentation_name")

    logger.info(
        "[SFN_SEG] MarkCompleted: video=%s segmentation=%s",
        video_id, segmentation_id,
    )

    from video_segmentation.video_utils import (
        update_segmentation_status,
        update_video_status,
    )

    await update_segmentation_status(
        session,
        segmentation_id,
        "completed",
        error_message=None,
        name=segmentation_name,
    )
    await update_video_status(
        session,
        video_id,
        "ready",
        error_message=None,
    )
    await session.commit()

    logger.info(
        "[SFN_SEG] MarkCompleted: segmentation %s completed, video %s ready",
        segmentation_id, video_id,
    )

    return SegmentationStepResult(
        status="complete",
        video_id=video_id,
        segmentation_id=segmentation_id,
        step_data=step_data,
    )
