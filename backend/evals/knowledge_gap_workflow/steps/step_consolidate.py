"""
Step: Consolidate

Runs Agent 3 (consolidation) to merge new raw findings with existing
summaries. Updates the run row with analysis results from the Map output,
then invokes the consolidation agent.

Skips consolidation if ``skip_consolidation`` is set in step_data.
"""

import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evals.knowledge_gap_workflow.base import KGStepResult

logger = logging.getLogger(__name__)


def _parse_optional_datetime(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


async def execute(
    *,
    session: AsyncSession,
    organization_id: str,
    run_id: str | None = None,
    user_id: str | None = None,
    step_data: dict | None = None,
) -> KGStepResult:
    step_data = step_data or {}

    from db.models.knowledge_gap import KnowledgeGapAnalysisRun
    from evals.knowledge_gap_service import KnowledgeGapService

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

    # Process analysis Map output — count findings and track failures
    map_output = step_data.get("map_output", {})
    analysis_results = map_output.get("analysis_results", [])

    total_findings = 0
    failed_trace_ids: set[str] = set()
    successful_trace_ids: list[str] = []

    for item in analysis_results:
        tid = item.get("trace_id", "")
        status = item.get("status", "continue")
        count = item.get("findings_count", 0)

        if status == "failed":
            failed_trace_ids.add(tid)
        else:
            total_findings += count
            if tid:
                successful_trace_ids.append(tid)

    run.traces_analyzed = len(analysis_results) - len(failed_trace_ids)
    run.findings_created = total_findings
    run.processed_trace_ids = successful_trace_ids

    # Update phase
    metadata = dict(run.extra_metadata or {})
    metadata["current_phase"] = "consolidating"
    run.extra_metadata = metadata
    await session.flush()

    skip_consolidation = step_data.get("skip_consolidation", False)
    consolidation_since = _parse_optional_datetime(
        step_data.get("consolidation_since")
    )
    reprocess_all = bool(step_data.get("reprocess_all", False))
    if skip_consolidation and (reprocess_all or consolidation_since is not None):
        raise ValueError(
            "consolidation options cannot be used when skip_consolidation is true"
        )

    # Run consolidation / re-consolidation (Agent 3)
    service = KnowledgeGapService(session)
    await service._run_requested_consolidation(
        run=run,
        organization_id=organization_id,
        since=consolidation_since,
        reprocess_all=reprocess_all,
        skip_consolidation=skip_consolidation,
    )

    await session.commit()

    logger.info(
        "[KGWorkflow] Consolidation completed for org=%s run=%s "
        "(findings=%d, analyzed=%d, failed_traces=%d)",
        organization_id, run_id, total_findings,
        run.traces_analyzed, len(failed_trace_ids),
    )

    # Clean step_data for next step
    clean_step_data = {k: v for k, v in step_data.items() if k != "map_output"}
    clean_step_data["failed_trace_ids"] = list(failed_trace_ids)

    return KGStepResult(
        status="continue",
        run_id=run_id,
        step_data=clean_step_data,
    )
