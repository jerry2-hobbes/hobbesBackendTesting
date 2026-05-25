"""
Knowledge Gap Analysis dispatch helper.

Single entry point for kicking off a KG analysis run. Picks between AWS Step
Functions (production path, gated by ``KNOWLEDGE_GAP_USE_STEP_FUNCTIONS``) and
the in-process FastAPI ``BackgroundTasks`` / ``asyncio.create_task`` fallback
(used locally and by background contexts that don't have a ``BackgroundTasks``
instance available).

This module exists so that every caller — the on-demand router endpoint, the
scheduled cron, and the simulation completion hook in the optimization
workflow — uses the same dispatch logic, the same SFN payload shape, and the
same fallback semantics.

Public surface:
    - dispatch_kg_run(...)            — choose & enqueue the right path
    - execute_analysis_pipeline(...)  — the in-process pipeline runner that
                                         is enqueued as a background task

Both are also re-exported from ``evals.knowledge_gap_router`` (under their
historical names) for backwards compatibility.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any

from fastapi import BackgroundTasks
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.knowledge_gap import KnowledgeGapAnalysisRun

logger = logging.getLogger(__name__)


# ── Module-level set to prevent GC of fire-and-forget background tasks ──
# (mirrors scheduled_pipeline_service._background_tasks)
_background_tasks: set[asyncio.Task] = set()


# ── Simulation auto-trigger config ──────────────────────────────────────
#
# A "simulation" in the user-facing sense = personas + experiments running
# against them. The simple flow ends in ``EvalSimulationBatch.status =
# "completed"`` (set by batch_eval_service.run_batch_experiments_core when
# called outside the optimization workflow). The optimization workflow uses
# its own ``workflow_complete*`` terminal states and must NOT trigger this
# helper — the call site in batch_eval_service is gated on ``not is_workflow``
# for that reason.
_SIM_KG_SUCCESSFUL_TERMINAL_STATUSES: frozenset[str] = frozenset({"completed"})


# ══════════════════════════════════════════════════════════════════════════
# In-process pipeline runner (BackgroundTasks / asyncio.create_task fallback)
# ══════════════════════════════════════════════════════════════════════════


async def execute_analysis_pipeline(
    *,
    run_id: str,
    organization_id: str,
    trigger_type: str = "on_demand",
    max_traces: int = 100,
    skip_consolidation: bool = False,
    consolidation_since: datetime | None = None,
    reprocess_all: bool = False,
    user_id: str | None = None,
    source_type: str = "real_session",
    source_batch_id: str | None = None,
    trace_window_override: tuple[datetime, datetime] | None = None,
) -> None:
    """Background task that runs the full pipeline with its own DB session.

    On any exception, marks the run as ``failed`` in a fresh fallback session
    so the concurrency guard doesn't block future runs for the same org.
    """
    try:
        from db.postgres.postgres_session import get_postgres_session
        from evals.knowledge_gap_service import KnowledgeGapService

        async with get_postgres_session() as session:
            service = KnowledgeGapService(session)
            await service.run_analysis(
                organization_id=organization_id,
                trigger_type=trigger_type,
                run_id=run_id,
                max_traces=max_traces,
                skip_consolidation=skip_consolidation,
                consolidation_since=consolidation_since,
                reprocess_all=reprocess_all,
                user_id=user_id,
                source_type=source_type,
                source_batch_id=source_batch_id,
                trace_window_override=trace_window_override,
            )
    except Exception as exc:
        logger.exception(
            "Background knowledge gap analysis failed for org %s (run %s): %s",
            organization_id,
            run_id,
            exc,
        )
        try:
            from db.postgres.postgres_session import get_postgres_session

            async with get_postgres_session() as fallback:
                now = datetime.now(timezone.utc)
                await fallback.execute(
                    update(KnowledgeGapAnalysisRun)
                    .where(KnowledgeGapAnalysisRun.id == run_id)
                    .values(
                        status="failed",
                        error_message=f"Background task error: {exc}"[:2000],
                        completed_at=now,
                    )
                )
                await fallback.commit()
        except Exception:
            logger.exception("Failed to mark run %s as failed", run_id)


# ══════════════════════════════════════════════════════════════════════════
# Unified dispatch
# ══════════════════════════════════════════════════════════════════════════


async def dispatch_kg_run(
    *,
    run_id: str,
    organization_id: str,
    trigger_type: str,
    max_traces: int,
    skip_consolidation: bool,
    consolidation_since: datetime | None = None,
    reprocess_all: bool = False,
    user_id: str | None = None,
    source_type: str = "real_session",
    source_batch_id: str | None = None,
    trace_window_override: tuple[datetime, datetime] | None = None,
    background_tasks: BackgroundTasks | None = None,
) -> dict[str, Any]:
    """Dispatch a KG analysis run via the appropriate path.

    Picks between:
      * AWS Step Functions (when ``KNOWLEDGE_GAP_USE_STEP_FUNCTIONS=true`` and
        the SFN client imports cleanly)
      * FastAPI ``BackgroundTasks`` (when ``background_tasks`` is provided —
        request-scoped contexts like the on-demand router endpoint)
      * ``asyncio.create_task`` fallback (when ``background_tasks`` is None —
        already-background contexts like the scheduled cron and the
        simulation completion hook)

    Returns a small dict describing the dispatch outcome. Raises ``RuntimeError``
    only when SFN was the chosen path and start_execution failed; the caller is
    expected to mark the run as failed so the concurrency guard doesn't block
    future runs.
    """
    # ── Step Functions path ───────────────────────────────────────────────
    try:
        from evals.knowledge_gap_workflow.knowledge_gap_step_functions_client import (
            STEP_FUNCTIONS_ENABLED,
            start_knowledge_gap_execution,
        )
    except ImportError:  # pragma: no cover — defensive for trimmed deployments
        STEP_FUNCTIONS_ENABLED = False
        start_knowledge_gap_execution = None  # type: ignore[assignment]

    if STEP_FUNCTIONS_ENABLED and start_knowledge_gap_execution is not None:
        try:
            execution_arn = await asyncio.to_thread(
                start_knowledge_gap_execution,
                run_id=run_id,
                organization_id=organization_id,
                user_id=user_id,
                max_traces=max_traces,
                skip_consolidation=skip_consolidation,
                consolidation_since=consolidation_since,
                reprocess_all=reprocess_all,
                trigger_type=trigger_type,
                source_type=source_type,
                source_batch_id=source_batch_id,
                trace_window_override=trace_window_override,
            )
        except Exception as exc:
            logger.exception(
                "Failed to start Step Functions execution for KG run %s (org=%s)",
                run_id,
                organization_id,
            )
            raise RuntimeError("Failed to start Step Functions execution") from exc

        logger.info(
            "Knowledge gap analysis dispatched to Step Functions: %s (org=%s, source=%s)",
            execution_arn,
            organization_id,
            source_type,
        )
        return {
            "method": "step_functions",
            "execution_arn": execution_arn,
        }

    # ── In-process path ───────────────────────────────────────────────────
    if background_tasks is not None:
        background_tasks.add_task(
            execute_analysis_pipeline,
            run_id=run_id,
            organization_id=organization_id,
            trigger_type=trigger_type,
            max_traces=max_traces,
            skip_consolidation=skip_consolidation,
            consolidation_since=consolidation_since,
            reprocess_all=reprocess_all,
            user_id=user_id,
            source_type=source_type,
            source_batch_id=source_batch_id,
            trace_window_override=trace_window_override,
        )
        logger.info(
            "Knowledge gap analysis enqueued via BackgroundTasks (run=%s, org=%s, source=%s)",
            run_id,
            organization_id,
            source_type,
        )
        return {"method": "background_tasks"}

    # asyncio fire-and-forget — used by already-background callers
    task = asyncio.create_task(
        execute_analysis_pipeline(
            run_id=run_id,
            organization_id=organization_id,
            trigger_type=trigger_type,
            max_traces=max_traces,
            skip_consolidation=skip_consolidation,
            consolidation_since=consolidation_since,
            reprocess_all=reprocess_all,
            user_id=user_id,
            source_type=source_type,
            source_batch_id=source_batch_id,
            trace_window_override=trace_window_override,
        )
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    logger.info(
        "Knowledge gap analysis enqueued via asyncio.create_task (run=%s, org=%s, source=%s)",
        run_id,
        organization_id,
        source_type,
    )
    return {"method": "asyncio_task"}


# ══════════════════════════════════════════════════════════════════════════
# Simulation auto-trigger
# ══════════════════════════════════════════════════════════════════════════


async def maybe_trigger_simulation_kg_analysis(
    *,
    session: AsyncSession,
    batch,  # EvalSimulationBatch — typed loosely to avoid an import cycle
    user_id: str | None = None,
    bypass_status_check: bool = False,
) -> None:
    """Insert a placeholder KnowledgeGapAnalysisRun and dispatch it.

    Two intended call sites:
      * ``batch_eval_service.run_batch_experiments_core`` — fires for simple-
        flow simulation batches once the batch is committed as ``completed``.
        That call site MUST keep gating on ``not is_workflow`` so the
        optimization workflow path doesn't double-trigger.
      * ``optimization_workflow_service`` — fires after the workflow's
        ``polling_scores`` step finishes, while the batch is still in a
        non-terminal workflow state (e.g. transitioning to ``optimizing``).
        Pass ``bypass_status_check=True`` for this caller; the workflow
        guarantees the simulations were committed and traces exist.

    No-ops when:
      * (without bypass) the batch did not reach a successful terminal state,
      * the org has no ``KnowledgeGapAnalysisSchedule`` row, or
      * the org's KG schedule is disabled (``is_enabled=False``).

    The caller is the user-facing gate: only call this helper when the user
    has explicitly opted into knowledge-gap analysis for this run.

    The run is enqueued via ``dispatch_kg_run`` with ``background_tasks=None``
    so the dispatch helper picks Step Functions in prod and an
    ``asyncio.create_task`` fallback locally — without us having to know
    which path is active.

    Failures are caught at the dispatch boundary (RuntimeError from a failed
    SFN start), and the placeholder run is marked ``failed`` so the per-org
    concurrency guard doesn't block subsequent attempts.
    """
    if not bypass_status_check and batch.status not in _SIM_KG_SUCCESSFUL_TERMINAL_STATUSES:
        return

    # Local imports keep the dispatch module's import graph thin and avoid
    # any potential circular imports with the KG service.
    from db.models.knowledge_gap import (
        KnowledgeGapAnalysisRun as _KGRun,
        KnowledgeGapAnalysisSchedule as _KGSchedule,
    )

    organization_id = str(batch.organization_id)
    batch_id = str(batch.id)

    # Respect the org's KG enablement flag. We don't auto-create a schedule
    # here — the org must have explicitly opted into knowledge-gap analysis
    # at least once for this trigger to fire.
    sched_result = await session.execute(
        select(_KGSchedule).where(
            _KGSchedule.organization_id == organization_id
        )
    )
    schedule = sched_result.scalar_one_or_none()
    if not schedule or not schedule.is_enabled:
        logger.info(
            "Simulation KG auto-trigger skipped: org %s has no enabled KG schedule",
            organization_id,
        )
        return

    # Acquire the source-typed advisory lock BEFORE inserting the placeholder
    # run so this path matches the convention used by trigger_analysis,
    # trigger_consolidation, the scheduled cron, and step_concurrency_guard.
    # Without this lock, two simulated batches for the same org completing
    # near-simultaneously would each insert a placeholder run before either
    # dispatched task reached _concurrency_guard, leaving one to fail later
    # with a wasted row + error log. The early in-flight check below — done
    # inside the lock — eliminates that wasted insert race-free.
    from evals.concurrency_utils import acquire_org_advisory_lock

    await acquire_org_advisory_lock(session, "kg_pipeline_simulated", organization_id)

    in_flight_result = await session.execute(
        select(_KGRun.id).where(
            _KGRun.organization_id == organization_id,
            _KGRun.status.in_(["pending", "running"]),
            _KGRun.source_type == "simulated",
        ).limit(1)
    )
    if in_flight_result.scalar_one_or_none() is not None:
        logger.info(
            "Simulation KG auto-trigger skipped: simulated run already in flight "
            "for org %s (batch %s)",
            organization_id,
            batch_id,
        )
        return

    # Trace window: from batch creation to now. Safe over-approximation that
    # contains all experiment-item-run traces this batch produced. The
    # simulated trace fetch is also pinned to this batch_id, so the exact
    # bounds rarely matter.
    now = datetime.now(timezone.utc)
    window_start = batch.created_at or now
    if window_start.tzinfo is None:
        window_start = window_start.replace(tzinfo=timezone.utc)

    # Insert placeholder run with source attribution. Committed before
    # dispatch so any retry / SFN execution can find it via run_id.
    run = _KGRun(
        organization_id=organization_id,
        trigger_type="simulation_completed",
        status="pending",
        source_type="simulated",
        source_batch_id=batch.id,
        extra_metadata={"batch_status": batch.status},
    )
    session.add(run)
    await session.flush()
    run_id = str(run.id)
    await session.commit()

    try:
        await dispatch_kg_run(
            run_id=run_id,
            organization_id=organization_id,
            trigger_type="simulation_completed",
            max_traces=int(os.getenv("KNOWLEDGE_GAP_MAX_TRACES", "100")),
            skip_consolidation=False,
            user_id=user_id,
            source_type="simulated",
            source_batch_id=batch_id,
            trace_window_override=(window_start, now),
            background_tasks=None,
        )
    except RuntimeError:
        # SFN start failed — mark the placeholder run failed so the
        # concurrency guard doesn't block subsequent attempts.
        try:
            await session.execute(
                update(_KGRun)
                .where(_KGRun.id == run_id)
                .values(
                    status="failed",
                    error_message="Failed to start Step Functions execution",
                    completed_at=datetime.now(timezone.utc),
                )
            )
            await session.commit()
        except Exception:
            logger.exception(
                "Failed to mark simulation KG run %s as failed after SFN start error",
                run_id,
            )
