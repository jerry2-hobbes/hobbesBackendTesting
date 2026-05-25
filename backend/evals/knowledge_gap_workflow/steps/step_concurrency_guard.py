"""
Step: ConcurrencyGuard

Enforces one-active-pipeline-per-org semantics. Marks stale runs as failed
and raises an error if a fresh run is already in progress.

Also creates/updates the schedule row and transitions the run to "running".
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evals.knowledge_gap_workflow.base import KGStepResult

logger = logging.getLogger(__name__)

_STALE_RUN_MINUTES = 30


async def execute(
    *,
    session: AsyncSession,
    organization_id: str,
    run_id: str | None = None,
    user_id: str | None = None,
    step_data: dict | None = None,
) -> KGStepResult:
    step_data = step_data or {}
    now = datetime.now(timezone.utc)

    from db.models.knowledge_gap import (
        KnowledgeGapAnalysisRun,
        KnowledgeGapAnalysisSchedule,
    )
    from evals.concurrency_utils import (
        ConcurrencyConflictError,
        acquire_org_advisory_lock,
        check_and_clean_in_flight,
    )

    # Source attribution flows through step_data so each step in the SFN
    # state machine can scope its work to the right bucket. Defaults match
    # the historical real-session behaviour for legacy executions.
    source_type = step_data.get("source_type") or "real_session"
    source_batch_id = step_data.get("source_batch_id")
    if source_type not in ("real_session", "simulated"):
        raise ValueError(
            f"Unsupported source_type {source_type!r}; "
            "expected 'real_session' or 'simulated'"
        )
    if source_type == "simulated" and not source_batch_id:
        raise ValueError(
            "source_batch_id is required when source_type='simulated'"
        )

    # Acquire a transaction-scoped advisory lock for this org so that
    # concurrent Lambda invocations serialize here — even when no in-flight
    # rows exist yet (SELECT FOR UPDATE cannot lock an empty result set).
    # Namespace by source_type so a real-session SFN execution and a
    # simulated SFN execution can run in parallel.
    await acquire_org_advisory_lock(
        session, f"kg_pipeline_{source_type}", organization_id,
    )

    # Upsert schedule
    result = await session.execute(
        select(KnowledgeGapAnalysisSchedule).where(
            KnowledgeGapAnalysisSchedule.organization_id == organization_id
        )
    )
    schedule = result.scalar_one_or_none()
    if not schedule:
        schedule = KnowledgeGapAnalysisSchedule(
            organization_id=organization_id,
            is_enabled=True,
            created_by_user_id=user_id,
        )
        session.add(schedule)
        await session.flush()

    # Concurrency guard — find in-flight runs *of the same source_type*
    # (excluding our own). The advisory lock above serializes access so
    # this read is safe.
    stmt = (
        select(KnowledgeGapAnalysisRun)
        .where(
            KnowledgeGapAnalysisRun.organization_id == organization_id,
            KnowledgeGapAnalysisRun.status.in_(["pending", "running"]),
            KnowledgeGapAnalysisRun.source_type == source_type,
        )
    )
    if run_id:
        stmt = stmt.where(KnowledgeGapAnalysisRun.id != run_id)

    inflight_result = await session.execute(stmt)
    inflight = list(inflight_result.scalars().all())

    def _mark_stale(r: KnowledgeGapAnalysisRun) -> None:
        r.status = "failed"
        r.error_message = "Terminated: stale run exceeded time limit"
        r.completed_at = now
        logger.warning("Marked stale run %s as failed", r.id)

    try:
        await check_and_clean_in_flight(
            in_flight=inflight,
            stale_cutoff=now - timedelta(minutes=_STALE_RUN_MINUTES),
            get_reference_time=lambda r: r.started_at,
            mark_stale=_mark_stale,
            build_conflict_message=lambda r: (
                f"Another {source_type} knowledge gap run ({r.id}) is "
                f"already in progress for org {organization_id}"
            ),
            session=session,
        )
    except ConcurrencyConflictError:
        raise

    # Transition run to "running"
    if run_id:
        run_result = await session.execute(
            select(KnowledgeGapAnalysisRun).where(
                KnowledgeGapAnalysisRun.id == run_id,
                KnowledgeGapAnalysisRun.organization_id == organization_id,
            )
        )
        run = run_result.scalar_one_or_none()
        if not run:
            raise ValueError(f"Run {run_id} not found for org {organization_id}")
        run.schedule_id = schedule.id
        run.trigger_type = step_data.get("trigger_type", "on_demand")
        run.status = "running"
        run.started_at = now
        run.traces_fetched = 0
        run.traces_flagged = 0
        run.traces_analyzed = 0
        run.findings_created = 0
        run.consolidation_status = None
        run.summaries_created = 0
        run.error_message = None
        run.extra_metadata = {"current_phase": "concurrency_guard"}
        run.completed_at = None
        # Source attribution: refresh from step_data in case the placeholder
        # row was inserted before SFN was reachable.
        run.source_type = source_type
        run.source_batch_id = source_batch_id
    else:
        run = KnowledgeGapAnalysisRun(
            organization_id=organization_id,
            schedule_id=schedule.id,
            trigger_type=step_data.get("trigger_type", "on_demand"),
            status="running",
            started_at=now,
            source_type=source_type,
            source_batch_id=source_batch_id,
            extra_metadata={"current_phase": "concurrency_guard"},
        )
        session.add(run)
        await session.flush()
        run_id = str(run.id)

    # Only the real-session schedule cooldown reflects the cron lifecycle.
    # Simulated runs are off-cron and must not stomp the cron's status.
    if source_type == "real_session":
        schedule.last_run_status = "running"
    if user_id:
        schedule.created_by_user_id = user_id

    await session.commit()

    logger.info(
        "[KGWorkflow] ConcurrencyGuard passed for org=%s run=%s",
        organization_id, run_id,
    )

    return KGStepResult(
        status="continue",
        run_id=run_id,
        step_data={
            **step_data,
            "schedule_id": str(schedule.id),
        },
    )
