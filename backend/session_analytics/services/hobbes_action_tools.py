"""
Hobbes Action Tools — additional Claude tools for Ask Hobbes.

Phase 1: Read-only intelligence (knowledge gaps, optimization history, A/B tests)
Phase 2: Action triggers (trigger knowledge gap analysis, trigger optimization)
"""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

# Strong references to background tasks so they aren't garbage-collected.
_background_tasks: set = set()


# ── Tool Definitions ─────────────────────────────────────────────────────────

HOBBES_ACTION_TOOLS: List[Dict[str, Any]] = [
    # ── Phase 1: Read-only tools ──
    {
        "name": "hobbes_knowledge_gaps_report",
        "description": (
            "Get the current knowledge gap analysis report for the organization. "
            "Returns a summary of active knowledge gaps by category (unanswered_question, "
            "missing_knowledge, segment_mismatch, repeated_question, user_dissatisfaction), "
            "with occurrence counts and the latest analysis run status. "
            "Use this when the user asks about knowledge gaps, agent weaknesses, "
            "missing knowledge, or what their agent struggles with."
        ),
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "name": "hobbes_knowledge_gaps_summaries",
        "description": (
            "Get detailed knowledge gap summaries with filtering options. "
            "Returns individual gap topics with their category, occurrence count, "
            "and suggested actions. Use this to drill into specific gap categories "
            "or to list the most frequent issues. "
            "Categories: unanswered_question, missing_knowledge, segment_mismatch, "
            "repeated_question, user_dissatisfaction."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": (
                        "Filter by category. One of: unanswered_question, "
                        "missing_knowledge, segment_mismatch, repeated_question, "
                        "user_dissatisfaction. Omit to show all categories."
                    ),
                },
                "status": {
                    "type": "string",
                    "description": "Filter by status: active (default), dismissed, resolved.",
                    "default": "active",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max number of summaries to return (default 10, max 50).",
                    "default": 10,
                },
            },
            "required": [],
        },
    },
    {
        "name": "hobbes_optimization_list",
        "description": (
            "List recent prompt optimization workflows for the organization. "
            "Returns workflow status, scores, and diff summaries. "
            "Use this when the user asks about optimization history, recent prompt changes, "
            "or wants to know what improvements have been made."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Max number of workflows to return (default 5, max 20).",
                    "default": 5,
                },
            },
            "required": [],
        },
    },
    {
        "name": "hobbes_optimization_status",
        "description": (
            "Get detailed status of a specific optimization workflow by batch_id. "
            "Returns full status including baseline scores, A/B test results, "
            "review artifacts, and prompt diff. Use this to check on a running "
            "or completed optimization workflow."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "batch_id": {
                    "type": "string",
                    "description": "The batch_id of the optimization workflow to check.",
                },
            },
            "required": ["batch_id"],
        },
    },
    {
        "name": "hobbes_ab_test_results",
        "description": (
            "Get the latest A/B test results for the organization's prompt. "
            "Returns per-evaluator score comparisons between production and staging "
            "versions, overall averages, and the pass/fail verdict. "
            "Use this when the user asks about A/B tests, prompt comparison results, "
            "or how a new prompt version performed."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Max number of A/B tests to return (default 3, max 10).",
                    "default": 3,
                },
            },
            "required": [],
        },
    },
    # ── Phase 2: Action triggers ──
    {
        "name": "hobbes_knowledge_gaps_trigger",
        "description": (
            "Trigger a new knowledge gap analysis run for the organization. "
            "This starts a background pipeline that analyzes recent conversation traces "
            "to identify knowledge gaps, unanswered questions, and other issues. "
            "The analysis takes a few minutes to complete. "
            "IMPORTANT: Always confirm with the user before triggering this action. "
            "Use this when the user explicitly asks to run or trigger a knowledge gap analysis."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "max_traces": {
                    "type": "integer",
                    "description": "Maximum number of traces to analyze (default 100, max 1000).",
                    "default": 100,
                },
                "confirmed": {
                    "type": "boolean",
                    "description": (
                        "Whether the user has confirmed they want to run the analysis. "
                        "Set to true only after asking the user for confirmation."
                    ),
                },
            },
            "required": ["confirmed"],
        },
    },
    {
        "name": "hobbes_optimization_trigger",
        "description": (
            "Trigger a new prompt optimization workflow for the organization. "
            "This starts a background workflow that analyzes recent traces, identifies "
            "failure patterns, generates prompt improvements, and optionally runs A/B tests. "
            "IMPORTANT: Always confirm with the user before triggering this action. "
            "For detailed prompt improvement planning with multi-turn conversation, "
            "suggest the user visit the Create Version page instead. "
            "Use this for quick, automated optimization runs."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "description": "Optimization mode: 'live_traces' (analyze recent real conversations) or 'batch_simulation' (use test datasets). Default: live_traces.",
                    "default": "live_traces",
                },
                "max_traces": {
                    "type": "integer",
                    "description": "Maximum traces to analyze (default 500, max 5000). Only for live_traces mode.",
                    "default": 500,
                },
                "improvement_request": {
                    "type": "string",
                    "description": "A description of what the user wants to improve (e.g., 'improve empathy in responses').",
                },
                "enable_ab_test": {
                    "type": "boolean",
                    "description": "Whether to run A/B testing after generating the new prompt. Default true.",
                    "default": True,
                },
                "confirmed": {
                    "type": "boolean",
                    "description": (
                        "Whether the user has confirmed they want to run the optimization. "
                        "Set to true only after asking the user for confirmation."
                    ),
                },
            },
            "required": ["confirmed"],
        },
    },
]


