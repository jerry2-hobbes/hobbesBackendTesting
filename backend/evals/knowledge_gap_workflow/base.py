"""
Base utilities for knowledge gap workflow steps.

Provides DB session management and the standard KGStepResult type
that all steps return.  Mirrors the pattern in
evals/workflow_steps/base.py and onboarding/extraction_workflow/base.py.
"""

import logging
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


@dataclass
class KGStepResult:
    """Standard return type for every knowledge gap workflow step."""

    status: str  # "continue", "completed_early", "complete", "failed"
    run_id: Optional[str] = None
    step_data: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    # Per-trace results used by flag_trace and analyze_trace steps
    trace_id: Optional[str] = None
    flagged: Optional[bool] = None
    flag_reasons: Optional[list[str]] = None
    findings_count: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


async def get_db_session() -> AsyncSession:
    """Create a standalone async DB session for a Lambda invocation."""
    from db.database_service import database_service

    logger.info("[KGWorkflow] Establishing DB connection...")
    await database_service._ensure_connected()
    logger.info("[KGWorkflow] DB connection established, creating session")
    session_factory = database_service.database.get_session_factory()
    return session_factory()


def _merge_context(event: dict[str, Any], step_result: dict[str, Any]) -> dict[str, Any]:
    """Merge the original execution context into the step result.

    Step Functions replaces the entire execution state with the Lambda
    response (``ResultPath: "$"``).  We must echo back
    ``organization_id``, ``run_id``, and ``user_id`` so that
    subsequent states can reference them in their ``Payload``.
    """
    return {
        **step_result,
        "organization_id": event.get("organization_id"),
        "run_id": step_result.get("run_id") or event.get("run_id"),
        "user_id": event.get("user_id"),
    }


async def run_step_with_session(step_fn, event: dict[str, Any]) -> dict[str, Any]:
    """
    Wrapper that creates a DB session, runs a step function, and handles errors.

    This is the standard entry point called by the Lambda handler for each step.
    It handles DB session lifecycle and maps exceptions to KGStepResult.

    The returned dict always includes the original execution context
    (``organization_id``, ``run_id``, ``user_id``) so that Step Functions
    preserves them across state transitions.
    """
    session = await get_db_session()
    step_name = event.get("step", "unknown")
    try:
        step_data = dict(event.get("step_data") or {})
        if "error_info" in event:
            step_data["error_info"] = event["error_info"]

        logger.info(
            "[KGWorkflow] Invoking step function '%s' for org=%s run=%s",
            step_name, event.get("organization_id"), event.get("run_id"),
        )
        result = await step_fn(
            session=session,
            organization_id=event["organization_id"],
            run_id=event.get("run_id"),
            user_id=event.get("user_id"),
            step_data=step_data,
        )

        logger.info(
            "[KGWorkflow] Step '%s' returned status=%s",
            step_name, result.status,
        )
        return _merge_context(event, result.to_dict())

    except Exception as e:
        logger.error(
            "[KGWorkflow] Step '%s' raised exception for org=%s run=%s: %s",
            step_name, event.get("organization_id"), event.get("run_id"), e,
            exc_info=True,
        )
        preserved_step_data = dict(event.get("step_data") or {})
        return _merge_context(event, KGStepResult(
            status="failed",
            run_id=event.get("run_id"),
            error=str(e),
            step_data=preserved_step_data,
        ).to_dict())

    finally:
        logger.info("[KGWorkflow] Closing DB session for step '%s'", step_name)
        await session.close()
