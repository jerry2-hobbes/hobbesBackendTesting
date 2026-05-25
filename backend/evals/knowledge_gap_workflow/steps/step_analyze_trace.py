"""
Step: AnalyzeTrace (Map iterator item)

Runs Agent 2 (deep gap analysis) on a single flagged trace. Re-fetches the
trace from Langfuse by ID, runs the analysis, and stores raw findings in DB.

Returns per-trace result with ``findings_count``.
"""

import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evals.knowledge_gap_workflow.base import KGStepResult

logger = logging.getLogger(__name__)

_ANALYSIS_MODEL = "claude-opus-4-6"
_API_TIMEOUT = 120


async def execute(
    *,
    session: AsyncSession,
    organization_id: str,
    run_id: str | None = None,
    user_id: str | None = None,
    step_data: dict | None = None,
) -> KGStepResult:
    step_data = step_data or {}
    trace_id = step_data.get("trace_id", "")

    if not trace_id:
        return KGStepResult(
            status="failed",
            run_id=run_id,
            trace_id=trace_id,
            findings_count=0,
            error="No trace_id in step_data",
        )

    # Re-fetch the individual trace from Langfuse
    trace = await _fetch_single_trace(organization_id, trace_id)
    if not trace:
        logger.warning(
            "[KGWorkflow] Could not fetch trace %s for analysis", trace_id,
        )
        return KGStepResult(
            status="continue",
            run_id=run_id,
            trace_id=trace_id,
            findings_count=0,
        )

    from db.models.knowledge_gap import KnowledgeGapAnalysisRun
    from evals.knowledge_gap_service import KnowledgeGapService

    service = KnowledgeGapService(session)
    try:
        # Build org context for analysis
        org_context = await service._build_org_context(organization_id)

        # Run Agent 2 gap analysis
        try:
            result = await asyncio.wait_for(
                service._run_gap_analysis_agent(trace, org_context),
                timeout=_API_TIMEOUT,
            )
        except Exception as exc:
            logger.exception(
                "[KGWorkflow] Gap analysis failed for trace %s: %s", trace_id, exc,
            )
            return KGStepResult(
                status="continue",
                run_id=run_id,
                trace_id=trace_id,
                findings_count=0,
            )

        # Store raw findings in DB
        findings_count = 0
        if result.findings:
            # Load run to associate findings
            run_result = await session.execute(
                select(KnowledgeGapAnalysisRun).where(
                    KnowledgeGapAnalysisRun.id == run_id,
                    KnowledgeGapAnalysisRun.organization_id == organization_id,
                )
            )
            run = run_result.scalar_one_or_none()
            if run:
                findings_count = await service._store_raw_findings(
                    result.findings, run, trace,
                )
                await session.commit()
    finally:
        await service.close()

    logger.info(
        "[KGWorkflow] Analyzed trace %s — %d findings for org=%s run=%s",
        trace_id, findings_count, organization_id, run_id,
    )

    return KGStepResult(
        status="continue",
        run_id=run_id,
        trace_id=trace_id,
        findings_count=findings_count,
    )


async def _fetch_single_trace(organization_id: str, trace_id: str) -> dict | None:
    """Fetch a single trace from Langfuse by ID."""
    try:
        from evaluators.langfuse_evaluator_service import get_trace

        # get_trace is synchronous (uses Langfuse blocking client) — offload to thread
        trace_obj = await asyncio.to_thread(get_trace, trace_id)
        if trace_obj is None:
            return None
        # Convert SDK Pydantic model to dict (downstream code uses .get())
        return {
            "id": trace_obj.id,
            "name": getattr(trace_obj, "name", None),
            "input": getattr(trace_obj, "input", None),
            "output": getattr(trace_obj, "output", None),
            "metadata": getattr(trace_obj, "metadata", None) or {},
            "tags": getattr(trace_obj, "tags", None) or [],
            "createdAt": str(getattr(trace_obj, "timestamp", "")),
        }
    except Exception as exc:
        logger.warning(
            "[KGWorkflow] Failed to fetch trace %s for org %s: %s",
            trace_id, organization_id, exc,
        )
        return None
