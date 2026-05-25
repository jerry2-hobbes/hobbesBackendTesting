"""
AWS Lambda handler for video segmentation workflow steps.

This is the single entry point for all segmentation step Lambda invocations.
The Step Functions state machine passes a ``step`` field in the event
to dispatch to the correct step module.

Event schema
------------
{
    "step": "validate_video" | "suggest_segments" | "create_segments" | ...
    "organization_id": "uuid",
    "video_id": "uuid | null",
    "config": { ... },
    "user_id": "uuid | null",
    "step_data": { ... }          # accumulated data from prior steps
}
"""

import asyncio
import logging
import os
import sys

# Ensure the backend package root is on sys.path so that imports like
# ``from video_segmentation.workflow_steps.base import ...`` resolve correctly
# when running inside a Lambda container image.
_BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

logger = logging.getLogger(__name__)
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))

# Cold-start secrets loading — shared with the optimization workflow handler.
from lambda_handlers.shared_secrets import load_secrets as _load_secrets


# Step registry — maps step names to their execute functions.
_STEP_REGISTRY: dict = {}


def _load_registry() -> dict:
    """Lazily import step modules to keep cold-start fast for unused steps."""
    if _STEP_REGISTRY:
        return _STEP_REGISTRY

    from video_segmentation.workflow_steps.step_validate_video import execute as validate_video
    from video_segmentation.workflow_steps.step_suggest_segments import execute as suggest_segments
    from video_segmentation.workflow_steps.step_create_segments import execute as create_segments
    from video_segmentation.workflow_steps.step_generate_thumbnails import execute as generate_thumbnails
    from video_segmentation.workflow_steps.step_generate_clips import execute as generate_clips
    from video_segmentation.workflow_steps.step_generate_metadata import execute as generate_metadata
    from video_segmentation.workflow_steps.step_generate_metadata_batch import execute as generate_metadata_batch
    from video_segmentation.workflow_steps.step_finalize_metadata import execute as finalize_metadata
    from video_segmentation.workflow_steps.step_generate_dom_segments import execute as generate_dom_segments
    from video_segmentation.workflow_steps.step_generate_clip_batch import execute as generate_clip_batch
    from video_segmentation.workflow_steps.step_generate_thumbnail_batch import execute as generate_thumbnail_batch
    from video_segmentation.workflow_steps.step_prompt_review import execute as prompt_review
    from video_segmentation.workflow_steps.step_mark_completed import execute as mark_completed
    from video_segmentation.workflow_steps.step_mark_failed import execute as mark_segmentation_failed

    _STEP_REGISTRY.update({
        "validate_video": validate_video,
        "suggest_segments": suggest_segments,
        "create_segments": create_segments,
        "generate_thumbnails": generate_thumbnails,
        "generate_clips": generate_clips,
        "generate_clip_batch": generate_clip_batch,
        "generate_thumbnail_batch": generate_thumbnail_batch,
        "generate_metadata": generate_metadata,
        "generate_metadata_batch": generate_metadata_batch,
        "finalize_metadata": finalize_metadata,
        "generate_dom_segments": generate_dom_segments,
        "prompt_review": prompt_review,
        "mark_completed": mark_completed,
        "mark_segmentation_failed": mark_segmentation_failed,
    })
    return _STEP_REGISTRY


def lambda_handler(event: dict, context) -> dict:
    """
    AWS Lambda entry point.

    Dispatches to the appropriate segmentation step based on ``event["step"]``.
    Returns a dict that Step Functions merges into the execution state.
    """
    import time

    _load_secrets()

    step_name = event.get("step")
    if not step_name:
        logger.error("Missing required 'step' field in event payload")
        return {
            "status": "failed",
            "error": "Missing required 'step' field in event",
        }

    registry = _load_registry()
    step_fn = registry.get(step_name)
    if not step_fn:
        logger.error("Unknown segmentation step '%s' requested. Valid steps: %s", step_name, list(registry.keys()))
        return {
            "status": "failed",
            "error": f"Unknown step: {step_name}. Valid steps: {list(registry.keys())}",
        }

    logger.info(
        "[SegmentationWorkflow] Starting step=%s org=%s video=%s user=%s",
        step_name,
        event.get("organization_id"),
        event.get("video_id"),
        event.get("user_id"),
    )
    step_data = event.get("step_data")
    if isinstance(step_data, dict) and step_data:
        logger.info("[SegmentationWorkflow] step=%s incoming step_data keys: %s", step_name, list(step_data.keys()))

    # Reset the global DB state before each invocation — asyncio.run()
    # creates a new event loop each time, so any asyncpg connection pool
    # from a previous warm-start invocation is bound to a dead loop.
    from db.database_service import database_service
    was_connected = database_service._connected
    if database_service._database is not None:
        database_service._database.engine = None
        database_service._database.session_factory = None
    database_service._connected = False
    logger.info("[SegmentationWorkflow] step=%s DB state reset (was_connected=%s)", step_name, was_connected)

    from video_segmentation.workflow_steps.base import run_step_with_session

    start_time = time.time()
    result = asyncio.run(run_step_with_session(step_fn, event))
    elapsed = time.time() - start_time

    logger.info(
        "[SegmentationWorkflow] Completed step=%s status=%s duration=%.2fs org=%s video=%s",
        step_name,
        result.get("status"),
        elapsed,
        event.get("organization_id"),
        event.get("video_id"),
    )
    if result.get("status") == "failed":
        logger.error("[SegmentationWorkflow] step=%s failed with error: %s", step_name, result.get("error"))
    return result
