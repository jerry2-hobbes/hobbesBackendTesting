"""
Scheduled Pipeline Service.

Orchestrates autonomous execution of knowledge-gap analysis and prompt
optimization pipelines on a cadence.  Called by EventBridge-triggered
internal endpoints that fan out to eligible organisations.

Key guarantees
--------------
* **Idempotent** — if a run is already in flight the org is skipped.
* **Cooldown-aware** — respects per-pipeline cooldown windows.
* **Opt-in only** — only processes orgs with ``auto_run_enabled=True``.
* **Smart trace selection** — scheduled runs apply stricter filters
  (min turns, exclude errored, stratified sampling, per-day caps).
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.knowledge_gap import (
    KnowledgeGapAnalysisRun,
    KnowledgeGapAnalysisSchedule,
    OptimizationPipelineSchedule,
)
from evals.concurrency_utils import (
    ConcurrencyConflictError,
    acquire_org_advisory_lock,
    check_and_clean_in_flight,
)

logger = logging.getLogger(__name__)

# ── Defaults ──────────────────────────────────────────────────────────

_KG_COOLDOWN_HOURS = int(os.getenv("SCHEDULED_KG_COOLDOWN_HOURS", "12"))
_OPT_COOLDOWN_HOURS = int(os.getenv("SCHEDULED_OPT_COOLDOWN_HOURS", "72"))
_STALE_RUN_MINUTES = 120  # 2 hours — same as KG service

# Smart trace selection defaults for *scheduled* runs
_SCHEDULED_KG_MAX_TRACES = int(os.getenv("SCHEDULED_KG_MAX_TRACES", "150"))
_SCHEDULED_OPT_MAX_TRACES = int(os.getenv("SCHEDULED_OPT_MAX_TRACES", "200"))
_SCHEDULED_MIN_SESSION_TURNS = 3
_SCHEDULED_MAX_TRACES_PER_DAY = 50

# Module-level set to prevent GC of fire-and-forget background tasks
_background_tasks: set = set()


def _ensure_utc(dt: datetime) -> datetime:
    """Normalise a datetime to UTC.  Handles naive timestamps from PostgreSQL."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


# ── Public API ────────────────────────────────────────────────────────


async def get_eligible_kg_orgs(session: AsyncSession) -> list[dict[str, Any]]:
    """Return orgs with autonomous KG analysis enabled that are past cooldown."""
    now = datetime.now(timezone.utc)
    result = await session.execute(
        select(KnowledgeGapAnalysisSchedule).where(
            KnowledgeGapAnalysisSchedule.auto_run_enabled.is_(True),
            KnowledgeGapAnalysisSchedule.is_enabled.is_(True),
        )
    )
    schedules = list(result.scalars().all())

    eligible: list[dict[str, Any]] = []
    for sched in schedules:
        cadence_hours = sched.auto_run_cadence_hours or 24
        cooldown = timedelta(hours=max(cadence_hours, _KG_COOLDOWN_HOURS))
        if sched.last_run_at:
            last_run = _ensure_utc(sched.last_run_at)
            if (now - last_run) < cooldown:
                logger.debug(
                    "Skipping KG for org %s — last run %s ago (cooldown %sh)",
                    sched.organization_id,
                    now - last_run,
                    cooldown.total_seconds() / 3600,
                )
                continue
        eligible.append({
            "organization_id": str(sched.organization_id),
            "schedule_id": str(sched.id),
            "auto_run_config": sched.auto_run_config or {},
        })
    return eligible


async def get_eligible_opt_orgs(session: AsyncSession) -> list[dict[str, Any]]:
    """Return orgs with autonomous optimization enabled that are past cooldown."""
    now = datetime.now(timezone.utc)
    result = await session.execute(
        select(OptimizationPipelineSchedule).where(
            OptimizationPipelineSchedule.auto_run_enabled.is_(True),
            OptimizationPipelineSchedule.is_enabled.is_(True),
        )
    )
    schedules = list(result.scalars().all())

    eligible: list[dict[str, Any]] = []
    for sched in schedules:
        cadence_hours = sched.auto_run_cadence_hours or 168
        cooldown = timedelta(hours=max(cadence_hours, _OPT_COOLDOWN_HOURS))
        if sched.last_run_at:
            last_run = _ensure_utc(sched.last_run_at)
            if (now - last_run) < cooldown:
                logger.debug(
                    "Skipping optimization for org %s — last run %s ago",
                    sched.organization_id,
                    now - last_run,
                )
                continue
        eligible.append({
            "organization_id": str(sched.organization_id),
            "schedule_id": str(sched.id),
            "auto_run_config": sched.auto_run_config or {},
        })
    return eligible


