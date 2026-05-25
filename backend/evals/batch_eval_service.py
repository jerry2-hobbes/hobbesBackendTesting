"""
Batch evaluation service.

Shared logic for running batch experiments and scoring runs,
used by both the batch router endpoints and the optimization
workflow orchestrator.
"""

import asyncio
import logging
import os
import time
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)

from db.database_service import database_service

# Default retry settings for transient experiment failures
_EXPERIMENT_MAX_RETRIES = 2
_EXPERIMENT_RETRY_BASE_DELAY = 5  # seconds
_DEFAULT_DATASET_EXPERIMENT_CONCURRENCY = 4
_MAX_DATASET_EXPERIMENT_CONCURRENCY = 8


def _get_dataset_experiment_concurrency() -> int:
    raw = (os.getenv("EVAL_BATCH_DATASET_CONCURRENCY") or "").strip()
    if not raw:
        return _DEFAULT_DATASET_EXPERIMENT_CONCURRENCY
    try:
        parsed = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_DATASET_EXPERIMENT_CONCURRENCY
    return max(1, min(parsed, _MAX_DATASET_EXPERIMENT_CONCURRENCY))


def _get_parallel_session_factory(session: AsyncSession) -> async_sessionmaker[AsyncSession]:
    try:
        return database_service.database.get_session_factory()
    except Exception:
        bind = session.bind
        if bind is None:
            raise RuntimeError("Unable to resolve session factory for parallel batch execution")
        return async_sessionmaker(
            bind,
            class_=AsyncSession,
            expire_on_commit=False,
        )


def load_org_prompt(organization_id: str, label: str = "production", version: int | None = None):
    """
    Load the pre-built org-specific prompt from Langfuse.

    Uses the same approach as the prompt optimizer pipeline:
    1. Search for a prompt matching the org ID pattern
    2. Fetch the compiled prompt text

    Falls back to build_prompt_for_agent if no org-specific prompt is found.

    Args:
        organization_id: The organization ID.
        label: Prompt label (default "production"). Ignored when version is set.
        version: Optional specific version number to fetch.
    """
    from prompt_optimizer.services.prompt_service import PromptService

    ps = PromptService()
    prompt_name = ps.find_org_prompt_name(organization_id)

    if prompt_name:
        prompt_text, prompt_obj = ps.get_prompt_from_langfuse(
            prompt_name, label=label, version=version,
        )
        if prompt_text:
            version_desc = f"version={version}" if version is not None else f"label={label}"
            logger.info(
                f"Loaded org-specific prompt '{prompt_name}' ({version_desc}) "
                f"for org {organization_id}"
            )
            return prompt_text, prompt_obj, prompt_name
        logger.warning(
            f"Found prompt name '{prompt_name}' but failed to fetch text, falling back"
        )

    logger.info(
        f"No org-specific Langfuse prompt for org {organization_id}, "
        f"falling back to agent prompt builder"
    )
    return None, None, None


async def _resolve_custom_eval_version_id(
    *,
    custom_eval_service,
    organization_id: str,
    explicit_version_id: Optional[str],
    run_custom_evaluators: bool,
) -> Optional[str]:
    """Return the custom evaluator version that should score this batch.

    An explicitly requested version must be valid for the organization. When
    custom scoring is enabled without an explicit version, use the org's active
    published custom evaluator version so workflows can score by default.
    """
    if explicit_version_id:
        _, version, _ = await custom_eval_service.get_version_for_org(
            version_id=explicit_version_id,
            organization_id=organization_id,
        )
        if not version:
            raise ValueError(
                f"Custom evaluator version '{explicit_version_id}' "
                f"not found for organization"
            )
        return explicit_version_id

    if not run_custom_evaluators:
        return None

    active_versions = await custom_eval_service.list_active_versions_for_org(
        organization_id=organization_id,
    )
    if not active_versions:
        logger.info(
            "Custom evaluator scoring enabled for org %s but no active published "
            "custom evaluator version exists",
            organization_id,
        )
        return None

    _custom_set, version = active_versions[0]
    return str(version.id)


