"""
Step: MarkRunFailed

Error handler invoked by the Step Functions Catch block. Marks the
knowledge gap analysis run as failed in the database.

This step itself should never fail — wraps everything in try/except.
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

    # Extract error details from the Catch block
    error_info = step_data.get("error_info", {})
    error_type = error_info.get("Error", "Unknown")
    error_cause = error_info.get("Cause", "Unknown error")
    error_message = f"{error_type}: {error_cause}"[:2000]

    logger.error(
        "[KGWorkflow] Marking run as failed: run=%s org=%s error=%s",
        run_id, organization_id, error_message,
    )

    if not run_id:
        logger.warning("[KGWorkflow] No run_id to mark as failed")
        return KGStepResult(
            status="failed",
            run_id=run_id,
            error=error_message,
        )

    try:
        from db.models.knowledge_gap import (
            KnowledgeGapAnalysisRun,
            KnowledgeGapAnalysisSchedule,
        )

        # Verify org ownership before updating
        run_result = await session.execute(
            select(KnowledgeGapAnalysisRun).where(
                KnowledgeGapAnalysisRun.id == run_id,
                KnowledgeGapAnalysisRun.organization_id == organization_id,
            )
        )
        run = run_result.scalar_one_or_none()
        if not run:
            logger.error(
                "[KGWorkflow] Run %s not found for org %s — cannot mark as failed",
                run_id, organization_id,
            )
            return KGStepResult(
                status="failed",
                run_id=run_id,
                error=f"Run not found: {error_message}",
            )

        now = datetime.now(timezone.utc)
        run.status = "failed"
        run.error_message = error_message
        run.completed_at = now

        # Update phase metadata
        metadata = dict(run.extra_metadata or {})
        metadata["current_phase"] = "failed"
        run.extra_metadata = metadata

        # Also update schedule status — only for real-session runs. The
        # schedule's last_run_status reflects the cron lifecycle; a simulated
        # failure is unrelated and must not flip the cron's status to "failed".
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
                schedule.last_run_status = "failed"

        await session.commit()

        logger.info(
            "[KGWorkflow] Successfully marked run %s as failed", run_id,
        )

    except Exception as exc:
        logger.exception(
            "[KGWorkflow] Failed to mark run %s as failed in DB: %s",
            run_id, exc,
        )
        try:
            await session.rollback()
        except Exception:
            pass

    return KGStepResult(
        status="failed",
        run_id=run_id,
        error=error_message,
        step_data=step_data,
    )
