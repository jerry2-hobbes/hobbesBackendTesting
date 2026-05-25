"""
Step: MarkFailed

Dedicated error-handler step invoked by the Step Functions ``Catch``
block when any workflow step raises an unhandled exception or times out.

Unlike the other steps this one receives ``$.error_info`` injected by
Step Functions (containing ``Error`` and ``Cause`` fields).  Its sole
job is to mark the batch as ``failed`` in the database so it doesn't
remain stuck in an intermediate status.
"""

import logging
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from evals.workflow_steps.base import StepResult, load_batch

logger = logging.getLogger(__name__)


async def execute(
    *,
    session: AsyncSession,
    organization_id: str,
    batch_id: Optional[str],
    config: dict[str, Any],
    user_id: Optional[str],
    step_data: dict[str, Any],
) -> StepResult:
    """Mark the batch as failed using error info from Step Functions Catch."""
    # error_info is passed as a top-level Payload field by the MarkBatchFailed
    # state (see state_machine_definition.py), NOT nested inside step_data.
    # The Lambda handler forwards it via step_data for convenience, but we
    # also accept it directly from the event for robustness.
    error_info = step_data.get("error_info") or {}
    error_msg = error_info.get("Cause") or error_info.get("Error") or "Unknown error"

    if not batch_id:
        logger.error("MarkFailed: no batch_id — cannot mark batch as failed")
        return StepResult(
            status="failed",
            batch_id=None,
            error=f"MarkFailed: no batch_id. Original error: {error_msg}",
        )

    try:
        batch = await load_batch(session, batch_id, organization_id)
        batch.status = "failed"

        # Persist the error in aggregate_metrics for debugging
        batch.aggregate_metrics = {
            **(batch.aggregate_metrics or {}),
            "failure_error": error_msg[:2000],  # Truncate to avoid huge payloads
        }
        await session.commit()

        logger.info("MarkFailed: batch=%s marked as failed: %s", batch_id, error_msg[:200])
    except Exception as e:
        logger.exception("MarkFailed: failed to mark batch %s as failed: %s", batch_id, e)
        # Still return failed status so the state machine transitions to WorkflowFailed
        return StepResult(
            status="failed",
            batch_id=batch_id,
            error=f"MarkFailed handler error: {e}. Original: {error_msg}",
        )

    return StepResult(
        status="failed",
        batch_id=batch_id,
        error=error_msg,
    )
