"""
Step: ConcurrencyGuard

Enforces the one-active-workflow-per-org constraint.
Marks stale runs as failed and auto-cancels paused batches.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from evals.workflow_steps.base import StepResult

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
    """Run the concurrency guard — raises ConcurrencyConflictError on conflict."""
    if config.get("force"):
        logger.info("Force flag set — skipping concurrency guard for org %s", organization_id)
        return StepResult(status="continue", batch_id=batch_id, step_data=step_data)

    from evals.optimization_workflow_service import _concurrency_guard

    logger.info("ConcurrencyGuard: checking org=%s batch=%s", organization_id, batch_id)
    now = datetime.now(timezone.utc)
    await _concurrency_guard(
        session,
        organization_id=organization_id,
        now=now,
        exclude_batch_id=batch_id,
    )
    logger.info("ConcurrencyGuard: passed for org=%s", organization_id)

    return StepResult(
        status="continue",
        batch_id=batch_id,
        step_data=step_data,
    )
