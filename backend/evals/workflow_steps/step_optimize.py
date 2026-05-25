"""
Step: Optimize

Runs the PromptOptimizationPipeline to analyse scores and rewrite the prompt.
This is typically the longest-running step (default timeout 45 min in the
monolith; capped to Lambda's 15 min here — see migration plan for follow-up).
"""

import asyncio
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
    """Run the prompt optimization pipeline."""
    from prompt_optimizer.schemas.models import OptimizationConfig, OptimizationRunStatus
    from prompt_optimizer.pipeline import PromptOptimizationPipeline
    from evals.optimization_workflow_service import (
        _normalize_score_threshold,
        _retry_pipeline,
        _build_review_artifacts,
        _has_reviewable_changes,
        _has_no_change_result,
    )

    if not batch_id:
        raise ValueError("batch_id is required for Optimize step")

    await check_cancelled(session, batch_id)

    batch = await load_batch(session, batch_id, organization_id)
    batch.status = "optimizing"
    await session.commit()

    step_start = time.monotonic()

    logger.info("Optimize: starting for batch=%s org=%s", batch_id, organization_id)

    dataset_names = step_data.get("dataset_names") or config.get("dataset_names") or []

    skip_baseline = bool(config.get("skip_baseline_scoring"))

    opt_config = OptimizationConfig(
        organization_id=organization_id,
        optimization_intent=config.get("optimization_intent") or "score_driven",
        score_threshold=_normalize_score_threshold(
            config.get("_normalized_score_threshold", config.get("score_threshold", 60))
        ),
        max_changes=config.get("max_changes", 5),
        pause_before_apply=config.get("pause_before_apply", False),
        enable_ab_test=config.get("enable_ab_test", True),
        user_id=user_id,
        source_eval_batch_id=batch_id,
        select_criteria_keys=config.get("select_criteria_keys"),
        dataset_names=dataset_names,
        improvement_request=config.get("improvement_request"),
        verbatim_content=config.get("verbatim_content"),
        improvement_focus_summary=config.get("improvement_focus_summary"),
        unchanged_areas_summary=config.get("unchanged_areas_summary"),
        requested_change_style=config.get("requested_change_style"),
        planner_reasoning_summary=config.get("planner_reasoning_summary"),
        must_preserve=config.get("must_preserve"),
        target_section_rationales=config.get("target_section_rationales"),
        target_policy_prompt_names=config.get("target_policy_prompt_names"),
        base_prompt_version=config.get("base_version"),
        skip_trace_fetch=skip_baseline,
    )

    # Close the DB session before the long-running pipeline call — the
    # optimizer only makes OpenAI API calls and doesn't need the DB.
    # Keeping the connection open for 5-14 min causes it to go stale
    # (ConnectionDoesNotExistError / connection reset by peer).
    await session.close()

    async def _cancel_ck() -> None:
        # Cancellation check needs its own fresh session
        from evals.workflow_steps.base import get_db_session
        cancel_session = await get_db_session()
        try:
            await check_cancelled(cancel_session, batch_id)
        finally:
            await cancel_session.close()

    pipeline = PromptOptimizationPipeline()
    # In Lambda the timeout is governed by the function timeout (15 min max).
    # Use a slightly shorter application timeout so we can persist state
    # before Lambda hard-kills us.
    pipeline_timeout = min(config.get("pipeline_timeout", 2700), 840)
    try:
        opt_result = await asyncio.wait_for(
            _retry_pipeline(pipeline, opt_config, cancellation_check=_cancel_ck),
            timeout=pipeline_timeout,
        )
    except asyncio.TimeoutError:
        # Get a fresh session for error handling
        from evals.workflow_steps.base import get_db_session
        session = await get_db_session()
        try:
            batch = await load_batch(session, batch_id, organization_id)
            batch.status = "failed"
            batch.aggregate_metrics = {
                **(batch.aggregate_metrics or {}),
                "failure_error": f"Pipeline timed out after {pipeline_timeout}s",
            }
            await session.commit()
        finally:
            await session.close()
        raise RuntimeError(
            f"Optimization pipeline timed out after {pipeline_timeout}s"
        )

    if opt_result.status == OptimizationRunStatus.FAILED:
        # Original session is closed — get a fresh one to mark batch as failed
        from evals.workflow_steps.base import get_db_session as _get_session
        fail_session = await _get_session()
        try:
            fail_batch = await load_batch(fail_session, batch_id, organization_id)
            fail_batch.status = "failed"
            fail_batch.aggregate_metrics = {
                **(fail_batch.aggregate_metrics or {}),
                "failure_error": opt_result.error or "Optimization pipeline returned failed status",
            }
            await fail_session.commit()
        finally:
            await fail_session.close()
        raise RuntimeError(
            opt_result.error or "Optimization pipeline returned failed status"
        )

    elapsed = time.monotonic() - step_start

    # Get a fresh DB session after the long pipeline run
    from evals.workflow_steps.base import get_db_session
    session = await get_db_session()
    try:
        # Re-check cancellation before persisting outcome
        await check_cancelled(session, batch_id)

        # Reload batch to avoid stale-object issues
        batch = await load_batch(session, batch_id, organization_id)

        await mark_step_complete(session, batch, "optimizing")

        # Link optimization run
        batch.optimization_run_id = opt_result.run_id

        # Persist step timings
        all_timings = {**step_data.get("step_timings", {}), "optimizing": round(elapsed, 2)}
        batch.aggregate_metrics = {
            **(batch.aggregate_metrics or {}),
            "step_timings": all_timings,
        }

        # Store review artifacts if available
        if opt_result.feedback_output or opt_result.correction_output:
            workflow_config = dict(batch.workflow_config or {})
            workflow_config["_review_artifacts"] = _build_review_artifacts(opt_result)
            batch.workflow_config = workflow_config

        await session.commit()
    finally:
        await session.close()

    logger.info(
        "Optimize: batch=%s run_id=%s status=%s elapsed=%.1fs",
        batch_id, opt_result.run_id, opt_result.status.value, elapsed,
    )

    return StepResult(
        status="continue",
        batch_id=batch_id,
        step_data={
            **step_data,
            "optimization_run_id": opt_result.run_id,
            "prompt_name": opt_result.prompt_name,
            "new_prompt_version": opt_result.new_prompt_version,
            "has_reviewable_changes": _has_reviewable_changes(opt_result),
            "has_no_changes": _has_no_change_result(opt_result),
            "ab_test_result": (
                opt_result.ab_test_result.result
                if opt_result.ab_test_result
                else None
            ),
            "diff_summary": (
                opt_result.rewriter_output.diff_summary
                if opt_result.rewriter_output
                else None
            ),
            "step_timings": all_timings,
        },
    )
