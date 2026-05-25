"""
Base utilities for asset extraction workflow steps.

Provides DB session management and the standard ExtractionStepResult type
that all steps return.  Mirrors the pattern in
video_segmentation/workflow_steps/base.py.
"""

import logging
from dataclasses import dataclass, field, asdict
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


@dataclass
class ExtractionStepResult:
    """Standard return type for every extraction workflow step."""

    status: str  # "continue", "complete", "failed"
    interviewer_id: Optional[str] = None
    step_data: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    # Per-file extraction results (used by extract_asset step)
    extracted_content: Optional[dict[str, Any]] = None
    facets: Optional[dict[str, Any]] = None
    asset_info: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


async def get_db_session() -> AsyncSession:
    """Create a standalone async DB session for a Lambda invocation."""
    from db.database_service import database_service

    logger.info("[ExtractionWorkflow] Establishing DB connection...")
    await database_service._ensure_connected()
    logger.info("[ExtractionWorkflow] DB connection established, creating session")
    session_factory = database_service.database.get_session_factory()
    return session_factory()


def _merge_context(event: dict[str, Any], step_result: dict[str, Any]) -> dict[str, Any]:
    """Merge the original execution context into the step result.

    Step Functions replaces the entire execution state with the Lambda
    response (``ResultPath: "$"``).  We must echo back
    ``organization_id``, ``interviewer_id``, and ``user_id`` so that
    subsequent states can reference them in their ``Payload``.
    """
    return {
        **step_result,
        "organization_id": event.get("organization_id"),
        "interviewer_id": event.get("interviewer_id"),
        "user_id": event.get("user_id"),
    }


async def run_step_with_session(step_fn, event: dict[str, Any]) -> dict[str, Any]:
    """
    Wrapper that creates a DB session, runs a step function, and handles errors.

    This is the standard entry point called by the Lambda handler for each step.
    It handles DB session lifecycle and maps exceptions to ExtractionStepResult.

    The returned dict always includes the original execution context
    (``organization_id``, ``interviewer_id``, ``user_id``) so that
    Step Functions preserves them across state transitions.
    """
    session = await get_db_session()
    step_name = event.get("step", "unknown")
    try:
        step_data = dict(event.get("step_data") or {})
        if "error_info" in event:
            step_data["error_info"] = event["error_info"]

        logger.info(
            "[ExtractionWorkflow] Invoking step function '%s' for org=%s interviewer=%s",
            step_name, event.get("organization_id"), event.get("interviewer_id"),
        )
        result = await step_fn(
            session=session,
            organization_id=event["organization_id"],
            interviewer_id=event.get("interviewer_id"),
            user_id=event.get("user_id"),
            step_data=step_data,
        )

        logger.info(
            "[ExtractionWorkflow] Step '%s' returned status=%s",
            step_name, result.status,
        )
        return _merge_context(event, result.to_dict())

    except Exception as e:
        logger.error(
            "[ExtractionWorkflow] Step '%s' raised exception for org=%s interviewer=%s: %s",
            step_name, event.get("organization_id"), event.get("interviewer_id"), e,
            exc_info=True,
        )
        preserved_step_data = dict(event.get("step_data") or {})
        return _merge_context(event, ExtractionStepResult(
            status="failed",
            interviewer_id=event.get("interviewer_id"),
            error=str(e),
            step_data=preserved_step_data,
        ).to_dict())

    finally:
        logger.info("[ExtractionWorkflow] Closing DB session for step '%s'", step_name)
        await session.close()
