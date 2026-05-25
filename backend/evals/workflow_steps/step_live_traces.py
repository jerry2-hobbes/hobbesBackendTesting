"""
Step: LiveTracesOptimize

Handles the ``live_traces`` workflow mode — fetches production traces and
runs the optimizer pipeline directly (no batch simulation).
"""

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from evals.workflow_steps.base import (
    StepResult,
    check_cancelled,
    load_batch,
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
    """Fetch live traces and run the optimization pipeline."""
    from db.models.eval_dataset import EvalSimulationBatch
    from prompt_optimizer.schemas.models import OptimizationConfig, OptimizationRunStatus
    from prompt_optimizer.pipeline import PromptOptimizationPipeline
    from evals.optimization_workflow_service import (
        _normalize_score_threshold,
        _retry_pipeline,
        _build_review_artifacts,
        _has_reviewable_changes,
        _has_no_change_result,
    )

    step_start = time.monotonic()

    logger.info("LiveTracesOptimize: starting for org=%s batch=%s", organization_id, batch_id)

    # ── Create or reuse batch ─────────────────────────────────────────
    if batch_id:
        batch = await load_batch(session, batch_id, organization_id)
    else:
        batch = EvalSimulationBatch(
            organization_id=organization_id,
            name=f"live-traces-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}",
            prompt_name=config.get("_prompt_name", ""),
            dataset_names=[],
            status="fetching_traces",
            workflow_config={k: v for k, v in config.items() if not k.startswith("_")},
            created_by_user_id=user_id,
        )
        session.add(batch)
        await session.flush()
        batch_id = str(batch.id)

    batch.status = "fetching_traces"
    await session.commit()

    # Parse optional date overrides
    since_date = config.get("override_since_date")
    until_date = config.get("override_until_date")
    if isinstance(since_date, str):
        since_date = datetime.fromisoformat(since_date)
    if isinstance(until_date, str):
        until_date = datetime.fromisoformat(until_date)

    opt_config = OptimizationConfig(
        organization_id=organization_id,
        optimization_intent=config.get("optimization_intent") or "score_driven",
        since_date=since_date,
        until_date=until_date,
        max_traces=config.get("max_traces", 500),
        score_threshold=_normalize_score_threshold(
            config.get("_normalized_score_threshold", config.get("score_threshold", 60))
        ),
        max_changes=config.get("max_changes", 5),
        enable_ab_test=config.get("enable_ab_test", True),
        user_id=user_id,
        qualification_filter=config.get("qualification_filter", False),
        trace_quality_filter=config.get("trace_quality_filter"),
        select_criteria_keys=config.get("select_criteria_keys"),
        langfuse_tags=config.get("langfuse_tags"),
        improvement_request=config.get("improvement_request"),
        verbatim_content=config.get("verbatim_content"),
        improvement_focus_summary=config.get("improvement_focus_summary"),
        unchanged_areas_summary=config.get("unchanged_areas_summary"),
        requested_change_style=config.get("requested_change_style"),
        planner_reasoning_summary=config.get("planner_reasoning_summary"),
        must_preserve=config.get("must_preserve"),
        target_section_rationales=config.get("target_section_rationales"),
        target_policy_prompt_names=config.get("target_policy_prompt_names"),
        pause_before_apply=config.get("pause_before_apply", False),
        base_prompt_version=config.get("base_version"),
        # Smart trace selection
        min_session_turns=config.get("min_session_turns", 0),
        exclude_errored=config.get("exclude_errored", False),
        max_traces_per_day=config.get("max_traces_per_day", 0),
    )

    fetch_elapsed = time.monotonic() - step_start

    # ── Run optimizer ─────────────────────────────────────────────────
    await check_cancelled(session, batch_id)

    batch = await load_batch(session, batch_id, organization_id)
    batch.status = "optimizing"
    await session.commit()

    # Close the DB session before the long-running pipeline call — the
    # optimizer only makes OpenAI API calls and doesn't need the DB.
    # Keeping the connection open for 5-14 min causes it to go stale
    # (ConnectionDoesNotExistError / connection reset by peer).
    await session.close()

    opt_start = time.monotonic()

    async def _cancel_ck() -> None:
        # Cancellation check needs its own fresh session
        from evals.workflow_steps.base import get_db_session
        cancel_session = await get_db_session()
        try:
            await check_cancelled(cancel_session, batch_id)
        finally:
            await cancel_session.close()

    pipeline = PromptOptimizationPipeline()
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
            f"Live-traces pipeline timed out after {pipeline_timeout}s"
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

    opt_elapsed = time.monotonic() - opt_start

    # Get a fresh DB session after the long pipeline run
    from evals.workflow_steps.base import get_db_session
    session = await get_db_session()
    try:
        # Re-check cancellation before writing outcome
        await check_cancelled(session, batch_id)

        batch = await load_batch(session, batch_id, organization_id)
        batch.optimization_run_id = opt_result.run_id

        step_timings = {
            "fetching_traces": round(fetch_elapsed, 2),
            "optimizing": round(opt_elapsed, 2),
        }
        batch.aggregate_metrics = {
            **(batch.aggregate_metrics or {}),
            "step_timings": step_timings,
        }

        if opt_result.feedback_output or opt_result.correction_output:
            workflow_config = dict(batch.workflow_config or {})
            workflow_config["_review_artifacts"] = _build_review_artifacts(opt_result)
            batch.workflow_config = workflow_config

        await session.commit()
    finally:
        await session.close()

    logger.info(
        "LiveTracesOptimize: batch=%s run_id=%s elapsed=%.1fs",
        batch_id, opt_result.run_id, fetch_elapsed + opt_elapsed,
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
            "step_timings": step_timings,
        },
    )
