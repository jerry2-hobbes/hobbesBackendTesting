"""
Error handler step: Mark segmentation as failed.

This step is invoked by the state machine's Catch block when any
upstream step raises an unhandled exception.  It records the error
in the database so the frontend can display a failure message.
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
    """Mark segmentation and video as failed in the database."""
    segmentation_id = step_data.get("segmentation_id")
    error_info = step_data.get("error_info", {})

    error_message = "Unknown error"
    if isinstance(error_info, dict):
        error_message = error_info.get("Cause") or error_info.get("Error") or str(error_info)
    elif isinstance(error_info, str):
        error_message = error_info

    logger.error(
        "[SFN_SEG] MarkFailed: video=%s segmentation=%s error=%s",
        video_id, segmentation_id, error_message,
    )

    from video_segmentation.video_utils import (
        update_segmentation_status,
        update_video_status,
    )

    try:
        if segmentation_id:
            await update_segmentation_status(
                session,
                segmentation_id,
                "failed",
                error_message=error_message,
            )
        if video_id:
            await update_video_status(
                session,
                video_id,
                "failed",
                error_message=error_message,
            )
        await session.commit()
    except Exception as exc:
        logger.error("[SFN_SEG] MarkFailed: failed to update DB: %s", exc)
        try:
            await session.rollback()
        except Exception:
            pass

    return SegmentationStepResult(
        status="failed",
        video_id=video_id,
        segmentation_id=segmentation_id,
        error=error_message,
        step_data=step_data,
    )
