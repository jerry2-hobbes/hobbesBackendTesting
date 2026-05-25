"""Backfill missing simulated knowledge-gap analysis runs for eval batches.

Dry-run by default. Use ``--apply`` only after reviewing the eligible batches.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from sqlalchemy import func, select

from db.models.eval_dataset import EvalRun, EvalRunItem, EvalSimulationBatch
from db.models.knowledge_gap import (
    KnowledgeGapAnalysisRun,
    KnowledgeGapAnalysisSchedule,
)
from db.postgres.postgres_session import get_postgres_session


logger = logging.getLogger(__name__)

DEFAULT_TERMINAL_STATUSES = {"completed", "workflow_complete"}


@dataclass
class BatchBackfillCandidate:
    batch_id: str
    batch_name: str
    batch_status: str
    created_at: str | None
    updated_at: str | None
    run_knowledge_gap_analysis: bool
    eval_items: int
    items_with_trace: int
    existing_simulated_kg_runs: int
    eligible: bool
    reason: str


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _requested_kg(batch: EvalSimulationBatch) -> bool:
    config = batch.workflow_config or {}
    value = config.get("run_knowledge_gap_analysis")
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() in {"1", "true", "yes"}
    return False


async def _count_eval_items(session, batch_id: UUID) -> tuple[int, int]:
    total_result = await session.execute(
        select(func.count())
        .select_from(EvalRunItem)
        .join(EvalRun, EvalRun.id == EvalRunItem.run_id)
        .where(EvalRun.batch_id == batch_id)
    )
    traced_result = await session.execute(
        select(func.count())
        .select_from(EvalRunItem)
        .join(EvalRun, EvalRun.id == EvalRunItem.run_id)
        .where(
            EvalRun.batch_id == batch_id,
            (EvalRunItem.trace_id.isnot(None))
            | (EvalRunItem.langfuse_trace_id.isnot(None)),
        )
    )
    return int(total_result.scalar() or 0), int(traced_result.scalar() or 0)


async def _count_existing_simulated_kg_runs(session, batch_id: UUID) -> int:
    result = await session.execute(
        select(func.count())
        .select_from(KnowledgeGapAnalysisRun)
        .where(
            KnowledgeGapAnalysisRun.source_type == "simulated",
            KnowledgeGapAnalysisRun.source_batch_id == batch_id,
        )
    )
    return int(result.scalar() or 0)


async def _build_candidate(
    session,
    batch: EvalSimulationBatch,
    *,
    include_nonterminal: bool,
) -> BatchBackfillCandidate:
    requested_kg = _requested_kg(batch)
    eval_items, items_with_trace = await _count_eval_items(session, batch.id)
    existing_kg_runs = await _count_existing_simulated_kg_runs(session, batch.id)

    eligible = True
    reasons: list[str] = []
    if not requested_kg:
        eligible = False
        reasons.append("batch did not request knowledge-gap analysis")
    if not include_nonterminal and batch.status not in DEFAULT_TERMINAL_STATUSES:
        eligible = False
        reasons.append(
            f"batch status is {batch.status!r}, not one of {sorted(DEFAULT_TERMINAL_STATUSES)}"
        )
    if items_with_trace <= 0:
        eligible = False
        reasons.append("batch has no eval items with trace IDs")
    if existing_kg_runs > 0:
        eligible = False
        reasons.append("simulated knowledge-gap run already exists")

    return BatchBackfillCandidate(
        batch_id=str(batch.id),
        batch_name=batch.name,
        batch_status=batch.status,
        created_at=batch.created_at.isoformat() if batch.created_at else None,
        updated_at=batch.updated_at.isoformat() if batch.updated_at else None,
        run_knowledge_gap_analysis=requested_kg,
        eval_items=eval_items,
        items_with_trace=items_with_trace,
        existing_simulated_kg_runs=existing_kg_runs,
        eligible=eligible,
        reason="eligible" if eligible else "; ".join(reasons),
    )


async def _load_batches(
    session,
    *,
    organization_id: UUID,
    batch_ids: list[UUID],
    limit: int,
    since: datetime | None,
) -> list[EvalSimulationBatch]:
    stmt = select(EvalSimulationBatch).where(
        EvalSimulationBatch.organization_id == organization_id,
        EvalSimulationBatch.workflow_config.isnot(None),
    )
    if batch_ids:
        stmt = stmt.where(EvalSimulationBatch.id.in_(batch_ids))
    if since:
        stmt = stmt.where(EvalSimulationBatch.created_at >= since)
    stmt = stmt.order_by(EvalSimulationBatch.created_at.desc()).limit(limit)
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def _run(
    *,
    organization_id: UUID,
    batch_ids: list[UUID],
    limit: int,
    since: datetime | None,
    include_nonterminal: bool,
    apply: bool,
    user_id: UUID | None,
    analysis_dry_run: bool,
    analysis_source: str,
    analysis_max_traces: int | None,
) -> None:
    async with get_postgres_session() as session:
        schedule_result = await session.execute(
            select(KnowledgeGapAnalysisSchedule).where(
                KnowledgeGapAnalysisSchedule.organization_id == organization_id
            )
        )
        schedule = schedule_result.scalar_one_or_none()
        batches = await _load_batches(
            session,
            organization_id=organization_id,
            batch_ids=batch_ids,
            limit=limit,
            since=since,
        )
        candidates = [
            await _build_candidate(
                session,
                batch,
                include_nonterminal=include_nonterminal,
            )
            for batch in batches
        ]

        dry_run_payload = {
            "mode": "apply" if apply else "dry_run",
            "organization_id": str(organization_id),
            "schedule": {
                "exists": schedule is not None,
                "is_enabled": bool(schedule and schedule.is_enabled),
                "schedule_id": str(schedule.id) if schedule else None,
            },
            "checked_batches": len(candidates),
            "eligible_batches": sum(1 for c in candidates if c.eligible),
            "candidates": [asdict(candidate) for candidate in candidates],
        }

        if analysis_dry_run:
            analysis = await _run_analysis_dry_run(
                session=session,
                organization_id=organization_id,
                batches_by_id={str(batch.id): batch for batch in batches},
                candidates=candidates,
                analysis_source=analysis_source,
                analysis_max_traces=analysis_max_traces,
            )
            print(
                json.dumps(
                    {
                        **dry_run_payload,
                        "analysis_dry_run": analysis,
                    },
                    indent=2,
                    default=_json_default,
                )
            )
            await session.rollback()
            return

        if not apply:
            print(json.dumps(dry_run_payload, indent=2, default=_json_default))
            await session.rollback()
            return

        if not schedule or not schedule.is_enabled:
            raise SystemExit(
                "Cannot apply: organization has no enabled knowledge-gap schedule."
            )

        from evals.knowledge_gap_service import KnowledgeGapService

        triggered: list[str] = []
        skipped: list[dict[str, str]] = []
        applied_runs: list[dict[str, Any]] = []
        batches_by_id = {str(batch.id): batch for batch in batches}
        service = KnowledgeGapService(session)
        now = datetime.now(timezone.utc)
        for candidate in candidates:
            if not candidate.eligible:
                skipped.append(
                    {"batch_id": candidate.batch_id, "reason": candidate.reason}
                )
                continue
            batch = batches_by_id[candidate.batch_id]
            window_start = batch.created_at or now
            if window_start.tzinfo is None:
                window_start = window_start.replace(tzinfo=timezone.utc)
            run = await service.run_analysis(
                organization_id=str(organization_id),
                trigger_type="simulation_completed_backfill",
                max_traces=int(candidate.items_with_trace or 100),
                skip_consolidation=False,
                user_id=str(user_id) if user_id else None,
                source_type="simulated",
                source_batch_id=str(batch.id),
                trace_window_override=(window_start, now),
            )
            triggered.append(candidate.batch_id)
            applied_runs.append(
                {
                    "batch_id": candidate.batch_id,
                    "run_id": str(run.id),
                    "status": run.status,
                    "traces_fetched": run.traces_fetched,
                    "traces_flagged": run.traces_flagged,
                    "traces_analyzed": run.traces_analyzed,
                    "findings_created": run.findings_created,
                    "summaries_created": run.summaries_created,
                    "consolidation_status": run.consolidation_status,
                }
            )

        print(
            json.dumps(
                {
                    **dry_run_payload,
                    "triggered_batch_ids": triggered,
                    "applied_runs": applied_runs,
                    "skipped": skipped,
                },
                indent=2,
                default=_json_default,
            )
        )


async def _run_analysis_dry_run(
    *,
    session,
    organization_id: UUID,
    batches_by_id: dict[str, EvalSimulationBatch],
    candidates: list[BatchBackfillCandidate],
    analysis_source: str,
    analysis_max_traces: int | None,
) -> list[dict[str, Any]]:
    """Run KG flagging/analysis on eligible batches without writing DB rows."""
    from evals.knowledge_gap_service import KnowledgeGapService

    service = KnowledgeGapService(session)
    org_context = await service._build_org_context(str(organization_id))
    now = datetime.now(timezone.utc)
    results: list[dict[str, Any]] = []

    for candidate in candidates:
        if not candidate.eligible:
            continue

        batch = batches_by_id[candidate.batch_id]
        window_start = batch.created_at or now
        if window_start.tzinfo is None:
            window_start = window_start.replace(tzinfo=timezone.utc)
        dry_run = SimpleNamespace(
            id=f"dry-run-{batch.id}",
            trace_window_start=None,
            trace_window_end=None,
        )
        dry_schedule = SimpleNamespace(id=None)
        traces: list[dict[str, Any]] = []
        trace_source = analysis_source
        if analysis_source in {"auto", "langfuse"}:
            traces = await service._fetch_traces(
                organization_id=str(organization_id),
                schedule=dry_schedule,
                max_traces=int(candidate.items_with_trace or 100),
                now=now,
                run=dry_run,
                source_type="simulated",
                source_batch_id=str(batch.id),
                trace_window_override=(window_start, now),
            )
            trace_source = "langfuse_batch_filter"
        if analysis_source == "eval_run_items" or (analysis_source == "auto" and not traces):
            traces = await _load_batch_item_traces(session, batch.id)
            trace_source = (
                "eval_run_items" if analysis_source == "eval_run_items"
                else "eval_run_items_fallback"
            )
        if analysis_max_traces is not None:
            traces = traces[:analysis_max_traces]
        logger.info(
            "Analysis dry-run batch=%s source=%s traces=%d",
            batch.id,
            trace_source,
            len(traces),
        )
        flagged_traces = await service._run_flagging_agent(traces)
        logger.info(
            "Analysis dry-run batch=%s flagged=%d/%d",
            batch.id,
            len(flagged_traces),
            len(traces),
        )
        batch_findings: list[dict[str, Any]] = []
        analysis_concurrency = int(
            os.getenv("KNOWLEDGE_GAP_ANALYSIS_DRY_RUN_CONCURRENCY", "3")
        )
        semaphore = asyncio.Semaphore(max(1, analysis_concurrency))

        async def _analyze_trace(trace: dict) -> tuple[dict, Any]:
            async with semaphore:
                return trace, await service._run_gap_analysis_agent(trace, org_context)

        analysis_results = await asyncio.gather(
            *[_analyze_trace(trace) for trace in flagged_traces],
            return_exceptions=True,
        )
        for result in analysis_results:
            if isinstance(result, Exception):
                logger.exception("Analysis dry-run trace analysis failed: %s", result)
                continue
            trace, analysis = result
            for finding in analysis.findings:
                data = finding.model_dump()
                data["trace_id"] = str(trace.get("id", ""))
                data["eval_run_item_id"] = (
                    trace.get("metadata", {}).get("eval_run_item_id")
                    if isinstance(trace.get("metadata"), dict)
                    else None
                )
                batch_findings.append(data)

        results.append(
            {
                "batch_id": str(batch.id),
                "batch_name": batch.name,
                "trace_window_start": dry_run.trace_window_start,
                "trace_window_end": dry_run.trace_window_end,
                "trace_source": trace_source,
                "analysis_max_traces": analysis_max_traces,
                "traces_fetched": len(traces),
                "traces_flagged": len(flagged_traces),
                "findings_count": len(batch_findings),
                "findings": batch_findings,
            }
        )

    return results


async def _load_batch_item_traces(session, batch_id: UUID) -> list[dict[str, Any]]:
    """Build trace-shaped records from stored eval run items without writes."""
    result = await session.execute(
        select(EvalRunItem, EvalRun)
        .join(EvalRun, EvalRun.id == EvalRunItem.run_id)
        .where(EvalRun.batch_id == batch_id)
        .order_by(EvalRun.created_at.asc(), EvalRunItem.created_at.asc())
    )
    traces: list[dict[str, Any]] = []
    for item, run in result.all():
        trace_id = item.langfuse_trace_id or item.trace_id or f"eval-run-item:{item.id}"
        traces.append(
            {
                "id": str(trace_id),
                "name": "experiment-item-run",
                "input": item.input_vars,
                "output": item.output,
                "metadata": {
                    "organization_id": str(run.organization_id),
                    "batch_id": str(batch_id),
                    "eval_run_id": str(run.id),
                    "eval_run_item_id": str(item.id),
                    "source": "eval_run_items",
                },
                "tags": [],
                "createdAt": item.created_at.isoformat() if item.created_at else "",
            }
        )
    return traces


def _parse_since(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(
        description=(
            "Find simulation batches that requested KG analysis but never got a "
            "source_type=simulated knowledge-gap run. Dry-run by default."
        )
    )
    parser.add_argument("--org-id", required=True, type=UUID)
    parser.add_argument(
        "--batch-id",
        dest="batch_ids",
        action="append",
        type=UUID,
        default=[],
        help="Specific batch id to check. May be passed multiple times.",
    )
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument(
        "--since",
        type=_parse_since,
        default=None,
        help="Only inspect batches created at or after this ISO timestamp.",
    )
    parser.add_argument(
        "--include-nonterminal",
        action="store_true",
        help="Allow non-completed batches to be considered eligible.",
    )
    parser.add_argument(
        "--user-id",
        type=UUID,
        default=None,
        help="Optional user id to attribute the backfilled KG trigger.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually trigger KG analysis for eligible batches. Omit for dry-run.",
    )
    parser.add_argument(
        "--analysis-dry-run",
        action="store_true",
        help=(
            "Run KG trace fetch, flagging, and gap analysis for eligible batches "
            "without writing runs, raw findings, or summaries."
        ),
    )
    parser.add_argument(
        "--analysis-source",
        choices=("auto", "langfuse", "eval_run_items"),
        default="auto",
        help=(
            "Trace source for --analysis-dry-run. Use eval_run_items to run "
            "against stored simulation outputs instead of Langfuse batch listing."
        ),
    )
    parser.add_argument(
        "--analysis-max-traces",
        type=int,
        default=None,
        help="Optional cap on traces analyzed per eligible batch.",
    )
    args = parser.parse_args()
    if args.apply and args.analysis_dry_run:
        raise SystemExit("--apply and --analysis-dry-run are mutually exclusive")
    asyncio.run(
        _run(
            organization_id=args.org_id,
            batch_ids=args.batch_ids,
            limit=args.limit,
            since=args.since,
            include_nonterminal=args.include_nonterminal,
            apply=args.apply,
            user_id=args.user_id,
            analysis_dry_run=args.analysis_dry_run,
            analysis_source=args.analysis_source,
            analysis_max_traces=args.analysis_max_traces,
        )
    )


if __name__ == "__main__":
    main()
