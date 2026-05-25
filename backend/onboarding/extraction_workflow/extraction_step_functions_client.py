"""
AWS Step Functions client for starting asset extraction workflow executions.

The interviewer service uses this module to start a Step Functions execution
instead of the sequential for-loop when the feature flag is enabled.
"""

import hashlib
import json
import logging
import os
import time
from typing import Any, Dict, List, Optional

import boto3

logger = logging.getLogger(__name__)

_SFN_CLIENT = None

# Feature flag — set in environment to switch from sequential to SFN.
STEP_FUNCTIONS_ENABLED = os.getenv(
    "ASSET_EXTRACTION_USE_STEP_FUNCTIONS", ""
).lower() in ("1", "true", "yes")

# The state machine ARN is injected as an environment variable by CDK.
STATE_MACHINE_ARN = os.getenv("ASSET_EXTRACTION_STATE_MACHINE_ARN", "")


def _get_client():
    """Lazy-init the boto3 Step Functions client."""
    global _SFN_CLIENT
    if _SFN_CLIENT is None:
        region = os.getenv("AWS_DEFAULT_REGION", "us-west-2")
        _SFN_CLIENT = boto3.client("stepfunctions", region_name=region)
    return _SFN_CLIENT


def start_extraction_execution(
    *,
    interviewer_id: str,
    organization_id: str,
    user_id: Optional[str] = None,
    website_url: Optional[str] = None,
    knowledge_base_url: Optional[str] = None,
    file_uploads: Optional[List[Dict[str, str]]] = None,
    name: Optional[str] = None,
    selected_video_ids: Optional[List[str]] = None,
    knowledge_asset_ids: Optional[List[str]] = None,
) -> str:
    """Start a new Step Functions execution for asset extraction.

    Parameters
    ----------
    interviewer_id:
        The interviewer record to process.
    organization_id:
        The org scope for the workflow.
    user_id:
        Optional user who triggered the extraction.
    website_url:
        Optional website URL to extract.
    knowledge_base_url:
        Optional knowledge base URL to extract.
    file_uploads:
        List of file upload descriptors [{file_type, storage_path, filename}].
    name:
        Optional interviewer name.
    selected_video_ids:
        Optional Content Library video IDs to aggregate.
    knowledge_asset_ids:
        Optional pre-existing knowledge asset IDs.

    Returns
    -------
    str
        The Step Functions execution ARN.
    """
    if not STATE_MACHINE_ARN:
        raise RuntimeError(
            "ASSET_EXTRACTION_STATE_MACHINE_ARN is not set — "
            "cannot start Step Functions execution"
        )

    client = _get_client()

    execution_input = {
        "interviewer_id": interviewer_id,
        "organization_id": organization_id,
        "user_id": user_id,
        "step_data": {
            "website_url": website_url,
            "knowledge_base_url": knowledge_base_url,
            "file_uploads": file_uploads or [],
            "name": name,
            "selected_video_ids": [str(vid) for vid in (selected_video_ids or [])],
            "knowledge_asset_ids": [str(aid) for aid in (knowledge_asset_ids or [])],
        },
    }

    # Include timestamp so re-processing the same interviewer gets a unique name.
    ts = str(int(time.time()))
    name_hash = hashlib.sha256(
        f"{organization_id}:{interviewer_id}:extract:{ts}".encode()
    ).hexdigest()[:12]
    execution_name = f"ext-{organization_id[:8]}-{interviewer_id[:8]}-{name_hash}"

    response = client.start_execution(
        stateMachineArn=STATE_MACHINE_ARN,
        name=execution_name,
        input=json.dumps(execution_input, default=str),
    )

    execution_arn = response["executionArn"]
    logger.info(
        "Started extraction SFN execution: name=%s arn=%s org=%s interviewer=%s",
        execution_name, execution_arn, organization_id, interviewer_id,
    )
    return execution_arn
