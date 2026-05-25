"""
AWS Step Functions client for starting video segmentation workflow executions.

The router uses this module to start a Step Functions execution instead of
a FastAPI ``BackgroundTasks`` coroutine when the feature flag is enabled.
"""

import hashlib
import json
import logging
import os
import time
from typing import Any, Optional

import boto3

logger = logging.getLogger(__name__)

_SFN_CLIENT = None

# Feature flag — set in environment to switch from background-task to SFN.
STEP_FUNCTIONS_ENABLED = os.getenv(
    "VIDEO_SEGMENTATION_USE_STEP_FUNCTIONS", ""
).lower() in ("1", "true", "yes")

# The state machine ARN is injected as an environment variable by CDK.
STATE_MACHINE_ARN = os.getenv("VIDEO_SEGMENTATION_STATE_MACHINE_ARN", "")


def _get_client():
    """Lazy-init the boto3 Step Functions client."""
    global _SFN_CLIENT
    if _SFN_CLIENT is None:
        region = os.getenv("AWS_DEFAULT_REGION", "us-west-2")
        _SFN_CLIENT = boto3.client("stepfunctions", region_name=region)
    return _SFN_CLIENT


def start_segmentation_execution(
    *,
    organization_id: str,
    video_id: str,
    config: dict[str, Any],
    user_id: Optional[str] = None,
) -> str:
    """Start a new Step Functions execution for video segmentation.

    Parameters
    ----------
    organization_id:
        The org scope for the workflow.
    video_id:
        The video to segment.
    config:
        Segmentation configuration (durations, flags, instructions).
    user_id:
        Optional user who triggered the segmentation.

    Returns
    -------
    str
        The Step Functions execution ARN.
    """
    if not STATE_MACHINE_ARN:
        raise RuntimeError(
            "VIDEO_SEGMENTATION_STATE_MACHINE_ARN is not set — "
            "cannot start Step Functions execution"
        )

    client = _get_client()

    execution_input = {
        "organization_id": organization_id,
        "video_id": video_id,
        "segmentation_id": None,  # Set by ValidateVideo step
        "config": config,
        "user_id": user_id,
        "step_data": {},
    }

    # Include timestamp so re-segmenting the same video gets a unique name.
    # Step Functions rejects duplicate names for 90 days after completion.
    # Trade-off: this sacrifices retry idempotency — if start_execution
    # succeeds but the response is lost, a retry could launch a second
    # execution.  This is acceptable because:
    #   (a) the caller falls back to background tasks on any exception,
    #       so a lost-response retry never calls start_execution again;
    #   (b) unlike the optimization workflow (which has a pre-created
    #       batch_id), segmentation has no stable caller-scoped key.
    ts = str(int(time.time()))
    name_hash = hashlib.sha256(
        f"{organization_id}:{video_id}:segment:{ts}".encode()
    ).hexdigest()[:12]
    execution_name = f"seg-{organization_id[:8]}-{video_id[:8]}-{name_hash}"

    response = client.start_execution(
        stateMachineArn=STATE_MACHINE_ARN,
        name=execution_name,
        input=json.dumps(execution_input, default=str),
    )

    execution_arn = response["executionArn"]
    logger.info(
        "Started segmentation SFN execution: name=%s arn=%s org=%s video=%s",
        execution_name, execution_arn, organization_id, video_id,
    )
    return execution_arn
