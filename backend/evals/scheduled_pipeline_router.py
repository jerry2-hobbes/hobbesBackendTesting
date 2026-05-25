"""
Internal Scheduled Pipeline Router.

Provides endpoints triggered by EventBridge rules on a cadence.
These fan out to eligible organisations, run concurrency checks,
and dispatch knowledge-gap or prompt-optimization pipelines.

Security: Protected by a shared API key (``SCHEDULED_PIPELINE_API_KEY``
env var).  EventBridge rules include this key in the Authorization header.
"""

from __future__ import annotations

import hmac
import logging
import os
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.session_dependency import get_session

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/internal/scheduled",
    tags=["Scheduled Pipelines (Internal)"],
)


# ── Auth ──────────────────────────────────────────────────────────────


def _verify_internal_key(
    authorization: str = Header(..., alias="x-internal-api-key"),
) -> None:
    """Verify the shared internal API key for EventBridge-triggered calls."""
    expected = os.getenv("SCHEDULED_PIPELINE_API_KEY", "")
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Scheduled pipeline API key not configured",
        )
    if not hmac.compare_digest(authorization, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid internal API key",
        )


# ── Schemas ───────────────────────────────────────────────────────────


class ScheduledRunResult(BaseModel):
    organization_id: str
    status: str
    run_id: str | None = None
    batch_id: str | None = None
    error: str | None = None
    reason: str | None = None
    notification_sent: bool = False


class ScheduledPipelineResponse(BaseModel):
    pipeline: str
    eligible_orgs: int = 0
    results: list[ScheduledRunResult] = Field(default_factory=list)


# ── Endpoints ─────────────────────────────────────────────────────────


@router.post(
    "/knowledge-gaps",
    response_model=ScheduledPipelineResponse,
    dependencies=[Depends(_verify_internal_key)],
)
async def trigger_scheduled_knowledge_gaps(
    session: AsyncSession = Depends(get_session),
):
    """Fan out scheduled knowledge-gap analysis to all eligible orgs.

    Called by EventBridge on a daily cadence.
    """
    from evals.scheduled_pipeline_service import (
        get_eligible_kg_orgs,
        run_scheduled_knowledge_gap,
        send_scheduled_run_notification,
    )

    eligible = await get_eligible_kg_orgs(session)
    logger.info("Scheduled KG: %d eligible orgs", len(eligible))

    results: list[ScheduledRunResult] = []
    for org_info in eligible:
        org_id = org_info["organization_id"]
        try:
            result = await run_scheduled_knowledge_gap(
                session=session,
                organization_id=org_id,
                schedule_id=org_info["schedule_id"],
                auto_run_config=org_info.get("auto_run_config"),
            )
            # Send Slack notification
            notified = await send_scheduled_run_notification(
                organization_id=org_id,
                pipeline_type="knowledge_gap",
                result=result,
            )
            results.append(ScheduledRunResult(
                organization_id=org_id,
                status=result.get("status", "unknown"),
                run_id=result.get("run_id"),
                error=result.get("error"),
                reason=result.get("reason"),
                notification_sent=notified,
            ))
        except Exception as exc:
            logger.exception("Scheduled KG failed for org %s", org_id)
            try:
                await session.rollback()
            except Exception:
                pass
            results.append(ScheduledRunResult(
                organization_id=org_id,
                status="error",
                error=str(exc),
            ))

    return ScheduledPipelineResponse(
        pipeline="knowledge_gap",
        eligible_orgs=len(eligible),
        results=results,
    )


@router.post(
    "/optimization",
    response_model=ScheduledPipelineResponse,
    dependencies=[Depends(_verify_internal_key)],
)
async def trigger_scheduled_optimization(
    session: AsyncSession = Depends(get_session),
):
    """Fan out scheduled prompt optimization to all eligible orgs.

    Called by EventBridge on a weekly cadence.
    """
    from evals.scheduled_pipeline_service import (
        get_eligible_opt_orgs,
        run_scheduled_optimization,
        send_scheduled_run_notification,
    )

    eligible = await get_eligible_opt_orgs(session)
    logger.info("Scheduled optimization: %d eligible orgs", len(eligible))

    results: list[ScheduledRunResult] = []
    for org_info in eligible:
        org_id = org_info["organization_id"]
        try:
            result = await run_scheduled_optimization(
                session=session,
                organization_id=org_id,
                schedule_id=org_info["schedule_id"],
                auto_run_config=org_info.get("auto_run_config"),
            )
            notified = await send_scheduled_run_notification(
                organization_id=org_id,
                pipeline_type="optimization",
                result=result,
            )
            results.append(ScheduledRunResult(
                organization_id=org_id,
                status=result.get("status", "unknown"),
                batch_id=result.get("batch_id"),
                error=result.get("error"),
                reason=result.get("reason"),
                notification_sent=notified,
            ))
        except Exception as exc:
            logger.exception("Scheduled optimization failed for org %s", org_id)
            try:
                await session.rollback()
            except Exception:
                pass
            results.append(ScheduledRunResult(
                organization_id=org_id,
                status="error",
                error=str(exc),
            ))

    return ScheduledPipelineResponse(
        pipeline="optimization",
        eligible_orgs=len(eligible),
        results=results,
    )


# ── Org settings endpoints ────────────────────────────────────────────


class AutoPipelineSettingsResponse(BaseModel):
    """Current autonomous pipeline settings for an org."""
    knowledge_gap: AutoPipelineConfig | None = None
    optimization: AutoPipelineConfig | None = None


