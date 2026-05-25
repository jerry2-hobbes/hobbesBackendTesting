"""
Step: FilterFlagged

Processes the Map output from FlagTracesMap to:
1. Count flagged vs. unflagged traces
2. Build the ``analysis_items`` list for the AnalyzeTracesMap
3. Update the run row with ``traces_flagged`` count

If no traces were flagged, passes an empty analysis list forward so the shared
consolidation/finalization tail still runs.
"""

import logging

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
    )

    # Extract Map output — flag_results is the array of per-trace results
    map_output = step_data.get("map_output", {})
    flag_results = map_output.get("flag_results", [])

    # Filter to flagged traces
    flagged_items = []
    for item in flag_results:
        if item.get("flagged", False):
            flagged_items.append({
                "trace_id": item.get("trace_id", ""),
                "flag_reasons": item.get("flag_reasons", []),
            })

    # Update run row
    run_result = await session.execute(
        select(KnowledgeGapAnalysisRun).where(
            KnowledgeGapAnalysisRun.id == run_id,
            KnowledgeGapAnalysisRun.organization_id == organization_id,
        )
    )
    run = run_result.scalar_one_or_none()
    if run:
        run.traces_flagged = len(flagged_items)
        metadata = dict(run.extra_metadata or {})
        metadata["current_phase"] = "filtering"
        metadata["traces_flagged"] = len(flagged_items)
        run.extra_metadata = metadata

    if not flagged_items:
        if run:
            metadata = dict(run.extra_metadata or {})
            metadata["current_phase"] = "consolidating"
            metadata["traces_flagged"] = 0
            run.extra_metadata = metadata

        await session.commit()

        logger.info(
            "[KGWorkflow] No traces flagged for org=%s run=%s; continuing to consolidation",
            organization_id, run_id,
        )
        clean_step_data = {k: v for k, v in step_data.items() if k != "map_output"}
        return KGStepResult(
            status="continue",
            run_id=run_id,
            step_data={
                **clean_step_data,
                "analysis_items": [],
                "flagged_count": 0,
            },
        )

    # Update phase to analyzing
    if run:
        metadata = dict(run.extra_metadata or {})
        metadata["current_phase"] = "analyzing"
        run.extra_metadata = metadata

    await session.commit()

    # Remove map_output from step_data (no longer needed) and add analysis_items
    clean_step_data = {k: v for k, v in step_data.items() if k != "map_output"}

    logger.info(
        "[KGWorkflow] %d/%d traces flagged for org=%s run=%s",
        len(flagged_items), len(flag_results), organization_id, run_id,
    )

    return KGStepResult(
        status="continue",
        run_id=run_id,
        step_data={
            **clean_step_data,
            "analysis_items": flagged_items,
            "flagged_count": len(flagged_items),
        },
    )
