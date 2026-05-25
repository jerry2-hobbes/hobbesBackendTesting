"""
AWS Step Functions client for starting knowledge asset extraction workflow executions.

The knowledge asset router uses this module to start a Step Functions execution
for parallel knowledge asset extraction when the feature flag is enabled.
"""

import hashlib
import json
import logging
import os
import time
import uuid
from typing import List, Optional

import boto3

logger = logging.getLogger(__name__)

_SFN_CLIENT = None

# Feature flag — set in environment to switch from inline to SFN.
KNOWLEDGE_ASSET_SFN_ENABLED = os.getenv(
    "KNOWLEDGE_ASSET_EXTRACTION_USE_STEP_FUNCTIONS", ""
).lower() in ("1", "true", "yes")

# The state machine ARN is injected as an environment variable by CDK.
KNOWLEDGE_ASSET_STATE_MACHINE_ARN = os.getenv(
    "KNOWLEDGE_ASSET_EXTRACTION_STATE_MACHINE_ARN", ""
)


def _get_client():
    """Lazy-init the boto3 Step Functions client."""
    global _SFN_CLIENT
    if _SFN_CLIENT is None:
        region = os.getenv("AWS_DEFAULT_REGION", "us-west-2")
        _SFN_CLIENT = boto3.client("stepfunctions", region_name=region)
    return _SFN_CLIENT


def start_knowledge_asset_extraction(
    *,
    organization_id: str,
    user_id: Optional[str] = None,
    knowledge_asset_ids: List[str],
) -> str:
    """Start a new Step Functions execution for knowledge asset extraction.

    Parameters
    ----------
    organization_id:
        The org scope for the workflow.
    user_id:
        Optional user who triggered the extraction.
    knowledge_asset_ids:
        List of knowledge asset UUIDs to process.

    Returns
    -------
    str
        The Step Functions execution ARN.
    """
    if not KNOWLEDGE_ASSET_STATE_MACHINE_ARN:
        raise RuntimeError(
            "KNOWLEDGE_ASSET_EXTRACTION_STATE_MACHINE_ARN is not set — "
            "cannot start Step Functions execution"
        )

    client = _get_client()

    execution_input = {
        "interviewer_id": None,
        "organization_id": organization_id,
        "user_id": user_id,
        "step_data": {
            "knowledge_asset_ids": [str(aid) for aid in knowledge_asset_ids],
        },
    }

    # Include timestamp + random UUID to guarantee uniqueness across concurrent requests.
    ts = str(int(time.time()))
    unique_id = str(uuid.uuid4())
    name_hash = hashlib.sha256(
        f"{organization_id}:ka-extract:{ts}:{unique_id}".encode()
    ).hexdigest()[:12]
    execution_name = f"ka-ext-{organization_id[:8]}-{name_hash}"

    response = client.start_execution(
        stateMachineArn=KNOWLEDGE_ASSET_STATE_MACHINE_ARN,
        name=execution_name,
        input=json.dumps(execution_input, default=str),
    )

    execution_arn = response["executionArn"]
    logger.info(
        "Started knowledge asset extraction SFN execution: name=%s arn=%s org=%s assets=%s",
        execution_name, execution_arn, organization_id, knowledge_asset_ids,
    )
    return execution_arn
