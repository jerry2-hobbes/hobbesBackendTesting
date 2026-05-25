"""
Batch evaluation router.

Handles multi-dataset simulation batches: CRUD, experiment execution,
custom scoring, and triggering the prompt optimizer pipeline.
"""

import asyncio
import logging
import os
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_auth_service, ensure_user_org_access
from auth.session_dependency import get_session
from auth.schemas import UserResponse

from .schemas import (
    BatchCreateRequest,
    BatchConversationItemResponse,
    BatchResponse,
    BatchListResponse,
    BatchRunRequest,
    BatchScoresRequest,
    BatchRunItemResponse,
    ExperimentScoresResponse,
)

logger = logging.getLogger(__name__)


def _normalize_score_threshold(score_threshold: float) -> float:
    """Convert user-facing 0-100 thresholds into internal 0-1 scale."""
    return max(0.0, min(float(score_threshold) / 100.0, 1.0))

router = APIRouter(prefix="/api/evals/batches", tags=["Evaluation Batches"])
_eval_bearer = HTTPBearer(auto_error=False)


async def _get_eval_user_optional(
    credentials: HTTPAuthorizationCredentials | None = Depends(_eval_bearer),
    auth_service=Depends(get_auth_service),
) -> UserResponse | None:
    if not credentials:
        return None
    token = credentials.credentials
    session_info = await auth_service.validate_session_token(token)
    if not session_info:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return await auth_service.get_current_user(token)


def _extract_org_id_from_metadata(metadata: object) -> str | None:
    if isinstance(metadata, dict):
        org_val = metadata.get("organization_id")
        return str(org_val) if org_val is not None else None
    return None


def _check_auth(current_user: UserResponse | None):
    if current_user is None and os.getenv("EVALS_ALLOW_UNAUTH", "false").lower() != "true":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")


def _check_org_access(current_user: UserResponse | None, organization_id: str) -> None:
    """Enforce org membership when a user is authenticated."""
    if current_user is None:
        return
    ensure_user_org_access(current_user, organization_id)


def _coalesce_batch_prompt_version(batch, run_versions: list[str | None] | None = None) -> str | None:
    """Return the best prompt version label available for a simulation batch."""
    metrics = batch.aggregate_metrics if isinstance(batch.aggregate_metrics, dict) else {}
    for key in ("applied_prompt_version", "original_prompt_version", "base_prompt_version"):
        value = metrics.get(key)
        if value is not None:
            return str(value)

    versions = {
        str(version)
        for version in (run_versions or [])
        if version is not None and str(version).strip()
    }
    if len(versions) == 1:
        return next(iter(versions))
    if len(versions) > 1:
        return "multiple"

    workflow_config = batch.workflow_config if isinstance(batch.workflow_config, dict) else {}
    requested_version = workflow_config.get("prompt_version")
    if requested_version is not None and str(requested_version).strip():
        return str(requested_version)
    return None


def _get_requested_prompt_version(batch) -> int | None:
    """Return the prompt version requested when the batch was created, if any."""
    workflow_config = batch.workflow_config if isinstance(batch.workflow_config, dict) else {}
    raw_version = workflow_config.get("prompt_version")
    if raw_version is None or str(raw_version).strip() == "":
        return None
    try:
        version = int(raw_version)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Stored prompt version is invalid") from exc
    if version < 1:
        raise HTTPException(status_code=400, detail="Stored prompt version is invalid")
    return version


# ---------------------------------------------------------------------------
# Helpers: prompt loading (uses org-specific Langfuse prompt)
# ---------------------------------------------------------------------------

from .batch_eval_service import load_org_prompt as _load_org_prompt


# ============================================================================
# CRUD Endpoints
# ============================================================================


