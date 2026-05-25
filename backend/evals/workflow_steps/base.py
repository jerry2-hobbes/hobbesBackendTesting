"""
Base utilities for workflow steps.

Provides DB session management, batch loading, and the standard StepResult
type that all steps return.
"""

import json
import logging
from dataclasses import dataclass, field, asdict
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# Step Functions enforces a 262 144-byte limit on every state transition's
# input and output. We leave headroom for the fields the SFN definition
# adds around the Lambda Payload (organization_id, config, user_id,
# error_info) and warn well before the hard limit so regressions are
# visible in logs before they fail a workflow.
_SFN_STATE_SIZE_WARN_BYTES = 200_000
_SFN_STATE_SIZE_HARD_BYTES = 240_000


@dataclass
class StepResult:
    """Standard return type for every workflow step."""

    status: str  # "continue", "awaiting_review", "complete", "failed"
    batch_id: Optional[str] = None
    # Accumulated data passed between steps (dataset_names, prompt info, etc.)
    step_data: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


async def get_db_session() -> AsyncSession:
    """Create a standalone async DB session for a Lambda invocation."""
    from db.database_service import database_service

    logger.info("[OptimizationWorkflow] Establishing DB connection...")
    await database_service._ensure_connected()
    logger.info("[OptimizationWorkflow] DB connection established, creating session")
    session_factory = database_service.database.get_session_factory()
    return session_factory()


async def load_batch(session: AsyncSession, batch_id: str, organization_id: str):
    """Load an EvalSimulationBatch by ID and org, or raise ValueError."""
    from db.models.eval_dataset import EvalSimulationBatch

    result = await session.execute(
        select(EvalSimulationBatch).where(
            EvalSimulationBatch.id == batch_id,
            EvalSimulationBatch.organization_id == organization_id,
        )
    )
    batch = result.scalar_one_or_none()
    if not batch:
        raise ValueError(f"Batch {batch_id} not found for org {organization_id}")
    return batch


async def mark_step_complete(
    session: AsyncSession,
    batch,
    step_name: str,
) -> None:
    """Persist the last completed step in workflow_config for resumability."""
    wc = dict(batch.workflow_config or {})
    wc["last_completed_step"] = step_name
    batch.workflow_config = wc
    await session.commit()


async def check_cancelled(session: AsyncSession, batch_id: str) -> None:
    """Re-read batch status and raise WorkflowCancelledError if cancelled."""
    from evals.optimization_workflow_service import _check_cancelled

    await _check_cancelled(session, batch_id)


def _merge_context(event: dict[str, Any], step_result: dict[str, Any]) -> dict[str, Any]:
    """Merge the original execution context into the step result.

    Step Functions replaces the entire execution state with the Lambda
    response (``ResultPath: "$"``).  We must echo back
    ``organization_id``, ``config``, and ``user_id`` so that
    subsequent states can reference them in their ``Payload``.
    """
    # Spread step_result first so the event context keys always take
    # precedence — preserving organization_id, config, and user_id
    # even if the step accidentally returns them.
    return {
        **step_result,
        "organization_id": event.get("organization_id"),
        "config": event.get("config", {}),
        "user_id": event.get("user_id"),
    }


def _check_result_payload_size(
    step_name: str,
    event: dict[str, Any],
    merged: dict[str, Any],
) -> None:
    """Warn (and if critical, strip step_data) when a step result is too big.

    Step Functions' 256 KB state I/O cap surfaces as
    ``States.DataLimitExceeded`` when a Lambda returns an oversized
    payload. We warn early so regressions are visible in logs, and when
    the payload is already past the safe threshold we strip oversized
    string values from ``step_data`` so the workflow can still make
    progress while an engineer investigates.
    """
    try:
        serialized = json.dumps(merged, default=str)
    except (TypeError, ValueError):
        logger.warning(
            "[OptimizationWorkflow] step=%s result payload is not "
            "JSON-serializable; skipping size guard",
            step_name,
        )
        return

    size = len(serialized.encode("utf-8"))
    if size < _SFN_STATE_SIZE_WARN_BYTES:
        return

    step_data = merged.get("step_data") or {}
    if isinstance(step_data, dict):
        field_sizes = {
            key: len(
                json.dumps(value, default=str).encode("utf-8")
            )
            for key, value in step_data.items()
        }
    else:
        field_sizes = {}

    logger.warning(
        "[OptimizationWorkflow] step=%s returning oversized payload "
        "(bytes=%d, warn_threshold=%d, hard_threshold=%d) org=%s batch=%s "
        "step_data_field_sizes=%s — persist large values on "
        "EvalSimulationBatch instead of step_data",
        step_name,
        size,
        _SFN_STATE_SIZE_WARN_BYTES,
        _SFN_STATE_SIZE_HARD_BYTES,
        event.get("organization_id"),
        event.get("batch_id"),
        field_sizes,
    )

    if size < _SFN_STATE_SIZE_HARD_BYTES:
        return

    # Defensive strip — drop step_data entries >32 KB so the step can
    # still return successfully. The next step may be missing context
    # but is expected to read large values from the batch row.
    if not isinstance(step_data, dict):
        return
    stripped = {
        key: value
        for key, value in step_data.items()
        if field_sizes.get(key, 0) <= 32_000
    }
    dropped = sorted(set(step_data) - set(stripped))
    if dropped:
        logger.error(
            "[OptimizationWorkflow] step=%s payload exceeded hard threshold; "
            "stripped step_data keys %s to stay under the Step Functions "
            "256 KB limit",
            step_name,
            dropped,
        )
        merged["step_data"] = stripped


