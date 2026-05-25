"""
Step 5: Generate prompt review recommendations for new segments.

Refreshes segment data from DB (to pick up metadata/thumbnails from
the parallel step), then builds prompt-review recommendations.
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
    """Generate prompt review recommendations for created segments."""
    segmentation_id = step_data.get("segmentation_id")
    created_segment_ids = step_data.get("created_segment_ids", [])

    logger.info(
        "[SFN_SEG] PromptReview: video=%s segmentation=%s segments=%d",
        video_id, segmentation_id, len(created_segment_ids),
    )

    from db.repositories.video_segment_repository import VideoSegmentRepository
    from voice_pipeline.services.prompt_review_service import (
        PromptReviewRecommendationService,
        merge_prompt_review,
    )

    try:
        segment_repo = VideoSegmentRepository(session)
        segments_by_id = await segment_repo.get_by_segment_ids(created_segment_ids)
        refreshed_segments = [
            segments_by_id[sid]
            for sid in created_segment_ids
            if sid in segments_by_id
        ]

        existing_segments = await segment_repo.get_all_for_organization(organization_id)
        review_updates = await PromptReviewRecommendationService().build_review_updates(
            new_segments=refreshed_segments,
            existing_segments=existing_segments,
        )

        for segment in refreshed_segments:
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

        logger.info(
            "[SFN_SEG] PromptReview: completed for %d segments",
            len(refreshed_segments),
        )
    except Exception as exc:
        logger.warning("[SFN_SEG] PromptReview failed: %s", exc)

    return SegmentationStepResult(
        status="continue",
        video_id=video_id,
        segmentation_id=segmentation_id,
        step_data=step_data,
    )
