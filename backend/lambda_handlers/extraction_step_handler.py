"""
AWS Lambda handler for asset extraction workflow steps.

This is the single entry point for all extraction step Lambda invocations.
The Step Functions state machine passes a ``step`` field in the event
to dispatch to the correct step module.

Event schema
------------
{
    "step": "validate_assets" | "extract_asset" | "merge_results" | ...
    "organization_id": "uuid",
    "interviewer_id": "uuid",
    "user_id": "uuid | null",
    "step_data": { ... }
}
"""

import asyncio
import logging
import os
import sys

# Ensure the backend package root is on sys.path so that imports like
# ``from onboarding.extraction_workflow.base import ...`` resolve correctly
# when running inside a Lambda container image.
_BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

logger = logging.getLogger(__name__)
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))

# Cold-start secrets loading — shared with other Lambda handlers.
from lambda_handlers.shared_secrets import load_secrets as _load_secrets


# Step registry — maps step names to their execute functions.
_STEP_REGISTRY: dict = {}


def _load_registry() -> dict:
    """Lazily import step modules to keep cold-start fast for unused steps."""
    if _STEP_REGISTRY:
        return _STEP_REGISTRY

    from onboarding.extraction_workflow.steps.step_validate_assets import execute as validate_assets
    from onboarding.extraction_workflow.steps.step_extract_asset import execute as extract_asset
    from onboarding.extraction_workflow.steps.step_merge_results import execute as merge_results
    from onboarding.extraction_workflow.steps.step_run_synthesis import execute as run_synthesis
    from onboarding.extraction_workflow.steps.step_update_interviewer import execute as update_interviewer
    from onboarding.extraction_workflow.steps.step_mark_completed import execute as mark_completed
    from onboarding.extraction_workflow.steps.step_mark_failed import execute as mark_extraction_failed
    from onboarding.extraction_workflow.steps.step_validate_knowledge_assets import execute as validate_knowledge_assets
    from onboarding.extraction_workflow.steps.step_update_knowledge_assets import execute as update_knowledge_assets

    _STEP_REGISTRY.update({
        "validate_assets": validate_assets,
        "extract_asset": extract_asset,
        "merge_results": merge_results,
        "run_synthesis": run_synthesis,
        "update_interviewer": update_interviewer,
        "mark_completed": mark_completed,
        "mark_extraction_failed": mark_extraction_failed,
        "validate_knowledge_assets": validate_knowledge_assets,
        "update_knowledge_assets": update_knowledge_assets,
    })
    return _STEP_REGISTRY


def lambda_handler(event: dict, context) -> dict:
    """
    AWS Lambda entry point.

    Dispatches to the appropriate extraction step based on ``event["step"]``.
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
        logger.error("Unknown extraction step '%s' requested. Valid steps: %s", step_name, list(registry.keys()))
        return {
            "status": "failed",
            "error": f"Unknown step: {step_name}. Valid steps: {list(registry.keys())}",
        }

    logger.info(
        "[ExtractionWorkflow] Starting step=%s org=%s interviewer=%s user=%s",
        step_name,
        event.get("organization_id"),
        event.get("interviewer_id"),
        event.get("user_id"),
    )
    step_data = event.get("step_data")
    if isinstance(step_data, dict) and step_data:
        logger.info("[ExtractionWorkflow] step=%s incoming step_data keys: %s", step_name, list(step_data.keys()))

    # Reset the global DB state before each invocation — asyncio.run()
    # creates a new event loop each time, so any asyncpg connection pool
    # from a previous warm-start invocation is bound to a dead loop.
    from db.database_service import database_service
    was_connected = database_service._connected
    if database_service._database is not None:
        database_service._database.engine = None
        database_service._database.session_factory = None
    database_service._connected = False
    logger.info("[ExtractionWorkflow] step=%s DB state reset (was_connected=%s)", step_name, was_connected)

    from onboarding.extraction_workflow.base import run_step_with_session

    start_time = time.time()
    result = asyncio.run(run_step_with_session(step_fn, event))
    elapsed = time.time() - start_time

    logger.info(
        "[ExtractionWorkflow] Completed step=%s status=%s duration=%.2fs org=%s interviewer=%s",
        step_name,
        result.get("status"),
        elapsed,
        event.get("organization_id"),
        event.get("interviewer_id"),
    )
    if result.get("status") == "failed":
        logger.error("[ExtractionWorkflow] step=%s failed with error: %s", step_name, result.get("error"))
    return result