async def run_scheduled_knowledge_gap(
    session: AsyncSession,
    organization_id: str,
    schedule_id: str,
    auto_run_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute a scheduled KG analysis for a single org.

    Returns a summary dict with status and key metrics.
    """
    config = auto_run_config or {}
    now = datetime.now(timezone.utc)

    # ── Advisory lock ─────────────────────────────────────────────────
    # Share the source-typed KG pipeline lock with the API trigger and the SFN
    # concurrency guard so cron and on-demand runs of the same source_type are
    # mutually serialised — without this, a scheduled real-session run and an
    # API-triggered real-session run can both pass their concurrency guards
    # simultaneously and insert duplicate run rows.
    await acquire_org_advisory_lock(session, "kg_pipeline_real_session", organization_id)

    # ── Concurrency guard ─────────────────────────────────────────────
    # Scope by source_type: scheduled runs only contend with other
    # real-session runs. An in-flight simulated run (auto-triggered from
    # the simple simulation flow) must not block the real-session cron,
    # since the two source buckets consolidate independently. Mirrors the
    # source-typed guard in knowledge_gap_service and step_concurrency_guard.
    in_flight_result = await session.execute(
        select(KnowledgeGapAnalysisRun).where(
            KnowledgeGapAnalysisRun.organization_id == organization_id,
            KnowledgeGapAnalysisRun.status.in_(["pending", "running"]),
            KnowledgeGapAnalysisRun.source_type == "real_session",
        )
    )
    in_flight = list(in_flight_result.scalars().all())

    def _mark_stale(r: KnowledgeGapAnalysisRun) -> None:
        r.status = "failed"
        r.error_message = "Terminated: stale scheduled run exceeded time limit"
        r.completed_at = now

    try:
        await check_and_clean_in_flight(
            in_flight=in_flight,
            stale_cutoff=now - timedelta(minutes=_STALE_RUN_MINUTES),
            get_reference_time=lambda r: r.started_at,
            mark_stale=_mark_stale,
            build_conflict_message=lambda r: (
                f"KG run {r.id} already in progress for org {organization_id}"
            ),
            session=session,
        )
    except ConcurrencyConflictError as exc:
        logger.info("Skipping scheduled KG for org %s: %s", organization_id, exc)
        return {"status": "skipped", "reason": str(exc)}

    # ── Create run ────────────────────────────────────────────────────
    # Scheduled runs are always real-session traffic — simulated runs are
    # auto-triggered from the optimization workflow finalizer, not cron.
    run = KnowledgeGapAnalysisRun(
        organization_id=organization_id,
        schedule_id=schedule_id,
        trigger_type="scheduled",
        status="pending",
        started_at=now,
        source_type="real_session",
        extra_metadata={"scheduled": True, "auto_run_config": config},
    )
    session.add(run)
    await session.flush()
    run_id = str(run.id)
    await session.commit()

    # ── Dispatch ──────────────────────────────────────────────────────
    max_traces = config.get("max_traces", _SCHEDULED_KG_MAX_TRACES)

    # Prefer Step Functions if enabled
    try:
        from evals.knowledge_gap_workflow.knowledge_gap_step_functions_client import (
            STEP_FUNCTIONS_ENABLED as _KG_SFN_ENABLED,
        )
    except ImportError:
        _KG_SFN_ENABLED = False

    if _KG_SFN_ENABLED:
        import asyncio
        from evals.knowledge_gap_workflow.knowledge_gap_step_functions_client import (
            start_knowledge_gap_execution,
        )
        try:
            execution_arn = await asyncio.to_thread(
                start_knowledge_gap_execution,
                run_id=run_id,
                organization_id=organization_id,
                user_id=None,
                max_traces=max_traces,
                skip_consolidation=False,
                trigger_type="scheduled",
            )
        except Exception:
            logger.exception("Failed to start SFN for scheduled KG run %s", run_id)
            run.status = "failed"
            run.error_message = "Failed to start Step Functions execution"
            run.completed_at = datetime.now(timezone.utc)
            await session.commit()
            return {"status": "failed", "run_id": run_id, "error": "step_functions_start_failed"}

        # SFN started successfully — update schedule (outside try/except so
        # a DB error here doesn't mask the successful SFN dispatch).
        logger.info(
            "Scheduled KG delegated to Step Functions: %s (org=%s)",
            execution_arn, organization_id,
        )
        try:
            await _update_kg_schedule(session, schedule_id, now, "dispatched")
        except Exception:
            try:
                await session.rollback()
            except Exception:
                pass
            logger.warning(
                "SFN dispatched for KG run %s but schedule update failed",
                run_id, exc_info=True,
            )
        return {"status": "dispatched", "run_id": run_id, "method": "step_functions"}

    # Fallback: run in-process (background task pattern)
    from evals.knowledge_gap_service import KnowledgeGapService

    service = KnowledgeGapService(session)
    try:
        await service.run_analysis(
            organization_id=organization_id,
            run_id=run_id,
            trigger_type="scheduled",
            max_traces=max_traces,
        )
        result_status = "completed"
    except Exception as exc:
        logger.exception("Scheduled KG failed for org %s", organization_id)
        result_status = "failed"

    # Update KG schedule last_run_at (mirrors the optimization pattern)
    try:
        await _update_kg_schedule(session, schedule_id, now, result_status)
    except Exception:
        try:
            await session.rollback()
        except Exception:
            pass
        logger.warning(
            "KG schedule update failed for run %s (status=%s)",
            run_id, result_status, exc_info=True,
        )

    if result_status == "failed":
        return {"status": "failed", "run_id": run_id, "error": "in_process_execution_failed"}
    return {"status": "completed", "run_id": run_id}


async def _update_kg_schedule(
    session: AsyncSession,
    schedule_id: str,
    now: datetime,
    run_status: str,
) -> None:
    """Update the KG schedule's last_run_at and status."""
    sched_result = await session.execute(
        select(KnowledgeGapAnalysisSchedule).where(
            KnowledgeGapAnalysisSchedule.id == schedule_id
        )
    )
    sched = sched_result.scalar_one_or_none()
    if sched:
        sched.last_run_at = now
        sched.last_run_status = run_status
        if not sched.first_run_at:
            sched.first_run_at = now
        await session.commit()


async def run_scheduled_optimization(
    session: AsyncSession,
    organization_id: str,
    schedule_id: str,
    auto_run_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute a scheduled prompt optimization for a single org.

    Returns a summary dict with status and key metrics.
    """
    from db.models.eval_dataset import EvalSimulationBatch

    config = auto_run_config or {}
    now = datetime.now(timezone.utc)

    # ── Advisory lock ─────────────────────────────────────────────────
    await acquire_org_advisory_lock(session, "opt_scheduled", organization_id)

    # ── Concurrency guard (check for in-flight optimization batches) ──
    batch_result = await session.execute(
        select(EvalSimulationBatch).where(
            EvalSimulationBatch.organization_id == organization_id,
            EvalSimulationBatch.status.in_([
                "pending", "fetching_traces", "optimizing", "running",
            ]),
        )
    )
    in_flight_batches = list(batch_result.scalars().all())

    def _mark_batch_stale(b: EvalSimulationBatch) -> None:
        b.status = "failed"
        b.aggregate_metrics = {
            **(b.aggregate_metrics or {}),
            "failure_error": "Terminated: stale scheduled batch exceeded time limit",
        }

    try:
        await check_and_clean_in_flight(
            in_flight=in_flight_batches,
            stale_cutoff=now - timedelta(minutes=_STALE_RUN_MINUTES),
            get_reference_time=lambda b: b.created_at,
            mark_stale=_mark_batch_stale,
            build_conflict_message=lambda b: (
                f"Optimization batch {b.id} already in progress for org {organization_id}"
            ),
            session=session,
        )
    except ConcurrencyConflictError as exc:
        logger.info("Skipping scheduled optimization for org %s: %s", organization_id, exc)
        return {"status": "skipped", "reason": str(exc)}

    # ── Build workflow config with smart trace selection defaults ─────
    workflow_config: dict[str, Any] = {
        "mode": "live_traces",
        "max_traces": config.get("max_traces", _SCHEDULED_OPT_MAX_TRACES),
        "score_threshold": config.get("score_threshold", 60),
        "qualification_filter": config.get("qualification_filter", True),
        "enable_ab_test": config.get("enable_ab_test", True),
        "max_changes": config.get("max_changes", 5),
        # Smart trace selection defaults
        "min_session_turns": config.get("min_session_turns", _SCHEDULED_MIN_SESSION_TURNS),
        "exclude_errored": config.get("exclude_errored", True),
        "max_traces_per_day": config.get("max_traces_per_day", _SCHEDULED_MAX_TRACES_PER_DAY),
    }

    # ── Resolve the prompt for this org ──────────────────────────────
    try:
        import asyncio
        from evals.optimization_workflow_router import _load_prompt_for_org

        prompt_text, prompt_name = await _load_prompt_for_org(organization_id)
    except HTTPException as exc:
        if exc.status_code == 404:
            logger.warning(
                "No prompt configured for org %s — skipping scheduled optimization",
                organization_id,
            )
            return {"status": "skipped", "reason": "no_prompt_configured"}
        logger.exception(
            "Prompt load returned HTTP %s for org %s", exc.status_code, organization_id,
        )
        return {"status": "failed", "error": f"prompt_load_http_{exc.status_code}"}
    except Exception:
        logger.exception(
            "Transient error loading prompt for org %s", organization_id,
        )
        return {"status": "failed", "error": "prompt_load_error"}

    workflow_config["_prompt_name"] = prompt_name
    workflow_config["_prompt_text"] = prompt_text
    workflow_config["_normalized_score_threshold"] = max(
        0.0, min(float(workflow_config.get("score_threshold", 60)) / 100.0, 1.0)
    )
    workflow_config.setdefault("max_turns", 18)
    workflow_config.setdefault("max_concurrency", 8)
    workflow_config.setdefault("max_wait_seconds", 300)
    # Scheduled runs should not pause for review
    workflow_config["pause_before_apply"] = False

    # ── Create batch and dispatch ────────────────────────────────────
    from db.models.eval_dataset import EvalSimulationBatch

    experiment_name = f"scheduled-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    config_for_db = {
        k: v for k, v in workflow_config.items() if not k.startswith("_")
    }

    batch = EvalSimulationBatch(
        organization_id=organization_id,
        name=f"workflow-{experiment_name}",
        prompt_name=prompt_name,
        dataset_names=[],
        status="pending",
        workflow_config=config_for_db,
        prompt_text=prompt_text,
        created_by_user_id=None,
    )
    session.add(batch)
    await session.commit()
    await session.refresh(batch)
    batch_id = str(batch.id)

    # Dispatch — Step Functions if enabled, else background task
    try:
        from evals.step_functions_client import STEP_FUNCTIONS_ENABLED
    except ImportError:
        STEP_FUNCTIONS_ENABLED = False

    if STEP_FUNCTIONS_ENABLED:
        from evals.step_functions_client import start_workflow_execution

        try:
            execution_arn = await asyncio.to_thread(
                start_workflow_execution,
                organization_id=organization_id,
                batch_id=batch_id,
                config=workflow_config,
                user_id=None,
            )
            logger.info(
                "Scheduled optimization delegated to SFN: %s (org=%s)",
                execution_arn, organization_id,
            )
            batch.workflow_config = {
                **(batch.workflow_config or {}),
                "_sfn_execution_arn": execution_arn,
            }
            await session.commit()
        except Exception:
            batch.status = "failed"
            batch.aggregate_metrics = {
                **(batch.aggregate_metrics or {}),
                "failure_error": "Failed to start Step Functions execution",
            }
            await session.commit()
            logger.exception("SFN start failed for scheduled opt batch %s", batch_id)
            return {"status": "failed", "batch_id": batch_id, "error": "sfn_start_failed"}
    else:
        from evals.optimization_workflow_router import _run_workflow_background

        # Fire-and-forget via asyncio.create_task (no BackgroundTasks available)
        import asyncio

        task = asyncio.create_task(
            _run_workflow_background(
                organization_id=organization_id,
                config_dict=workflow_config,
                user_id=None,
                batch_id=batch_id,
            )
        )
        # Store reference to prevent GC
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)

    # Update schedule (wrapped in try/except to match KG path — a DB failure
    # here must not mask the already-successful batch dispatch).
    try:
        sched_result = await session.execute(
            select(OptimizationPipelineSchedule).where(
                OptimizationPipelineSchedule.id == schedule_id
            )
        )
        sched = sched_result.scalar_one_or_none()
        if sched:
            sched.last_run_at = now
            sched.last_run_status = "dispatched"
            if not sched.first_run_at:
                sched.first_run_at = now
            await session.commit()
    except Exception:
        try:
            await session.rollback()
        except Exception:
            pass
        logger.warning(
            "Optimization schedule update failed for batch %s (org=%s)",
            batch_id, organization_id, exc_info=True,
        )

    return {"status": "dispatched", "batch_id": batch_id}


# ── Slack notification helper ─────────────────────────────────────────


async def send_scheduled_run_notification(
    organization_id: str,
    pipeline_type: str,
    result: dict[str, Any],
) -> bool:
    """Post a Slack notification about a completed scheduled pipeline run.

    Returns True if the notification was sent.
    """
    from db.postgres.postgres_session import get_postgres_session
    from db.repositories.slack_integration_repository import SlackIntegrationRepository
    from slack.services.slack_client import get_slack_client

    try:
        async with get_postgres_session() as session:
            repo = SlackIntegrationRepository(session)
            integration = await repo.get_by_organization_id(UUID(organization_id))
            if not integration or not integration.notification_channel_id:
                return False

            client = get_slack_client(integration.bot_token)

            status = result.get("status", "unknown")
            run_id = result.get("run_id") or result.get("batch_id") or "N/A"
            error = result.get("error")

            frontend_url = os.getenv("FRONTEND_URL", "https://app.hihobbes.com")

            if pipeline_type == "knowledge_gap":
                emoji = ":mag:" if status in ("completed", "dispatched") else ":warning:"
                title = f"{emoji} Scheduled Knowledge Gap Analysis"
                if status in ("completed", "dispatched"):
                    detail = f"Run `{run_id}` {'completed' if status == 'completed' else 'dispatched'} successfully."
                    link = f"{frontend_url}/analytics/knowledge-gaps"
                else:
                    detail = f"Run `{run_id}` failed: {error or 'unknown error'}"
                    link = None
            else:
                emoji = ":rocket:" if status in ("completed", "dispatched") else ":warning:"
                title = f"{emoji} Scheduled Prompt Optimization"
                if status in ("completed", "dispatched"):
                    detail = f"Batch `{run_id}` dispatched successfully."
                    link = f"{frontend_url}/analytics/optimization"
                else:
                    detail = f"Batch `{run_id}` failed: {error or 'unknown error'}"
                    link = None

            blocks: list[dict[str, Any]] = [
                {
                    "type": "header",
                    "text": {"type": "plain_text", "text": title, "emoji": True},
                },
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": detail},
                },
            ]
            if link:
                blocks.append({
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "View Details", "emoji": True},
                            "url": link,
                            "action_id": "view_scheduled_run",
                        }
                    ],
                })

            slack_result = await client.post_message(
                channel=integration.notification_channel_id,
                text=f"{title}: {detail}",
                blocks=blocks,
            )
            return slack_result.ok

    except Exception:
        logger.exception(
            "Failed to send scheduled run notification for org %s", organization_id,
        )
        return False


# ── Private helpers ───────────────────────────────────────────────────


async def _load_prompt_for_org(
    session: AsyncSession, organization_id: str
) -> str | None:
    """Load the active prompt name for an organisation."""
    from db.models.sales_agent import SalesAgent

    result = await session.execute(
        select(SalesAgent.prompt_name).where(
            SalesAgent.organization_id == organization_id
        )
    )
    row = result.first()
    return row[0] if row and row[0] else None
