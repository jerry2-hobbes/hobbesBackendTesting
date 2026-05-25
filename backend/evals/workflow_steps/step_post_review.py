"""
Step: PostReview

Handles the three post-review actions that can follow an ``awaiting_review``
or ``scores_ready`` pause:

* ``generate_changes`` — run the optimizer in targeted-revision mode
* ``run_scores``       — run preview experiments + custom scoring
* ``save`` / ``run_ab_test`` — apply the reviewed prompt (with optional A/B)

Each action is a separate Step Functions execution started by the router's
``apply_reviewed_prompt`` endpoint.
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
    """Dispatch to the correct post-review action."""
    if not batch_id:
        raise ValueError("batch_id is required for PostReview step")

    batch = await load_batch(session, batch_id, organization_id)
    existing_workflow_config = dict(batch.workflow_config or {})
    post_review_action = existing_workflow_config.get("_post_review_action")
    entrypoint = config.get("_entrypoint")

    # ── generate_changes (initial pass — no approved prompt yet) ──────
    is_initial_generate_changes = (
        entrypoint == "generate_changes"
        and post_review_action is None
        and batch.status in {"pending", "generating_changes"}
        and not existing_workflow_config.get("_approved_prompt_text")
    )

    if is_initial_generate_changes or post_review_action == "generate_changes":
        return await _generate_changes(
            session=session,
            batch=batch,
            batch_id=batch_id,
            organization_id=organization_id,
            config=config,
            user_id=user_id,
            step_data=step_data,
        )

    # ── run_scores — preview experiments + scoring ────────────────────
    if post_review_action == "run_scores" or batch.status == "running_preview_experiments":
        return await _run_scores(
            session=session,
            batch=batch,
            batch_id=batch_id,
            organization_id=organization_id,
            config=config,
            user_id=user_id,
            step_data=step_data,
        )

    # ── save / run_ab_test — apply the reviewed prompt ────────────────
    should_apply = (
        batch.status == "applying_changes"
        or post_review_action in {"save", "run_ab_test"}
        or (
            post_review_action is None
            and existing_workflow_config.get("_approved_prompt_text")
        )
    )
    if should_apply:
        return await _apply_prompt(
            session=session,
            batch=batch,
            batch_id=batch_id,
            organization_id=organization_id,
            user_id=user_id,
            step_data=step_data,
        )

    raise ValueError(
        f"PostReview: no matching action for batch {batch_id} "
        f"(status={batch.status}, action={post_review_action}, entrypoint={entrypoint})"
    )


# ── Sub-actions ──────────────────────────────────────────────────────────


async def _generate_changes(
    *,
    session: AsyncSession,
    batch,
    batch_id: str,
    organization_id: str,
    config: dict[str, Any],
    user_id: Optional[str],
    step_data: dict[str, Any],
) -> StepResult:
    """Run optimizer in targeted-revision mode to generate prompt changes."""
    from prompt_optimizer.schemas.models import OptimizationConfig, OptimizationRunStatus
    from prompt_optimizer.pipeline import PromptOptimizationPipeline
    from evals.optimization_workflow_service import (
        _normalize_score_threshold,
        _retry_pipeline,
        _build_review_artifacts,
        _has_reviewable_changes,
        _has_no_change_result,
    )

    await check_cancelled(session, batch_id)

    logger.info("PostReview _generate_changes: starting for batch=%s org=%s", batch_id, organization_id)
    batch.status = "generating_changes"
    await session.commit()

    opt_config = OptimizationConfig(
        organization_id=organization_id,
        optimization_intent="targeted_revision",
        score_threshold=_normalize_score_threshold(
            config.get("_normalized_score_threshold", config.get("score_threshold", 60))
        ),
        max_changes=config.get("max_changes", 5),
        enable_ab_test=config.get("enable_ab_test", True),
        user_id=user_id,
        improvement_request=config.get("improvement_request"),
        verbatim_content=config.get("verbatim_content"),
        improvement_focus_summary=config.get("improvement_focus_summary"),
        unchanged_areas_summary=config.get("unchanged_areas_summary"),
        requested_change_style=config.get("requested_change_style"),
        planner_reasoning_summary=config.get("planner_reasoning_summary"),
        must_preserve=config.get("must_preserve"),
        target_section_rationales=config.get("target_section_rationales"),
        target_policy_prompt_names=config.get("target_policy_prompt_names"),
        pause_before_apply=True,
        existing_run_id=(
            str(batch.optimization_run_id) if batch.optimization_run_id else None
        ),
        skip_trace_fetch=True,
        base_prompt_version=config.get("base_version"),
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
                "failure_error": f"generate_changes pipeline timed out after {pipeline_timeout}s",
            }
            await session.commit()
        finally:
            await session.close()
        raise RuntimeError(
            f"generate_changes pipeline timed out after {pipeline_timeout}s"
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

    # Get a fresh DB session after the long pipeline run
    from evals.workflow_steps.base import get_db_session
    session = await get_db_session()
    try:
        await check_cancelled(session, batch_id)
        batch = await load_batch(session, batch_id, organization_id)

        batch.optimization_run_id = opt_result.run_id

        existing_workflow_config = dict(batch.workflow_config or {})
        if opt_result.feedback_output or opt_result.correction_output:
            existing_workflow_config["_review_artifacts"] = _build_review_artifacts(opt_result)
            batch.workflow_config = existing_workflow_config

        if opt_result.rewriter_output and _has_reviewable_changes(opt_result):
            batch.status = "awaiting_review"
        elif _has_no_change_result(opt_result):
            batch.status = "workflow_complete_no_changes"
        else:
            batch.status = "workflow_complete"

        await session.commit()
    finally:
        await session.close()

    return StepResult(
        status="awaiting_review" if batch.status == "awaiting_review" else "complete",
        batch_id=batch_id,
        step_data={
            **step_data,
            "optimization_run_id": opt_result.run_id,
            "final_status": batch.status,
        },
    )


async def _run_scores(
    *,
    session: AsyncSession,
    batch,
    batch_id: str,
    organization_id: str,
    config: dict[str, Any],
    user_id: Optional[str],
    step_data: dict[str, Any],
) -> StepResult:
    """Run preview experiments and score them."""
    from evals.batch_eval_service import (
        run_batch_experiments_core,
        poll_batch_scores_core,
    )

    workflow_config = dict(batch.workflow_config or {})
    review_artifacts = workflow_config.get("_review_artifacts") or {}
    approved_prompt = (
        workflow_config.get("_approved_prompt_text")
        or review_artifacts.get("updated_prompt")
    )
    if not approved_prompt:
        raise ValueError("No reviewed prompt text available for simulations and scoring")

    # Discover datasets
    dataset_names = list(
        batch.dataset_names or workflow_config.get("dataset_names") or []
    )
    if not dataset_names and workflow_config.get("auto_discover_datasets", False):
        from prompt_optimizer.services.ab_test_service import ABTestService

        ab_svc = ABTestService()
        discovered = await ab_svc._find_org_datasets(organization_id)
        dataset_names = [item.dataset_name for item in (discovered or [])]

    if not dataset_names:
        raise ValueError(
            "No datasets available for simulations and scoring — provide dataset_names "
            "or enable auto_discover_datasets"
        )

    # Validate datasets
    from evaluators.langfuse_evaluator_service import get_dataset as lf_get_dataset

    async def _validate_dataset(ds_name: str) -> None:
        lf_ds = await asyncio.to_thread(lf_get_dataset, ds_name)
        if not lf_ds:
            raise ValueError(f"Dataset '{ds_name}' not found in Langfuse")
        ds_metadata = getattr(lf_ds, "metadata", {}) or {}
        ds_org = ds_metadata.get("organization_id")
        if ds_org != organization_id:
            raise ValueError(
                f"Dataset '{ds_name}' does not belong to organization {organization_id}"
            )

    await asyncio.gather(*[_validate_dataset(ds_name) for ds_name in dataset_names])

    batch.dataset_names = dataset_names
    workflow_config["dataset_names"] = dataset_names
    batch.workflow_config = workflow_config
    await session.commit()

    aggregate_before = dict(batch.aggregate_metrics or {})
    experiment_name = (
        config.get("experiment_name") or batch.name or "workflow-preview"
    )
    prompt_name = (
        batch.prompt_name or config.get("_prompt_name") or "unknown-prompt"
    )

    # Run preview experiments
    batch.status = "running_preview_experiments"
    await session.commit()

    all_run_items, completed_count = await run_batch_experiments_core(
        session=session,
        batch=batch,
        organization_id=organization_id,
        prompt_text=approved_prompt,
        prompt_obj=None,
        prompt_name=prompt_name,
        experiment_name=f"{experiment_name}-preview",
        max_turns=config.get("max_turns", 18),
        use_single_shot=config.get("use_single_shot", False),
        max_concurrency=config.get("max_concurrency", 8),
        user_id=user_id,
        prompt_version_label="preview",
        run_custom_evaluators=config.get("run_custom_evaluators", True),
        is_workflow=True,
    )

    if completed_count == 0:
        raise RuntimeError("All preview experiments failed — no completed runs")

    # Run custom evaluator scores
    batch.status = "scoring_preview"
    await session.commit()

    score_result = await poll_batch_scores_core(
        session=session,
        batch=batch,
        organization_id=organization_id,
        max_wait_seconds=config.get("max_wait_seconds", 180),
        run_custom_evaluators=config.get("run_custom_evaluators", True),
        is_workflow=True,
    )

    preview_scores = score_result.get("aggregate_metrics") or {}
    batch.aggregate_metrics = {
        **aggregate_before,
        "post_change_scores": preview_scores,
        "preview_runs_completed": completed_count,
    }
    workflow_config.pop("_post_review_action", None)
    batch.workflow_config = workflow_config
    batch.status = "scores_ready"
    await session.commit()

    logger.info(
        "PostReview run_scores: batch=%s preview scoring complete (%s/%s scored)",
        batch_id,
        preview_scores.get("scored_items"),
        preview_scores.get("total_items"),
    )

    return StepResult(
        status="complete",
        batch_id=batch_id,
        step_data={
            **step_data,
            "final_status": "scores_ready",
            "completed_runs": len(all_run_items),
            "scored_items": preview_scores.get("scored_items"),
        },
    )


async def _apply_prompt(
    *,
    session: AsyncSession,
    batch,
    batch_id: str,
    organization_id: str,
    user_id: Optional[str],
    step_data: dict[str, Any],
) -> StepResult:
    """Apply the reviewed prompt (save / A/B test)."""
    from evals.optimization_workflow_service import _apply_reviewed_prompt_and_validate

    logger.info("PostReview _apply_prompt: applying reviewed prompt for batch=%s org=%s", batch_id, organization_id)
    await _apply_reviewed_prompt_and_validate(
        session=session,
        batch=batch,
        organization_id=organization_id,
        user_id=user_id,
    )

    # _apply_reviewed_prompt_and_validate mutates ``batch`` in place and
    # persists the final state on a fresh session, so we can read status
    # and optimization_run_id directly from the in-memory object.
    logger.info("PostReview _apply_prompt: completed for batch=%s final_status=%s", batch_id, batch.status)

    return StepResult(
        status="complete",
        batch_id=batch_id,
        step_data={
            **step_data,
            "final_status": batch.status,
            "optimization_run_id": (
                str(batch.optimization_run_id) if batch.optimization_run_id else None
            ),
        },
    )
