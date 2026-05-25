"""
FastAPI router for Prompt Optimization Pipeline.

Provides endpoints to trigger and monitor prompt optimization runs.
"""

import logging
import os
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user, get_auth_service, ensure_user_org_access
from auth.session_dependency import get_session
from auth.schemas import UserResponse

_opt_bearer = HTTPBearer(auto_error=False)


async def _get_optimizer_user_optional(
    credentials: HTTPAuthorizationCredentials | None = Depends(_opt_bearer),
    auth_service=Depends(get_auth_service),
) -> UserResponse | None:
    """Optional auth — returns None when no token is provided."""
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


from prompt_optimizer.api_schemas import (
    OptimizationRunRequest,
    OptimizationRunResponse,
    OptimizationStatusResponse,
    ABTestResponse,
    ABTestListItem,
)
from prompt_optimizer.schemas.models import OptimizationConfig, OptimizationRunStatus
from prompt_optimizer.pipeline import PromptOptimizationPipeline
from prompt_optimizer.services.tracking_service import TrackingService
from prompt_optimizer.services.ab_test_tracking import ABTestTrackingService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/prompt-optimizer", tags=["Prompt Optimizer"])


def _normalize_score_threshold(score_threshold: float) -> float:
    """Convert user-facing 0-100 thresholds into internal 0-1 scale."""
    return max(0.0, min(float(score_threshold) / 100.0, 1.0))


@router.post("/run", response_model=OptimizationRunResponse, status_code=status.HTTP_200_OK)
async def run_optimization(
    request: OptimizationRunRequest,
    current_user: UserResponse | None = Depends(_get_optimizer_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """
    Run the prompt optimization pipeline.
    
    This endpoint triggers a full optimization run that:
    1. Fetches traces from Langfuse within the specified date range
    2. Identifies low-scoring traces using configured evaluators
    3. Analyzes failure patterns using AI agents
    4. Generates and applies prompt improvements
    5. Uploads the new prompt to Langfuse and tracks in database
    
    Requires authentication and organization membership.
    """
    if current_user is None and os.getenv("PROMPT_OPTIMIZER_ALLOW_UNAUTH", "false").lower() != "true":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
    if current_user is not None:
        ensure_user_org_access(current_user, request.organization_id)

    user_id = str(current_user.id) if current_user else None
    logger.info(
        f"Optimization run requested by user {user_id} "
        f"for org {request.organization_id}"
    )
    
    # Validate date range
    if request.start_date >= request.end_date:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="start_date must be before end_date"
        )
    
    # Validate date range is not too wide (max 30 days for performance)
    date_diff = (request.end_date - request.start_date).days
    if date_diff > 30:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Date range too wide ({date_diff} days). Maximum allowed is 30 days."
        )
    
    try:
        # Build optimization config
        config = OptimizationConfig(
            organization_id=request.organization_id,
            since_date=request.start_date,
            until_date=request.end_date,
            max_traces=request.max_traces,
            score_threshold=_normalize_score_threshold(request.score_threshold),
            enable_ab_test=request.enable_ab_test,
            qualification_filter=request.qualification_filter,
            trace_quality_filter=request.trace_quality_filter,
            user_id=user_id,
        )
        
        # Run the pipeline
        pipeline = PromptOptimizationPipeline()
        result = await pipeline.run(config)
        
        # Build response
        ab_test_status = None
        ab_test_verdict = None
        if result.ab_test_result:
            ab_test_status = result.ab_test_result.status
            ab_test_verdict = result.ab_test_result.result
        
        response = OptimizationRunResponse(
            run_id=result.run_id,
            organization_id=result.organization_id,
            prompt_name=result.prompt_name,
            status=result.status.value,
            traces_fetched=result.traces_fetched,
            traces_with_low_scores=result.traces_with_low_scores,
            evaluators_analyzed=result.evaluators_analyzed,
            failure_patterns_count=(
                len(result.feedback_output.failure_patterns) 
                if result.feedback_output else 0
            ),
            changes_count=(
                len(result.correction_output.changes) 
                if result.correction_output else 0
            ),
            started_at=result.started_at,
            completed_at=result.completed_at,
            duration_seconds=result.duration_seconds,
            new_prompt_version=result.new_prompt_version,
            new_prompt_label=result.new_prompt_label,
            diff_summary=(
                result.rewriter_output.diff_summary 
                if result.rewriter_output else None
            ),
            original_prompt=result.original_prompt,
            new_prompt=result.new_prompt,
            ab_test_status=ab_test_status,
            ab_test_result=ab_test_verdict,
            error=result.error,
            warnings=result.warnings,
        )
        
        logger.info(
            f"Optimization run {result.run_id} completed with status {result.status.value}"
        )
        
        return response
        
    except ValueError as e:
        logger.error(f"Validation error in optimization run: {e}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        logger.exception(f"Error running optimization pipeline: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Pipeline execution failed: {str(e)}"
        )


@router.get("/runs/{run_id}", response_model=OptimizationStatusResponse)
async def get_run_status(
    run_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """
    Get the status of an optimization run.
    
    Useful for checking progress of long-running optimizations.
    """
    try:
        tracking_service = TrackingService()
        run_data = await tracking_service.get_run(run_id)
        
        if not run_data:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Run {run_id} not found"
            )
        ensure_user_org_access(current_user, str(run_data.get("organization_id")))
        
        return OptimizationStatusResponse(
            run_id=run_data.get("id", run_id),
            status=run_data.get("status", "unknown"),
            progress_message=run_data.get("progress_message"),
            started_at=run_data.get("run_started_at", datetime.now(timezone.utc)),
            completed_at=run_data.get("run_completed_at"),
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error fetching run status: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch run status: {str(e)}"
        )


