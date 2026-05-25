"""
Step: DetermineOutcome

Sets the final batch status based on the optimization result.
This is the last step in both the batch-simulation and live-traces paths.

For KG-triggered workflows (knowledge_gap_summary_ids present in config),
this step also handles the auto-apply writeback that persists prompt version
metadata and marks KG summaries as resolved — mirroring the in-process
service's post-optimization logic.
"""

import logging
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from evals.workflow_steps.base import StepResult, check_cancelled, load_batch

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
    """Determine final workflow status from optimization results."""
    if not batch_id:
        raise ValueError("batch_id is required for DetermineOutcome step")

    await check_cancelled(session, batch_id)

    logger.info("DetermineOutcome: evaluating batch=%s org=%s", batch_id, organization_id)
    batch = await load_batch(session, batch_id, organization_id)

    pause_before_apply = config.get("pause_before_apply", False)
    has_reviewable = step_data.get("has_reviewable_changes", False)
    has_no_changes = step_data.get("has_no_changes", False)
    ab_test_result = step_data.get("ab_test_result")

    if pause_before_apply and has_reviewable:
        batch.status = "awaiting_review"
        await session.commit()
        logger.info("DetermineOutcome: batch=%s paused for review", batch_id)
        return StepResult(
            status="awaiting_review",
            batch_id=batch_id,
            step_data=step_data,
        )

    # ── KG auto-apply writeback ───────────────────────────────────────
    workflow_config = dict(batch.workflow_config or {})
    kg_summary_ids = workflow_config.get("knowledge_gap_summary_ids") or []
    kg_auto_apply_succeeded = False

    new_prompt_version = step_data.get("new_prompt_version")
    prompt_name = step_data.get("prompt_name")
    optimization_run_id = step_data.get("optimization_run_id")
    review_artifacts = workflow_config.get("_review_artifacts") or {}
    rewriter_prompt_text = review_artifacts.get("updated_prompt")
    optimization_run_id_str = (
        str(optimization_run_id)
        if optimization_run_id
        else (str(batch.optimization_run_id) if batch.optimization_run_id else None)
    )

    if (
        kg_summary_ids
        and not has_no_changes
        and ab_test_result != "failed"
        and new_prompt_version is not None
        and prompt_name
        and rewriter_prompt_text
        and optimization_run_id_str
    ):
        original_prompt = (
            review_artifacts.get("original_prompt")
            or batch.prompt_text
        )
        try:
            from evals.optimization_workflow_service import _persist_apply_results

            await _persist_apply_results(
                session=session,
                batch=batch,
                organization_id=organization_id,
                prompt_name=prompt_name,
                prompt_text=rewriter_prompt_text,
                original_prompt=original_prompt,
                version=new_prompt_version,
                user_id=user_id,
                workflow_config=workflow_config,
                review_artifacts=review_artifacts,
                optimization_run_id=optimization_run_id_str,
            )
            kg_auto_apply_succeeded = True
            logger.info(
                "DetermineOutcome: KG auto-apply succeeded for batch=%s",
                batch_id,
            )
        except Exception as apply_err:
            logger.exception(
                "DetermineOutcome: KG auto-apply writeback failed for batch %s",
                batch_id,
            )
            batch.status = "failed"
            batch.aggregate_metrics = {
                **(batch.aggregate_metrics or {}),
                "workflow_error": f"KG auto-apply persist failed: {apply_err}",
            }
            await session.commit()
            await _reconcile_kg_summaries(session, batch)
            raise

    # ── Final status ──────────────────────────────────────────────────
    if has_no_changes:
        batch.status = "workflow_complete_no_changes"
    elif ab_test_result == "passed":
        batch.status = "workflow_complete"
    elif ab_test_result == "failed":
        batch.status = "workflow_complete_regression"
    elif ab_test_result is not None:
        batch.status = "workflow_complete_inconclusive"
    else:
        batch.status = "workflow_complete"

    await session.commit()

    # ── KG terminal reconciliation ────────────────────────────────────
    if (
        kg_summary_ids
        and not kg_auto_apply_succeeded
        and batch.status in (
            "workflow_complete",
            "workflow_complete_no_changes",
            "workflow_complete_regression",
            "workflow_complete_inconclusive",
        )
    ):
        await _reconcile_kg_summaries(session, batch)

    logger.info(
        "DetermineOutcome: batch=%s final_status=%s ab_result=%s kg_apply=%s",
        batch_id, batch.status, ab_test_result or "N/A", kg_auto_apply_succeeded,
    )

    return StepResult(
        status="complete",
        batch_id=batch_id,
        step_data={
            **step_data,
            "final_status": batch.status,
        },
    )


async def _reconcile_kg_summaries(
    session: AsyncSession, batch: Any
) -> None:
    """Delegate to the shared reconciliation helper."""
    from evals.optimization_workflow_service import (
        _reconcile_kg_summary_on_terminal_failure,
    )

    await _reconcile_kg_summary_on_terminal_failure(session, batch)
