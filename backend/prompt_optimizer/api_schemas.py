"""
API request and response schemas for the Prompt Optimizer endpoint.
"""

from datetime import datetime
from typing import Optional, Literal
from pydantic import BaseModel, Field


class OptimizationRunRequest(BaseModel):
    """Request schema for triggering a prompt optimization run."""
    
    organization_id: str = Field(
        ...,
        description="Organization UUID to optimize prompts for"
    )
    start_date: datetime = Field(
        ...,
        description="Start date for trace analysis (UTC)"
    )
    end_date: datetime = Field(
        ...,
        description="End date for trace analysis (UTC)"
    )
    max_traces: int = Field(
        default=500,
        ge=1,
        le=5000,
        description="Maximum number of traces to analyze"
    )
    score_threshold: float = Field(
        default=60.0,
        ge=0,
        le=100,
        description="Minimum acceptable score on a 0-100 scale before a trace is considered low-performing"
    )
    enable_ab_test: bool = Field(
        default=True,
        description="Whether to run A/B test after optimization"
    )
    qualification_filter: bool = Field(
        default=False,
        description="If True, only fetch traces tagged qualification:qualified. If False, fetch all traces regardless of qualification."
    )
    trace_quality_filter: Optional[list[str]] = Field(
        default=None,
        description="Quality tiers to include (e.g. ['golden', 'silver']). None = no filter."
    )


class OptimizationRunResponse(BaseModel):
    """Response schema for an optimization run."""
    
    run_id: str = Field(..., description="Unique run identifier")
    organization_id: str = Field(..., description="Organization UUID")
    prompt_name: str = Field(..., description="Langfuse prompt name")
    status: str = Field(..., description="Run status: pending, running, completed, failed")
    
    # Trace metrics
    traces_fetched: int = Field(default=0, description="Total traces analyzed")
    traces_with_low_scores: int = Field(default=0, description="Traces below threshold")
    evaluators_analyzed: list[str] = Field(default_factory=list, description="Evaluators used")
    
    # Summary
    failure_patterns_count: int = Field(default=0, description="Number of failure patterns identified")
    changes_count: int = Field(default=0, description="Number of prompt changes applied")
    
    # Timestamps
    started_at: datetime = Field(..., description="Run start time")
    completed_at: Optional[datetime] = Field(None, description="Run completion time")
    duration_seconds: Optional[float] = Field(None, description="Total run duration")
    
    # Prompt versioning
    new_prompt_version: Optional[str] = Field(None, description="New Langfuse prompt version")
    new_prompt_label: Optional[str] = Field(None, description="Label applied to new prompt")
    
    # Outputs
    diff_summary: Optional[str] = Field(None, description="Human-readable diff summary")
    original_prompt: Optional[str] = Field(None, description="Original prompt text")
    new_prompt: Optional[str] = Field(None, description="Updated prompt text")
    
    # A/B test summary
    ab_test_status: Optional[str] = Field(None, description="A/B test status: running|scoring|comparing|completed|failed")
    ab_test_result: Optional[str] = Field(None, description="A/B test verdict: passed|failed|inconclusive")
    
    # Errors
    error: Optional[str] = Field(None, description="Error message if failed")
    warnings: list[str] = Field(default_factory=list, description="Non-fatal warnings")


class OptimizationStatusResponse(BaseModel):
    """Response for checking optimization run status."""
    
    run_id: str
    status: str
    progress_message: Optional[str] = None
    started_at: datetime
    completed_at: Optional[datetime] = None


# ─────────────────────────────────────────────────────────────────────────────
# A/B Test Schemas
# ─────────────────────────────────────────────────────────────────────────────


class EvaluatorComparisonItem(BaseModel):
    """Single evaluator comparison in an A/B test response."""
    evaluator_name: str
    production_avg: float
    staging_avg: float
    delta: float
    delta_pct: float
    production_trace_count: int = 0
    staging_trace_count: int = 0


class ABTestResponse(BaseModel):
    """Full A/B test comparison response."""
    ab_test_run_id: str
    optimization_run_id: str
    organization_id: str
    prompt_name: str
    production_version: Optional[str] = None
    staging_version: Optional[str] = None
    datasets_used: list[dict] = Field(default_factory=list)
    per_evaluator: list[EvaluatorComparisonItem] = Field(default_factory=list)
    production_overall_avg: Optional[float] = None
    staging_overall_avg: Optional[float] = None
    result: Optional[str] = None
    status: str = "running"
    error_message: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None


class ABTestListItem(BaseModel):
    """Summary item for listing A/B tests."""
    ab_test_run_id: str
    optimization_run_id: str
    prompt_name: str
    production_version: Optional[str] = None
    staging_version: Optional[str] = None
    result: Optional[str] = None
    status: str
    production_overall_avg: Optional[float] = None
    staging_overall_avg: Optional[float] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
