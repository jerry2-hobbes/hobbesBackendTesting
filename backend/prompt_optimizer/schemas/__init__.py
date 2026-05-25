"""
Prompt Optimization Schemas.

Pydantic models for structured inputs and outputs across the pipeline.
"""

from prompt_optimizer.schemas.models import (
    # Trace and score models
    TraceScore,
    EvaluatorScore,
    EvaluatorStats,
    LowScoreTrace,
    TraceFetchResult,
    # Feedback agent models
    FailurePattern,
    ResponsibleSection,
    FeedbackOutput,
    # Correction agent models
    PromptChange,
    CorrectionOutput,
    # Rewriter agent models
    RewriterOutput,
    PromptDiff,
    # Pipeline models
    OptimizationConfig,
    OptimizationResult,
    OptimizationRunStatus,
)

__all__ = [
    "TraceScore",
    "EvaluatorScore",
    "EvaluatorStats",
    "LowScoreTrace",
    "TraceFetchResult",
    "FailurePattern",
    "ResponsibleSection",
    "FeedbackOutput",
    "PromptChange",
    "CorrectionOutput",
    "RewriterOutput",
    "PromptDiff",
    "OptimizationConfig",
    "OptimizationResult",
    "OptimizationRunStatus",
]