def _collect_score_metrics(run_items: list) -> tuple[dict[str, list[float]], int]:
    """Collect score averages inputs and count items with at least one score."""
    all_score_averages: dict[str, list[float]] = {}
    scored_items = 0

    for run_item in run_items:
        item_had_score = False
        for name, score_data in (run_item.scores or {}).items():
            score_value = (
                score_data.get("score")
                if isinstance(score_data, dict)
                else None
            )
            if score_value is None:
                continue
            all_score_averages.setdefault(name, []).append(float(score_value))
            item_had_score = True
        if item_had_score:
            scored_items += 1

    return all_score_averages, scored_items


async def run_batch_experiments_core(
    session: AsyncSession,
    batch,
    organization_id: str,
    prompt_text: str,
    prompt_obj,
    prompt_name: str,
    experiment_name: str,
    max_turns: int = 18,
    use_single_shot: bool = False,
    max_concurrency: int = 8,
    custom_eval_version_id: Optional[str] = None,
    user_id: Optional[str] = None,
    prompt_version_label: str = "production",
    run_custom_evaluators: bool = True,
    is_workflow: bool = False,
    dataset_subset: Optional[list[str]] = None,
    time_budget_seconds: Optional[int] = None,
):
    """
    Run experiments for all datasets in a batch.

    Extracted from batch_router.run_batch_experiments so it can be
    called from both the REST endpoint and the workflow orchestrator.

    Parameters
    ----------
    dataset_subset:
        If provided, only run experiments for these dataset names
        instead of all datasets on the batch.  Used by the Step
        Functions continuation pattern to process remaining datasets.
    time_budget_seconds:
        If provided, run datasets **sequentially** and stop launching
        new datasets once this many seconds have elapsed since the
        call started.  Already-running datasets are allowed to finish.
        When ``None`` (default) all datasets run with full parallelism
        and no time cap.

    Returns:
        tuple[list[BatchRunItemResponse], int]
    """
    from db.models.eval_dataset import EvalDataset, EvalRun, EvalRunItem
    from evaluators.langfuse_evaluator_service import (
        run_experiment as lf_run_experiment,
        get_dataset as lf_get_dataset,
    )
    from evaluators.transcript_generator import (
        create_experiment_task,
        create_experiment_task_single_shot,
        TranscriptConfig,
    )
    from .custom_eval_service import CustomEvalService
    from .schemas import BatchRunItemResponse

    batch_id = str(batch.id)
    session_factory = _get_parallel_session_factory(session)

    custom_eval_service = CustomEvalService(session)
    resolved_custom_eval_version_id = await _resolve_custom_eval_version_id(
        custom_eval_service=custom_eval_service,
        organization_id=organization_id,
        explicit_version_id=custom_eval_version_id,
        run_custom_evaluators=run_custom_evaluators,
    )

    # Get agent info for transcript generation
    from evaluators.sync_sales_agent_loader import get_sales_agent_by_org

    agents = await asyncio.to_thread(get_sales_agent_by_org, organization_id)
    agent_name = agents[0].get("agent_name", "Agent") if agents else "Agent"
    company_name = agents[0].get("company_name", "Company") if agents else "Company"

    # Only update to "running" if not already in a more descriptive state
    # (e.g. the workflow orchestrator sets "running_experiments" before calling us)
    if batch.status not in ("running_experiments", "running_preview_experiments"):
        batch.status = "running"
    await session.commit()

    all_run_items: list[BatchRunItemResponse] = []
    dataset_names = dataset_subset if dataset_subset is not None else (batch.dataset_names or [])

    config = TranscriptConfig(max_turns=max_turns)

    # Build task function once (reused across datasets)
    if use_single_shot:
        task_func = create_experiment_task_single_shot(
            prompt_text,
            config,
            agent_name=agent_name,
            company_name=company_name,
        )
    else:
        task_func = create_experiment_task(
            prompt_text,
            config,
            agent_name=agent_name,
            company_name=company_name,
            organization_id=organization_id,
        )

    prompt_obj_version = getattr(prompt_obj, "version", None)
    resolved_prompt_version = (
        str(prompt_obj_version)
        if prompt_obj_version is not None
        else prompt_version_label
    )

    async def _run_single_dataset(ds_name: str) -> BatchRunItemResponse:
        """Run experiment for a single dataset with retry logic."""
        run_id: str | None = None
        try:
            # Validate dataset
            lf_ds = await asyncio.to_thread(lf_get_dataset, ds_name)
            if not lf_ds:
                logger.warning(f"Dataset '{ds_name}' not found, skipping")
                return BatchRunItemResponse(
                    run_id="unknown", dataset_name=ds_name, status="failed"
                )

            async with session_factory() as run_session:
                # Find or create eval_dataset
                ds_result = await run_session.execute(
                    select(EvalDataset).where(
                        EvalDataset.organization_id == organization_id,
                        EvalDataset.name == ds_name,
                    )
                )
                eval_dataset = ds_result.scalar_one_or_none()
                if not eval_dataset:
                    eval_dataset = EvalDataset(
                        organization_id=organization_id,
                        name=ds_name,
                        description=f"Auto-created for batch: {batch.name}",
                        prompt_name=batch.prompt_name,
                        extra_metadata={"source": "batch", "batch_id": batch_id},
                    )
                    run_session.add(eval_dataset)
                    await run_session.flush()

                # Create eval_run linked to batch
                eval_run = EvalRun(
                    organization_id=organization_id,
                    dataset_id=str(eval_dataset.id),
                    batch_id=batch_id,
                    custom_eval_set_version_id=resolved_custom_eval_version_id,
                    prompt_name=batch.prompt_name,
                    prompt_version=resolved_prompt_version,
                    status="running",
                    extra_metadata={
                        "batch_id": batch_id,
                        "batch_name": batch.name,
                        "dataset_name": ds_name,
                        "agent_name": agent_name,
                        "company_name": company_name,
                    },
                    started_at=datetime.now(timezone.utc),
                    created_by_user_id=user_id,
                )
                run_session.add(eval_run)
                await run_session.flush()
                run_id = str(eval_run.id)
                await run_session.commit()

            # Run experiment with retry
            exp_name = f"{experiment_name}-{ds_name}"
            exp_result = None
            last_err: Exception | None = None
            for attempt in range(_EXPERIMENT_MAX_RETRIES + 1):
                try:
                    exp_result = await asyncio.to_thread(
                        lf_run_experiment,
                        dataset_name=ds_name,
                        experiment_name=exp_name,
                        task_func=task_func,
                        evaluators=[],
                        max_concurrency=max_concurrency,
                        metadata={
                            # Use "organization_id" to match the convention
                            # used everywhere else in the codebase
                            # (_extract_org_id_from_metadata, TraceFetcher's
                            # server-side filter, optimization_workflow_router,
                            # services/langfuse_service). Previously this was
                            # "org_id", which silently caused TraceFetcher's
                            # metadata.organization_id filter to reject every
                            # experiment-item-run trace produced by the simple
                            # batch flow.
                            "organization_id": organization_id,
                            "batch_id": batch_id,
                            "run_id": run_id,
                        },
                    )
                    if exp_result:
                        if attempt > 0:
                            logger.info(
                                f"Batch {batch_id}: experiment '{ds_name}' succeeded on attempt {attempt + 1}"
                            )
                        break
                except Exception as retry_err:
                    last_err = retry_err
                    if attempt < _EXPERIMENT_MAX_RETRIES:
                        delay = _EXPERIMENT_RETRY_BASE_DELAY * (2 ** attempt)
                        logger.warning(
                            f"Batch {batch_id}: experiment '{ds_name}' attempt "
                            f"{attempt + 1} failed ({retry_err}), retrying in {delay}s"
                        )
                        await asyncio.sleep(delay)

            if not exp_result:
                if last_err:
                    logger.error(
                        f"Batch {batch_id}: experiment '{ds_name}' failed after "
                        f"{_EXPERIMENT_MAX_RETRIES + 1} attempts: {last_err}"
                    )
                async with session_factory() as run_session:
                    failed_run = await run_session.get(EvalRun, run_id)
                    if failed_run is not None:
                        failed_run.status = "failed"
                        await run_session.commit()
                return BatchRunItemResponse(
                    run_id=run_id, dataset_name=ds_name, status="failed"
                )

            # Update run + items in an isolated session so multiple datasets can finish in parallel.
            async with session_factory() as run_session:
                stored_run = await run_session.get(EvalRun, run_id)
                if stored_run is None:
                    raise RuntimeError(f"Eval run {run_id} disappeared during batch execution")

                stored_run.status = "completed"
                stored_run.completed_at = datetime.now(timezone.utc)
                stored_run.langfuse_run_id = exp_result.get("run_name", "")

                trace_ids = exp_result.get("trace_ids", [])
                for item in exp_result.get("item_results", []):
                    item_input = item.get("input", {})
                    langfuse_item_id = item.get("dataset_item_id")
                    langfuse_obs_id = item.get("observation_id")
                    if isinstance(item_input, dict):
                        if langfuse_item_id:
                            item_input = {
                                **item_input,
                                "_langfuse_item_id": str(langfuse_item_id),
                            }
                        if langfuse_obs_id:
                            item_input = {
                                **item_input,
                                "_langfuse_observation_id": str(langfuse_obs_id),
                            }

                    run_item = EvalRunItem(
                        run_id=run_id,
                        dataset_item_id=None,
                        input_vars=item_input,
                        output=item.get("output"),
                        trace_id=item.get("trace_id"),
                        langfuse_trace_id=item.get("trace_id"),
                        status="completed",
                        started_at=datetime.now(timezone.utc),
                        completed_at=datetime.now(timezone.utc),
                    )
                    run_session.add(run_item)

                await run_session.commit()

            logger.info(
                f"Batch {batch_id}: completed experiment for dataset "
                f"'{ds_name}' ({len(trace_ids)} traces)"
            )

            return BatchRunItemResponse(
                run_id=run_id,
                dataset_name=ds_name,
                status="completed",
                trace_ids=trace_ids,
                run_name=exp_result.get("run_name", ""),
            )

        except Exception as e:
            logger.error(
                f"Batch {batch_id}: failed experiment for dataset '{ds_name}': {e}"
            )
            return BatchRunItemResponse(
                run_id=run_id or "unknown",
                dataset_name=ds_name,
                status="failed",
            )

    if time_budget_seconds is not None:
        # ── Time-budgeted sequential mode (Lambda continuation) ──────
        budget_start = time.monotonic()
        logger.info(
            "Batch %s: running %s dataset(s) sequentially with %ds time budget",
            batch_id, len(dataset_names), time_budget_seconds,
        )
        for ds_name in dataset_names:
            elapsed = time.monotonic() - budget_start
            if elapsed >= time_budget_seconds:
                logger.info(
                    "Batch %s: time budget exhausted (%.0fs >= %ds) after %d dataset(s)",
                    batch_id, elapsed, time_budget_seconds, len(all_run_items),
                )
                break
            try:
                result = await _run_single_dataset(ds_name)
            except Exception as e:
                logger.error(f"Batch {batch_id}: unexpected experiment error for '{ds_name}': {e}")
                result = BatchRunItemResponse(run_id="unknown", dataset_name=ds_name, status="failed")
            all_run_items.append(result)
    else:
        # ── Default parallel mode ────────────────────────────────────
        dataset_parallelism = min(
            len(dataset_names) or 1,
            _get_dataset_experiment_concurrency(),
        )
        logger.info(
            "Batch %s: running %s dataset experiment(s) with dataset parallelism=%s and item max_concurrency=%s",
            batch_id,
            len(dataset_names),
            dataset_parallelism,
            max_concurrency,
        )

        sem = asyncio.Semaphore(dataset_parallelism)

        async def _run_with_semaphore(ds_name: str):
            async with sem:
                return await _run_single_dataset(ds_name)

        results = await asyncio.gather(
            *[_run_with_semaphore(ds) for ds in dataset_names],
            return_exceptions=True,
        )

        for r in results:
            if isinstance(r, Exception):
                logger.error(f"Batch {batch_id}: unexpected experiment error: {r}")
                all_run_items.append(
                    BatchRunItemResponse(run_id="unknown", dataset_name="unknown", status="failed")
                )
            else:
                all_run_items.append(r)

    # Check final batch status — when running inside the SFN workflow
    # (is_workflow=True) the orchestrator owns status transitions, so we
    # must not prematurely mark the batch as "failed" here (a continuation
    # invocation with 0 completions doesn't mean the whole batch failed).
    completed_count = sum(1 for r in all_run_items if r.status == "completed")
    if completed_count == 0 and not is_workflow:
        batch.status = "failed"
    elif not is_workflow:
        batch.status = "completed"

    await session.commit()

    return all_run_items, completed_count


