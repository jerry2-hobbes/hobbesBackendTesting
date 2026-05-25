"""
Step 1: Validate video and create segmentation record.

Loads the video from DB, verifies it's ready for segmentation,
obtains the video URL, and creates a segmentation record with
status=processing.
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
    """Validate video exists and is ready, create segmentation record."""
    if not video_id:
        return SegmentationStepResult(
            status="failed",
            error="video_id is required",
        )

    logger.info("[SFN_SEG] ValidateVideo: video=%s org=%s", video_id, organization_id)

    from db.repositories.video_segmentation_repository import VideoSegmentationRepository
    from video_segmentation.video_utils import (
        get_video_url_for_processing,
        update_video_status,
    )

    video = await load_video(session, video_id)

    if str(video.organization_id) != organization_id:
        return SegmentationStepResult(
            status="failed",
            video_id=video_id,
            error=f"Video {video_id} does not belong to org {organization_id}",
        )

    video_url = get_video_url_for_processing(video)
    if not video_url:
        await update_video_status(
            session, video_id, "failed",
            error_message="Could not get video URL for processing",
        )
        await session.commit()
        return SegmentationStepResult(
            status="failed",
            video_id=video_id,
            error="Could not get video URL for processing",
        )

    video_title = video.title or video.original_filename or "Video"

    segmentation_repo = VideoSegmentationRepository(session)
    segmentation = await segmentation_repo.create_segmentation(
        organization_video_id=video_id,
        name=f"{video_title} (processing...)",
        segmentation_type="auto",
        status="processing",
    )
    await session.commit()

    logger.info(
        "[SFN_SEG] ValidateVideo: created segmentation %s for video %s",
        segmentation.id, video_id,
    )

    return SegmentationStepResult(
        status="continue",
        video_id=video_id,
        segmentation_id=str(segmentation.id),
        step_data={
            **step_data,
            "segmentation_id": str(segmentation.id),
            "video_url": video_url,
            "video_title": video_title,
            "has_dom_recording": bool(
                video.source_dom_recording_path or video.source_dom_recording_url
            ),
            "video_metadata": _safe_serialize_metadata(video.video_metadata),
        },
    )


def _safe_serialize_metadata(metadata: Any) -> dict:
    """Extract only JSON-serializable fields from video_metadata."""
    if not metadata or not isinstance(metadata, dict):
        return {}
    safe = {}
    for key in (
        "recording_source",
        "source_action_timeline_path",
        "narration_audio_url",
        "recording_timing",
    ):
        if key in metadata:
            safe[key] = metadata[key]
    return safe
