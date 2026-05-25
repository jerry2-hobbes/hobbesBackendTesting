"""
Step: PollScores

Runs custom evaluator scoring for completed batch experiments.
"""

import logging
import time
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from evals.workflow_steps.base import (
    StepResult,
    check_cancelled,
    load_batch,
    mark_step_complete,
)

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
    """Run custom evaluation scores on completed experiments."""
    if config.get("skip_baseline_scoring"):
        logger.info(
            "PollScores: skipping (skip_baseline_scoring=True) batch=%s org=%s",
            batch_id, organization_id,
        )
        return StepResult(status="continue", batch_id=batch_id, step_data=step_data)

    from evals.batch_eval_service import poll_batch_scores_core

    if not batch_id:
        raise ValueError("batch_id is required for PollScores step")

    await check_cancelled(session, batch_id)

    batch = await load_batch(session, batch_id, organization_id)
    batch.status = "scoring"
    await session.commit()

    step_start = time.monotonic()

    logger.info("PollScores: custom scoring starting for batch=%s org=%s", batch_id, organization_id)

    score_result = await poll_batch_scores_core(
        session=session,
        batch=batch,
        organization_id=organization_id,
        max_wait_seconds=config.get("max_wait_seconds", 180),
        run_custom_evaluators=config.get("run_custom_evaluators", True),
        is_workflow=True,
    )

    elapsed = time.monotonic() - step_start
    logger.info(
        "PollScores: batch=%s custom-scored %s/%s items in %.1fs",
        batch_id,
        score_result.get("scored_items", 0),
        score_result.get("total_items", 0),
        elapsed,
    )

    await mark_step_complete(session, batch, "polling_scores")

    if config.get("run_knowledge_gap_analysis", False):
        try:
            from evals.knowledge_gap_dispatch import maybe_trigger_simulation_kg_analysis

            await maybe_trigger_simulation_kg_analysis(
                session=session,
                batch=batch,
                user_id=user_id,
                bypass_status_check=True,
            )
        except Exception:
            logger.exception(
                "PollScores: KG auto-trigger failed for workflow batch %s; workflow continues",
                batch_id,
            )

    return StepResult(
        status="continue",
        batch_id=batch_id,
        step_data={
            **step_data,
            "score_result": score_result,
            "step_timings": {
                **step_data.get("step_timings", {}),
                "polling_scores": round(elapsed, 2),
            },
        },
    )
