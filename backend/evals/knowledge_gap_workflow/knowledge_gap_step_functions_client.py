"""
AWS Step Functions client for starting knowledge gap workflow executions.

The knowledge gap router uses this module to start a Step Functions execution
instead of the BackgroundTasks coroutine when the feature flag is enabled.
"""

import hashlib
import json
import logging
import os
import time
from datetime import datetime
from typing import Optional

import boto3

logger = logging.getLogger(__name__)

_SFN_CLIENT = None

# Feature flag — set in environment to switch from BackgroundTasks to SFN.
STEP_FUNCTIONS_ENABLED = os.getenv(
    "KNOWLEDGE_GAP_USE_STEP_FUNCTIONS", ""
).lower() in ("1", "true", "yes")

# The state machine ARN is injected as an environment variable by CDK.
STATE_MACHINE_ARN = os.getenv("KNOWLEDGE_GAP_STATE_MACHINE_ARN", "")


def _get_client():
    """Lazy-init the boto3 Step Functions client."""
    global _SFN_CLIENT
    if _SFN_CLIENT is None:
        region = os.getenv("AWS_DEFAULT_REGION", "us-west-2")
        _SFN_CLIENT = boto3.client("stepfunctions", region_name=region)
    return _SFN_CLIENT


def start_knowledge_gap_execution(
    *,
    run_id: str,
    organization_id: str,
    user_id: Optional[str] = None,
    max_traces: int = 100,
    skip_consolidation: bool = False,
    consolidation_since: Optional[datetime] = None,
    reprocess_all: bool = False,
    trigger_type: str = "on_demand",
    source_type: str = "real_session",
    source_batch_id: Optional[str] = None,
    trace_window_override: Optional[tuple[datetime, datetime]] = None,
) -> str:
    """Start a new Step Functions execution for knowledge gap analysis.

    Parameters
    ----------
    run_id:
        The pre-created KnowledgeGapAnalysisRun ID.
    organization_id:
        The org scope for the workflow.
    user_id:
        Optional user who triggered the analysis.
    max_traces:
        Maximum number of traces to fetch from Langfuse.
    skip_consolidation:
        If True, skip Agent 3 consolidation step.
    consolidation_since:
        Optional raw-finding created_at lower bound for the consolidation step.
    reprocess_all:
        If True, reset matching raw findings before consolidation.
    trigger_type:
        How the run was triggered (on_demand, scheduled, simulation_completed, ...).
    source_type:
        ``"real_session"`` (default) or ``"simulated"``. Threaded through
        ``step_data`` so downstream steps can scope trace fetch and
        consolidation correctly.
    source_batch_id:
        Required when ``source_type="simulated"`` — the EvalSimulationBatch
        whose traces should be analysed.
    trace_window_override:
        Optional explicit (since, until) bounds. When provided, the
        ``FetchTraces`` step bypasses the CDC watermark and uses these
        ISO-formatted timestamps verbatim. Used by the simulation
        auto-trigger.

    Returns
    -------
    str
        The Step Functions execution ARN.
    """
    if not STATE_MACHINE_ARN:
        raise RuntimeError(
            "KNOWLEDGE_GAP_STATE_MACHINE_ARN is not set — "
            "cannot start Step Functions execution"
        )

    if source_type not in ("real_session", "simulated"):
        raise ValueError(
            f"Unsupported source_type {source_type!r}; "
            "expected 'real_session' or 'simulated'"
        )
    if source_type == "simulated" and not source_batch_id:
        raise ValueError(
            "source_batch_id is required when source_type='simulated'"
        )
    if skip_consolidation and (reprocess_all or consolidation_since is not None):
        raise ValueError(
            "consolidation options cannot be used when skip_consolidation is true"
        )

    client = _get_client()

    step_data: dict = {
        "max_traces": max_traces,
        "skip_consolidation": skip_consolidation,
        "consolidation_since": (
            consolidation_since.isoformat() if consolidation_since else None
        ),
        "reprocess_all": reprocess_all,
        "trigger_type": trigger_type,
        "source_type": source_type,
        "source_batch_id": source_batch_id,
    }
    if trace_window_override is not None:
        since, until = trace_window_override
        # Step Functions input is JSON; serialise datetimes as ISO 8601 so the
        # FetchTraces step can parse them back without ambiguity.
        step_data["trace_window_start"] = since.isoformat()
        step_data["trace_window_end"] = until.isoformat()

    execution_input = {
        "organization_id": organization_id,
        "run_id": run_id,
        "user_id": user_id,
        "step_data": step_data,
    }

    # Include timestamp so re-triggering the same org gets a unique name.
    ts = str(int(time.time()))
    name_hash = hashlib.sha256(
        f"{organization_id}:{run_id}:kg:{ts}".encode()
    ).hexdigest()[:12]
    execution_name = f"kg-{organization_id[:8]}-{run_id[:8]}-{name_hash}"

    try:
        response = client.start_execution(
            stateMachineArn=STATE_MACHINE_ARN,
            name=execution_name,
            input=json.dumps(execution_input, default=str),
        )
    except Exception:
        logger.exception(
            "Failed to start knowledge gap SFN execution: name=%s org=%s run=%s",
            execution_name, organization_id, run_id,
        )
        raise

    execution_arn = response["executionArn"]
    logger.info(
        "Started knowledge gap SFN execution: name=%s arn=%s org=%s run=%s",
        execution_name, execution_arn, organization_id, run_id,
    )
    return execution_arn
