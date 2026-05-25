"""
AWS Step Functions state machine definition for the optimization workflow.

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
    """Return the ASL definition dict for the optimization workflow.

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
        """Build a Task state that invokes the workflow Lambda.

        Parameters
        ----------
        catch:
            If ``True`` (default), add a Catch block routing errors to
            ``MarkBatchFailed``.  Set to ``False`` for the error-handler
            state itself to avoid an infinite self-referencing loop.
        """
        state: dict[str, Any] = {
            "Type": "Task",
            "Resource": "arn:aws:states:::lambda:invoke",
            "Parameters": {
                "FunctionName": workflow_lambda_arn,
                "Payload": {
                    "step": step_name,
                    "organization_id.$": "$.organization_id",
                    "batch_id.$": "$.batch_id",
                    "config.$": "$.config",
                    "user_id.$": "$.user_id",
                    "step_data.$": "$.step_data",
                },
            },
            "ResultSelector": {
                "organization_id.$": "$.Payload.organization_id",
                "config.$": "$.Payload.config",
                "user_id.$": "$.Payload.user_id",
                "status.$": "$.Payload.status",
                "batch_id.$": "$.Payload.batch_id",
                "step_data.$": "$.Payload.step_data",
                "error.$": "$.Payload.error",
            },
            # Replace the entire execution state with the Lambda output
            # (which includes the echoed context fields from _merge_context).
            "ResultPath": "$",
            "OutputPath": "$",
            "TimeoutSeconds": timeout_seconds,
            "Retry": [
                {
                    "ErrorEquals": ["Lambda.ServiceException", "Lambda.TooManyRequestsException"],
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
                    "Next": "MarkBatchFailed",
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
        "Comment": "Hobbes Optimization Workflow — Step Functions migration",
        "StartAt": "ConcurrencyGuard",
        "States": {
            # ── Concurrency check ────────────────────────────────────
            "ConcurrencyGuard": _task_state(
                step_name="concurrency_guard",
                next_state="CheckStepStatus_Guard",
                timeout_seconds=60,
                comment="Enforce one-active-workflow-per-org",
            ),

            "CheckStepStatus_Guard": {
                "Type": "Choice",
                "Choices": [
                    {
                        "Variable": "$.status",
                        "StringEquals": "failed",
                        "Next": "WorkflowFailed",
                    },
                    {
                        "Variable": "$.status",
                        "StringEquals": "cancelled",
                        "Next": "WorkflowCancelled",
                    },
                ],
                "Default": "RouteByMode",
            },

            # ── Mode routing ─────────────────────────────────────────
            "RouteByMode": {
                "Type": "Choice",
                "Comment": "Dispatch to batch-sim, live-traces, or post-review path",
                "Choices": [
                    # Post-review path (triggered by apply endpoint)
                    {
                        "Or": [
                            {
                                "Variable": "$.config._entrypoint",
                                "StringEquals": "generate_changes",
                            },
                            {
                                "Variable": "$.config._post_review_action",
                                "IsPresent": True,
                            },
                            {
                                "Variable": "$.config._approved_prompt_text",
                                "IsPresent": True,
                            },
                        ],
                        "Next": "PostReview",
                    },
                    # Live-traces mode
                    {
                        "Variable": "$.config.mode",
                        "StringEquals": "live_traces",
                        "Next": "LiveTracesOptimize",
                    },
                ],
                "Default": "GenerateDataset",
            },

            # ══════════════════════════════════════════════════════════
            # BATCH SIMULATION PATH
            # ══════════════════════════════════════════════════════════

            "GenerateDataset": _task_state(
                step_name="generate_dataset",
                next_state="CheckStepStatus_GenDS",
                timeout_seconds=300,
                comment="Optional persona generation",
            ),

            "CheckStepStatus_GenDS": {
                "Type": "Choice",
                "Choices": [
                    {"Variable": "$.status", "StringEquals": "failed", "Next": "WorkflowFailed"},
                    {"Variable": "$.status", "StringEquals": "cancelled", "Next": "WorkflowCancelled"},
                ],
                "Default": "SelectAndPrepare",
            },

            "SelectAndPrepare": _task_state(
                step_name="select_and_prepare",
                next_state="CheckStepStatus_Prep",
                timeout_seconds=120,
                comment="Validate datasets, load prompt, create batch",
            ),

            "CheckStepStatus_Prep": {
                "Type": "Choice",
                "Choices": [
                    {"Variable": "$.status", "StringEquals": "failed", "Next": "WorkflowFailed"},
                    {"Variable": "$.status", "StringEquals": "cancelled", "Next": "WorkflowCancelled"},
                ],
                "Default": "RunExperiments",
            },

            "RunExperiments": _task_state(
                step_name="run_experiments",
                next_state="CheckStepStatus_Exp",
                timeout_seconds=900,  # 15 min
                comment="Execute batch simulation experiments",
            ),

            "CheckStepStatus_Exp": {
                "Type": "Choice",
                "Choices": [
                    {"Variable": "$.status", "StringEquals": "failed", "Next": "WorkflowFailed"},
                    {"Variable": "$.status", "StringEquals": "cancelled", "Next": "WorkflowCancelled"},
                    {"Variable": "$.status", "StringEquals": "experiments_in_progress", "Next": "RunExperiments"},
                ],
                "Default": "PollScores",
            },

            "PollScores": _task_state(
                step_name="poll_scores",
                next_state="CheckStepStatus_Scores",
                timeout_seconds=300,
                comment="Run custom evaluator scores",
            ),

            "CheckStepStatus_Scores": {
                "Type": "Choice",
                "Choices": [
                    {"Variable": "$.status", "StringEquals": "failed", "Next": "WorkflowFailed"},
                    {"Variable": "$.status", "StringEquals": "cancelled", "Next": "WorkflowCancelled"},
                ],
                "Default": "Optimize",
            },

            "Optimize": _task_state(
                step_name="optimize",
                next_state="CheckStepStatus_Opt",
                timeout_seconds=900,  # 15 min
                comment="Run PromptOptimizationPipeline",
            ),

            "CheckStepStatus_Opt": {
                "Type": "Choice",
                "Choices": [
                    {"Variable": "$.status", "StringEquals": "failed", "Next": "WorkflowFailed"},
                    {"Variable": "$.status", "StringEquals": "cancelled", "Next": "WorkflowCancelled"},
                ],
                "Default": "DetermineOutcome",
            },

            "DetermineOutcome": _task_state(
                step_name="determine_outcome",
                next_state="CheckFinalStatus",
                timeout_seconds=60,
                comment="Set final batch status based on optimization result",
            ),

            "CheckFinalStatus": {
                "Type": "Choice",
                "Choices": [
                    {
                        "Variable": "$.status",
                        "StringEquals": "awaiting_review",
                        "Next": "WorkflowAwaitingReview",
                    },
                    {
                        "Variable": "$.status",
                        "StringEquals": "failed",
                        "Next": "WorkflowFailed",
                    },
                    {
                        "Variable": "$.status",
                        "StringEquals": "cancelled",
                        "Next": "WorkflowCancelled",
                    },
                ],
                "Default": "WorkflowComplete",
            },

            # ══════════════════════════════════════════════════════════
            # LIVE-TRACES PATH
            # ══════════════════════════════════════════════════════════

            "LiveTracesOptimize": _task_state(
                step_name="live_traces",
                next_state="CheckStepStatus_LT",
                timeout_seconds=900,
                comment="Fetch production traces and optimise",
            ),

            "CheckStepStatus_LT": {
                "Type": "Choice",
                "Choices": [
                    {"Variable": "$.status", "StringEquals": "failed", "Next": "WorkflowFailed"},
                    {"Variable": "$.status", "StringEquals": "cancelled", "Next": "WorkflowCancelled"},
                ],
                "Default": "DetermineOutcome",
            },

            # ══════════════════════════════════════════════════════════
            # POST-REVIEW PATH (separate execution)
            # ══════════════════════════════════════════════════════════

            "PostReview": _task_state(
                step_name="post_review",
                next_state="CheckPostReviewStatus",
                timeout_seconds=900,
                comment="Handle post-review actions (generate_changes / run_scores / apply)",
            ),

            "CheckPostReviewStatus": {
                "Type": "Choice",
                "Choices": [
                    {
                        "Variable": "$.status",
                        "StringEquals": "awaiting_review",
                        "Next": "WorkflowAwaitingReview",
                    },
                    {
                        "Variable": "$.status",
                        "StringEquals": "failed",
                        "Next": "WorkflowFailed",
                    },
                    {
                        "Variable": "$.status",
                        "StringEquals": "cancelled",
                        "Next": "WorkflowCancelled",
                    },
                ],
                "Default": "WorkflowComplete",
            },

            # ══════════════════════════════════════════════════════════
            # TERMINAL STATES
            # ══════════════════════════════════════════════════════════

            "MarkBatchFailed": {
                "Type": "Task",
                "Resource": "arn:aws:states:::lambda:invoke",
                "Parameters": {
                    "FunctionName": workflow_lambda_arn,
                    "Payload": {
                        "step": "mark_failed",
                        "organization_id.$": "$.organization_id",
                        "batch_id.$": "$.batch_id",
                        "config.$": "$.config",
                        "user_id.$": "$.user_id",
                        "step_data.$": "$.step_data",
                        # Pass error_info from the Catch ResultPath so
                        # step_mark_failed can record the actual error.
                        "error_info.$": "$.error_info",
                    },
                },
                "ResultPath": "$",
                "OutputPath": "$",
                "TimeoutSeconds": 60,
                "Comment": "Error handler — mark batch as failed in DB",
                # No Retry / Catch to avoid infinite loop.
                "Next": "WorkflowFailed",
            },

            "WorkflowComplete": {
                "Type": "Succeed",
                "Comment": "Workflow finished successfully",
            },

            "WorkflowAwaitingReview": {
                "Type": "Succeed",
                "Comment": "Workflow paused — awaiting human review",
            },

            "WorkflowCancelled": {
                "Type": "Succeed",
                "Comment": "Workflow was cancelled",
            },

            "WorkflowFailed": {
                "Type": "Fail",
                "Error": "WorkflowStepFailed",
                "Cause": "A workflow step returned status=failed — check batch aggregate_metrics for details",
            },
        },
    }
