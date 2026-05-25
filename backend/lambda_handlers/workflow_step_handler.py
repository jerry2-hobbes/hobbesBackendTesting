"""
AWS Lambda handler for optimization workflow steps.

This is the single entry point for all workflow step Lambda invocations.
The Step Functions state machine passes an ``step`` field in the event
to dispatch to the correct step module.

Event schema
------------
{
    "step": "concurrency_guard" | "generate_dataset" | "select_and_prepare" | ...
    "organization_id": "uuid",
    "batch_id": "uuid | null",
    "config": { ... },
    "user_id": "uuid | null",
    "step_data": { ... }          # accumulated data from prior steps
}
"""

import asyncio
import logging
import os
import sys

# Ensure the backend package root is on sys.path so that imports like
# ``from evals.workflow_steps.base import ...`` resolve correctly when
# running inside a Lambda container image.
_BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

logger = logging.getLogger(__name__)
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))

# Cold-start secrets loading — shared with the segmentation workflow handler.
from lambda_handlers.shared_secrets import load_secrets as _load_secrets

# Step registry — maps step names to their execute functions.
_STEP_REGISTRY: dict = {}


def _load_registry() -> dict:
    """Lazily import step modules to keep cold-start fast for unused steps."""
    if _STEP_REGISTRY:
        return _STEP_REGISTRY

    from evals.workflow_steps.step_concurrency_guard import execute as concurrency_guard
    from evals.workflow_steps.step_generate_dataset import execute as generate_dataset
    from evals.workflow_steps.step_select_and_prepare import execute as select_and_prepare
    from evals.workflow_steps.step_run_experiments import execute as run_experiments
    from evals.workflow_steps.step_poll_scores import execute as poll_scores
    from evals.workflow_steps.step_optimize import execute as optimize
    from evals.workflow_steps.step_determine_outcome import execute as determine_outcome
    from evals.workflow_steps.step_live_traces import execute as live_traces
    from evals.workflow_steps.step_post_review import execute as post_review
    from evals.workflow_steps.step_mark_failed import execute as mark_failed

    _STEP_REGISTRY.update({
        "concurrency_guard": concurrency_guard,
        "generate_dataset": generate_dataset,
        "select_and_prepare": select_and_prepare,
        "run_experiments": run_experiments,
        "poll_scores": poll_scores,
        "optimize": optimize,
        "determine_outcome": determine_outcome,
        "live_traces": live_traces,
        "post_review": post_review,
        "mark_failed": mark_failed,
    })
    return _STEP_REGISTRY


def lambda_handler(event: dict, context) -> dict:
    """
    AWS Lambda entry point.

    Dispatches to the appropriate workflow step based on ``event["step"]``.
    Returns a dict that Step Functions merges into the execution state.
    """
    import time

    _load_secrets()

    step_name = event.get("step")
    if not step_name:
        logger.error("Missing required 'step' field in event payload")
        return {
            "status": "failed",
            "error": "Missing required 'step' field in event",
        }

    registry = _load_registry()
    step_fn = registry.get(step_name)
    if not step_fn:
        logger.error("Unknown optimization step '%s' requested. Valid steps: %s", step_name, list(registry.keys()))
        return {
            "status": "failed",
            "error": f"Unknown step: {step_name}. Valid steps: {list(registry.keys())}",
        }

    logger.info(
        "[OptimizationWorkflow] Starting step=%s org=%s batch=%s user=%s",
        step_name,
        event.get("organization_id"),
        event.get("batch_id"),
        event.get("user_id"),
    )
    step_data = event.get("step_data")
    if isinstance(step_data, dict) and step_data:
        logger.info("[OptimizationWorkflow] step=%s incoming step_data keys: %s", step_name, list(step_data.keys()))

    # Reset the global DB state before each invocation — asyncio.run()
    # creates a new event loop each time, so any asyncpg connection pool
    # from a previous warm-start invocation is bound to a dead loop.
    # Drop references without dispose() — asyncpg can't close connections
    # synchronously outside the original event loop. The old connections
    # get garbage collected; a fresh engine is created on the new loop.
    from db.database_service import database_service
    was_connected = database_service._connected
    if database_service._database is not None:
        database_service._database.engine = None
        database_service._database.session_factory = None
    database_service._connected = False
    logger.info("[OptimizationWorkflow] step=%s DB state reset (was_connected=%s)", step_name, was_connected)

    from evals.workflow_steps.base import run_step_with_session

    start_time = time.time()
    result = asyncio.run(run_step_with_session(step_fn, event))
    elapsed = time.time() - start_time

    logger.info(
        "[OptimizationWorkflow] Completed step=%s status=%s duration=%.2fs org=%s batch=%s",
        step_name,
        result.get("status"),
        elapsed,
        event.get("organization_id"),
        event.get("batch_id"),
    )
    if result.get("status") == "failed":
        logger.error("[OptimizationWorkflow] step=%s failed with error: %s", step_name, result.get("error"))
    return result
