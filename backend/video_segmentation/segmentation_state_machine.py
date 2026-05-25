"""
AWS Step Functions state machine definition for the video segmentation workflow.

This module generates the Amazon States Language (ASL) JSON definition
that the CDK stack uses to create the state machine.  Keeping the
definition in Python (instead of a static JSON file) lets us
parameterise ARNs at deploy time.
"""

from typing import Any


def build_definition(
    *,
    workflow_lambda_arn: str,
) -> dict[str, Any]:
    """Return the ASL definition dict for the video segmentation workflow.

    Parameters
    ----------
    workflow_lambda_arn:
        ARN of the single Lambda function that runs all steps.
        The ``step`` field in the payload selects the step module.
    """

    def _task_state(
        step_name: str,
        next_state: str,
        timeout_seconds: int = 900,
        comment: str | None = None,
        *,
        catch: bool = True,
    ) -> dict[str, Any]:
        """Build a Task state that invokes the segmentation Lambda."""
        state: dict[str, Any] = {
            "Type": "Task",
            "Resource": "arn:aws:states:::lambda:invoke",
            "Parameters": {
                "FunctionName": workflow_lambda_arn,
                "Payload": {
                    "step": step_name,
                    "organization_id.$": "$.organization_id",
                    "video_id.$": "$.video_id",
                    "segmentation_id.$": "$.segmentation_id",
                    "config.$": "$.config",
                    "user_id.$": "$.user_id",
                    "step_data.$": "$.step_data",
                },
            },
            "ResultSelector": {
                "organization_id.$": "$.Payload.organization_id",
                "video_id.$": "$.Payload.video_id",
                "config.$": "$.Payload.config",
                "user_id.$": "$.Payload.user_id",
                "status.$": "$.Payload.status",
                "segmentation_id.$": "$.Payload.segmentation_id",
                "step_data.$": "$.Payload.step_data",
                "error.$": "$.Payload.error",
            },
            "ResultPath": "$",
            "OutputPath": "$",
            "TimeoutSeconds": timeout_seconds,
            "Retry": [
                {
                    "ErrorEquals": [
                        "Lambda.ServiceException",
                        "Lambda.TooManyRequestsException",
                    ],
                    "IntervalSeconds": 5,
                    "MaxAttempts": 2,
                    "BackoffRate": 2.0,
                }
            ],
        }
        if catch:
            state["Catch"] = [
                {
                    "ErrorEquals": ["States.ALL"],
                    "Next": "MarkSegmentationFailed",
                    "ResultPath": "$.error_info",
                }
            ]
        if comment:
            state["Comment"] = comment
        if next_state == "End":
            state["End"] = True
        else:
            state["Next"] = next_state
        return state

    return {
        "Comment": "Hobbes Video Segmentation Workflow — Step Functions",
        "StartAt": "ValidateVideo",
        "States": {
            # ── Step 1: Validate ──────────────────────────────────────
            "ValidateVideo": _task_state(
                step_name="validate_video",
                next_state="CheckValidateStatus",
                timeout_seconds=120,
                comment="Load video, verify URL, create segmentation record",
            ),

            "CheckValidateStatus": {
                "Type": "Choice",
                "Choices": [
                    {
                        "Variable": "$.status",
                        "StringEquals": "failed",
                        "Next": "WorkflowFailed",
                    },
                ],
                "Default": "SuggestSegments",
            },

            # ── Step 2: Gemini suggestion ─────────────────────────────
            "SuggestSegments": _task_state(
                step_name="suggest_segments",
                next_state="CheckSuggestStatus",
                timeout_seconds=900,  # 15 min — downloads video, transcribes, 2-pass Gemini
                comment="Download video, transcribe, 2-pass Gemini analysis",
            ),

            "CheckSuggestStatus": {
                "Type": "Choice",
                "Choices": [
                    {
                        "Variable": "$.status",
                        "StringEquals": "failed",
                        "Next": "PrepareErrorInfo",
                    },
                ],
                "Default": "CreateSegments",
            },

            # ── Step 3: Create segment records ────────────────────────
            "CreateSegments": _task_state(
                step_name="create_segments",
                next_state="CheckCreateStatus",
                timeout_seconds=60,
                comment="Batch-insert segment records into DB",
            ),

            "CheckCreateStatus": {
                "Type": "Choice",
                "Choices": [
                    {
                        "Variable": "$.status",
                        "StringEquals": "failed",
                        "Next": "PrepareErrorInfo",
                    },
                ],
                "Default": "ParallelAssetGeneration",
            },

            # ── Step 4: Parallel asset generation ─────────────────────
            # Each branch has its own Catch → Pass state so that Lambda
            # infrastructure failures (timeout, OOM) are absorbed within
            # the branch instead of failing the entire Parallel state.
            # Application errors are already caught by run_step_with_session
            # and returned as status=failed (never thrown).
            "ParallelAssetGeneration": {
                "Type": "Parallel",
                "Comment": "Generate thumbnails, clips, metadata, and DOM segments concurrently",
                "Branches": [
                    {
                        "StartAt": "GenerateThumbnails",
                        "States": {
                            "GenerateThumbnails": {
                                **_task_state(
                                    step_name="generate_thumbnails",
                                    next_state="End",
                                    timeout_seconds=300,
                                    comment="Extract thumbnail frames (ffmpeg)",
                                    catch=False,
                                ),
                                "Catch": [{"ErrorEquals": ["States.ALL"], "Next": "ThumbnailsFailed", "ResultPath": "$.branch_error"}],
                            },
                            "ThumbnailsFailed": {"Type": "Pass", "End": True},
                        },
                    },
                    {
                        "StartAt": "GenerateClips",
                        "States": {
                            "GenerateClips": {
                                **_task_state(
                                    step_name="generate_clips",
                                    next_state="End",
                                    timeout_seconds=900,
                                    comment="Trim per-segment MP4 clips (ffmpeg)",
                                    catch=False,
                                ),
                                "Catch": [{"ErrorEquals": ["States.ALL"], "Next": "ClipsFailed", "ResultPath": "$.branch_error"}],
                            },
                            "ClipsFailed": {"Type": "Pass", "End": True},
                        },
                    },
                    {
                        "StartAt": "GenerateMetadata",
                        "States": {
                            "GenerateMetadata": {
                                **_task_state(
                                    step_name="generate_metadata",
                                    next_state="End",
                                    timeout_seconds=300,
                                    comment="Gemini metadata generation",
                                    catch=False,
                                ),
                                "Catch": [{"ErrorEquals": ["States.ALL"], "Next": "MetadataFailed", "ResultPath": "$.branch_error"}],
                            },
                            "MetadataFailed": {"Type": "Pass", "End": True},
                        },
                    },
                    {
                        "StartAt": "GenerateDomSegments",
                        "States": {
                            "GenerateDomSegments": {
                                **_task_state(
                                    step_name="generate_dom_segments",
                                    next_state="End",
                                    timeout_seconds=120,
                                    comment="Slice rrweb JSON recordings",
                                    catch=False,
                                ),
                                "Catch": [{"ErrorEquals": ["States.ALL"], "Next": "DomSegmentsFailed", "ResultPath": "$.branch_error"}],
                            },
                            "DomSegmentsFailed": {"Type": "Pass", "End": True},
                        },
                    },
                ],
                # The Parallel state merges branch outputs into an array.
                # Identity fields (org, video, config, etc.) are identical
                # across branches, so we read them from $[0].  Status is set
                # to the literal "completed" because parallel branches are
                # fault-tolerant — individual branch failures (status=failed)
                # must NOT propagate as the overall status.  Each branch
                # writes its results directly to the DB, and downstream
                # steps (PromptReview) fetch fresh data independently.
                "ResultSelector": {
                    "organization_id.$": "$[0].organization_id",
                    "video_id.$": "$[0].video_id",
                    "config.$": "$[0].config",
                    "user_id.$": "$[0].user_id",
                    "status": "completed",
                    "segmentation_id.$": "$[0].segmentation_id",
                    "step_data.$": "$[0].step_data",
                },
                "ResultPath": "$",
                "Catch": [
                    {
                        "ErrorEquals": ["States.ALL"],
                        "Next": "MarkSegmentationFailed",
                        "ResultPath": "$.error_info",
                    }
                ],
                "Next": "PromptReview",
            },

            # ── Step 5: Prompt review ─────────────────────────────────
            "PromptReview": _task_state(
                step_name="prompt_review",
                next_state="CheckPromptReviewStatus",
                timeout_seconds=120,
                comment="Build prompt-review recommendations",
            ),

            "CheckPromptReviewStatus": {
                "Type": "Choice",
                "Choices": [
                    {
                        "Variable": "$.status",
                        "StringEquals": "failed",
                        "Next": "PrepareErrorInfo",
                    },
                ],
                "Default": "MarkCompleted",
            },

            # ── Step 6: Mark completed ────────────────────────────────
            "MarkCompleted": _task_state(
                step_name="mark_completed",
                next_state="WorkflowComplete",
                timeout_seconds=120,
                comment="Update segmentation + video status to completed/ready",
            ),

            # ── Prepare error_info for controlled failures ────────────
            # When a step returns status=failed (not an exception), the
            # error field is set but error_info is not.  This Pass state
            # constructs error_info from the error field so
            # MarkSegmentationFailed can read it uniformly.
            "PrepareErrorInfo": {
                "Type": "Pass",
                "Parameters": {
                    "organization_id.$": "$.organization_id",
                    "video_id.$": "$.video_id",
                    "segmentation_id.$": "$.segmentation_id",
                    "config.$": "$.config",
                    "user_id.$": "$.user_id",
                    "status.$": "$.status",
                    "step_data.$": "$.step_data",
                    "error_info": {
                        "Error": "StepReturnedFailed",
                        "Cause.$": "$.error",
                    },
                },
                "Next": "MarkSegmentationFailed",
            },

            # ── Error handler ─────────────────────────────────────────
            "MarkSegmentationFailed": {
                "Type": "Task",
                "Resource": "arn:aws:states:::lambda:invoke",
                "Parameters": {
                    "FunctionName": workflow_lambda_arn,
                    "Payload": {
                        "step": "mark_segmentation_failed",
                        "organization_id.$": "$.organization_id",
                        "video_id.$": "$.video_id",
                        "segmentation_id.$": "$.segmentation_id",
                        "config.$": "$.config",
                        "user_id.$": "$.user_id",
                        "step_data.$": "$.step_data",
                        "error_info.$": "$.error_info",
                    },
                },
                "ResultPath": "$",
                "OutputPath": "$",
                "TimeoutSeconds": 120,
                "Comment": "Error handler — mark segmentation as failed in DB",
                "Catch": [
                    {
                        "ErrorEquals": ["States.ALL"],
                        "Next": "WorkflowFailed",
                        "ResultPath": "$.mark_failed_error",
                    },
                ],
                "Next": "WorkflowFailed",
            },

            # ── Terminal states ───────────────────────────────────────
            "WorkflowComplete": {
                "Type": "Succeed",
                "Comment": "Segmentation finished successfully",
            },

            "WorkflowFailed": {
                "Type": "Fail",
                "Error": "SegmentationStepFailed",
                "Cause": "A segmentation step returned status=failed — check segmentation error_message for details",
            },
        },
    }