class AutoPipelineConfig(BaseModel):
    auto_run_enabled: bool = False
    auto_run_cadence_hours: int = 24
    auto_run_config: dict[str, Any] | None = None


class UpdateAutoPipelineRequest(BaseModel):
    pipeline: str = Field(..., pattern="^(knowledge_gap|optimization)$")
    auto_run_enabled: bool
    auto_run_cadence_hours: int | None = None
    auto_run_config: dict[str, Any] | None = None


# Note: These org-settings endpoints use the standard user auth
# (imported from the knowledge_gap_router pattern).

_settings_bearer = HTTPBearer(auto_error=False)


async def _get_settings_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_settings_bearer),
    session: AsyncSession = Depends(get_session),
) -> Any:
    from auth.services import AuthService

    auth_service = AuthService(session)
    if not credentials:
        if os.getenv("EVALS_ALLOW_UNAUTH", "false").lower() == "true":
            return None
        raise HTTPException(status_code=401, detail="Unauthorized")
    token = credentials.credentials
    session_info = await auth_service.validate_session_token(token)
    if not session_info:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return await auth_service.get_current_user(token)


def _check_org_access(user: Any, organization_id: str) -> None:
    """Enforce org membership for org-scoped settings endpoints.

    When ``EVALS_ALLOW_UNAUTH=true`` the auth dependency returns ``None``
    to allow unauthenticated dev/test access — honour that bypass here.
    """
    if user is None:
        if os.getenv("EVALS_ALLOW_UNAUTH", "false").lower() == "true":
            return
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization access cannot be verified without authentication",
        )
    from auth.dependencies import ensure_user_org_access
    ensure_user_org_access(user, organization_id)


@router.get(
    "/settings/{org_id}",
    response_model=AutoPipelineSettingsResponse,
)
async def get_auto_pipeline_settings(
    org_id: str,
    current_user=Depends(_get_settings_user),
    session: AsyncSession = Depends(get_session),
):
    """Get autonomous pipeline settings for an org."""
    _check_org_access(current_user, org_id)

    from db.models.knowledge_gap import (
        KnowledgeGapAnalysisSchedule,
        OptimizationPipelineSchedule,
    )

    # KG schedule
    kg_result = await session.execute(
        select(KnowledgeGapAnalysisSchedule).where(
            KnowledgeGapAnalysisSchedule.organization_id == org_id
        )
    )
    kg_sched = kg_result.scalar_one_or_none()

    # Optimization schedule
    opt_result = await session.execute(
        select(OptimizationPipelineSchedule).where(
            OptimizationPipelineSchedule.organization_id == org_id
        )
    )
    opt_sched = opt_result.scalar_one_or_none()

    return AutoPipelineSettingsResponse(
        knowledge_gap=AutoPipelineConfig(
            auto_run_enabled=kg_sched.auto_run_enabled if kg_sched else False,
            auto_run_cadence_hours=kg_sched.auto_run_cadence_hours if kg_sched else 24,
            auto_run_config=kg_sched.auto_run_config if kg_sched else None,
        ),
        optimization=AutoPipelineConfig(
            auto_run_enabled=opt_sched.auto_run_enabled if opt_sched else False,
            auto_run_cadence_hours=opt_sched.auto_run_cadence_hours if opt_sched else 168,
            auto_run_config=opt_sched.auto_run_config if opt_sched else None,
        ),
    )


@router.put(
    "/settings/{org_id}",
    response_model=AutoPipelineSettingsResponse,
)
async def update_auto_pipeline_settings(
    org_id: str,
    request: UpdateAutoPipelineRequest,
    current_user=Depends(_get_settings_user),
    session: AsyncSession = Depends(get_session),
):
    """Update autonomous pipeline settings for an org (opt-in/out)."""
    _check_org_access(current_user, org_id)

    from sqlalchemy import select as sa_select

    from db.models.knowledge_gap import (
        KnowledgeGapAnalysisSchedule,
        OptimizationPipelineSchedule,
    )

    if request.pipeline == "knowledge_gap":
        result = await session.execute(
            sa_select(KnowledgeGapAnalysisSchedule).where(
                KnowledgeGapAnalysisSchedule.organization_id == org_id
            )
        )
        sched = result.scalar_one_or_none()
        if not sched:
            sched = KnowledgeGapAnalysisSchedule(
                organization_id=org_id,
                is_enabled=True,
            )
            session.add(sched)
            await session.flush()
        sched.auto_run_enabled = request.auto_run_enabled
        if request.auto_run_cadence_hours is not None:
            sched.auto_run_cadence_hours = request.auto_run_cadence_hours
        if request.auto_run_config is not None:
            sched.auto_run_config = request.auto_run_config
    else:
        result = await session.execute(
            sa_select(OptimizationPipelineSchedule).where(
                OptimizationPipelineSchedule.organization_id == org_id
            )
        )
        sched = result.scalar_one_or_none()
        if not sched:
            sched = OptimizationPipelineSchedule(
                organization_id=org_id,
                is_enabled=True,
            )
            session.add(sched)
            await session.flush()
        sched.auto_run_enabled = request.auto_run_enabled
        if request.auto_run_cadence_hours is not None:
            sched.auto_run_cadence_hours = request.auto_run_cadence_hours
        if request.auto_run_config is not None:
            sched.auto_run_config = request.auto_run_config

    await session.commit()

    # Return updated settings
    return await get_auto_pipeline_settings(org_id, current_user, session)
