"""
Knowledge Gap Analysis API.

Endpoints for triggering the gap analysis pipeline, managing summaries,
and querying raw findings and runs.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Any, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Query, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import ensure_user_org_access, get_auth_service
from auth.schemas import UserResponse
from auth.session_dependency import get_session
from db.models.eval_dataset import EvalDataset, EvalRun, EvalRunItem, EvalSimulationBatch
from db.models.knowledge_gap import KnowledgeGapAnalysisRun
from evals.concurrency_utils import acquire_org_advisory_lock
from evals.knowledge_gap_dispatch import (
    dispatch_kg_run,
    execute_analysis_pipeline as _execute_analysis_pipeline,  # re-exported for back-compat
)
from onboarding.services.gap_training_service import (
    GapTrainingService,
    StartTrainingSessionResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/evals/knowledge-gaps",
    tags=["Knowledge Gap Analysis"],
)
_bearer = HTTPBearer(auto_error=False)
_KG_RUN_LOCK_NAMESPACE = "kg_pipeline"


# ── Response / Request schemas ────────────────────────────────────────────


class KGRunTriggerRequest(BaseModel):
    max_traces: int = Field(default=100, ge=1, le=1000)
    skip_consolidation: bool = False
    consolidation_since: Optional[datetime] = None
    reprocess_all: bool = False
    # Source attribution. Defaults preserve the existing on-demand UX (real
    # session traffic). To trigger a simulation analysis, pass
    # ``source_type="simulated"`` and the ``source_batch_id`` of an
    # EvalSimulationBatch the user owns.
    source_type: Literal["real_session", "simulated"] = "real_session"
    source_batch_id: Optional[UUID] = None

    @model_validator(mode="after")
    def _validate_source_consistency(self) -> "KGRunTriggerRequest":
        if self.skip_consolidation and (
            self.reprocess_all or self.consolidation_since is not None
        ):
            raise ValueError(
                "consolidation options cannot be used when skip_consolidation is true"
            )
        if self.source_type == "simulated" and self.source_batch_id is None:
            raise ValueError(
                "source_batch_id is required when source_type='simulated'"
            )
        if self.source_type == "real_session" and self.source_batch_id is not None:
            raise ValueError(
                "source_batch_id must be omitted when source_type='real_session'"
            )
        return self


class KGConsolidateRequest(BaseModel):
    since: Optional[datetime] = None
    reprocess_all: bool = False


class KGRunResponse(BaseModel):
    id: UUID
    organization_id: UUID
    trigger_type: str
    status: str
    source_type: str = "real_session"
    source_batch_id: Optional[UUID] = None
    trace_window_start: Optional[datetime] = None
    trace_window_end: Optional[datetime] = None
    traces_fetched: int = 0
    traces_flagged: int = 0
    traces_analyzed: int = 0
    findings_created: int = 0
    consolidation_status: Optional[str] = None
    summaries_created: int = 0
    error_message: Optional[str] = None
    metadata: Optional[dict[str, Any]] = Field(default=None, alias="extra_metadata")
    processed_trace_ids: Optional[list[str]] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    last_trace_created_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class KGRunListResponse(BaseModel):
    runs: list[KGRunResponse]
    total: int


class KGTriggerResponse(BaseModel):
    run_id: UUID
    organization_id: str
    status: str
    message: str


class KGRawFindingResponse(BaseModel):
    id: UUID
    organization_id: UUID
    run_id: UUID
    trace_id: str
    trace_created_at: Optional[datetime] = None
    finding_data: dict[str, Any]
    is_consolidated: bool
    created_at: datetime
    session_id: Optional[str] = None
    # Source attribution derived from the parent run row (set by the router
    # after loading the finding so the model itself doesn't need a column).
    source_type: Optional[str] = None
    source_batch_id: Optional[UUID] = None
    provenance_type: Literal["session", "simulation", "trace"] = "trace"
    provenance_label: Optional[str] = None
    eval_batch_id: Optional[UUID] = None
    eval_batch_name: Optional[str] = None
    eval_dataset_name: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class KGInProgressPromptUpdate(BaseModel):
    batch_id: UUID
    status: str
    started_at: datetime


class KGLastPromptUpdateOutcome(BaseModel):
    """Outcome of the most recent prompt-update attempt for a gap.

    Populated by terminal-reconciliation and consumed by State 5 on the KG
    detail panel. ``null`` on the parent response whenever no failed attempt
    is outstanding (never attempted, last attempt succeeded, or user just
    retried).
    """

    status: Literal["no_changes", "failed", "incomplete"]
    batch_id: UUID
    failed_at: datetime
    error: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class KGInFlightCapture(BaseModel):
    """In-flight product-capture state for a knowledge gap.

    Populated server-side by the capture service after reconciling any
    orphan transient state. ``null`` on the parent response when no live
    linked Demo Studio session exists. Drives the in-flight indicator and
    "View capture" button on the gap detail panel.
    """

    session_id: UUID
    status: Literal["launching", "active", "processing", "complete", "failed", "abandoned"]
    started_at: datetime
    completed_at: Optional[datetime] = None
    organization_video_id: Optional[UUID] = None
    video_ready: bool = False
    error_message: Optional[str] = None
    live_view_url: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class KGSummaryResponse(BaseModel):
    id: UUID
    organization_id: UUID
    topic: str
    category: str
    summary: str
    occurrence_count: int
    raw_finding_ids: Optional[list[str]] = None
    findings: Optional[list[KGRawFindingResponse]] = None
    suggested_action: Optional[str] = None
    status: str
    source_type: str = "real_session"
    first_seen_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    dismissed_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None
    # Classification of where this gap's fix lives (nullable until backfill lands)
    resolution_type: Optional[str] = None
    resolution_type_confidence: Optional[float] = None
    # Prompt-update-resolution attribution (nullable for manual/legacy resolutions)
    resolved_by_user_id: Optional[UUID] = None
    resolved_by_prompt_version_id: Optional[UUID] = None
    resolved_by_optimization_batch_id: Optional[UUID] = None
    # Integer version number for the prompt version referenced by
    # ``resolved_by_prompt_version_id`` — server-side enriched via JOIN so the
    # detail-panel modal can call ``/prompt-versions/.../diff`` directly
    # without an intermediate UUID→int lookup round-trip.
    resolved_by_prompt_version_number: Optional[int] = None
    # Display name for ``resolved_by_user_id``, resolved server-side so the
    # resolved-banner row can render "by {name} on {date}" without a second
    # fetch.
    resolved_by_display_name: Optional[str] = None
    # Asset-attached resolution attribution (nullable for prompt-update /
    # manual / dismissed rows). When set, the resolved banner renders
    # "Resolved with: <asset title>".
    resolved_by_organization_video_id: Optional[UUID] = None
    resolved_by_presentation_deck_id: Optional[UUID] = None
    resolved_by_asset_type: Optional[Literal["video", "presentation_deck"]] = None
    resolved_by_asset_title: Optional[str] = None
    # Training-session resolution attribution. Populated when an
    # ``unanswered_question`` gap is resolved by an authenticated user
    # answering it through the in-platform training modal. The resolved
    # banner branches on this to render "Resolved via training session".
    resolved_by_training_session_id: Optional[UUID] = None
    # Server-side enriched FK — the interviewer that owns the resolving
    # training session. Lets the FE call /interviewers/{id}/sessions/{id}
    # directly without a second lookup. Mirrors
    # resolved_by_prompt_version_number — best-effort enrichment, stays None
    # if the JOIN fails.
    resolved_by_training_session_interviewer_id: Optional[UUID] = None
    # Auto-regen-produced prompt version for training-resolved gaps. When
    # populated, the resolved-banner can render a prior→after diff modal the
    # same way it does for prompt-update-resolved gaps. Number is server-side
    # enriched via JOIN — same pattern as resolved_by_prompt_version_number.
    auto_regen_prompt_version_id: Optional[UUID] = None
    auto_regen_prompt_version_number: Optional[int] = None
    # In-flight prompt optimization batch for this summary (null when none running)
    in_progress_prompt_update: Optional[KGInProgressPromptUpdate] = None
    # Outcome of the most recent prompt-update attempt (null when no failed
    # attempt is outstanding). Drives State 5 on the detail panel.
    last_prompt_update_outcome: Optional[KGLastPromptUpdateOutcome] = None
    # In-flight product-capture state for this summary (null when no live
    # linked Demo Studio session exists). Drives the "Capture in progress"
    # / "Capture ready" cards on the gap detail panel.
    in_flight_capture: Optional[KGInFlightCapture] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class KGSummaryListResponse(BaseModel):
    summaries: list[KGSummaryResponse]
    total: int


class KGRawFindingListResponse(BaseModel):
    findings: list[KGRawFindingResponse]
    total: int


class KGReportResponse(BaseModel):
    organization_id: str
    total_active_summaries: int
    categories: list[dict[str, Any]]
    # Active summary count by source bucket. Drives the sidebar count badge.
    by_source: dict[str, int] = Field(
        default_factory=lambda: {"real_session": 0, "simulated": 0}
    )
    latest_run: Optional[dict[str, Any]] = None


# ── Auth helpers ──────────────────────────────────────────────────────────


async def _get_user_optional(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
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
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized"
        )


def _check_org_access(current_user: UserResponse | None, organization_id: str) -> None:
    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization access cannot be verified without authentication",
        )
    ensure_user_org_access(current_user, organization_id)


async def _acquire_knowledge_gap_run_lock(
    session: AsyncSession,
    organization_id: str,
    source_type: str = "real_session",
) -> None:
    """Acquire the source-typed KG run lock.

    Namespaced by source_type to match the lock key used inline by
    trigger_analysis (``f"{_KG_RUN_LOCK_NAMESPACE}_{source_type}"``).
    Both endpoints must share the same key so the guard-check + run-row
    insert is serialised across concurrent analysis/consolidation
    triggers for the same org/source_type, preventing TOCTOU races.
    """
    await acquire_org_advisory_lock(
        session, f"{_KG_RUN_LOCK_NAMESPACE}_{source_type}", organization_id,
    )


# ── Background helpers ────────────────────────────────────────────────────
#
# _execute_analysis_pipeline is imported from evals.knowledge_gap_dispatch and
# re-exported above for backwards compatibility (kept under the same name in
# case any external code imported it from this module).


async def _execute_consolidation(
    *,
    run_id: str,
    organization_id: str,
    since: datetime | None = None,
    reprocess_all: bool = False,
) -> None:
    """Background task for standalone consolidation."""
    try:
        from db.postgres.postgres_session import get_postgres_session
        from evals.knowledge_gap_service import KnowledgeGapService

        async with get_postgres_session() as session:
            service = KnowledgeGapService(session)
            await service.run_consolidation_standalone(
                organization_id=organization_id,
                run_id=run_id,
                since=since,
                reprocess_all=reprocess_all,
            )
    except Exception as exc:
        logger.exception(
            "Background consolidation failed for org %s: %s",
            organization_id,
            exc,
        )
        try:
            from db.postgres.postgres_session import get_postgres_session
            from sqlalchemy import update

            async with get_postgres_session() as fallback:
                from datetime import timezone

                now = datetime.now(timezone.utc)
                await fallback.execute(
                    update(KnowledgeGapAnalysisRun)
                    .where(KnowledgeGapAnalysisRun.id == run_id)
                    .values(
                        status="failed",
                        error_message=f"Consolidation error: {exc}"[:2000],
                        completed_at=now,
                    )
                )
                await fallback.commit()
        except Exception:
            logger.exception("Failed to mark consolidation run %s as failed", run_id)


# ── Endpoints ─────────────────────────────────────────────────────────────


@router.post(
    "/{org_id}/runs",
    response_model=KGTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_analysis(
    org_id: str,
    request: KGRunTriggerRequest,
    background_tasks: BackgroundTasks,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Trigger the full knowledge gap analysis pipeline (collection + consolidation).

    Accepts ``source_type="simulated"`` with a ``source_batch_id`` to analyse
    a specific eval simulation batch. Defaults to ``real_session`` for the
    historical on-demand UX.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_service import KnowledgeGapService

    service = KnowledgeGapService(session)

    source_type = request.source_type
    source_batch_id_str: str | None = (
        str(request.source_batch_id) if request.source_batch_id else None
    )

    # Validate that the referenced simulation batch exists and belongs to this
    # org. Done before the placeholder row insert so we can return a clean 400
    # without leaving an orphan run row behind.
    if source_type == "simulated":
        batch_result = await session.execute(
            select(EvalSimulationBatch.id).where(
                EvalSimulationBatch.id == request.source_batch_id,
                EvalSimulationBatch.organization_id == org_id,
            )
        )
        if batch_result.scalar_one_or_none() is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="source_batch_id does not match any simulation batch in this organization",
            )

    # Advisory lock serialises the guard-check + row-insert to prevent TOCTOU races.
    # Namespace by source_type so a real-session run and a simulated run can
    # serialise independently and run in parallel.
    await acquire_org_advisory_lock(
        session, f"{_KG_RUN_LOCK_NAMESPACE}_{source_type}", org_id,
    )

    # Concurrency check — raise 409 if another run *of the same source_type*
    # is in progress.
    from datetime import timezone
    try:
        await service._concurrency_guard(
            org_id,
            datetime.now(timezone.utc),
            exclude_run_id=None,
            source_type=source_type,
        )
    except RuntimeError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e),
        )

    # Create placeholder run with source attribution
    run = KnowledgeGapAnalysisRun(
        organization_id=org_id,
        trigger_type="on_demand",
        status="pending",
        source_type=source_type,
        source_batch_id=request.source_batch_id,
    )
    session.add(run)
    await session.flush()
    run_id = str(run.id)
    await session.commit()

    user_id = str(current_user.id) if current_user else None

    try:
        await dispatch_kg_run(
            run_id=run_id,
            organization_id=org_id,
            trigger_type="on_demand",
            max_traces=request.max_traces,
            skip_consolidation=request.skip_consolidation,
            consolidation_since=request.consolidation_since,
            reprocess_all=request.reprocess_all,
            user_id=user_id,
            source_type=source_type,
            source_batch_id=source_batch_id_str,
            background_tasks=background_tasks,
        )
    except RuntimeError as exc:
        # SFN failed to start — mark the placeholder run failed so the
        # concurrency guard doesn't block subsequent attempts.
        _fail_result = await session.execute(
            select(KnowledgeGapAnalysisRun).where(
                KnowledgeGapAnalysisRun.id == run_id,
                KnowledgeGapAnalysisRun.organization_id == org_id,
            )
        )
        _fail_run = _fail_result.scalar_one_or_none()
        if _fail_run:
            _fail_run.status = "failed"
            _fail_run.error_message = str(exc)[:2000]
            await session.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to start analysis pipeline. Please try again.",
        )

    return KGTriggerResponse(
        run_id=run.id,
        organization_id=org_id,
        status="pending",
        message="Analysis pipeline queued",
    )


@router.post(
    "/{org_id}/consolidate",
    response_model=KGTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_consolidation(
    org_id: str,
    request: KGConsolidateRequest,
    background_tasks: BackgroundTasks,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Trigger standalone re-consolidation of raw findings."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_service import KnowledgeGapService

    service = KnowledgeGapService(session)

    # Advisory lock serialises the guard-check + row-insert to prevent TOCTOU
    # races. Consolidation is real-session only, so it shares the
    # ``kg_pipeline_real_session`` lock with trigger_analysis and the SFN guard.
    await _acquire_knowledge_gap_run_lock(session, org_id, source_type="real_session")

    # Concurrency check — raise 409 if another run is in progress
    from datetime import timezone as _tz
    try:
        await service._concurrency_guard(
            org_id,
            datetime.now(_tz.utc),
            exclude_run_id=None,
        )
    except RuntimeError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e),
        )

    run = KnowledgeGapAnalysisRun(
        organization_id=org_id,
        trigger_type="on_demand",
        status="pending",
        extra_metadata={"standalone_consolidation": True},
    )
    session.add(run)
    await session.flush()
    run_id = str(run.id)
    await session.commit()

    background_tasks.add_task(
        _execute_consolidation,
        run_id=run_id,
        organization_id=org_id,
        since=request.since,
        reprocess_all=request.reprocess_all,
    )

    return KGTriggerResponse(
        run_id=run.id,
        organization_id=org_id,
        status="pending",
        message="Consolidation queued",
    )


@router.get("/{org_id}/runs", response_model=KGRunListResponse)
async def list_runs(
    org_id: str,
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    source_type: Optional[Literal["real_session", "simulated"]] = Query(
        None, description="Filter to a single source bucket. Omit to return both."
    ),
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """List analysis runs for an organisation."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_service import KnowledgeGapService

    service = KnowledgeGapService(session)
    offset = (page - 1) * limit
    runs, total = await service.get_runs(
        org_id, limit=limit, offset=offset, source_type=source_type,
    )
    return KGRunListResponse(
        runs=[KGRunResponse.model_validate(r) for r in runs],
        total=total,
    )


