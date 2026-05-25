"""
Step: SelectAndPrepare

Validates/discovers datasets, loads the org prompt, and creates or reuses
the EvalSimulationBatch that anchors the rest of the workflow.
"""

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evals.workflow_steps.base import (
    StepResult,
    check_cancelled,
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
    """Select datasets, load prompt, and create/reuse the workflow batch."""
    if config.get("skip_baseline_scoring"):
        logger.info(
            "SelectAndPrepare: skipping (skip_baseline_scoring=True) batch=%s org=%s",
            batch_id, organization_id,
        )
        return StepResult(status="continue", batch_id=batch_id, step_data=step_data)

    from db.models.eval_dataset import EvalSimulationBatch
    from evals.batch_eval_service import load_org_prompt

    step_start = time.monotonic()

    # ── Dataset selection ─────────────────────────────────────────────
    dataset_names = step_data.get("dataset_names") or config.get("dataset_names")
    auto_discover = config.get("auto_discover_datasets", False)

    if auto_discover:
        logger.info("Auto-discovering datasets for org %s", organization_id)
        from prompt_optimizer.services.ab_test_service import ABTestService

        ab_svc = ABTestService()
        discovered = await ab_svc._find_org_datasets(organization_id)
        dataset_names = [d.dataset_name for d in discovered] if discovered else []
        logger.info("Discovered %d datasets: %s", len(dataset_names), dataset_names)

    if not dataset_names:
        raise ValueError(
            "No datasets available — provide dataset_names or enable auto_discover_datasets"
        )

    # Validate datasets belong to the org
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

    await asyncio.gather(*[_validate_dataset(ds) for ds in dataset_names])

    select_elapsed = time.monotonic() - step_start

    # ── Load prompt ───────────────────────────────────────────────────
    prep_start = time.monotonic()
    prompt_text = config.get("_prompt_text")
    prompt_name = config.get("_prompt_name")

    if not prompt_text:
        prompt_text, _, prompt_name = await asyncio.to_thread(
            load_org_prompt, organization_id
        )

    if not prompt_text:
        from evaluators.sync_sales_agent_loader import (
            get_sales_agent_by_org,
            build_prompt_for_agent,
        )

        agents = await asyncio.to_thread(get_sales_agent_by_org, organization_id)
        if not agents:
            raise ValueError("No sales agent found for organization")
        agent = agents[0]
        prompt_text, _ = await asyncio.to_thread(
            build_prompt_for_agent, agent["id"], use_langfuse=True
        )
        prompt_name = f"org-prompt-{organization_id[:8]}"

    if not prompt_text:
        raise ValueError("Failed to load prompt for organization")

    experiment_name = config.get("experiment_name") or (
        f"workflow-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    )

    # ── Create or reuse batch ─────────────────────────────────────────
    if batch_id:
        await check_cancelled(session, batch_id)

        result = await session.execute(
            select(EvalSimulationBatch).where(
                EvalSimulationBatch.id == batch_id,
                EvalSimulationBatch.organization_id == organization_id,
            )
        )
        batch = result.scalar_one_or_none()
        if not batch:
            raise ValueError(f"Pre-created batch {batch_id} not found")

        batch.dataset_names = dataset_names
        batch.status = "selecting_datasets"
        batch.prompt_name = prompt_name
        # Persist the prompt on the batch row instead of carrying it through
        # Step Functions state. Only set it when absent so we don't overwrite
        # an approved prompt that was already stored for a resumed workflow.
        if not batch.prompt_text:
            batch.prompt_text = prompt_text
        # Merge with existing workflow_config to preserve internal keys
        # like _sfn_execution_arn that were set by _dispatch_workflow.
        existing_wc = dict(batch.workflow_config or {})
        existing_wc.update({
            k: v for k, v in config.items() if not k.startswith("_")
        })
        batch.workflow_config = existing_wc
        await session.commit()
    else:
        batch = EvalSimulationBatch(
            organization_id=organization_id,
            name=f"workflow-{experiment_name}",
            prompt_name=prompt_name,
            dataset_names=dataset_names,
            status="selecting_datasets",
            workflow_config={k: v for k, v in config.items() if not k.startswith("_")},
            prompt_text=prompt_text,
            created_by_user_id=user_id,
        )
        session.add(batch)
        await session.flush()
        batch_id = str(batch.id)
        await session.commit()

    await mark_step_complete(session, batch, "selecting_datasets")
    await mark_step_complete(session, batch, "prepare_batch")

    prep_elapsed = time.monotonic() - prep_start

    logger.info(
        "SelectAndPrepare: batch=%s datasets=%s prompt=%s",
        batch_id, dataset_names, prompt_name,
    )

    # NOTE: ``prompt_text`` is deliberately NOT echoed back into step_data.
    # Step Functions forwards ``step_data`` into every downstream Lambda
    # invocation; including the full system prompt here causes
    # States.DataLimitExceeded once the prompt exceeds the 256 KB state
    # I/O limit. Downstream steps read the prompt from batch.prompt_text.
    return StepResult(
        status="continue",
        batch_id=batch_id,
        step_data={
            **step_data,
            "dataset_names": dataset_names,
            "prompt_name": prompt_name,
            "experiment_name": experiment_name,
            "step_timings": {
                **step_data.get("step_timings", {}),
                "selecting_datasets": round(select_elapsed, 2),
                "prepare_batch": round(prep_elapsed, 2),
            },
        },
    )
