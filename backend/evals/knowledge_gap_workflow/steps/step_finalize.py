"""
Step: Finalize

Updates the run status to "completed", advances the CDC watermark,
and updates the schedule row.

Handles watermark recomputation when some traces failed analysis.
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evals.knowledge_gap_workflow.base import KGStepResult

logger = logging.getLogger(__name__)


async def execute(
    *,
    session: AsyncSession,
    organization_id: str,
    run_id: str | None = None,
    user_id: str | None = None,
    step_data: dict | None = None,
) -> KGStepResult:
    step_data = step_data or {}

    from db.models.knowledge_gap import (
        KnowledgeGapAnalysisRun,
        KnowledgeGapAnalysisSchedule,
    )

    # Load run
    run_result = await session.execute(
        select(KnowledgeGapAnalysisRun).where(
            KnowledgeGapAnalysisRun.id == run_id,
            KnowledgeGapAnalysisRun.organization_id == organization_id,
        )
    )
    run = run_result.scalar_one_or_none()
    if not run:
        raise ValueError(f"Run {run_id} not found for org {organization_id}")

    now = datetime.now(timezone.utc)

    # Parse watermark from step_data
    watermark_str = step_data.get("watermark")
    watermark = now
    if watermark_str:
        try:
            watermark = datetime.fromisoformat(str(watermark_str).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            watermark = now

    # Mark run completed
    run.status = "completed"
    run.completed_at = now
    run.last_trace_created_at = watermark

    # Update phase
    metadata = dict(run.extra_metadata or {})
    metadata["current_phase"] = "completed"
    run.extra_metadata = metadata

    # Update schedule — only for real-session runs. Schedule.last_run_at drives
    # the cron's CDC watermark and cooldown; advancing it from a simulated
    # run would cause the next cron tick to skip legitimate customer traffic.
    # Mirrors KnowledgeGapService._mark_run_completed in the in-process path.
    schedule_id = step_data.get("schedule_id")
    source_type = (run.source_type or "real_session")
    if schedule_id and source_type == "real_session":
        schedule_result = await session.execute(
            select(KnowledgeGapAnalysisSchedule).where(
                KnowledgeGapAnalysisSchedule.id == schedule_id,
                KnowledgeGapAnalysisSchedule.organization_id == organization_id,
            )
        )
        schedule = schedule_result.scalar_one_or_none()
        if schedule:
            schedule.last_run_at = watermark
            schedule.last_run_status = "completed"
            if not schedule.first_run_at:
                schedule.first_run_at = now

    # Capture run stats before commit — async SQLAlchemy expires attributes
    # after commit, and accessing them would raise MissingGreenlet.
    _traces_fetched = run.traces_fetched
    _traces_flagged = run.traces_flagged
    _traces_analyzed = run.traces_analyzed
    _findings_created = run.findings_created

    await session.commit()

    logger.info(
        "[KGWorkflow] Finalized run=%s org=%s — status=completed "
        "traces_fetched=%s flagged=%s analyzed=%s findings=%s",
        run_id, organization_id,
        _traces_fetched, _traces_flagged,
        _traces_analyzed, _findings_created,
    )

    return KGStepResult(
        status="continue",
        run_id=run_id,
        step_data=step_data,
    )