@router.post("", response_model=BatchResponse, status_code=status.HTTP_201_CREATED)
async def create_batch(
    request: BatchCreateRequest,
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Create a new simulation batch grouping multiple datasets."""
    _check_auth(current_user)
    _check_org_access(current_user, request.organization_id)

    from db.models.eval_dataset import EvalSimulationBatch

    # Validate datasets exist in Langfuse and belong to this org
    from evaluators.langfuse_evaluator_service import get_dataset as lf_get_dataset
    for ds_name in request.dataset_names:
        ds = lf_get_dataset(ds_name)
        if not ds:
            raise HTTPException(status_code=404, detail=f"Dataset '{ds_name}' not found in Langfuse")
        ds_org = _extract_org_id_from_metadata(getattr(ds, "metadata", {}))
        if ds_org != request.organization_id:
            raise HTTPException(status_code=404, detail=f"Dataset '{ds_name}' does not belong to organization")

    batch = EvalSimulationBatch(
        organization_id=request.organization_id,
        name=request.name,
        prompt_name=request.prompt_name,
        dataset_names=request.dataset_names,
        status="pending",
        workflow_config=(
            {"prompt_version": request.prompt_version}
            if request.prompt_version is not None
            else None
        ),
        created_by_user_id=request.user_id,
    )
    session.add(batch)
    await session.flush()
    batch_id = str(batch.id)
    await session.commit()
    logger.info(f"Created batch {batch_id} with {len(request.dataset_names)} datasets")

    return BatchResponse(
        id=batch_id,
        organization_id=request.organization_id,
        name=request.name,
        prompt_name=request.prompt_name,
        prompt_version=str(request.prompt_version) if request.prompt_version is not None else None,
        dataset_names=request.dataset_names,
        status="pending",
        created_by_user_id=request.user_id,
        created_at=batch.created_at,
        updated_at=batch.updated_at,
    )


@router.get("", response_model=BatchListResponse)
async def list_batches(
    organization_id: str = Query(..., min_length=1),
    limit: int = Query(default=20, ge=1, le=100),
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """List batches for an organization."""
    _check_auth(current_user)
    _check_org_access(current_user, organization_id)

    from db.models.eval_dataset import EvalSimulationBatch, EvalRun

    result = await session.execute(
        select(EvalSimulationBatch)
        .where(EvalSimulationBatch.organization_id == organization_id)
        .order_by(EvalSimulationBatch.created_at.desc())
        .limit(limit)
    )
    batches = result.scalars().all()
    batch_ids = [str(b.id) for b in batches]
    run_versions_by_batch: dict[str, list[str | None]] = {batch_id: [] for batch_id in batch_ids}
    if batch_ids:
        run_version_result = await session.execute(
            select(EvalRun.batch_id, EvalRun.prompt_version).where(EvalRun.batch_id.in_(batch_ids))
        )
        for batch_id, prompt_version in run_version_result.all():
            run_versions_by_batch.setdefault(str(batch_id), []).append(prompt_version)

    items = []
    for b in batches:
        items.append(BatchResponse(
            id=str(b.id),
            organization_id=str(b.organization_id),
            name=b.name,
            prompt_name=b.prompt_name,
            prompt_version=_coalesce_batch_prompt_version(b, run_versions_by_batch.get(str(b.id))),
            dataset_names=b.dataset_names or [],
            status=b.status,
            aggregate_metrics=b.aggregate_metrics,
            optimization_run_id=str(b.optimization_run_id) if b.optimization_run_id else None,
            created_by_user_id=str(b.created_by_user_id) if b.created_by_user_id else None,
            created_at=b.created_at,
            updated_at=b.updated_at,
        ))

    return BatchListResponse(batches=items, total=len(items))


@router.get("/{batch_id}", response_model=BatchResponse)
async def get_batch(
    batch_id: str,
    organization_id: str = Query(..., min_length=1),
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Get a batch with its linked eval_runs."""
    _check_auth(current_user)
    _check_org_access(current_user, organization_id)

    from db.models.eval_dataset import EvalSimulationBatch, EvalRun, EvalRunItem, EvalDataset

    result = await session.execute(
        select(EvalSimulationBatch).where(
            EvalSimulationBatch.id == batch_id,
            EvalSimulationBatch.organization_id == organization_id,
        )
    )
    batch = result.scalar_one_or_none()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    # Get linked runs
    runs_result = await session.execute(
        select(EvalRun).where(EvalRun.batch_id == batch_id).order_by(EvalRun.created_at)
    )
    runs = runs_result.scalars().all()

    run_items = []
    conversations = []
    for r in runs:
        # Get dataset name
        ds_result = await session.execute(select(EvalDataset).where(EvalDataset.id == r.dataset_id))
        ds = ds_result.scalar_one_or_none()
        ds_name = ds.name if ds else "unknown"

        # Get trace IDs and generated conversations from run items
        items_result = await session.execute(
            select(EvalRunItem)
            .where(EvalRunItem.run_id == str(r.id))
            .order_by(EvalRunItem.created_at.desc())
        )
        items = list(items_result.scalars().all())
        trace_ids = [
            item.trace_id
            for item in items
            if item.trace_id
        ]

        for item in items:
            conversations.append(BatchConversationItemResponse(
                id=str(item.id),
                run_id=str(r.id),
                dataset_name=ds_name,
                status=item.status,
                input_vars=item.input_vars or {},
                output=item.output,
                scores=item.scores,
                trace_id=item.trace_id or item.langfuse_trace_id,
                started_at=item.started_at,
                completed_at=item.completed_at,
                created_at=item.created_at,
            ))

        run_items.append(BatchRunItemResponse(
            run_id=str(r.id),
            dataset_name=ds_name,
            status=r.status,
            trace_ids=trace_ids,
            run_name=r.langfuse_run_id,
            metrics=r.metrics,
            prompt_version=r.prompt_version,
        ))

    return BatchResponse(
        id=str(batch.id),
        organization_id=str(batch.organization_id),
        name=batch.name,
        prompt_name=batch.prompt_name,
        prompt_version=_coalesce_batch_prompt_version(batch, [r.prompt_version for r in runs]),
        dataset_names=batch.dataset_names or [],
        status=batch.status,
        aggregate_metrics=batch.aggregate_metrics,
        optimization_run_id=str(batch.optimization_run_id) if batch.optimization_run_id else None,
        runs=run_items,
        conversations=conversations,
        created_by_user_id=str(batch.created_by_user_id) if batch.created_by_user_id else None,
        created_at=batch.created_at,
        updated_at=batch.updated_at,
    )


# ============================================================================
# Experiment Execution
# ============================================================================


@router.post("/{batch_id}/run")
async def run_batch_experiments(
    batch_id: str,
    request: BatchRunRequest,
    background_tasks: BackgroundTasks,
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """
    Run experiments for all datasets in a batch.

    **Workflow batches** (those with ``workflow_config``) are dispatched
    through Step Functions when SFN is enabled.  This gives them the full
    pipeline (experiments → scoring → optimize) with the continuation
    pattern that guards against Lambda timeouts.  The endpoint returns
    immediately with the batch status set to ``"pending"``.

    **Standalone batches** run experiments on ECS and automatically
    trigger custom-evaluator scoring in a background task once the
    experiments finish.
    """
    _check_auth(current_user)
    _check_org_access(current_user, request.organization_id)

    from db.models.eval_dataset import EvalSimulationBatch
    from .batch_eval_service import run_batch_experiments_core

    # Load batch
    result = await session.execute(
        select(EvalSimulationBatch).where(
            EvalSimulationBatch.id == batch_id,
            EvalSimulationBatch.organization_id == request.organization_id,
        )
    )
    batch = result.scalar_one_or_none()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    retryable_status = batch.status == "pending" or "fail" in (batch.status or "").lower()
    if not retryable_status:
        raise HTTPException(
            status_code=400,
            detail=f"Batch is in '{batch.status}' state. Only pending or failed batches can run."
        )

    # ── Workflow batch → dispatch through Step Functions ──────────────
    from evals.step_functions_client import STEP_FUNCTIONS_ENABLED

    if batch.workflow_config and STEP_FUNCTIONS_ENABLED:
        return await _dispatch_retry_to_sfn(
            session=session,
            batch=batch,
            batch_id=batch_id,
            organization_id=request.organization_id,
            user_id=str(current_user.id) if current_user else request.user_id,
        )

    # ── Non-workflow batch → run on ECS ──────────────────────────────
    requested_prompt_version = request.prompt_version or _get_requested_prompt_version(batch)
    if request.prompt_version is not None:
        workflow_config = dict(batch.workflow_config or {})
        workflow_config["prompt_version"] = request.prompt_version
        batch.workflow_config = workflow_config

    # Load org-specific prompt from Langfuse
    prompt_text, prompt_obj, prompt_name = _load_org_prompt(
        request.organization_id,
        version=requested_prompt_version,
    )

    if requested_prompt_version is not None and not prompt_text:
        raise HTTPException(
            status_code=404,
            detail=f"Prompt version {requested_prompt_version} was not found",
        )

    if not prompt_text:
        # Fallback: try via sales agent loader
        from evaluators.sync_sales_agent_loader import get_sales_agent_by_org, build_prompt_for_agent
        agents = get_sales_agent_by_org(request.organization_id)
        if not agents:
            raise HTTPException(status_code=404, detail="No sales agent found for organization")
        agent = agents[0]
        prompt_text, prompt_obj = build_prompt_for_agent(agent["id"], use_langfuse=True)
        prompt_name = batch.prompt_name

    if not prompt_text:
        raise HTTPException(status_code=500, detail="Failed to load prompt for organization")

    custom_eval_version_id = (
        str(request.custom_eval_set_version_id)
        if request.custom_eval_set_version_id
        else None
    )

    try:
        all_run_items, completed_count = await run_batch_experiments_core(
            session=session,
            batch=batch,
            organization_id=request.organization_id,
            prompt_text=prompt_text,
            prompt_obj=prompt_obj,
            prompt_name=prompt_name,
            experiment_name=request.experiment_name,
            max_turns=request.max_turns or 18,
            use_single_shot=request.use_single_shot,
            max_concurrency=request.max_concurrency or 8,
            custom_eval_version_id=custom_eval_version_id,
            user_id=request.user_id,
            prompt_version_label=str(requested_prompt_version or "production"),
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

    # Auto-score completed runs in the background so the caller doesn't
    # have to fire a separate POST /{batch_id}/scores request.
    if completed_count > 0:
        background_tasks.add_task(
            _auto_score_batch,
            batch_id=batch_id,
            organization_id=request.organization_id,
        )

    return {
        "batch_id": batch_id,
        "status": batch.status,
        "runs": [r.model_dump() for r in all_run_items],
        "completed": completed_count,
        "total": len(batch.dataset_names or []),
    }


# ============================================================================
# Retry helpers — SFN dispatch and background auto-scoring
# ============================================================================


async def _dispatch_retry_to_sfn(
    *,
    session: AsyncSession,
    batch,
    batch_id: str,
    organization_id: str,
    user_id: Optional[str],
) -> dict:
    """Re-dispatch a workflow batch through Step Functions.

    Resets the batch to ``"pending"`` and starts a new SFN execution so
    the full pipeline (experiments → scores → optimize) runs with the
    continuation pattern.
    """
    from db.utils import is_transient_connection_error
    from evals.step_functions_client import start_workflow_execution

    batch.status = "pending"
    await session.commit()

    # Build the SFN config from the batch's persisted workflow_config.
    config_dict = dict(batch.workflow_config or {})
    # Ensure the prompt text is available for downstream steps that read
    # it from config (it may have been stripped from SFN state earlier).
    if not config_dict.get("_prompt_text") and batch.prompt_text:
        config_dict["_prompt_text"] = batch.prompt_text
    # Unique retry identifier so the SFN execution name doesn't collide
    # with previous runs of the same batch.
    config_dict["_retry"] = str(time.time_ns())

    try:
        execution_arn = await asyncio.to_thread(
            start_workflow_execution,
            organization_id=organization_id,
            batch_id=batch_id,
            config=config_dict,
            user_id=user_id,
        )
    except Exception as exc:
        batch.status = "failed"
        batch.aggregate_metrics = {
            **(batch.aggregate_metrics or {}),
            "failure_error": "Failed to start Step Functions execution on retry",
        }
        try:
            await session.commit()
        except Exception:
            pass
        logger.exception(
            "Failed to start SFN execution on retry for batch %s: %s",
            batch_id, exc,
        )
        raise HTTPException(
            status_code=502,
            detail="Failed to start workflow execution. Please try again.",
        )

    logger.info(
        "Dispatched retry to Step Functions for batch %s: %s",
        batch_id, execution_arn,
    )
    wc = dict(batch.workflow_config or {})
    wc["_sfn_execution_arn"] = execution_arn
    batch.workflow_config = wc
    for _attempt in range(2):
        try:
            await session.commit()
            break
        except Exception as exc:
            if _attempt == 0 and is_transient_connection_error(exc):
                logger.warning(
                    "Transient DB error saving SFN ARN on retry for batch %s, "
                    "retrying: %s",
                    batch_id, exc,
                )
                try:
                    await session.rollback()
                except Exception:
                    pass
                batch.workflow_config = {
                    **(batch.workflow_config or {}),
                    "_sfn_execution_arn": execution_arn,
                }
                continue
            logger.warning(
                "Failed to persist SFN ARN on retry for batch %s (non-fatal): %s",
                batch_id, exc,
            )
            break

    return {"batch_id": batch_id, "status": "pending"}


async def _auto_score_batch(batch_id: str, organization_id: str) -> None:
    """Score a batch's completed runs using custom evaluators.

    Runs as a FastAPI background task after experiments finish on the ECS
    path so the caller doesn't need a separate ``POST /{batch_id}/scores``.
    """
    from evals.workflow_steps.base import get_db_session
    from .batch_eval_service import poll_batch_scores_core

    session: Optional[AsyncSession] = None
    try:
        session = await get_db_session()
        from db.models.eval_dataset import EvalSimulationBatch

        result = await session.execute(
            select(EvalSimulationBatch).where(
                EvalSimulationBatch.id == batch_id,
                EvalSimulationBatch.organization_id == organization_id,
            )
        )
        batch = result.scalar_one_or_none()
        if not batch:
            logger.warning("Auto-score: batch %s not found", batch_id)
            return

        await poll_batch_scores_core(
            session=session,
            batch=batch,
            organization_id=organization_id,
            run_custom_evaluators=True,
        )
        logger.info("Auto-score completed for batch %s", batch_id)
    except Exception:
        logger.exception("Auto-score failed for batch %s", batch_id)
    finally:
        if session:
            await session.close()


# ============================================================================
# Batch Scoring
# ============================================================================


@router.post("/{batch_id}/scores")
async def poll_batch_scores(
    batch_id: str,
    request: BatchScoresRequest,
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """
    Run custom evaluator scores on all completed runs in this batch.

    After scores are generated, updates eval_run_items.scores and computes
    batch aggregate_metrics. Langfuse-hosted/default evaluator scores are not
    polled or imported.
    """
    _check_auth(current_user)
    _check_org_access(current_user, request.organization_id)

    from db.models.eval_dataset import EvalSimulationBatch
    from .batch_eval_service import poll_batch_scores_core

    # Load batch
    result = await session.execute(
        select(EvalSimulationBatch).where(
            EvalSimulationBatch.id == batch_id,
            EvalSimulationBatch.organization_id == request.organization_id,
        )
    )
    batch = result.scalar_one_or_none()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    try:
        return await poll_batch_scores_core(
            session=session,
            batch=batch,
            organization_id=request.organization_id,
            max_wait_seconds=request.max_wait_seconds,
            poll_interval=request.poll_interval,
            min_evaluators_per_item=request.min_evaluators_per_item,
            run_custom_evaluators=request.run_custom_evaluators,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ============================================================================
# Trigger Prompt Optimizer from Batch
# ============================================================================


@router.post("/{batch_id}/optimize")
async def trigger_optimization_from_batch(
    batch_id: str,
    organization_id: str = Query(..., min_length=1),
    score_threshold: float = Query(
        default=60.0,
        ge=0,
        le=100,
        description="Minimum acceptable score on a 0-100 scale before a conversation is treated as needing improvement",
    ),
    max_changes: int = Query(default=5, ge=1, le=20),
    enable_ab_test: bool = Query(default=True),
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """
    Trigger the prompt optimization pipeline using scores from this batch.
    
    Skips Langfuse trace fetching (steps 1-3 of the optimizer pipeline) and
    instead loads scores from the batch's eval_run_items as input to the
    feedback agent.
    
    For A/B testing, skips running the production prompt experiment (already
    done via the batch) and only runs the staging (optimized) prompt. The
    batch scores serve as the production baseline.
    """
    _check_auth(current_user)
    _check_org_access(current_user, organization_id)

    from db.models.eval_dataset import EvalSimulationBatch

    # Validate batch
    result = await session.execute(
        select(EvalSimulationBatch).where(
            EvalSimulationBatch.id == batch_id,
            EvalSimulationBatch.organization_id == organization_id,
        )
    )
    batch = result.scalar_one_or_none()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    if batch.status != "completed":
        raise HTTPException(
            status_code=400,
            detail=f"Batch must be in 'completed' state to trigger optimization (current: {batch.status})"
        )

    if batch.optimization_run_id:
        raise HTTPException(
            status_code=400,
            detail=f"Batch already has an optimization run: {batch.optimization_run_id}"
        )

    user_id = str(current_user.id) if current_user else None

    # Update batch status
    batch.status = "optimizing"
    await session.commit()

    try:
        from prompt_optimizer.schemas.models import OptimizationConfig, OptimizationRunStatus
        from prompt_optimizer.pipeline import PromptOptimizationPipeline

        config = OptimizationConfig(
            organization_id=organization_id,
            score_threshold=_normalize_score_threshold(score_threshold),
            max_changes=max_changes,
            enable_ab_test=enable_ab_test,
            user_id=user_id,
            source_eval_batch_id=batch_id,
        )

        pipeline = PromptOptimizationPipeline()
        opt_result = await pipeline.run(config)

        # The pipeline reports failures in-band (status=failed) without raising.
        # Treat that as a failure here so the batch remains retryable.
        if opt_result.status == OptimizationRunStatus.FAILED:
            raise RuntimeError(opt_result.error or "Optimization pipeline returned failed status")

        # Link optimization run to batch
        batch.optimization_run_id = opt_result.run_id
        batch.status = "optimization_complete"
        await session.commit()

        from prompt_optimizer.api_schemas import OptimizationRunResponse

        ab_test_status = None
        ab_test_verdict = None
        if opt_result.ab_test_result:
            ab_test_status = opt_result.ab_test_result.status
            ab_test_verdict = opt_result.ab_test_result.result

        return OptimizationRunResponse(
            run_id=opt_result.run_id,
            organization_id=opt_result.organization_id,
            prompt_name=opt_result.prompt_name,
            status=opt_result.status.value,
            traces_fetched=opt_result.traces_fetched,
            traces_with_low_scores=opt_result.traces_with_low_scores,
            evaluators_analyzed=opt_result.evaluators_analyzed,
            failure_patterns_count=(
                len(opt_result.feedback_output.failure_patterns)
                if opt_result.feedback_output else 0
            ),
            changes_count=(
                len(opt_result.correction_output.changes)
                if opt_result.correction_output else 0
            ),
            started_at=opt_result.started_at,
            completed_at=opt_result.completed_at,
            duration_seconds=opt_result.duration_seconds,
            new_prompt_version=opt_result.new_prompt_version,
            new_prompt_label=opt_result.new_prompt_label,
            diff_summary=(
                opt_result.rewriter_output.diff_summary
                if opt_result.rewriter_output else None
            ),
            original_prompt=opt_result.original_prompt,
            new_prompt=opt_result.new_prompt,
            ab_test_status=ab_test_status,
            ab_test_result=ab_test_verdict,
            error=opt_result.error,
            warnings=opt_result.warnings,
        )

    except Exception as e:
        logger.error(f"Optimization from batch {batch_id} failed: {e}", exc_info=True)
        batch.status = "completed"  # Revert so user can retry
        batch.optimization_run_id = None
        await session.commit()
        raise HTTPException(status_code=500, detail=f"Optimization failed: {str(e)}")
