"""
Pydantic models for the A/B Testing subsystem of the Prompt Optimization Framework.

Defines structured schemas for:
- A/B test configuration
- Dataset and experiment run tracking
- Score comparison results
- Overall A/B test outcome
"""

from datetime import datetime
from typing import Optional, Literal, Any
from pydantic import BaseModel, Field


# =============================================================================
# CONFIGURATION
# =============================================================================


class ABTestConfig(BaseModel):
    """Configuration for an A/B test run."""
    max_turns: int = Field(
        18, ge=1, le=30,
        description="Max turns for multi-turn transcript simulation"
    )
    max_concurrency: int = Field(
        4, ge=1, le=10,
        description="Max concurrent experiment executions"
    )
    score_poll_timeout_seconds: int = Field(
        600, ge=60, le=3600,
        description="Legacy no-op; custom evaluator scoring does not poll Langfuse scores"
    )
    score_poll_interval_seconds: int = Field(
        15, ge=5, le=60,
        description="Legacy no-op; custom evaluator scoring does not poll Langfuse scores"
    )
    min_evaluators_per_item: int = Field(
        3, ge=1, le=20,
        description="Legacy no-op for Langfuse score polling"
    )
    score_initial_delay_seconds: int = Field(
        15, ge=5, le=60,
        description="Legacy no-op; custom evaluator scoring starts immediately"
    )
    inconclusive_threshold: float = Field(
        1.0, ge=0, le=10,
        description="Absolute score delta (0-100 scale) below which result is inconclusive"
    )


# =============================================================================
# DATASET & EXPERIMENT INFO
# =============================================================================


class DatasetInfo(BaseModel):
    """Info about a dataset used in the A/B test."""
    dataset_name: str = Field(..., description="Langfuse dataset name")
    item_count: int = Field(0, ge=0, description="Number of items in the dataset")


class ExperimentRunInfo(BaseModel):
    """Info about a single experiment run (one prompt variant × one dataset)."""
    dataset_name: str = Field(..., description="Langfuse dataset name")
    langfuse_run_name: str = Field(..., description="Langfuse experiment run name")
    eval_run_id: Optional[str] = Field(None, description="Local eval_runs DB ID")
    trace_ids: list[str] = Field(default_factory=list, description="Langfuse trace IDs")
    item_results: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Experiment item inputs/outputs used for custom evaluator scoring",
    )


# =============================================================================
# SCORE COMPARISON
# =============================================================================


class EvaluatorScoreStats(BaseModel):
    """Aggregated score stats for a single evaluator."""
    avg_score: float = Field(..., description="Average score across all traces")
    trace_count: int = Field(0, ge=0, description="Number of traces scored")


class EvaluatorScoreComparison(BaseModel):
    """Side-by-side comparison for one evaluator."""
    evaluator_name: str = Field(..., description="Name of the evaluator")
    production_avg: float = Field(..., description="Production prompt average score")
    staging_avg: float = Field(..., description="Staging prompt average score")
    delta: float = Field(..., description="staging_avg - production_avg")
    delta_pct: float = Field(
        ..., description="Percentage change from production to staging"
    )
    production_trace_count: int = Field(0, description="Traces scored for production")
    staging_trace_count: int = Field(0, description="Traces scored for staging")


# =============================================================================
# A/B TEST RESULT
# =============================================================================


class ABTestResult(BaseModel):
    """Full result of an A/B test comparison."""
    ab_test_run_id: str = Field(..., description="UUID of the A/B test row")
    optimization_run_id: str = Field(..., description="Linked optimization run")
    organization_id: str
    prompt_name: str

    # Versions compared
    production_version: Optional[str] = None
    staging_version: Optional[str] = None

    # Datasets
    datasets_used: list[DatasetInfo] = Field(default_factory=list)

    # Per-evaluator comparison
    per_evaluator: list[EvaluatorScoreComparison] = Field(default_factory=list)

    # Overall averages
    production_overall_avg: Optional[float] = None
    staging_overall_avg: Optional[float] = None

    # Verdict
    result: Optional[Literal["passed", "failed", "inconclusive"]] = None

    # Status tracking
    status: str = Field("running", description="running|scoring|comparing|completed|failed")
    error_message: Optional[str] = None

    # Timing
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
