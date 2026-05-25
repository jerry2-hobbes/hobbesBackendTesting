"""
Step: FlagTrace (Map iterator item)

Runs Agent 1 (flagging triage) on a single trace. Re-fetches the trace
from Langfuse by ID to avoid the 256KB payload limit.

Returns per-trace result with ``flagged`` boolean and ``flag_reasons``.
"""

import asyncio
import logging
import os

from sqlalchemy.ext.asyncio import AsyncSession

from evals.knowledge_gap_workflow.base import KGStepResult

logger = logging.getLogger(__name__)

_FLAGGING_MODEL = "claude-sonnet-4-6"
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
            flagged=True,
            flag_reasons=["missing_trace_id"],
            error="No trace_id in step_data",
        )

    # Re-fetch the individual trace from Langfuse
    trace = await _fetch_single_trace(organization_id, trace_id)
    if not trace:
        logger.warning(
            "[KGWorkflow] Could not fetch trace %s — flagging by default", trace_id,
        )
        return KGStepResult(
            status="continue",
            run_id=run_id,
            trace_id=trace_id,
            flagged=True,
            flag_reasons=["fetch_failed"],
        )

    # Run Agent 1 flagging — lazy import to avoid circular dependency
    from evals.knowledge_gap_service import KnowledgeGapService

    model = os.getenv("KNOWLEDGE_GAP_FLAGGING_MODEL", _FLAGGING_MODEL)
    service = KnowledgeGapService(session)
    try:
        result = await asyncio.wait_for(
            service._call_flagging_llm(trace, model),
            timeout=_API_TIMEOUT,
        )
        return KGStepResult(
            status="continue",
            run_id=run_id,
            trace_id=trace_id,
            flagged=result.flagged,
            flag_reasons=result.flag_reasons,
        )
    except Exception as exc:
        logger.exception(
            "[KGWorkflow] Flagging failed for trace %s — flagging by default: %s",
            trace_id, exc,
        )
        return KGStepResult(
            status="continue",
            run_id=run_id,
            trace_id=trace_id,
            flagged=True,
            flag_reasons=["flag_error"],
        )
    finally:
        await service.close()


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
