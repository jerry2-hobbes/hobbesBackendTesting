"""
AWS Step Functions client for starting and querying workflow executions.

The router uses this module to start a Step Functions execution instead of
a FastAPI ``BackgroundTasks`` coroutine when the feature flag is enabled.
"""

import hashlib
import json
import logging
import os
from typing import Any, Optional

import boto3

logger = logging.getLogger(__name__)

_SFN_CLIENT = None

# Feature flag — set in environment to switch from background-task to SFN.
STEP_FUNCTIONS_ENABLED = os.getenv("OPTIMIZATION_WORKFLOW_USE_STEP_FUNCTIONS", "").lower() in (
    "1", "true", "yes",
)

# The state machine ARN is injected as an environment variable by CDK.
STATE_MACHINE_ARN = os.getenv("OPTIMIZATION_WORKFLOW_STATE_MACHINE_ARN", "")


def _get_client():
    """Lazy-init the boto3 Step Functions client."""
    global _SFN_CLIENT
    if _SFN_CLIENT is None:
        region = os.getenv("AWS_DEFAULT_REGION", "us-west-2")
        _SFN_CLIENT = boto3.client("stepfunctions", region_name=region)
    return _SFN_CLIENT


def start_workflow_execution(
    *,
    organization_id: str,
    batch_id: str,
    config: dict[str, Any],
    user_id: Optional[str] = None,
) -> str:
    """Start a new Step Functions execution for the optimization workflow.

    Parameters
    ----------
    organization_id:
        The org scope for the workflow.
    batch_id:
        Pre-created batch ID (from ``_queue_workflow_batch``).
    config:
        Full workflow configuration dict.
    user_id:
        Optional user who triggered the workflow.

    Returns
    -------
    str
        The Step Functions execution ARN.
    """
    if not STATE_MACHINE_ARN:
        raise RuntimeError(
            "OPTIMIZATION_WORKFLOW_STATE_MACHINE_ARN is not set — "
            "cannot start Step Functions execution"
        )

    client = _get_client()

    # Build the execution input — this is the top-level state that all steps
    # read from and write to.
    execution_input = {
        "organization_id": organization_id,
        "batch_id": batch_id,
        "config": _build_sfn_config(config),
        "user_id": user_id,
        "step_data": {},
    }

    # Deterministic name per invocation phase so retries are idempotent but
    # separate workflow phases (initial run vs. post-review) get unique names.
    # We include a "phase" derived from the config so that:
    #   - initial batch-sim / live-traces → phase "init"
    #   - post-review actions             → phase from _post_review_action or "apply"
    # Step Functions rejects duplicate names for 90 days after completion,
    # so the phase suffix avoids ExecutionAlreadyExists when a batch resumes.
    phase = "init"
    if config.get("_retry"):
        phase = f"retry-{config['_retry']}"
    elif config.get("_post_review_action"):
        phase = config["_post_review_action"]
    elif config.get("_approved_prompt_text"):
        phase = "apply"
    elif config.get("_entrypoint") == "generate_changes":
        phase = "gen_changes"
    name_hash = hashlib.sha256(
        f"{organization_id}:{batch_id}:{phase}".encode()
    ).hexdigest()[:12]
    execution_name = f"opt-{organization_id[:8]}-{batch_id[:8]}-{name_hash}"

    response = client.start_execution(
        stateMachineArn=STATE_MACHINE_ARN,
        name=execution_name,
        input=json.dumps(execution_input, default=str),
    )

    execution_arn = response["executionArn"]
    logger.info(
        "Started Step Functions execution: name=%s arn=%s org=%s batch=%s",
        execution_name, execution_arn, organization_id, batch_id,
    )
    return execution_arn


def get_execution_status(execution_arn: str) -> dict[str, Any]:
    """Return the current status of a Step Functions execution."""
    client = _get_client()
    response = client.describe_execution(executionArn=execution_arn)
    return {
        "status": response["status"],
        "start_date": response.get("startDate"),
        "stop_date": response.get("stopDate"),
    }


def stop_execution(execution_arn: str, cause: str = "Cancelled by user") -> None:
    """Stop a running Step Functions execution."""
    client = _get_client()
    try:
        client.stop_execution(
            executionArn=execution_arn,
            cause=cause,
        )
        logger.info("Stopped Step Functions execution: %s", execution_arn)
    except client.exceptions.ExecutionDoesNotExist:
        logger.warning("Execution not found (already finished?): %s", execution_arn)


# Step Functions has a hard 262144-byte limit on execution input (and on
# every state transition's I/O). These workflow_config keys carry large
# text that is already persisted on the EvalSimulationBatch DB row.
# Lambda steps read them via load_batch(), so we strip them from the SFN
# input to stay under the limit.
#
# _approved_prompt_text is kept as a short sentinel because the state
# machine's RouteByMode Choice checks ``IsPresent`` on that key.
# _prompt_text is dropped entirely — downstream steps read
# ``batch.prompt_text`` from the DB.
_LARGE_CONFIG_KEYS = frozenset({
    "_prompt_text",
    "_review_artifacts",
    "_approved_summary",
    "_approved_full_summary",
})

_SENTINEL = "__see_db__"


def _build_sfn_config(config: dict[str, Any]) -> dict[str, Any]:
    """Create a lightweight copy of *config* safe for the SFN input payload.

    Large text fields that are already persisted in the DB are either
    removed or replaced with a short sentinel so the state-machine
    routing (``IsPresent`` checks) still works.
    """
    slim = {}
    for key, value in config.items():
        if key in _LARGE_CONFIG_KEYS:
            continue
        if key == "_approved_prompt_text" and value:
            # Keep the key so RouteByMode's IsPresent check passes,
            # but replace the (potentially huge) prompt text.
            slim[key] = _SENTINEL
            continue
        slim[key] = value
    return _serialize_config(slim)


def _serialize_config(config: dict[str, Any]) -> dict[str, Any]:
    """Make the config JSON-serializable (handle datetime, etc.)."""
    from datetime import date, datetime

    serialized = {}
    for key, value in config.items():
        if isinstance(value, (datetime, date)):
            serialized[key] = value.isoformat()
        elif isinstance(value, dict):
            serialized[key] = _serialize_config(value)
        else:
            serialized[key] = value
    return serialized