async def run_step_with_session(step_fn, event: dict[str, Any]) -> dict[str, Any]:
    """
    Wrapper that creates a DB session, runs a step function, and handles errors.

    This is the standard entry point called by the Lambda handler for each step.
    It handles DB session lifecycle and maps exceptions to StepResult.

    The returned dict always includes the original execution context
    (``organization_id``, ``config``, ``user_id``) so that Step Functions
    preserves them across state transitions.
    """
    from evals.optimization_workflow_service import (
        _TERMINAL_STATUSES,
        WorkflowCancelledError,
    )
    from evals.concurrency_utils import ConcurrencyConflictError

    session = await get_db_session()
    step_name = event.get("step", "unknown")
    try:
        # Build step_data, merging in error_info if present (used by
        # MarkBatchFailed — the Catch block stores error details at
        # $.error_info which the state machine forwards as a top-level
        # Payload field).
        step_data = dict(event.get("step_data") or {})
        if "error_info" in event:
            step_data["error_info"] = event["error_info"]

        logger.info(
            "[OptimizationWorkflow] Invoking step function '%s' for org=%s batch=%s",
            step_name, event.get("organization_id"), event.get("batch_id"),
        )
        result = await step_fn(
            session=session,
            organization_id=event["organization_id"],
            batch_id=event.get("batch_id"),
            config=event.get("config", {}),
            user_id=event.get("user_id"),
            step_data=step_data,
        )
        logger.info(
            "[OptimizationWorkflow] Step '%s' returned status=%s",
            step_name, result.status,
        )
        merged = _merge_context(event, result.to_dict())
        _check_result_payload_size(step_name, event, merged)
        return merged

    except ConcurrencyConflictError as e:
        logger.warning("Step blocked by concurrency guard: %s", e)
        batch_id = event.get("batch_id")
        if batch_id:
            try:
                from db.models.eval_dataset import EvalSimulationBatch

                await session.rollback()
                result = await session.execute(
                    select(EvalSimulationBatch).where(
                        EvalSimulationBatch.id == batch_id,
                    )
                )
                batch = result.scalar_one_or_none()
                if batch and batch.status not in _TERMINAL_STATUSES:
                    batch.status = "failed"
                    batch.aggregate_metrics = {
                        **(batch.aggregate_metrics or {}),
                        "workflow_error": f"ConcurrencyConflict: {e}",
                    }
                    await session.commit()
            except Exception:
                logger.error("Failed to mark batch %s as failed in concurrency handler", batch_id)
        return _merge_context(event, StepResult(
            status="failed",
            batch_id=batch_id,
            error=f"ConcurrencyConflict: {e}",
        ).to_dict())

    except WorkflowCancelledError:
        logger.info("Step detected workflow cancellation for batch %s", event.get("batch_id"))
        return _merge_context(event, StepResult(
            status="cancelled",
            batch_id=event.get("batch_id"),
        ).to_dict())

    except Exception as e:
        logger.error(
            "[OptimizationWorkflow] Step '%s' raised exception for org=%s batch=%s: %s",
            step_name, event.get("organization_id"), event.get("batch_id"), e,
            exc_info=True,
        )
        batch_id = event.get("batch_id")
        if batch_id:
            try:
                from db.models.eval_dataset import EvalSimulationBatch

                await session.rollback()
                result = await session.execute(
                    select(EvalSimulationBatch).where(
                        EvalSimulationBatch.id == batch_id,
                    )
                )
                batch = result.scalar_one_or_none()
                if batch and batch.status not in _TERMINAL_STATUSES:
                    batch.status = "failed"
                    batch.aggregate_metrics = {
                        **(batch.aggregate_metrics or {}),
                        "workflow_error": str(e),
                    }
                    await session.commit()
            except Exception:
                logger.error("Failed to mark batch %s as failed in error handler", batch_id)

        return _merge_context(event, StepResult(
            status="failed",
            batch_id=batch_id,
            error=str(e),
        ).to_dict())

    finally:
        logger.info("[OptimizationWorkflow] Closing DB session for step '%s'", step_name)
        await session.close()
