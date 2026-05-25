"""
Step: FetchTraces

Fetches conversation traces from Langfuse using the CDC watermark pattern.
Stores only trace IDs and metadata in step_data (not full trace content)
to stay within the 256KB Step Functions payload limit.

If no traces are found, passes an empty trace list forward so the shared
consolidation/finalization tail still runs.
"""

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import AsyncSession

from evals.knowledge_gap_workflow.base import KGStepResult

logger = logging.getLogger(__name__)

_MAX_DATE_RANGE_DAYS = 7
_DEFAULT_FIRST_RUN_LOOKBACK_HOURS = 24 * 7
_API_TIMEOUT = 120
_MAX_ATTEMPTS = 2
_RETRY_BASE_DELAY = 0.8
_MAX_TRACES_DEFAULT = 100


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
        KnowledgeGapRawFinding,
    )

    max_traces = step_data.get("max_traces") or int(
        os.getenv("KNOWLEDGE_GAP_MAX_TRACES", str(_MAX_TRACES_DEFAULT))
    )

    # Source attribution from step_data (defaults match historical behaviour
    # so legacy SFN executions continue to behave as real-session runs).
    source_type = step_data.get("source_type") or "real_session"
    source_batch_id = step_data.get("source_batch_id")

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

    # TTL cleanup of old consolidated raw findings
    ttl_days = int(os.getenv("KNOWLEDGE_GAP_RAW_FINDINGS_TTL_DAYS", "90"))
    ttl_cutoff = now - timedelta(days=ttl_days)
    await session.execute(
        delete(KnowledgeGapRawFinding).where(
            KnowledgeGapRawFinding.organization_id == organization_id,
            KnowledgeGapRawFinding.created_at < ttl_cutoff,
            KnowledgeGapRawFinding.is_consolidated == True,  # noqa: E712
        )
    )

    # Trace window: explicit override (simulated case) wins over CDC watermark.
    window_start_raw = step_data.get("trace_window_start")
    window_end_raw = step_data.get("trace_window_end")
    if window_start_raw and window_end_raw:
        try:
            since = datetime.fromisoformat(str(window_start_raw))
            until = datetime.fromisoformat(str(window_end_raw))
        except ValueError as exc:
            raise ValueError(
                "trace_window_start/end must be ISO-8601 timestamps"
            ) from exc
        if since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        if until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
    else:
        # Derive CDC watermark from the latest completed run's
        # last_trace_created_at, scoped to the same source_type so real and
        # simulated watermarks don't cross-contaminate.
        latest_run_result = await session.execute(
            select(KnowledgeGapAnalysisRun.last_trace_created_at)
            .where(
                KnowledgeGapAnalysisRun.organization_id == organization_id,
                KnowledgeGapAnalysisRun.status == "completed",
                KnowledgeGapAnalysisRun.source_type == source_type,
                KnowledgeGapAnalysisRun.last_trace_created_at.isnot(None),
            )
            .order_by(KnowledgeGapAnalysisRun.last_trace_created_at.desc())
            .limit(1)
        )
        last_watermark = latest_run_result.scalar_one_or_none()

        if last_watermark:
            since = last_watermark
            if (now - since) > timedelta(days=_MAX_DATE_RANGE_DAYS):
                since = now - timedelta(days=_MAX_DATE_RANGE_DAYS)
        else:
            since = now - timedelta(hours=_DEFAULT_FIRST_RUN_LOOKBACK_HOURS)
        until = now

    run.trace_window_start = since
    run.trace_window_end = until

    # Update phase
    metadata = dict(run.extra_metadata or {})
    metadata["current_phase"] = "fetching"
    run.extra_metadata = metadata
    await session.flush()

    # Fetch traces from Langfuse with source-aware filtering
    from prompt_optimizer.services.trace_fetcher import TraceFetcher

    fetcher = TraceFetcher()
    traces: list[dict] = []
    source_filter = "simulated" if source_type == "simulated" else "real"

    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            traces = await asyncio.wait_for(
                fetcher.fetch_traces(
                    since_date=since,
                    until_date=until,
                    organization_id=organization_id,
                    limit=max_traces,
                    source_filter=source_filter,
                    batch_id=source_batch_id,
                ),
                timeout=_API_TIMEOUT,
            )
            break
        except asyncio.TimeoutError as exc:
            if attempt >= _MAX_ATTEMPTS:
                raise TimeoutError(
                    f"Timed out fetching traces from Langfuse after {_API_TIMEOUT}s"
                ) from exc
            delay = _RETRY_BASE_DELAY * (2 ** (attempt - 1))
            logger.warning(
                "Langfuse trace-list timeout (attempt %s/%s). Retrying in %.1fs...",
                attempt, _MAX_ATTEMPTS, delay,
            )
            await asyncio.sleep(delay)
        except Exception as exc:
            if attempt >= _MAX_ATTEMPTS:
                raise
            delay = _RETRY_BASE_DELAY * (2 ** (attempt - 1))
            logger.warning(
                "Langfuse trace-list error (attempt %s/%s): %s. Retrying in %.1fs...",
                attempt, _MAX_ATTEMPTS, exc, delay,
            )
            await asyncio.sleep(delay)

    run.traces_fetched = len(traces)

    if not traces:
        metadata["current_phase"] = "consolidating"
        run.extra_metadata = metadata
        await session.commit()

        logger.info(
            "[KGWorkflow] No traces found for org=%s; continuing to consolidation",
            organization_id,
        )
        return KGStepResult(
            status="continue",
            run_id=run_id,
            step_data={
                **step_data,
                "trace_items": [],
                "trace_count": 0,
                "watermark": str(now),
                "max_traces": max_traces,
                "skip_consolidation": step_data.get("skip_consolidation", False),
            },
        )

    # Build trace items for the Map state (only IDs + essential metadata)
    trace_items = []
    for t in traces:
        trace_items.append({
            "trace_id": str(t.get("id", "")),
            "created_at": str(t.get("createdAt", "")),
        })

    # Compute watermark from all fetched traces
    max_dt: datetime | None = None
    for t in traces:
        raw = t.get("createdAt")
        if not raw:
            continue
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if max_dt is None or dt > max_dt:
                max_dt = dt
        except (ValueError, TypeError):
            pass

    # Update phase
    metadata["current_phase"] = "flagging"
    run.extra_metadata = metadata
    await session.commit()

    logger.info(
        "[KGWorkflow] Fetched %d traces for org=%s run=%s",
        len(traces), organization_id, run_id,
    )

    return KGStepResult(
        status="continue",
        run_id=run_id,
        step_data={
            **step_data,
            "trace_items": trace_items,
            "trace_count": len(traces),
            "watermark": str(max_dt) if max_dt else str(now),
            "max_traces": max_traces,
            "skip_consolidation": step_data.get("skip_consolidation", False),
        },
    )