# ── Tool Handlers ────────────────────────────────────────────────────────────


def _safe_serialize(obj: Any) -> Any:
    """Convert complex types to JSON-safe values."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {_safe_serialize(k): _safe_serialize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_safe_serialize(v) for v in obj]
    return str(obj)


async def handle_knowledge_gaps_report(org_id: str) -> Dict[str, Any]:
    """Execute hobbes_knowledge_gaps_report tool."""
    try:
        from db.postgres.postgres_session import get_postgres_session
        from evals.knowledge_gap_service import KnowledgeGapService

        async with get_postgres_session() as session:
            service = KnowledgeGapService(session)
            report = await service.get_gap_report(org_id)

        return _safe_serialize(report)
    except Exception as e:
        logger.exception("Knowledge gap report failed for org %s", org_id)
        return {"error": f"Failed to retrieve knowledge gap report: {e}"}


async def handle_knowledge_gaps_summaries(
    org_id: str, tool_input: Dict[str, Any]
) -> Dict[str, Any]:
    """Execute hobbes_knowledge_gaps_summaries tool."""
    try:
        from db.postgres.postgres_session import get_postgres_session
        from evals.knowledge_gap_service import KnowledgeGapService

        category = tool_input.get("category")
        status_filter = tool_input.get("status", "active")
        limit = min(tool_input.get("limit", 10), 50)

        async with get_postgres_session() as session:
            service = KnowledgeGapService(session)
            summaries, total = await service.get_summaries(
                org_id,
                status_filter=status_filter,
                category=category,
                limit=limit,
                offset=0,
            )

            items = []
            for s in summaries:
                items.append({
                    "id": str(s.id),
                    "topic": s.topic,
                    "category": s.category,
                    "summary": s.summary,
                    "occurrence_count": s.occurrence_count,
                    "suggested_action": s.suggested_action,
                    "status": s.status,
                    "first_seen_at": s.first_seen_at.isoformat() if s.first_seen_at else None,
                    "last_seen_at": s.last_seen_at.isoformat() if s.last_seen_at else None,
                })

        return {"summaries": items, "total": total}
    except Exception as e:
        logger.exception("Knowledge gap summaries failed for org %s", org_id)
        return {"error": f"Failed to retrieve knowledge gap summaries: {e}"}


async def handle_optimization_list(
    org_id: str, tool_input: Dict[str, Any]
) -> Dict[str, Any]:
    """Execute hobbes_optimization_list tool."""
    try:
        from db.models.eval_dataset import EvalSimulationBatch
        from db.postgres.postgres_session import get_postgres_session
        from sqlalchemy import select

        limit = min(tool_input.get("limit", 5), 20)

        async with get_postgres_session() as session:
            result = await session.execute(
                select(EvalSimulationBatch)
                .where(
                    EvalSimulationBatch.organization_id == org_id,
                    EvalSimulationBatch.workflow_config.isnot(None),
                )
                .order_by(EvalSimulationBatch.created_at.desc())
                .limit(limit)
            )
            batches = result.scalars().all()

            workflows = []
            for batch in batches:
                workflow_config = batch.workflow_config or {}
                workflows.append({
                    "batch_id": str(batch.id),
                    "status": batch.status,
                    "mode": workflow_config.get("mode", "unknown"),
                    "improvement_request": workflow_config.get("improvement_request"),
                    "dataset_names": batch.dataset_names or [],
                    "started_at": batch.created_at.isoformat() if batch.created_at else None,
                    "has_optimization_run": bool(batch.optimization_run_id),
                })

        return {"workflows": workflows, "total": len(workflows)}
    except Exception as e:
        logger.exception("Optimization list failed for org %s", org_id)
        return {"error": f"Failed to retrieve optimization workflows: {e}"}


async def handle_optimization_status(
    org_id: str, tool_input: Dict[str, Any]
) -> Dict[str, Any]:
    """Execute hobbes_optimization_status tool."""
    try:
        from db.models.eval_dataset import EvalSimulationBatch
        from db.postgres.postgres_session import get_postgres_session
        from sqlalchemy import select

        batch_id = tool_input.get("batch_id")
        if not batch_id:
            return {"error": "batch_id is required"}

        async with get_postgres_session() as session:
            result = await session.execute(
                select(EvalSimulationBatch).where(
                    EvalSimulationBatch.id == batch_id,
                    EvalSimulationBatch.organization_id == org_id,
                )
            )
            batch = result.scalar_one_or_none()

            if not batch:
                return {"error": f"Workflow batch {batch_id} not found"}

            # Extract all attributes while session is open
            response: Dict[str, Any] = {
                "batch_id": str(batch.id),
                "status": batch.status,
                "dataset_names": batch.dataset_names or [],
                "started_at": batch.created_at.isoformat() if batch.created_at else None,
            }

            if batch.aggregate_metrics and isinstance(batch.aggregate_metrics, dict):
                response["error_message"] = batch.aggregate_metrics.get("workflow_error")

            optimization_run_id = str(batch.optimization_run_id) if batch.optimization_run_id else None

        if optimization_run_id:
            response["optimization_run_id"] = optimization_run_id
            try:
                from prompt_optimizer.services.tracking_service import TrackingService

                tracking = TrackingService()
                run_data = await tracking.get_run(optimization_run_id)
                if run_data:
                    response["prompt_name"] = run_data.get("prompt_name")
                    response["new_prompt_version"] = run_data.get("new_prompt_version")
                    response["diff_summary"] = run_data.get("diff_summary")
                    response["completed_at"] = run_data.get("completed_at")
            except Exception as e:
                logger.warning("Failed to fetch optimization run data: %s", e)

            try:
                from prompt_optimizer.services.ab_test_tracking import ABTestTrackingService

                ab_tracking = ABTestTrackingService()
                ab_data = await ab_tracking.get_ab_test_for_optimization_run(
                    optimization_run_id
                )
                if ab_data:
                    response["ab_test"] = {
                        "result": ab_data.get("result"),
                        "production_version": ab_data.get("production_prompt_version"),
                        "staging_version": ab_data.get("staging_prompt_version"),
                        "production_overall_avg": ab_data.get("production_overall_avg"),
                        "staging_overall_avg": ab_data.get("staging_overall_avg"),
                    }
            except Exception as e:
                logger.warning("Failed to fetch A/B test data: %s", e)

        return _safe_serialize(response)
    except Exception as e:
        logger.exception("Optimization status failed for org %s", org_id)
        return {"error": f"Failed to retrieve optimization status: {e}"}


async def handle_ab_test_results(
    org_id: str, tool_input: Dict[str, Any]
) -> Dict[str, Any]:
    """Execute hobbes_ab_test_results tool."""
    try:
        from prompt_optimizer.services.ab_test_tracking import ABTestTrackingService

        limit = min(tool_input.get("limit", 3), 10)
        tracking = ABTestTrackingService()
        rows = await tracking.get_ab_tests_for_org(org_id, limit=limit)

        tests = []
        for row in rows:
            prod_scores = row.get("production_scores") or {}
            staging_scores = row.get("staging_scores") or {}
            all_names = sorted(set(list(prod_scores.keys()) + list(staging_scores.keys())))

            per_evaluator = []
            for name in all_names:
                p = prod_scores.get(name, {})
                s = staging_scores.get(name, {})
                p_avg = p.get("avg_score") or 0.0
                s_avg = s.get("avg_score") or 0.0
                delta = s_avg - p_avg
                per_evaluator.append({
                    "evaluator": name,
                    "production_avg": round(p_avg, 3),
                    "staging_avg": round(s_avg, 3),
                    "delta": round(delta, 3),
                })

            tests.append({
                "ab_test_id": str(row.get("id", "")),
                "optimization_run_id": str(row.get("optimization_run_id", "")),
                "prompt_name": row.get("prompt_name", ""),
                "result": row.get("result"),
                "status": row.get("status", "unknown"),
                "production_version": row.get("production_prompt_version"),
                "staging_version": row.get("staging_prompt_version"),
                "production_overall_avg": row.get("production_overall_avg"),
                "staging_overall_avg": row.get("staging_overall_avg"),
                "per_evaluator": per_evaluator,
                "started_at": row.get("started_at").isoformat() if row.get("started_at") else None,
                "completed_at": row.get("completed_at").isoformat() if row.get("completed_at") else None,
            })

        return {"ab_tests": tests, "total": len(tests)}
    except Exception as e:
        logger.exception("A/B test results failed for org %s", org_id)
        return {"error": f"Failed to retrieve A/B test results: {e}"}


async def handle_knowledge_gaps_trigger(
    org_id: str, tool_input: Dict[str, Any]
) -> Dict[str, Any]:
    """Execute hobbes_knowledge_gaps_trigger tool."""
    confirmed = tool_input.get("confirmed", False)
    if not confirmed:
        return {
            "status": "confirmation_required",
            "message": (
                "Please confirm with the user before triggering the knowledge gap analysis. "
                "This will analyze recent conversation traces and may take a few minutes."
            ),
        }

    try:
        from db.postgres.postgres_session import get_postgres_session
        from db.models.knowledge_gap import KnowledgeGapAnalysisRun
        from evals.knowledge_gap_service import KnowledgeGapService

        max_traces = min(tool_input.get("max_traces", 100), 1000)

        async with get_postgres_session() as session:
            service = KnowledgeGapService(session)

            # Concurrency check
            try:
                await service._concurrency_guard(
                    org_id,
                    datetime.now(timezone.utc),
                    exclude_run_id=None,
                )
            except RuntimeError as e:
                return {
                    "status": "conflict",
                    "message": f"Another analysis is already running: {e}",
                }

            # Create placeholder run with started_at set so the concurrency
            # guard doesn't classify it as stale (it checks started_at, not created_at).
            run = KnowledgeGapAnalysisRun(
                organization_id=org_id,
                trigger_type="ask_hobbes",
                status="pending",
                started_at=datetime.now(timezone.utc),
            )
            session.add(run)
            await session.flush()
            run_id = str(run.id)
            await session.commit()

        # Execute in background — store strong reference to prevent GC
        import asyncio

        async def _bg_analysis():
            try:
                async with get_postgres_session() as bg_session:
                    bg_service = KnowledgeGapService(bg_session)
                    await bg_service.run_analysis(
                        organization_id=org_id,
                        trigger_type="ask_hobbes",
                        run_id=run_id,
                        max_traces=max_traces,
                    )
            except Exception as exc:
                logger.exception(
                    "Background knowledge gap analysis (ask_hobbes) failed for org %s: %s",
                    org_id, exc,
                )

        task = asyncio.create_task(_bg_analysis())
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)

        return {
            "status": "triggered",
            "run_id": run_id,
            "message": (
                f"Knowledge gap analysis started. Analyzing up to {max_traces} recent traces. "
                "This typically takes 2-5 minutes. You can check progress by asking about "
                "knowledge gaps again once it completes."
            ),
        }
    except Exception as e:
        logger.exception("Knowledge gap trigger failed for org %s", org_id)
        return {"error": f"Failed to trigger knowledge gap analysis: {e}"}


async def handle_optimization_trigger(
    org_id: str, tool_input: Dict[str, Any]
) -> Dict[str, Any]:
    """Execute hobbes_optimization_trigger tool."""
    confirmed = tool_input.get("confirmed", False)
    if not confirmed:
        return {
            "status": "confirmation_required",
            "message": (
                "Please confirm with the user before triggering prompt optimization. "
                "This will analyze traces, identify issues, and generate prompt improvements. "
                "It may take several minutes."
            ),
        }

    try:
        from db.models.eval_dataset import EvalSimulationBatch
        from db.postgres.postgres_session import get_postgres_session
        from evals.optimization_workflow_router import _load_prompt_for_org

        mode = tool_input.get("mode", "live_traces")
        max_traces = min(tool_input.get("max_traces", 500), 5000)
        improvement_request = tool_input.get("improvement_request")
        enable_ab_test = tool_input.get("enable_ab_test", True)

        # Load the org prompt so we can store prompt_name on the batch and
        # pass _prompt_name/_prompt_text through config_dict — matching the
        # normal workflow path in optimization_workflow_router._queue_workflow_batch.
        try:
            prompt_text, prompt_name = await _load_prompt_for_org(org_id)
        except Exception as e:
            logger.warning("Could not load prompt for org %s: %s", org_id, e)
            prompt_text, prompt_name = "", ""

        config_dict = {
            "mode": mode,
            "max_traces": max_traces,
            "enable_ab_test": enable_ab_test,
            "pause_before_apply": True,
            "run_custom_evaluators": True,
            "score_threshold": 0.6,
            "max_changes": 5,
        }
        if prompt_text:
            config_dict["_prompt_text"] = prompt_text
        if prompt_name:
            config_dict["_prompt_name"] = prompt_name
        if improvement_request:
            config_dict["improvement_request"] = improvement_request
        if mode == "live_traces":
            config_dict["auto_discover_datasets"] = False
        else:
            config_dict["auto_discover_datasets"] = True

        async with get_postgres_session() as session:
            batch = EvalSimulationBatch(
                organization_id=org_id,
                name=f"ask-hobbes-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}",
                prompt_name=prompt_name or "",
                status="pending",
                workflow_config=config_dict,
            )
            session.add(batch)
            await session.flush()
            batch_id = str(batch.id)
            await session.commit()

        # Execute in background — store strong reference to prevent GC
        import asyncio

        async def _bg_workflow():
            try:
                from evals.optimization_workflow_router import _run_workflow_background
                await _run_workflow_background(
                    organization_id=org_id,
                    config_dict=config_dict,
                    user_id=None,
                    batch_id=batch_id,
                )
            except Exception as exc:
                logger.exception(
                    "Background optimization workflow (ask_hobbes) failed for org %s: %s",
                    org_id, exc,
                )

        task = asyncio.create_task(_bg_workflow())
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)

        return {
            "status": "triggered",
            "batch_id": batch_id,
            "message": (
                f"Prompt optimization workflow started (mode: {mode}). "
                f"Analyzing up to {max_traces} traces. "
                "This typically takes 5-15 minutes. "
                "You can check progress by asking about the optimization status."
            ),
        }
    except Exception as e:
        logger.exception("Optimization trigger failed for org %s", org_id)
        return {"error": f"Failed to trigger optimization workflow: {e}"}


# ── Dispatcher ───────────────────────────────────────────────────────────────

TOOL_HANDLERS = {
    "hobbes_knowledge_gaps_report": handle_knowledge_gaps_report,
    "hobbes_knowledge_gaps_summaries": handle_knowledge_gaps_summaries,
    "hobbes_optimization_list": handle_optimization_list,
    "hobbes_optimization_status": handle_optimization_status,
    "hobbes_ab_test_results": handle_ab_test_results,
    "hobbes_knowledge_gaps_trigger": handle_knowledge_gaps_trigger,
    "hobbes_optimization_trigger": handle_optimization_trigger,
}


async def execute_hobbes_tool(
    tool_name: str, tool_input: Dict[str, Any], org_id: str
) -> Dict[str, Any]:
    """Dispatch a Hobbes action tool call and return the result."""
    handler = TOOL_HANDLERS.get(tool_name)
    if not handler:
        return {"error": f"Unknown Hobbes tool: {tool_name}"}

    # Tools that only take org_id
    if tool_name == "hobbes_knowledge_gaps_report":
        return await handler(org_id)

    # Tools that take org_id + tool_input
    return await handler(org_id, tool_input)