async def poll_batch_scores_core(
    session: AsyncSession,
    batch,
    organization_id: str,
    max_wait_seconds: int = 300,
    poll_interval: int = 5,
    min_evaluators_per_item: int = 1,
    run_custom_evaluators: bool = True,
    is_workflow: bool = False,
):
    """
    Score all completed runs in a batch with custom evaluators.

    Langfuse-hosted/default evaluator scores are intentionally ignored here.
    The function name is kept for API compatibility with existing callers.
    Updates eval_run_items.scores and batch aggregate_metrics.

    Extracted from batch_router.poll_batch_scores so it can be
    called from both the REST endpoint and the workflow orchestrator.

    Returns:
        dict with batch_id, status, aggregate_metrics, scored_items, total_items
    """
    from db.models.eval_dataset import EvalRun, EvalRunItem, EvalDataset
    from .custom_eval_service import CustomEvalService

    batch_id = str(batch.id)

    # Load completed runs
    runs_result = await session.execute(
        select(EvalRun).where(
            EvalRun.batch_id == batch_id,
            EvalRun.status == "completed",
        )
    )
    runs = runs_result.scalars().all()

    if not runs:
        raise ValueError("No completed runs found for this batch")

    if batch.status not in ("polling_preview_scores", "scoring_preview"):
        batch.status = "scoring"
    await session.commit()

    all_score_averages: dict[str, list[float]] = {}
    total_scored = 0
    total_items = 0
    custom_eval_service = CustomEvalService(session)

    # Pre-load run metadata (dataset names, items) for all runs
    run_contexts: list[dict] = []
    for run in runs:
        ds_result = await session.execute(
            select(EvalDataset).where(EvalDataset.id == run.dataset_id)
        )
        ds = ds_result.scalar_one_or_none()
        ds_name = ds.name if ds else "unknown"

        items_result = await session.execute(
            select(EvalRunItem).where(EvalRunItem.run_id == str(run.id))
        )
        run_items = items_result.scalars().all()

        run_contexts.append({
            "run": run,
            "ds_name": ds_name,
            "run_items": run_items,
        })

    for ctx in run_contexts:
        run = ctx["run"]
        run_items = ctx["run_items"]
        total_items += len(run_items)

        if run_custom_evaluators and not run.custom_eval_set_version_id:
            run.custom_eval_set_version_id = await _resolve_custom_eval_version_id(
                custom_eval_service=custom_eval_service,
                organization_id=organization_id,
                explicit_version_id=None,
                run_custom_evaluators=True,
            )
            if run.custom_eval_set_version_id:
                await session.flush()

        if run_custom_evaluators and run.custom_eval_set_version_id:
            await custom_eval_service.score_run_with_custom_evaluators(
                run=run,
                organization_id=organization_id,
            )
        elif run_custom_evaluators:
            logger.info(
                "Batch %s run %s has no custom evaluator version; no scores generated",
                batch_id,
                run.id,
            )

        run_score_averages, run_scored_items = _collect_score_metrics(run_items)
        total_scored += run_scored_items
        for name, vals in run_score_averages.items():
            all_score_averages.setdefault(name, []).extend(vals)

    # Update batch aggregate metrics
    aggregate = {
        "score_averages": {
            name: sum(vals) / len(vals) if vals else None
            for name, vals in all_score_averages.items()
        },
        "total_items": total_items,
        "scored_items": total_scored,
    }
    batch.aggregate_metrics = aggregate
    if not is_workflow:
        batch.status = "completed"
    await session.commit()

    logger.info(
        f"Batch {batch_id}: scored {total_scored}/{total_items} items "
        f"across {len(runs)} runs"
    )

    return {
        "batch_id": batch_id,
        "status": "completed",
        "aggregate_metrics": aggregate,
        "scored_items": total_scored,
        "total_items": total_items,
    }
