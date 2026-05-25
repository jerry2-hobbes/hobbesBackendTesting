"""
Batch custom eval scoring API.

Provides endpoints to trigger on-demand batch scoring, manage
per-org scoring schedules, and list scoring run logs.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import ensure_user_org_access, get_auth_service
from auth.schemas import UserResponse
from auth.session_dependency import get_session
from db.models.eval_dataset import CustomEvalScoringRun, CustomEvalScoringSchedule

from .batch_scoring_service import BatchScoringService
from .custom_eval_service import CustomEvalService
from .schemas import (
    ActiveCriteriaResponse,
    ActiveCriterionItem,
    BatchScoringRunListResponse,
    BatchScoringRunResponse,
    BatchScoringScheduleResponse,
    BatchScoringScheduleUpdateRequest,
    BatchScoringTriggerRequest,
    BatchScoringTriggerResponse,
)

logger = logging.getLogger(__name__)
_STALE_RUN_MINUTES = 30

router = APIRouter(
    prefix="/api/evals/custom-eval-scoring",
    tags=["Custom Eval Batch Scoring"],
)
_eval_bearer = HTTPBearer(auto_error=False)


# ── Auth helpers (same pattern as batch_router / custom_eval_router) ──────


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


def _check_auth(current_user: UserResponse | None):
    if current_user is None and os.getenv("EVALS_ALLOW_UNAUTH", "false").lower() != "true":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")


def _check_org_access(current_user: UserResponse | None, organization_id: str) -> None:
    if current_user is None:
        return
    ensure_user_org_access(current_user, organization_id)


# ── Background task wrapper ──────────────────────────────────────────────


async def _execute_batch_scoring(
    *,
    run_id: str,
    organization_id: str,
    trigger_type: str = "on_demand",
    select_criteria_keys: list[str] | None = None,
    trace_ids: list[str] | None = None,
    max_traces: int = 200,
    user_id: str | None = None,
) -> None:
    """Background task that executes the scoring pipeline with its own DB session."""
    try:
        from db.postgres.postgres_session import get_postgres_session

        async with get_postgres_session() as session:
            service = BatchScoringService(session)
            await service.run_batch_scoring(
                organization_id=organization_id,
                trigger_type=trigger_type,
                run_id=run_id,
                select_criteria_keys=select_criteria_keys,
                trace_ids=trace_ids,
                max_traces=max_traces,
                user_id=user_id,
            )
    except Exception as exc:
        logger.exception(
            "Background batch scoring failed for org %s: %s",
            organization_id,
            exc,
        )
        # Fallback: mark run as failed using a fresh session so it doesn't
        # stay stuck in 'pending'/'running' forever.
        try:
            from db.postgres.postgres_session import get_postgres_session

            async with get_postgres_session() as fallback_session:
                from sqlalchemy import update
                now = datetime.now(timezone.utc)
                await fallback_session.execute(
                    update(CustomEvalScoringRun)
                    .where(
                        CustomEvalScoringRun.id == run_id,
                        CustomEvalScoringRun.status.in_(["pending", "running"]),
                    )
                    .values(
                        status="failed",
                        error_message=str(exc)[:2000],
                        completed_at=now,
                        updated_at=now,
                    )
                )
                await fallback_session.commit()
        except Exception as fallback_exc:
            logger.error(
                "CRITICAL: Fallback session also failed to mark run %s as failed: %s",
                run_id,
                fallback_exc,
            )


async def _cleanup_or_raise_inflight_runs(
    session: AsyncSession,
    *,
    organization_id: str,
) -> None:
    """
    Fail stale in-flight runs so new triggers aren't permanently blocked.

    Fresh `pending`/`running` runs still raise 409.
    """
    now = datetime.now(timezone.utc)
    result = await session.execute(
        select(CustomEvalScoringRun).where(
            CustomEvalScoringRun.organization_id == organization_id,
            CustomEvalScoringRun.status.in_(["pending", "running"]),
        )
    )
    in_flight = result.scalars().all()
    if not in_flight:
        logger.debug("No in-flight scoring runs for org %s", organization_id)
        return

    stale_updated = False
    for run in in_flight:
        reference_time = run.started_at or run.created_at
        # Defensive: make both datetimes timezone-aware for comparison
        if reference_time is not None and reference_time.tzinfo is None:
            reference_time = reference_time.replace(tzinfo=timezone.utc)

        age = (now - reference_time) if reference_time else None
        is_fresh = (
            reference_time is not None
            and age < timedelta(minutes=_STALE_RUN_MINUTES)
        )
        logger.info(
            "In-flight run %s: status=%s, reference_time=%s, age=%s, is_fresh=%s",
            run.id, run.status, reference_time, age, is_fresh,
        )
        if is_fresh:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"A scoring run is already in progress (run_id={run.id})",
            )
        original_status = run.status
        run.status = "failed"
        run.error_message = (
            f"Stale {original_status} run forcefully terminated by trigger endpoint"
        )
        run.completed_at = now
        stale_updated = True
        logger.info(
            "Marked stale run %s (was %s) as failed", run.id, original_status,
        )

    if stale_updated:
        # Keep stale-run updates in the same transaction as pending-run insert.
        await session.flush()


async def _acquire_trigger_serialization_lock(
    session: AsyncSession,
    *,
    organization_id: str,
) -> None:
    """
    Serialize trigger requests per organization to avoid check+insert races.

    Uses a transaction-scoped PostgreSQL advisory lock and no-ops for non-PG
    dialects (e.g., isolated unit tests).
    """
    bind = getattr(session, "bind", None)
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    if dialect_name != "postgresql":
        return

    result = await session.execute(
        text(
            """
            SELECT pg_try_advisory_xact_lock(
                hashtext(:lock_namespace),
                hashtext(:organization_id)
            )
            """
        ),
        {
            "lock_namespace": "custom_eval_scoring_trigger",
            "organization_id": organization_id,
        },
    )
    lock_acquired = bool(result.scalar())
    if not lock_acquired:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Another scoring trigger request is already being processed "
                "for this organization"
            ),
        )


# ── Endpoints ────────────────────────────────────────────────────────────


@router.post("/{org_id}/trigger", response_model=BatchScoringTriggerResponse)
async def trigger_batch_scoring(
    org_id: str,
    request: BatchScoringTriggerRequest,
    background_tasks: BackgroundTasks,
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Trigger on-demand batch scoring. Returns immediately; scoring runs in background."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    user_id = str(current_user.id) if current_user else None

    # Serialize concurrent triggers so the check+insert sequence is atomic.
    await _acquire_trigger_serialization_lock(
        session,
        organization_id=org_id,
    )

    # Concurrency check with stale cleanup.
    await _cleanup_or_raise_inflight_runs(
        session,
        organization_id=org_id,
    )

    # Create a placeholder run so we can return the ID immediately
    run = CustomEvalScoringRun(
        organization_id=org_id,
        trigger_type="on_demand",
        status="pending",
        select_criteria_keys=request.select_criteria_keys,
    )
    session.add(run)
    await session.flush()
    run_id = str(run.id)
    await session.commit()

    background_tasks.add_task(
        _execute_batch_scoring,
        run_id=run_id,
        organization_id=org_id,
        trigger_type="on_demand",
        select_criteria_keys=request.select_criteria_keys,
        trace_ids=request.trace_ids,
        max_traces=request.max_traces,
        user_id=user_id,
    )

    return BatchScoringTriggerResponse(
        run_id=run.id,
        organization_id=org_id,
        status="pending",
        message="Batch scoring triggered. Poll the run endpoint for progress.",
    )


@router.get("/{org_id}/schedule", response_model=BatchScoringScheduleResponse)
async def get_schedule(
    org_id: str,
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Get the scoring schedule / CDC config for an org."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    result = await session.execute(
        select(CustomEvalScoringSchedule).where(
            CustomEvalScoringSchedule.organization_id == org_id,
        )
    )
    schedule = result.scalar_one_or_none()
    if not schedule:
        raise HTTPException(status_code=404, detail="No scoring schedule found for this organization")
    return BatchScoringScheduleResponse.model_validate(schedule)


@router.put("/{org_id}/schedule", response_model=BatchScoringScheduleResponse)
async def update_schedule(
    org_id: str,
    request: BatchScoringScheduleUpdateRequest,
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Update the scoring schedule config (cron, enabled)."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    result = await session.execute(
        select(CustomEvalScoringSchedule).where(
            CustomEvalScoringSchedule.organization_id == org_id,
        )
    )
    schedule = result.scalar_one_or_none()
    if not schedule:
        # Auto-create
        user_id = str(current_user.id) if current_user else None
        schedule = CustomEvalScoringSchedule(
            organization_id=org_id,
            is_enabled=True,
            created_by_user_id=user_id,
            updated_by_user_id=user_id,
        )
        session.add(schedule)

    if request.is_enabled is not None:
        schedule.is_enabled = request.is_enabled
    if request.cron_expressions is not None:
        schedule.cron_expressions = request.cron_expressions

    if current_user:
        schedule.updated_by_user_id = str(current_user.id)

    await session.commit()
    await session.refresh(schedule)
    return BatchScoringScheduleResponse.model_validate(schedule)


@router.get("/{org_id}/runs", response_model=BatchScoringRunListResponse)
async def list_runs(
    org_id: str,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """List scoring run logs (paginated, newest first)."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    # Count total
    count_result = await session.execute(
        select(func.count()).select_from(CustomEvalScoringRun).where(
            CustomEvalScoringRun.organization_id == org_id,
        )
    )
    total = count_result.scalar_one()

    # Fetch page
    offset = (page - 1) * limit
    result = await session.execute(
        select(CustomEvalScoringRun)
        .where(CustomEvalScoringRun.organization_id == org_id)
        .order_by(CustomEvalScoringRun.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    runs = result.scalars().all()

    return BatchScoringRunListResponse(
        runs=[BatchScoringRunResponse.model_validate(r) for r in runs],
        total=total,
    )


@router.get("/{org_id}/runs/{run_id}", response_model=BatchScoringRunResponse)
async def get_run(
    org_id: str,
    run_id: str,
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Get a single scoring run detail."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    result = await session.execute(
        select(CustomEvalScoringRun).where(
            CustomEvalScoringRun.id == run_id,
            CustomEvalScoringRun.organization_id == org_id,
        )
    )
    run = result.scalar_one_or_none()
    if not run:
        raise HTTPException(status_code=404, detail="Scoring run not found")
    return BatchScoringRunResponse.model_validate(run)


@router.get("/{org_id}/active-criteria", response_model=ActiveCriteriaResponse)
async def get_active_criteria(
    org_id: str,
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """List criteria from the org's active eval set version."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    eval_service = CustomEvalService(session)
    active_pairs = await eval_service.list_active_versions_for_org(
        organization_id=org_id,
    )
    if not active_pairs:
        return ActiveCriteriaResponse(
            organization_id=org_id,
        )

    custom_set, version = active_pairs[0]  # 1 active set per org
    criteria = await eval_service.get_criteria_for_version(str(version.id))

    return ActiveCriteriaResponse(
        organization_id=org_id,
        eval_set_name=custom_set.name,
        version_id=str(version.id),
        criteria=[
            ActiveCriterionItem(
                id=c.id,
                key=c.key,
                name=c.name,
                rubric=c.rubric,
                score_type=c.score_type,
                pass_threshold=c.pass_threshold,
                weight=c.weight,
            )
            for c in criteria
        ],
    )
