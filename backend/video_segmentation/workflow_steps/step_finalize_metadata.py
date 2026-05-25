"""
Step 4c-finalize: Compute overview tour positions across all segments.

Runs once after every ``generate_metadata_batch`` invocation in the Map
state has finished.  The per-batch Lambdas persist label / description /
content_type / etc. to the DB, but cannot assign ``overview_position``
because that requires a coherent global ordering across every segment.

This step reads the persisted metadata back from the DB, asks Gemini for
an ordered subset suitable for an overview tour (text-only — no video
upload, very fast), and writes ``overview_position`` back to each
selected segment.

Failures are tolerated — overview positions are a nice-to-have, not a
correctness requirement.
"""

import asyncio
import logging
import os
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
    """Assign overview_position to segments that belong in the overview tour."""
    segmentation_id = step_data.get("segmentation_id")
    created_segment_ids = step_data.get("created_segment_ids", [])

    logger.info(
        "[SFN_SEG] FinalizeMetadata: video=%s segments=%d",
        video_id, len(created_segment_ids),
    )

    if not created_segment_ids:
        logger.warning("[SFN_SEG] FinalizeMetadata: no segment IDs, skipping")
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

    try:
        segment_repo = VideoSegmentRepository(session)
        segments_by_id = await segment_repo.get_by_segment_ids(created_segment_ids)
        # Preserve insertion order so the overview prompt sees chronological
        # segments (created_segment_ids are already in segment_order).
        segments = [segments_by_id[sid] for sid in created_segment_ids if sid in segments_by_id]

        if not segments:
            logger.warning("[SFN_SEG] FinalizeMetadata: no segments found, skipping")
            return SegmentationStepResult(
                status="continue",
                video_id=video_id,
                segmentation_id=segmentation_id,
                step_data=step_data,
            )

        summary_rows = [
            {
                "segment_id": str(seg.id),
                "label": seg.label or "",
                "description": seg.description or "",
                "content_type": seg.content_type or "",
                "start_time": seg.start_time_seconds,
                "end_time": seg.end_time_seconds,
            }
            for seg in segments
        ]

        gemini_service = GeminiMetadataService()
        overview_positions_raw = await gemini_service.compute_overview_positions(summary_rows)

        if not overview_positions_raw:
            logger.info(
                "[SFN_SEG] FinalizeMetadata: no overview positions returned by Gemini"
            )
            return SegmentationStepResult(
                status="continue",
                video_id=video_id,
                segmentation_id=segmentation_id,
                step_data=step_data,
            )

        # Deduplicate / normalize positions by sorting by Gemini's suggested
        # position and reassigning sequential 1-indexed positions.  Matches the
        # legacy behaviour of ``_generate_metadata_for_segments``.
        segments_with_positions = []
        for seg in segments:
            pos = overview_positions_raw.get(str(seg.id))
            if pos is not None:
                segments_with_positions.append((seg, pos))
        segments_with_positions.sort(key=lambda x: x[1])

        position_map: dict[str, int] = {}
        for i, (seg, _) in enumerate(segments_with_positions):
            position_map[str(seg.id)] = i + 1

        logger.info(
            "[SFN_SEG] FinalizeMetadata: overview tour has %d segments",
            len(position_map),
        )

        max_concurrent_writes = int(
            os.getenv("SEGMENT_METADATA_MAX_CONCURRENT_DB_WRITES", "10")
        )
        write_semaphore = asyncio.Semaphore(max(1, max_concurrent_writes))

        async def _write_position(segment, pos: int) -> None:
            async with write_semaphore:
                for attempt in range(2):
                    try:
                        async with get_postgres_session() as update_session:
                            update_repo = VideoSegmentRepository(update_session)
                            await update_repo.update_segment(
                                segment_id=segment.id,
                                overview_position=pos,
                            )
                            await update_session.commit()
                        return
                    except Exception as db_err:
                        if attempt == 0 and is_connection_closed_error(db_err):
                            logger.warning(
                                "[SFN_SEG] Connection closed during overview position update for %s, retrying...",
                                segment.id,
                            )
                            continue
                        logger.error(
                            "[SFN_SEG] Failed to persist overview position for segment %s: %s",
                            segment.id, db_err, exc_info=True,
                        )
                        return

        await asyncio.gather(
            *(_write_position(seg, pos) for seg, pos in
              [(s, position_map[str(s.id)]) for s in segments if str(s.id) in position_map])
        )

        logger.info("[SFN_SEG] FinalizeMetadata: completed")
    except Exception as exc:
        logger.warning("[SFN_SEG] FinalizeMetadata failed: %s", exc, exc_info=True)

    return SegmentationStepResult(
        status="continue",
        video_id=video_id,
        segmentation_id=segmentation_id,
        step_data=step_data,
    )
