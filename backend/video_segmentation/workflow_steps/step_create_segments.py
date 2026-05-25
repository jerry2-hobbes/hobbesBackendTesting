"""
Step 3: Create segment records in the database.

Takes the validated segment suggestions from step 2 and batch-inserts
them into the video_segments table.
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
    """Batch-insert segment records from validated suggestions."""
    segmentation_id = step_data.get("segmentation_id")
    suggested_segments = step_data.get("suggested_segments", [])
    video_title = step_data.get("video_title", "Video")

    logger.info(
        "[SFN_SEG] CreateSegments: video=%s segmentation=%s count=%d",
        video_id, segmentation_id, len(suggested_segments),
    )

    from db.repositories.video_segment_repository import VideoSegmentRepository
    from db.utils import is_connection_closed_error
    from video_segmentation.video_utils import build_segment_playlist_metadata

    video = await load_video(session, video_id)
    # Capture metadata before closing session to avoid DetachedInstanceError
    # if video_metadata were ever changed to a lazy-loaded relationship.
    video_metadata = video.video_metadata
    await session.close()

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
                **build_segment_playlist_metadata(video_metadata),
                **({"action_summary": segment["action_summary"]}
                   if segment.get("action_summary") else {}),
                **({"boundary_evidence": segment["boundary_evidence"]}
                   if segment.get("boundary_evidence") else {}),
            },
        }
        for index, segment in enumerate(suggested_segments)
    ]

    created_segment_ids = []
    batch_size = 50

    from video_segmentation.workflow_steps.base import get_db_session

    for batch_start in range(0, len(segments_data), batch_size):
        batch = segments_data[batch_start:batch_start + batch_size]
        for attempt in range(2):
            insert_session = await get_db_session()
            try:
                insert_repo = VideoSegmentRepository(insert_session)
                created = await insert_repo.create_segments_batch(batch)
                created_segment_ids.extend([str(s.id) for s in created])
                break
            except Exception as exc:
                if is_connection_closed_error(exc) and attempt == 0:
                    logger.warning(
                        "[SFN_SEG] Connection closed during batch insert (%d-%d), retrying...",
                        batch_start,
                        batch_start + len(batch) - 1,
                    )
                    continue
                raise
            finally:
                await insert_session.close()

    segmentation_name = f"{video_title} ({len(created_segment_ids)} segments)"

    # Split segment IDs into batches for Map-state fan-out in Step Functions.
    # Clips are heavier (ffmpeg trim) so use smaller batches; thumbnails are
    # lighter (single-frame extract) so larger batches are fine.  Metadata
    # batches send the full video to Gemini per Lambda, so keep each batch
    # small enough that a single invocation finishes well under the 15-minute
    # Lambda cap even on long videos.
    CLIP_BATCH_SIZE = 10
    THUMBNAIL_BATCH_SIZE = 25
    METADATA_BATCH_SIZE = 20

    clip_batches = [
        created_segment_ids[i:i + CLIP_BATCH_SIZE]
        for i in range(0, len(created_segment_ids), CLIP_BATCH_SIZE)
    ]
    thumbnail_batches = [
        created_segment_ids[i:i + THUMBNAIL_BATCH_SIZE]
        for i in range(0, len(created_segment_ids), THUMBNAIL_BATCH_SIZE)
    ]
    metadata_batches = [
        created_segment_ids[i:i + METADATA_BATCH_SIZE]
        for i in range(0, len(created_segment_ids), METADATA_BATCH_SIZE)
    ]

    logger.info(
        "[SFN_SEG] CreateSegments: created %d segments for segmentation %s "
        "(clip_batches=%d, thumbnail_batches=%d, metadata_batches=%d)",
        len(created_segment_ids), segmentation_id,
        len(clip_batches), len(thumbnail_batches), len(metadata_batches),
    )

    return SegmentationStepResult(
        status="continue",
        video_id=video_id,
        segmentation_id=segmentation_id,
        step_data={
            **step_data,
            "created_segment_ids": created_segment_ids,
            "segmentation_name": segmentation_name,
            "segment_batches_clips": clip_batches,
            "segment_batches_thumbnails": thumbnail_batches,
            "segment_batches_metadata": metadata_batches,
            # Remove bulky suggested_segments from state to save space
            "suggested_segments": [],
        },
    )