@router.get("/{org_id}/runs/{run_id}", response_model=KGRunResponse)
async def get_run(
    org_id: str,
    run_id: str,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Get a single run's details."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_service import KnowledgeGapService

    service = KnowledgeGapService(session)
    run = await service.get_run(run_id, org_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    return KGRunResponse.model_validate(run)


@router.get("/{org_id}/report", response_model=KGReportResponse)
async def get_report(
    org_id: str,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Get an aggregated knowledge gap report."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_service import KnowledgeGapService

    service = KnowledgeGapService(session)
    return await service.get_gap_report(org_id)


@router.get("/{org_id}/summaries", response_model=KGSummaryListResponse)
async def list_summaries(
    org_id: str,
    status_filter: str | None = Query(
        "active",
        alias="status",
        description=(
            "Single status or comma-separated list "
            "(e.g. 'active,resolving_via_prompt')."
        ),
    ),
    category: str | None = Query(None, description="Filter by category (e.g., knowledge_gap, segment_mismatch)"),
    resolution_type: str | None = Query(
        None,
        description="Filter by resolution type: prompt_update | other",
    ),
    sort_by: str = Query("occurrence_count_desc", description="occurrence_count_desc | first_seen_desc"),
    include_evidence: bool = Query(False, description="Include raw findings for each summary"),
    source_type: Optional[Literal["real_session", "simulated"]] = Query(
        None, description="Filter to a single source bucket. Omit to return both."
    ),
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """List consolidated knowledge gap summaries."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_service import KnowledgeGapService

    service = KnowledgeGapService(session)
    offset = (page - 1) * limit
    summaries, total = await service.get_summaries(
        org_id,
        status_filter=status_filter,
        category=category,
        resolution_type=resolution_type,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
        include_findings=include_evidence,
        source_type=source_type,
    )
    # Enrich each summary with its in-flight product-capture state. The
    # capture service reconciles orphan transient state before reading, so
    # gaps whose linked session has terminated reappear as active here.
    capture_states: dict[UUID, Any] = {}
    try:
        from evals.knowledge_gap_capture_service import KnowledgeGapCaptureService

        try:
            org_uuid_for_states = UUID(org_id)
        except ValueError:
            org_uuid_for_states = None
        if org_uuid_for_states is not None:
            capture_service = KnowledgeGapCaptureService(session)
            capture_states = await capture_service.batch_get_capture_states(
                org_id=org_uuid_for_states,
                summary_ids=[s.id for s in summaries],
            )
    except Exception:
        logger.warning(
            "Failed to batch-load capture states for list_summaries", exc_info=True
        )
        capture_states = {}

    response_items: list[KGSummaryResponse] = []
    for s in summaries:
        response = KGSummaryResponse.model_validate(s)
        state = capture_states.get(s.id)
        if state is not None:
            response.in_flight_capture = KGInFlightCapture.model_validate(state)
        response_items.append(response)
    return KGSummaryListResponse(summaries=response_items, total=total)


@router.get("/{org_id}/summaries/{summary_id}", response_model=KGSummaryResponse)
async def get_summary(
    org_id: str,
    summary_id: str,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Fetch a single summary by id, regardless of status.

    Used by the Active Gaps detail panel when the selected summary has
    dropped off the list filter (e.g. just transitioned to ``resolved``).
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_service import KnowledgeGapService

    service = KnowledgeGapService(session)
    summary = await service.get_summary_by_id(org_id, summary_id)
    if summary is None:
        raise HTTPException(status_code=404, detail="Summary not found")

    response = KGSummaryResponse.model_validate(summary)

    # Enrich with in-flight product-capture state (best-effort). Reconciles
    # any orphan transient status server-side before the read.
    try:
        from evals.knowledge_gap_capture_service import KnowledgeGapCaptureService

        capture_service = KnowledgeGapCaptureService(session)
        state = await capture_service.get_capture_state_for_gap(
            org_id=UUID(org_id),
            summary_id=UUID(summary_id),
        )
        if state is not None:
            response.in_flight_capture = KGInFlightCapture.model_validate(state)
    except Exception:
        logger.warning(
            "Failed to load in_flight_capture for summary %s", summary_id, exc_info=True
        )

    return response


@router.get("/{org_id}/summaries/{summary_id}/findings", response_model=list[KGRawFindingResponse])
async def list_summary_raw_findings(
    org_id: str,
    summary_id: str,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """List raw findings for a specific summary.

    Each finding is enriched with the parent run's ``source_type`` and
    ``source_batch_id`` (resolved via a single batched query) so the UI can
    surface per-evidence source attribution without follow-up requests.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_service import KnowledgeGapService

    service = KnowledgeGapService(session)
    findings, session_map = await service.get_raw_findings_for_summary(org_id, summary_id)

    # Batch-resolve run -> (source_type, source_batch_id) for the finding set
    run_source_map: dict[str, tuple[str, Optional[UUID]]] = {}
    run_ids = list({str(f.run_id) for f in findings if f.run_id})
    if run_ids:
        run_rows = await session.execute(
            select(
                KnowledgeGapAnalysisRun.id,
                KnowledgeGapAnalysisRun.source_type,
                KnowledgeGapAnalysisRun.source_batch_id,
            ).where(
                KnowledgeGapAnalysisRun.id.in_(run_ids),
                KnowledgeGapAnalysisRun.organization_id == org_id,
            )
        )
        for row in run_rows.all():
            run_source_map[str(row[0])] = (
                row[1] or "real_session",
                row[2],
            )

    # Batch-resolve trace_id -> eval simulation provenance. Some legacy KG
    # rows were defaulted to source_type="real_session" even though their
    # traces came from simulation batches, so provenance is derived from the
    # concrete linked record when possible.
    eval_trace_map: dict[str, dict[str, Any]] = {}
    trace_ids = list({f.trace_id for f in findings if f.trace_id})
    if trace_ids:
        eval_rows = await session.execute(
            select(
                EvalRunItem.trace_id,
                EvalRunItem.langfuse_trace_id,
                EvalSimulationBatch.id,
                EvalSimulationBatch.name,
                EvalDataset.name,
            )
            .join(EvalRun, EvalRun.id == EvalRunItem.run_id)
            .join(EvalSimulationBatch, EvalSimulationBatch.id == EvalRun.batch_id)
            .outerjoin(EvalDataset, EvalDataset.id == EvalRun.dataset_id)
            .where(
                EvalRun.organization_id == org_id,
                (
                    EvalRunItem.trace_id.in_(trace_ids)
                    | EvalRunItem.langfuse_trace_id.in_(trace_ids)
                ),
            )
        )
        for row in eval_rows.all():
            for trace_key in (row[0], row[1]):
                if not trace_key:
                    continue
                eval_trace_map[str(trace_key)] = {
                    "batch_id": row[2],
                    "batch_name": row[3],
                    "dataset_name": row[4],
                }

    result = []
    for f in findings:
        resp = KGRawFindingResponse.model_validate(f)
        resp.session_id = session_map.get(f.trace_id)
        src = run_source_map.get(str(f.run_id))
        if src:
            resp.source_type, resp.source_batch_id = src
        eval_provenance = eval_trace_map.get(f.trace_id)
        if resp.session_id:
            resp.provenance_type = "session"
            resp.provenance_label = "Session"
        elif eval_provenance:
            resp.provenance_type = "simulation"
            resp.provenance_label = "Simulation"
            resp.eval_batch_id = eval_provenance["batch_id"]
            resp.eval_batch_name = eval_provenance["batch_name"]
            resp.eval_dataset_name = eval_provenance["dataset_name"]
        else:
            resp.provenance_type = "trace"
            resp.provenance_label = "Trace only"
        result.append(resp)
    return result


@router.get("/{org_id}/raw-findings", response_model=KGRawFindingListResponse)
async def list_raw_findings(
    org_id: str,
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """List raw findings (debug/audit view)."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_service import KnowledgeGapService

    service = KnowledgeGapService(session)
    offset = (page - 1) * limit
    findings, total = await service.get_raw_findings(org_id, limit=limit, offset=offset)
    return KGRawFindingListResponse(
        findings=[KGRawFindingResponse.model_validate(f) for f in findings],
        total=total,
    )


@router.patch(
    "/{org_id}/summaries/{summary_id}/dismiss",
    response_model=KGSummaryResponse,
)
async def dismiss_summary(
    org_id: str,
    summary_id: str,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Dismiss a knowledge gap summary."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_service import KnowledgeGapService

    service = KnowledgeGapService(session)
    try:
        summary = await service.dismiss_summary(summary_id, org_id)
        return KGSummaryResponse.model_validate(summary)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception:
        logger.exception("Failed to dismiss summary %s", summary_id)
        raise HTTPException(status_code=500, detail="Failed to dismiss summary. Please try again.")


@router.patch(
    "/{org_id}/summaries/{summary_id}/resolve",
    response_model=KGSummaryResponse,
)
async def resolve_summary(
    org_id: str,
    summary_id: str,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Mark a knowledge gap summary as resolved."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_service import KnowledgeGapService

    service = KnowledgeGapService(session)
    try:
        summary = await service.resolve_summary(summary_id, org_id)
        return KGSummaryResponse.model_validate(summary)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception:
        logger.exception("Failed to resolve summary %s", summary_id)
        raise HTTPException(status_code=500, detail="Failed to resolve summary. Please try again.")


# ── KG → Prompt update auto-apply flow ────────────────────────────────


class ResolveWithPromptUpdateResponse(BaseModel):
    batch_id: UUID
    status: str
    message: str


@router.post(
    "/{org_id}/summaries/{summary_id}/resolve-with-prompt-update",
    response_model=ResolveWithPromptUpdateResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def resolve_with_prompt_update(
    org_id: str,
    summary_id: str,
    background_tasks: BackgroundTasks,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
) -> ResolveWithPromptUpdateResponse:
    """Kick off an auto-apply prompt-optimization run for a prompt-fixable gap.

    Validates:
      - auth/org access (422 if missing)
      - resolution_type == "prompt_update" (422 otherwise)
      - status == "active" (422 otherwise — rejects already-resolved/dismissed)
      - no in-flight batch already covers this summary (409 if one exists)

    Atomically transitions summary.status = "resolving_via_prompt" and queues
    the batch so subsequent GETs (and a double-click) see the locked state.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from db.models.knowledge_gap import KnowledgeGapSummary
    from db.models.eval_dataset import EvalSimulationBatch
    from evals.optimization_workflow_router import (
        OptimizationWorkflowRequest,
        _queue_workflow_batch,
    )
    from evals.optimization_workflow_service import _TERMINAL_STATUSES
    from sqlalchemy import String as _SAString, cast, or_

    # 1. Load the summary scoped to the org.
    # Row-lock the summary up front to serialize concurrent resolve attempts on
    # the same gap. Without this, two requests can both read status='active',
    # both flush 'resolving_via_prompt', and the second's 409 rollback then
    # overwrites the first's legitimate transition — leaving the batch running
    # against an 'active' row and tripping mark_resolved_by_prompt_version's
    # invariant check on completion.
    summary_result = await session.execute(
        select(KnowledgeGapSummary)
        .where(
            KnowledgeGapSummary.id == summary_id,
            KnowledgeGapSummary.organization_id == org_id,
        )
        .with_for_update()
    )
    summary = summary_result.scalar_one_or_none()
    if summary is None:
        raise HTTPException(status_code=404, detail="Knowledge gap summary not found")

    # 2. resolution_type gate (defense-in-depth — frontend also gates the button).
    if summary.resolution_type != "prompt_update":
        raise HTTPException(
            status_code=422,
            detail=(
                "Summary is not classified as prompt-fixable "
                f"(resolution_type={summary.resolution_type or 'null'})"
            ),
        )

    # 3. Status gate.
    if summary.status == "resolving_via_prompt":
        raise HTTPException(
            status_code=409,
            detail="A prompt-update optimization run is already in progress for this summary",
        )
    if summary.status != "active":
        raise HTTPException(
            status_code=422,
            detail=f"Summary is not active (status={summary.status}); cannot start a prompt update",
        )

    # 4. Belt-and-suspenders idempotency: reject if any non-terminal batch already
    # references this summary id in workflow_config.knowledge_gap_summary_ids.
    # Uses a text-search filter because JSONB containment requires a cast that
    # differs by driver; the uuid string is safe to embed.
    conflict_result = await session.execute(
        select(EvalSimulationBatch).where(
            EvalSimulationBatch.organization_id == org_id,
            EvalSimulationBatch.status.notin_(_TERMINAL_STATUSES),
            cast(EvalSimulationBatch.workflow_config, _SAString).ilike(f'%"{summary_id}"%'),
        )
    )
    for conflict in conflict_result.scalars().all():
        kg_ids = (conflict.workflow_config or {}).get("knowledge_gap_summary_ids") or []
        if any(str(kg_id) == str(summary_id) for kg_id in kg_ids):
            raise HTTPException(
                status_code=409,
                detail=f"An in-flight optimization batch ({conflict.id}) already covers this summary",
            )

    # 5. Build the templated improvement_request.
    improvement_request = _build_kg_improvement_request(summary)

    try:
        request = OptimizationWorkflowRequest(
            mode="batch_simulation",
            knowledge_gap_summary_ids=[UUID(str(summary.id))],
            knowledge_gap_triggered_by_user_id=(
                UUID(str(current_user.id)) if current_user else None
            ),
            # Validator will force these, but setting them explicitly keeps the
            # request coherent and self-documenting if inspected in logs.
            skip_baseline_scoring=True,
            skip_ab_test_on_apply=True,
            pause_before_apply=False,
            enable_ab_test=False,
            optimization_intent="targeted_revision",
            improvement_request=improvement_request,
        )
    except Exception as validation_error:
        logger.exception(
            "resolve_with_prompt_update: failed to build OptimizationWorkflowRequest "
            "for summary %s",
            summary_id,
        )
        raise HTTPException(
            status_code=500,
            detail=f"Failed to start prompt update flow: {validation_error}",
        )

    # 6. Transition the summary BEFORE queueing so the status change and the
    # batch insert ride the same commit inside _queue_workflow_batch, and the
    # SELECT FOR UPDATE lock from step 1 still holds. This prevents a concurrent
    # dismiss_summary / resolve_summary from being silently overwritten by a
    # later status assignment, and guarantees the batch never runs against an
    # 'active' row (which would break mark_resolved_by_prompt_version's
    # invariant check). On queue failure, session.rollback() discards both.
    summary.status = "resolving_via_prompt"
    summary.last_prompt_update_outcome = None

    try:
        start_response = await _queue_workflow_batch(
            session=session,
            background_tasks=background_tasks,
            org_id=org_id,
            request=request,
            current_user=current_user,
            message="Prompt-update optimization started for knowledge gap",
        )
    except HTTPException:
        # Queue rejected the request (e.g. 409 from concurrency guard).
        # _queue_workflow_batch may have committed unrelated cleanup before
        # raising; explicitly revert the in-memory summary change so the
        # caller's session reflects the actual on-disk state.
        await session.rollback()
        raise
    except Exception:
        await session.rollback()
        logger.exception(
            "resolve_with_prompt_update: _queue_workflow_batch failed for summary %s",
            summary_id,
        )
        raise HTTPException(
            status_code=500,
            detail="Failed to queue prompt update workflow. Please try again.",
        )

    return ResolveWithPromptUpdateResponse(
        batch_id=UUID(start_response.batch_id),
        status=start_response.status,
        message=start_response.message,
    )


def _build_kg_improvement_request(summary) -> str:
    """Render a concise, bounded improvement_request from a KG summary.

    Kept small (≤ ~2000 chars) so the optimizer prompt stays readable.
    """
    parts: list[str] = []
    topic = (summary.topic or "").strip()
    category = (summary.category or "").strip()
    suggested_action = (summary.suggested_action or "").strip()
    body = (summary.summary or "").strip()

    if topic:
        parts.append(f"Knowledge gap topic: {topic}")
    if category:
        parts.append(f"Category: {category}")
    if body:
        parts.append(f"Observed gap: {body}")
    if suggested_action:
        parts.append(f"Suggested fix: {suggested_action}")
    request_text = "\n\n".join(parts)
    # Belt-and-suspenders: hard cap at 2000 chars even if fields grow.
    return request_text[:2000]


# ── KG → Asset attachment flow ────────────────────────────────────────────


class KGAssetRefRequest(BaseModel):
    asset_type: Literal["video", "presentation_deck"]
    asset_id: UUID


class KGRankedAssetResponse(BaseModel):
    asset_ref: KGAssetRefRequest
    title: str
    relevance_score: float
    summary: Optional[str] = None
    is_ready: bool


class KGSuggestedAssetsResponse(BaseModel):
    assets: list[KGRankedAssetResponse]


class KGValidationSnippetResponse(BaseModel):
    text: str
    source_location: Optional[str] = None


class KGToggleStateResponse(BaseModel):
    key: Literal["use_all_videos", "use_active_deck"]
    currently_enabled: bool


class KGAssetValidationResponse(BaseModel):
    status: Literal["completed", "unavailable"]
    verdict: Optional[Literal["addresses", "partial", "not_relevant"]] = None
    confidence: Optional[float] = None
    snippets: list[KGValidationSnippetResponse] = Field(default_factory=list)
    rationale: str = ""
    cached: bool
    asset_ref: KGAssetRefRequest
    required_toggle: KGToggleStateResponse
    deck_activation_needed: bool


class KGResolveWithAssetRequest(BaseModel):
    asset_ref: KGAssetRefRequest
    enable_toggle: bool = False
    activate_deck: bool = False


class KGValidateAssetsBatchRequest(BaseModel):
    """Batch validate up to 20 assets against a gap in one round trip.

    Top-level errors (gap not found / not attachable) raise as before.
    Per-row failures are reported in ``results[*].error`` so a partial
    backend outage on one asset never fails the whole batch.
    """

    asset_refs: list[KGAssetRefRequest] = Field(..., min_length=1, max_length=20)


class KGValidateAssetsBatchResultRow(BaseModel):
    """One row in a batched validation response.

    Exactly one of ``result`` / ``error`` is populated, never both.
    """

    asset_ref: KGAssetRefRequest
    result: Optional[KGAssetValidationResponse] = None
    error: Optional[dict[str, Any]] = None  # {"code": str, "message": str}


class KGValidateAssetsBatchResponse(BaseModel):
    results: list[KGValidateAssetsBatchResultRow]


def _kg_asset_service_error_to_http(exc) -> HTTPException:
    """Translate a ``KGAssetServiceError`` into the matching HTTPException.

    Always carries ``code`` in the response body, plus any extra structured
    fields the service attached (e.g. asset readiness info, missing-consent
    list). Mirrors the existing knowledge-gap router style of returning
    structured 422 / 409 bodies the frontend can branch on.
    """
    detail: dict[str, Any] = {
        "code": exc.code,
        "message": str(exc),
    }
    if exc.body:
        detail.update(exc.body)
    return HTTPException(status_code=exc.http_status, detail=detail)


@router.get(
    "/{org_id}/summaries/{summary_id}/suggested-assets",
    response_model=KGSuggestedAssetsResponse,
)
async def get_suggested_assets(
    org_id: str,
    summary_id: str,
    limit: int = Query(10, ge=1, le=50),
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
) -> KGSuggestedAssetsResponse:
    """Return org assets ranked by cheap text-overlap relevance to the gap.

    Filters disallowed asset types based on category (segment_mismatch =>
    videos only) and only returns ready assets (videos with segments, decks
    with slides). No LLM call.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_asset_service import (
        KGAssetServiceError,
        KnowledgeGapAssetService,
    )

    try:
        org_uuid = UUID(org_id)
        summary_uuid = UUID(summary_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid UUID: {e}")

    service = KnowledgeGapAssetService(session)
    try:
        ranked = await service.rank_suggested_assets(
            summary_id=summary_uuid,
            org_id=org_uuid,
            limit=limit,
        )
    except KGAssetServiceError as exc:
        raise _kg_asset_service_error_to_http(exc)
    except Exception:
        logger.exception(
            "Failed to rank suggested assets for summary %s", summary_id
        )
        raise HTTPException(
            status_code=500,
            detail={
                "code": "internal_error",
                "message": "Failed to load suggested assets. Please try again.",
            },
        )

    return KGSuggestedAssetsResponse(
        assets=[
            KGRankedAssetResponse(
                asset_ref=KGAssetRefRequest(
                    asset_type=r.asset_ref.asset_type,
                    asset_id=r.asset_ref.asset_id,
                ),
                title=r.title,
                relevance_score=r.relevance_score,
                summary=r.summary,
                is_ready=r.is_ready,
            )
            for r in ranked
        ]
    )


@router.post(
    "/{org_id}/summaries/{summary_id}/validate-asset",
    response_model=KGAssetValidationResponse,
)
async def validate_asset(
    org_id: str,
    summary_id: str,
    body: KGAssetRefRequest,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
) -> KGAssetValidationResponse:
    """Run (or reuse cached) LLM validation of the asset against the gap.

    Always returns 200 with a ``status`` field. ``status='unavailable'`` is
    returned when the LLM call fails — preflight metadata
    (``required_toggle``, ``deck_activation_needed``) is populated either
    way so the frontend confirmation step can render normally.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_asset_service import (
        AssetRef,
        KGAssetServiceError,
        KnowledgeGapAssetService,
    )

    try:
        org_uuid = UUID(org_id)
        summary_uuid = UUID(summary_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid UUID: {e}")

    service = KnowledgeGapAssetService(session)
    asset_ref = AssetRef(asset_type=body.asset_type, asset_id=body.asset_id)
    user_id = UUID(str(current_user.id)) if current_user else None

    try:
        result = await service.validate_asset_against_gap(
            summary_id=summary_uuid,
            asset_ref=asset_ref,
            user_id=user_id,
            org_id=org_uuid,
        )
    except KGAssetServiceError as exc:
        raise _kg_asset_service_error_to_http(exc)
    except Exception:
        logger.exception(
            "Failed to validate asset for summary %s", summary_id
        )
        raise HTTPException(
            status_code=500,
            detail={
                "code": "internal_error",
                "message": "Failed to validate asset. Please try again.",
            },
        )

    return KGAssetValidationResponse(
        status=result.status,
        verdict=result.verdict,
        confidence=result.confidence,
        snippets=[
            KGValidationSnippetResponse(
                text=s.text, source_location=s.source_location
            )
            for s in result.snippets
        ],
        rationale=result.rationale,
        cached=result.cached,
        asset_ref=KGAssetRefRequest(
            asset_type=result.asset_ref.asset_type,
            asset_id=result.asset_ref.asset_id,
        ),
        required_toggle=KGToggleStateResponse(
            key=result.required_toggle.key,
            currently_enabled=result.required_toggle.currently_enabled,
        ),
        deck_activation_needed=result.deck_activation_needed,
    )


@router.post(
    "/{org_id}/summaries/{summary_id}/validate-assets",
    response_model=KGValidateAssetsBatchResponse,
)
async def validate_assets_batch(
    org_id: str,
    summary_id: str,
    body: KGValidateAssetsBatchRequest,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
) -> KGValidateAssetsBatchResponse:
    """Batched advisory validation of multiple assets against one gap.

    Same per-row semantics as ``POST /validate-asset`` but runs N validations
    concurrently in isolated DB sessions (capped server-side via the
    ``KG_BATCH_VALIDATE_CONCURRENCY`` env var, default 2). Top-level guard
    failures (gap not found, gap not attachable) raise as before; per-row
    failures land in ``results[*].error`` with the same code taxonomy as the
    single-asset endpoint.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from db.database_service import database_service
    from evals.knowledge_gap_asset_service import (
        AssetRef,
        KGAssetServiceError,
        KnowledgeGapAssetService,
    )

    try:
        org_uuid = UUID(org_id)
        summary_uuid = UUID(summary_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid UUID: {e}")

    service = KnowledgeGapAssetService(session)
    user_id = UUID(str(current_user.id)) if current_user else None
    try:
        session_factory = database_service.database.get_session_factory()
    except Exception:
        logger.exception(
            "Database session factory unavailable for batch-validate (summary=%s)",
            summary_id,
        )
        raise HTTPException(
            status_code=500,
            detail={
                "code": "internal_error",
                "message": "Database is not ready. Please try again.",
            },
        )

    asset_refs = [
        AssetRef(asset_type=r.asset_type, asset_id=r.asset_id)
        for r in body.asset_refs
    ]

    try:
        rows = await service.batch_validate_assets_against_gap(
            summary_id=summary_uuid,
            asset_refs=asset_refs,
            user_id=user_id,
            org_id=org_uuid,
            session_factory=session_factory,
        )
    except KGAssetServiceError as exc:
        raise _kg_asset_service_error_to_http(exc)
    except Exception:
        logger.exception(
            "Failed to batch-validate assets for summary %s", summary_id
        )
        raise HTTPException(
            status_code=500,
            detail={
                "code": "internal_error",
                "message": "Failed to validate assets. Please try again.",
            },
        )

    response_rows: list[KGValidateAssetsBatchResultRow] = []
    for asset_ref, result, err in rows:
        ref_payload = KGAssetRefRequest(
            asset_type=asset_ref.asset_type,
            asset_id=asset_ref.asset_id,
        )
        if err is not None:
            response_rows.append(
                KGValidateAssetsBatchResultRow(
                    asset_ref=ref_payload,
                    result=None,
                    error={"code": err.code, "message": str(err)},
                )
            )
            continue
        # Mypy/runtime guard: when err is None the service contract guarantees
        # ``result`` is populated.
        if result is None:  # pragma: no cover — defensive
            response_rows.append(
                KGValidateAssetsBatchResultRow(
                    asset_ref=ref_payload,
                    result=None,
                    error={
                        "code": "internal_error",
                        "message": "Validation produced no result.",
                    },
                )
            )
            continue
        response_rows.append(
            KGValidateAssetsBatchResultRow(
                asset_ref=ref_payload,
                result=KGAssetValidationResponse(
                    status=result.status,
                    verdict=result.verdict,
                    confidence=result.confidence,
                    snippets=[
                        KGValidationSnippetResponse(
                            text=s.text, source_location=s.source_location
                        )
                        for s in result.snippets
                    ],
                    rationale=result.rationale,
                    cached=result.cached,
                    asset_ref=ref_payload,
                    required_toggle=KGToggleStateResponse(
                        key=result.required_toggle.key,
                        currently_enabled=result.required_toggle.currently_enabled,
                    ),
                    deck_activation_needed=result.deck_activation_needed,
                ),
                error=None,
            )
        )

    return KGValidateAssetsBatchResponse(results=response_rows)


@router.post(
    "/{org_id}/summaries/{summary_id}/resolve-with-asset",
    response_model=KGSummaryResponse,
)
async def resolve_with_asset(
    org_id: str,
    summary_id: str,
    body: KGResolveWithAssetRequest,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
) -> KGSummaryResponse:
    """Resolve a knowledge gap by attaching a knowledge source.

    Atomically validates state, applies any user-consented toggle flip /
    deck activation, marks the gap resolved with attribution, and dispatches
    the appropriate prompt-snapshot sync after commit.

    Returns the refreshed summary, enriched server-side with display name +
    asset title for the resolved banner.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_asset_service import (
        AssetRef,
        KGAssetServiceError,
        KnowledgeGapAssetService,
    )
    from evals.knowledge_gap_service import KnowledgeGapService

    try:
        org_uuid = UUID(org_id)
        summary_uuid = UUID(summary_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid UUID: {e}")

    service = KnowledgeGapAssetService(session)
    asset_ref = AssetRef(
        asset_type=body.asset_ref.asset_type,
        asset_id=body.asset_ref.asset_id,
    )
    user_id = UUID(str(current_user.id)) if current_user else None

    try:
        summary = await service.resolve_gap_with_asset(
            summary_id=summary_uuid,
            asset_ref=asset_ref,
            user_id=user_id,
            org_id=org_uuid,
            enable_toggle=body.enable_toggle,
            activate_deck=body.activate_deck,
        )
    except KGAssetServiceError as exc:
        raise _kg_asset_service_error_to_http(exc)
    except Exception:
        logger.exception(
            "Failed to resolve summary %s with asset", summary_id
        )
        raise HTTPException(
            status_code=500,
            detail={
                "code": "internal_error",
                "message": "Failed to resolve gap with asset. Please try again.",
            },
        )

    # Enrich the response with display-name + asset-title transient
    # attributes so the resolved banner can render with no extra round-trip.
    # Best-effort: any failure leaves the attributes None.
    enrich_service = KnowledgeGapService(session)
    try:
        await enrich_service._attach_in_progress_prompt_update([summary])
        await enrich_service._attach_resolved_by_display_name([summary])
        await enrich_service._attach_resolved_by_prompt_version_number([summary])
        await enrich_service._attach_resolved_by_asset_info([summary])
        await enrich_service._attach_resolved_by_training_session_interviewer_id([summary])
        await enrich_service._attach_auto_regen_prompt_version_number([summary])
    except Exception:
        logger.debug(
            "Could not enrich resolved summary %s response", summary.id
        )

    return KGSummaryResponse.model_validate(summary)


# ── KG → Training session resolution flow ──────────────────────────────


class KGTrainingSourceRef(BaseModel):
    """One org-scoped source unit to snapshot into a focused gap interview."""

    source_type: Literal["knowledge_asset", "video_segment"]
    id: UUID


class KGStartTrainingSessionRequest(BaseModel):
    """Optional context to include before starting a focused gap interview."""

    knowledge_asset_ids: list[UUID] = Field(default_factory=list, max_length=1)
    sources: list[KGTrainingSourceRef] = Field(default_factory=list, max_length=1)

    @model_validator(mode="after")
    def _validate_single_source_shape(self) -> "KGStartTrainingSessionRequest":
        if self.knowledge_asset_ids and self.sources:
            raise ValueError("Use either knowledge_asset_ids or sources, not both")
        return self


@router.post(
    "/{org_id}/summaries/{summary_id}/start-training-session",
    response_model=StartTrainingSessionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def start_training_session_for_gap(
    org_id: str,
    summary_id: str,
    request: KGStartTrainingSessionRequest | None = Body(default=None),
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
) -> StartTrainingSessionResponse:
    """Bootstrap a focused training session that asks the gap's question.

    The org admin clicks "Answer in training" on any active non-config_change
    gap; this endpoint validates the gap, locates the org's primary
    interviewer, optionally snapshots one completed source unit (document,
    URL, or video segment) into the session rubric, builds a focused
    single-question rubric, creates the session with the gap id stored on it,
    and returns a payload the FE chat modal can seed itself with directly (no
    second resolve/start round-trip). On session completion the centralized
    resolution hook in
    ``ReviewService.confirm_review`` (and the legacy ``/complete`` handler)
    marks the linked gap resolved with training-session attribution.

    Response model + service live in
    ``onboarding.services.gap_training_service`` so the router depends on
    the service, not the other way around.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    service = GapTrainingService(session)
    try:
        return await service.start_training_session_for_gap(
            organization_id=org_id,
            summary_id=summary_id,
            user_id=current_user.id,
            knowledge_asset_ids=(
                request.knowledge_asset_ids if request is not None else []
            ),
            training_sources=(
                [
                    {
                        "source_type": source.source_type,
                        "id": source.id,
                    }
                    for source in request.sources
                ]
                if request is not None
                else []
            ),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception:
        logger.exception(
            "Failed to start training session for gap %s", summary_id
        )
        raise HTTPException(
            status_code=500,
            detail="Failed to start training session. Please try again.",
        )


# ── KG → Product-capture resolution flow ──────────────────────────────


class KGStartProductCaptureRequest(BaseModel):
    """Request body for starting a Demo Studio session linked to a gap.

    Mirrors the loose validation of the existing Demo Studio launch form:
    non-empty trimmed strings, no ``HttpUrl`` constraint so that any input
    the Demo Studio surface accepts is accepted here.
    """

    title: str = Field(..., min_length=1, max_length=255)
    initial_url: str = Field(..., min_length=1)

    @model_validator(mode="after")
    def _strip_and_validate(self) -> "KGStartProductCaptureRequest":
        self.title = self.title.strip()
        self.initial_url = self.initial_url.strip()
        if not self.title:
            raise ValueError("title must be non-empty after trimming")
        if not self.initial_url:
            raise ValueError("initial_url must be non-empty after trimming")
        return self


class KGStartProductCaptureResponse(BaseModel):
    session_id: UUID
    status: str
    live_view_url: Optional[str] = None
    created_at: Optional[datetime] = None


def _kg_capture_service_error_to_http(exc) -> HTTPException:
    """Translate a ``KGCaptureServiceError`` into the matching HTTPException."""
    detail: dict[str, Any] = {
        "code": exc.code,
        "message": str(exc),
    }
    if exc.body:
        detail.update(exc.body)
    return HTTPException(status_code=exc.http_status, detail=detail)


@router.post(
    "/{org_id}/summaries/{summary_id}/start-product-capture",
    response_model=KGStartProductCaptureResponse,
    status_code=status.HTTP_201_CREATED,
)
async def start_product_capture(
    org_id: str,
    summary_id: str,
    body: KGStartProductCaptureRequest,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
) -> KGStartProductCaptureResponse:
    """Launch a Demo Studio session linked to a product-capture knowledge gap.

    Validates the gap is ``active`` + ``resolution_type='product_capture'``,
    atomically flips its status to ``resolving_via_product_capture``, and
    creates the session with ``linked_knowledge_gap_summary_id`` set in a
    single commit. On Demo Studio failure the gap status is reverted; the
    reconciler self-heals any orphan transient state on the next read.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_asset_service import KGAssetServiceError
    from evals.knowledge_gap_capture_service import (
        KGCaptureServiceError,
        KnowledgeGapCaptureService,
    )

    try:
        org_uuid = UUID(org_id)
        summary_uuid = UUID(summary_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid UUID: {e}")

    if current_user is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    capture_service = KnowledgeGapCaptureService(session)
    try:
        result = await capture_service.start_capture_for_gap(
            org_id=org_uuid,
            user_id=UUID(str(current_user.id)),
            summary_id=summary_uuid,
            title=body.title,
            initial_url=body.initial_url,
        )
    except KGCaptureServiceError as exc:
        raise _kg_capture_service_error_to_http(exc)
    except KGAssetServiceError as exc:  # bubbles through GapNotFoundError
        raise _kg_asset_service_error_to_http(exc)
    except Exception:
        logger.exception(
            "Failed to start product capture for gap %s", summary_id
        )
        raise HTTPException(
            status_code=500,
            detail={
                "code": "internal_error",
                "message": "Failed to start product capture. Please try again.",
            },
        )

    return KGStartProductCaptureResponse(
        session_id=result["session_id"],
        status=result["status"],
        live_view_url=result.get("live_view_url"),
        created_at=result.get("created_at"),
    )


@router.post(
    "/{org_id}/summaries/{summary_id}/resolve-with-product-capture",
    response_model=KGSummaryResponse,
)
async def resolve_with_product_capture(
    org_id: str,
    summary_id: str,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
) -> KGSummaryResponse:
    """Apply the captured video from the linked Demo Studio session to resolve the gap.

    Looks up the linked complete session, requires its ``OrganizationVideo``
    to be ready (status=ready, segment_count>0), and routes through the
    shared ``_apply_asset_resolution`` helper with all segment IDs of the
    captured video so they enter the prompt-facing catalog atomically with
    the resolve. Fires a single unconditional ``sync_full_prompt_snapshot``
    after commit.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_asset_service import KGAssetServiceError
    from evals.knowledge_gap_capture_service import (
        KGCaptureServiceError,
        KnowledgeGapCaptureService,
    )
    from evals.knowledge_gap_service import KnowledgeGapService

    try:
        org_uuid = UUID(org_id)
        summary_uuid = UUID(summary_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid UUID: {e}")

    if current_user is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    capture_service = KnowledgeGapCaptureService(session)
    try:
        summary = await capture_service.resolve_gap_with_capture(
            org_id=org_uuid,
            user_id=UUID(str(current_user.id)),
            summary_id=summary_uuid,
        )
    except KGCaptureServiceError as exc:
        raise _kg_capture_service_error_to_http(exc)
    except KGAssetServiceError as exc:
        raise _kg_asset_service_error_to_http(exc)
    except Exception:
        logger.exception(
            "Failed to resolve summary %s with product capture", summary_id
        )
        raise HTTPException(
            status_code=500,
            detail={
                "code": "internal_error",
                "message": "Failed to resolve gap with capture. Please try again.",
            },
        )

    # Same enrichment pattern as resolve-with-asset so the ResolvedBanner
    # has display name + asset title to render with no extra round-trip.
    enrich_service = KnowledgeGapService(session)
    try:
        await enrich_service._attach_in_progress_prompt_update([summary])
        await enrich_service._attach_resolved_by_display_name([summary])
        await enrich_service._attach_resolved_by_prompt_version_number([summary])
        await enrich_service._attach_resolved_by_asset_info([summary])
        await enrich_service._attach_resolved_by_training_session_interviewer_id([summary])
        await enrich_service._attach_auto_regen_prompt_version_number([summary])
    except Exception:
        logger.debug(
            "Could not enrich product-capture-resolved summary %s response",
            summary.id,
        )

    return KGSummaryResponse.model_validate(summary)


@router.delete(
    "/{org_id}/summaries/{summary_id}/in-flight-capture",
    response_model=KGSummaryResponse,
)
async def cancel_in_flight_capture(
    org_id: str,
    summary_id: str,
    current_user: UserResponse | None = Depends(_get_user_optional),
    session: AsyncSession = Depends(get_session),
) -> KGSummaryResponse:
    """Discard the in-flight product capture for a gap.

    Unlinks the session and reverts the gap from
    ``resolving_via_product_capture`` to ``active``. Does NOT call any Demo
    Studio lifecycle method — the unlinked session continues running under
    its normal lifecycle and the user manages it from the Demo Studio
    surface (or the stale-session reaper handles it).

    Idempotent only in the sense that a 404 is returned if the gap is not
    currently in product-capture state. Mutations are protected by a
    SELECT FOR UPDATE.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.knowledge_gap_asset_service import KGAssetServiceError
    from evals.knowledge_gap_capture_service import (
        KGCaptureServiceError,
        KnowledgeGapCaptureService,
    )

    try:
        org_uuid = UUID(org_id)
        summary_uuid = UUID(summary_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid UUID: {e}")

    if current_user is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    capture_service = KnowledgeGapCaptureService(session)
    try:
        summary = await capture_service.cancel_capture_for_gap(
            org_id=org_uuid,
            user_id=UUID(str(current_user.id)),
            summary_id=summary_uuid,
        )
    except KGCaptureServiceError as exc:
        raise _kg_capture_service_error_to_http(exc)
    except KGAssetServiceError as exc:
        raise _kg_asset_service_error_to_http(exc)
    except Exception:
        logger.exception(
            "Failed to cancel in-flight capture for gap %s", summary_id
        )
        raise HTTPException(
            status_code=500,
            detail={
                "code": "internal_error",
                "message": "Failed to cancel in-flight capture. Please try again.",
            },
        )

    return KGSummaryResponse.model_validate(summary)