@router.get("/runs", response_model=list[OptimizationStatusResponse])
async def list_runs(
    organization_id: str,
    limit: int = 10,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """
    List recent optimization runs for an organization.
    """
    try:
        ensure_user_org_access(current_user, organization_id)
        tracking_service = TrackingService()
        runs = await tracking_service.get_runs_for_org(organization_id, limit=limit)
        
        return [
            OptimizationStatusResponse(
                run_id=run.get("id", ""),
                status=run.get("status", "unknown"),
                progress_message=run.get("progress_message"),
                started_at=run.get("run_started_at", datetime.now(timezone.utc)),
                completed_at=run.get("run_completed_at"),
            )
            for run in runs
        ]
        
    except Exception as e:
        logger.exception(f"Error listing runs: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to list runs: {str(e)}"
        )


# ─────────────────────────────────────────────────────────────────────────────
# A/B Test Endpoints
# ─────────────────────────────────────────────────────────────────────────────


@router.get("/runs/{run_id}/ab-test", response_model=ABTestResponse)
async def get_ab_test_for_run(
    run_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """
    Get the A/B test comparison linked to an optimization run.

    Returns per-evaluator score comparisons, overall averages,
    and the pass/fail verdict.
    """
    try:
        tracking = ABTestTrackingService()
        row = await tracking.get_ab_test_for_optimization_run(run_id)

        if not row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No A/B test found for run {run_id}",
            )
        ensure_user_org_access(current_user, str(row.get("organization_id")))

        return _row_to_ab_test_response(row)

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error fetching A/B test for run {run_id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@router.get("/ab-tests/{ab_test_id}", response_model=ABTestResponse)
async def get_ab_test(
    ab_test_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Get a specific A/B test by its own ID."""
    try:
        tracking = ABTestTrackingService()
        row = await tracking.get_ab_test_run(ab_test_id)

        if not row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"A/B test {ab_test_id} not found",
            )
        ensure_user_org_access(current_user, str(row.get("organization_id")))

        return _row_to_ab_test_response(row)

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error fetching A/B test {ab_test_id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@router.get("/ab-tests", response_model=list[ABTestListItem])
async def list_ab_tests(
    organization_id: str,
    limit: int = 10,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """List A/B tests for an organization."""
    try:
        ensure_user_org_access(current_user, organization_id)
        tracking = ABTestTrackingService()
        rows = await tracking.get_ab_tests_for_org(organization_id, limit=limit)

        return [
            ABTestListItem(
                ab_test_run_id=r.get("id", ""),
                optimization_run_id=r.get("optimization_run_id", ""),
                prompt_name=r.get("prompt_name", ""),
                production_version=r.get("production_prompt_version"),
                staging_version=r.get("staging_prompt_version"),
                result=r.get("result"),
                status=r.get("status", "unknown"),
                production_overall_avg=r.get("production_overall_avg"),
                staging_overall_avg=r.get("staging_overall_avg"),
                started_at=r.get("started_at"),
                completed_at=r.get("completed_at"),
            )
            for r in rows
        ]

    except Exception as e:
        logger.exception(f"Error listing A/B tests: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _row_to_ab_test_response(row: dict) -> ABTestResponse:
    """Convert a DB row dict to an ABTestResponse."""
    from prompt_optimizer.api_schemas import EvaluatorComparisonItem

    per_evaluator: list[EvaluatorComparisonItem] = []

    prod_scores = row.get("production_scores") or {}
    staging_scores = row.get("staging_scores") or {}
    all_names = sorted(set(list(prod_scores.keys()) + list(staging_scores.keys())))

    for name in all_names:
        p = prod_scores.get(name, {})
        s = staging_scores.get(name, {})
        p_avg = p.get("avg_score", 0.0)
        s_avg = s.get("avg_score", 0.0)
        delta = s_avg - p_avg
        delta_pct = (delta / p_avg * 100) if p_avg else 0.0
        per_evaluator.append(
            EvaluatorComparisonItem(
                evaluator_name=name,
                production_avg=round(p_avg, 4),
                staging_avg=round(s_avg, 4),
                delta=round(delta, 4),
                delta_pct=round(delta_pct, 2),
                production_trace_count=p.get("trace_count", 0),
                staging_trace_count=s.get("trace_count", 0),
            )
        )

    return ABTestResponse(
        ab_test_run_id=row.get("id", ""),
        optimization_run_id=row.get("optimization_run_id", ""),
        organization_id=row.get("organization_id", ""),
        prompt_name=row.get("prompt_name", ""),
        production_version=row.get("production_prompt_version"),
        staging_version=row.get("staging_prompt_version"),
        datasets_used=row.get("datasets_used") or [],
        per_evaluator=per_evaluator,
        production_overall_avg=row.get("production_overall_avg"),
        staging_overall_avg=row.get("staging_overall_avg"),
        result=row.get("result"),
        status=row.get("status", "unknown"),
        error_message=row.get("error_message"),
        started_at=row.get("started_at"),
        completed_at=row.get("completed_at"),
    )
