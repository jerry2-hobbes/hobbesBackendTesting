"""
Base utilities for video segmentation workflow steps.

Provides DB session management, video loading, and the standard
SegmentationStepResult type that all steps return.
"""

import logging
from dataclasses import dataclass, field, asdict
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


@dataclass
class SegmentationStepResult:
    """Standard return type for every segmentation workflow step."""

    status: str  # "continue", "complete", "failed"
    video_id: Optional[str] = None
    segmentation_id: Optional[str] = None
    step_data: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


async def get_db_session() -> AsyncSession:
    """Create a standalone async DB session for a Lambda invocation."""
    from db.database_service import database_service

    logger.info("[SegmentationWorkflow] Establishing DB connection...")
    await database_service._ensure_connected()
    logger.info("[SegmentationWorkflow] DB connection established, creating session")
    session_factory = database_service.database.get_session_factory()
    return session_factory()


async def load_video(session: AsyncSession, video_id: str):
    """Load an OrganizationVideo by ID, or raise ValueError."""
    from db.repositories.organization_video_repository import OrganizationVideoRepository

    repo = OrganizationVideoRepository(session)
    video = await repo.get_by_id(video_id)
    if not video:
        raise ValueError(f"Video {video_id} not found")
    return video


def _merge_context(event: dict[str, Any], step_result: dict[str, Any]) -> dict[str, Any]:
    """Merge the original execution context into the step result.

    Step Functions replaces the entire execution state with the Lambda
    response (``ResultPath: "$"``).  We must echo back
    ``organization_id``, ``config``, ``video_id``, and ``user_id`` so
    that subsequent states can reference them in their ``Payload``.
    """
    return {
        **step_result,
        "organization_id": event.get("organization_id"),
        "video_id": event.get("video_id"),
        "config": event.get("config", {}),
        "user_id": event.get("user_id"),
    }


async def run_step_with_session(step_fn, event: dict[str, Any]) -> dict[str, Any]:
    """
    Wrapper that creates a DB session, runs a step function, and handles errors.

    This is the standard entry point called by the Lambda handler for each step.
    It handles DB session lifecycle and maps exceptions to SegmentationStepResult.

    The returned dict always includes the original execution context
    (``organization_id``, ``video_id``, ``config``, ``user_id``) so that
    Step Functions preserves them across state transitions.
    """
    session = await get_db_session()
    step_name = event.get("step", "unknown")
    try:
        step_data = dict(event.get("step_data") or {})
        if "error_info" in event:
            step_data["error_info"] = event["error_info"]
        # Ensure segmentation_id is in step_data even if a previous
        # step forgot to propagate it.  The top-level event field is
        # set by the state-machine ResultSelector.
        if "segmentation_id" not in step_data and event.get("segmentation_id"):
            step_data["segmentation_id"] = event["segmentation_id"]

        logger.info(
            "[SegmentationWorkflow] Invoking step function '%s' for org=%s video=%s",
            step_name, event.get("organization_id"), event.get("video_id"),
        )
        result = await step_fn(
            session=session,
            organization_id=event["organization_id"],
            video_id=event.get("video_id"),
            config=event.get("config", {}),
            user_id=event.get("user_id"),
            step_data=step_data,
        )

        logger.info(
            "[SegmentationWorkflow] Step '%s' returned status=%s",
            step_name, result.status,
        )

        # Make sure step_data always carries segmentation_id forward,
        # even when a step returns status=failed with empty step_data.
        result_dict = result.to_dict()
        result_step_data = result_dict.get("step_data") or {}
        if "segmentation_id" not in result_step_data and step_data.get("segmentation_id"):
            result_step_data["segmentation_id"] = step_data["segmentation_id"]
            result_dict["step_data"] = result_step_data

        return _merge_context(event, result_dict)

    except Exception as e:
        logger.error(
            "[SegmentationWorkflow] Step '%s' raised exception for org=%s video=%s: %s",
            step_name, event.get("organization_id"), event.get("video_id"), e,
            exc_info=True,
        )
        # Preserve the incoming step_data so that segmentation_id and
        # other context survives to the error handler.
        preserved_step_data = dict(event.get("step_data") or {})
        return _merge_context(event, SegmentationStepResult(
            status="failed",
            video_id=event.get("video_id"),
            segmentation_id=preserved_step_data.get("segmentation_id") or event.get("segmentation_id"),
            error=str(e),
            step_data=preserved_step_data,
        ).to_dict())

    finally:
        logger.info("[SegmentationWorkflow] Closing DB session for step '%s'", step_name)
        await session.close()
