"""
Step: RunExperiments

Executes batch simulation experiments against all selected datasets.

Supports a **continuation pattern** to work within the Lambda 15-minute
hard timeout.  Datasets that have already been completed (tracked via
``step_data["completed_datasets"]``) are skipped on re-entry.  Datasets
that fail permanently are also tracked (in ``step_data["failed_datasets"]``)
so they are not retried.  If the remaining datasets cannot all finish
within the time budget the step returns
``status="experiments_in_progress"`` so the Step Functions state machine
loops back and invokes the Lambda again for the next chunk.
"""

import logging
import os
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

# Leave 3 minutes of headroom before the Lambda 15-min hard limit so we
# can persist progress and return cleanly.  Overridable via env var for
# testing / tweaking without a redeploy.
_DEFAULT_TIME_BUDGET_SECONDS = 720  # 12 minutes


def _get_time_budget() -> int:
    raw = (os.getenv("RUN_EXPERIMENTS_TIME_BUDGET_SECONDS") or "").strip()
    if raw:
        try:
            return max(60, int(raw))
        except (TypeError, ValueError):
            pass
    return _DEFAULT_TIME_BUDGET_SECONDS


async def execute(
    *,
    session: AsyncSession,
    organization_id: str,
    batch_id: Optional[str],
    config: dict[str, Any],
    user_id: Optional[str],
    step_data: dict[str, Any],
) -> StepResult:
    """Run batch experiments for each dataset persona.

    Datasets are processed incrementally.  On each invocation only the
    *remaining* datasets (those not already in
    ``step_data["completed_datasets"]``) are run, bounded by a time
    budget.  When the budget is exhausted the step returns
    ``status="experiments_in_progress"`` so Step Functions can loop back.
    """
    if config.get("skip_baseline_scoring"):
        logger.info(
            "RunExperiments: skipping (skip_baseline_scoring=True) batch=%s org=%s",
            batch_id, organization_id,
        )
        return StepResult(status="continue", batch_id=batch_id, step_data=step_data)

    from evals.batch_eval_service import run_batch_experiments_core

    if not batch_id:
        raise ValueError("batch_id is required for RunExperiments step")

    await check_cancelled(session, batch_id)

    batch = await load_batch(session, batch_id, organization_id)
    batch.status = "running_experiments"
    await session.commit()

    invocation_start = time.monotonic()

    # ── Resolve parameters ────────────────────────────────────────────
    prompt_text = (
        getattr(batch, "prompt_text", None)
        or step_data.get("prompt_text")
        or config.get("_prompt_text")
    )
    prompt_name = step_data.get("prompt_name") or batch.prompt_name or config.get("_prompt_name")
    experiment_name = step_data.get("experiment_name") or config.get("experiment_name") or "workflow"
    dataset_names: list[str] = step_data.get("dataset_names") or batch.dataset_names or config.get("dataset_names") or []

    if not prompt_text:
        raise ValueError(
            f"RunExperiments: no prompt_text available for batch {batch_id} "
            f"(org={organization_id}). Expected batch.prompt_text to be set "
            f"by SelectAndPrepare."
        )

    # ── Continuation bookkeeping ──────────────────────────────────────
    already_completed: list[str] = list(step_data.get("completed_datasets") or [])
    already_failed: list[str] = list(step_data.get("failed_datasets") or [])
    already_done = set(already_completed) | set(already_failed)
    remaining = [ds for ds in dataset_names if ds not in already_done]

    cumulative_completed_count: int = step_data.get("completed_experiment_count", 0)
    cumulative_run_items: int = step_data.get("total_run_items", 0)
    cumulative_elapsed: float = step_data.get("step_timings", {}).get("running_experiments", 0.0)

    if not remaining:
        logger.info(
            "RunExperiments: all %d datasets already processed for batch=%s "
            "(%d completed, %d failed)",
            len(dataset_names), batch_id,
            len(already_completed), len(already_failed),
        )
        await mark_step_complete(session, batch, "running_experiments")
        return StepResult(
            status="continue",
            batch_id=batch_id,
            step_data={
                **step_data,
                "completed_experiment_count": cumulative_completed_count,
                "total_run_items": cumulative_run_items,
                "step_timings": {
                    **step_data.get("step_timings", {}),
                    "running_experiments": round(cumulative_elapsed, 2),
                },
            },
        )

    is_continuation = len(already_completed) > 0
    logger.info(
        "RunExperiments: %s for batch=%s org=%s — %d remaining of %d total datasets",
        "continuing" if is_continuation else "starting",
        batch_id, organization_id, len(remaining), len(dataset_names),
    )

    # ── Run experiments for remaining datasets ────────────────────────
    time_budget = _get_time_budget()

    all_run_items, completed_count = await run_batch_experiments_core(
        session=session,
        batch=batch,
        organization_id=organization_id,
        prompt_text=prompt_text,
        prompt_obj=None,
        prompt_name=prompt_name,
        experiment_name=experiment_name,
        max_turns=config.get("max_turns", 18),
        use_single_shot=config.get("use_single_shot", False),
        max_concurrency=config.get("max_concurrency", 8),
        user_id=user_id,
        run_custom_evaluators=config.get("run_custom_evaluators", True),
        is_workflow=True,
        dataset_subset=remaining,
        time_budget_seconds=time_budget,
    )

    invocation_elapsed = time.monotonic() - invocation_start

    # Determine which datasets completed/failed in this invocation
    newly_completed = [
        r.dataset_name for r in all_run_items if r.status == "completed"
    ]
    newly_failed = [
        r.dataset_name for r in all_run_items if r.status != "completed"
    ]
    all_completed = already_completed + newly_completed
    all_failed = already_failed + newly_failed
    all_done = set(all_completed) | set(all_failed)

    cumulative_completed_count += completed_count
    cumulative_run_items += len(all_run_items)
    cumulative_elapsed += invocation_elapsed

    still_remaining = [ds for ds in dataset_names if ds not in all_done]

    updated_step_data = {
        **step_data,
        "completed_datasets": all_completed,
        "failed_datasets": all_failed,
        "completed_experiment_count": cumulative_completed_count,
        "total_run_items": cumulative_run_items,
        "step_timings": {
            **step_data.get("step_timings", {}),
            "running_experiments": round(cumulative_elapsed, 2),
        },
    }

    if still_remaining:
        # More datasets to process — ask SFN to loop back
        logger.info(
            "RunExperiments: batch=%s finished %d datasets this invocation "
            "(%d/%d total), %d remaining — requesting continuation",
            batch_id, len(newly_completed),
            len(all_completed), len(dataset_names), len(still_remaining),
        )
        return StepResult(
            status="experiments_in_progress",
            batch_id=batch_id,
            step_data=updated_step_data,
        )

    # ── All datasets done ─────────────────────────────────────────────
    if cumulative_completed_count == 0:
        raise RuntimeError("All experiments failed — no completed runs")

    logger.info(
        "RunExperiments: batch=%s all %d/%d experiments completed in %.1fs (across %s invocation(s))",
        batch_id, cumulative_completed_count, len(dataset_names),
        cumulative_elapsed, len(already_completed) > 0 and "multiple" or "1",
    )

    await mark_step_complete(session, batch, "running_experiments")

    # Clean up continuation bookkeeping from step_data
    updated_step_data.pop("completed_datasets", None)
    updated_step_data.pop("failed_datasets", None)

    return StepResult(
        status="continue",
        batch_id=batch_id,
        step_data=updated_step_data,
    )
