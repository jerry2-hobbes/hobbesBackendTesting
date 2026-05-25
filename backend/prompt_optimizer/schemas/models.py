"""
Pydantic models for the Prompt Optimization Framework.

Defines structured schemas for all pipeline components:
- Trace and score models
- Feedback agent output
- Correction agent output
- Rewriter agent output
- Pipeline configuration and results
"""

from datetime import datetime
from enum import Enum
from typing import Any, Optional, Literal
from pydantic import BaseModel, Field, model_validator


# =============================================================================
# SHARED PLANNER MODELS
# =============================================================================


class TargetSectionRationale(BaseModel):
    """Planner-selected editable target section with rationale and confidence.

    Defined here (in the foundational schema module) so both the planner
    contracts in `evals` and the pipeline schemas in `prompt_optimizer` can
    share the same type without inverting the `evals -> prompt_optimizer`
    dependency direction used elsewhere in the codebase.
    """

    policy_prompt_name: str
    section_header: Optional[str] = None
    reason: str = Field(..., min_length=1)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


# =============================================================================
# ENUMS
# =============================================================================


class OptimizationRunStatus(str, Enum):
    """Status of an optimization run."""
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    REVIEW = "review"  # Awaiting human review
    AB_TESTING = "ab_testing"  # A/B test in progress
    AB_PASSED = "ab_passed"  # Optimized prompt scored higher
    AB_FAILED = "ab_failed"  # Optimized prompt scored lower


class ChangeAction(str, Enum):
    """Type of change to apply to a prompt."""
    ADD = "add"
    REMOVE = "remove"
    MODIFY = "modify"


# =============================================================================
# TRACE AND SCORE MODELS
# =============================================================================


class EvaluatorScore(BaseModel):
    """Score from a single evaluator for a trace."""
    evaluator_name: str = Field(..., description="Name of the evaluator")
    score: float = Field(..., ge=0, le=1, description="Normalized score (0-1)")
    raw_score: Optional[float] = Field(None, description="Original score before normalization")
    reasoning: Optional[str] = Field(None, description="Evaluator's reasoning/comment")
    source: Optional[str] = Field(None, description="Score source (e.g., 'langfuse-ui', 'custom')")
    created_at: Optional[datetime] = Field(None, description="When the score was created")


class TraceScore(BaseModel):
    """All scores for a single trace."""
    trace_id: str = Field(..., description="Langfuse trace ID")
    scores: list[EvaluatorScore] = Field(default_factory=list)
    min_score: Optional[float] = Field(None, description="Minimum score across evaluators")
    avg_score: Optional[float] = Field(None, description="Average score across evaluators")
    created_at: Optional[datetime] = Field(None, description="Trace creation time")
    metadata: dict = Field(default_factory=dict)

    def compute_stats(self) -> None:
        """Compute min and avg scores from evaluator scores."""
        if self.scores:
            score_values = [s.score for s in self.scores if s.score is not None]
            if score_values:
                self.min_score = min(score_values)
                self.avg_score = sum(score_values) / len(score_values)


class LowScoreTrace(BaseModel):
    """A trace with at least one low score, used for analysis."""
    trace_id: str
    low_score_evaluators: list[EvaluatorScore] = Field(
        ..., description="Evaluators that scored below threshold"
    )
    all_scores: list[EvaluatorScore] = Field(default_factory=list)
    transcript: Optional[str] = Field(None, description="Conversation transcript if available")
    input_data: Optional[dict] = Field(None, description="Trace input data")
    output_data: Optional[str] = Field(None, description="Trace output")
    created_at: Optional[datetime] = None


class EvaluatorStats(BaseModel):
    """Aggregated statistics for a single evaluator across all fetched traces."""
    count: int = Field(..., description="Total traces scored by this evaluator")
    avg: float = Field(..., description="Average score across all traces")
    min: float = Field(..., description="Minimum score seen")
    max: float = Field(..., description="Maximum score seen")
    below_threshold: int = Field(..., description="Number of traces scoring below threshold")
    below_threshold_pct: float = Field(..., description="Percentage of traces below threshold")


class TraceFetchResult(BaseModel):
    """Result of fetching traces from Langfuse."""
    organization_id: str
    prompt_name: str
    since_date: datetime
    until_date: datetime
    total_traces: int = 0
    traces_with_scores: int = 0
    processed_trace_ids: list[str] = Field(
        default_factory=list,
        description="Trace IDs that were processed in this run (used for de-duplication across runs)",
    )
    low_score_traces: list[LowScoreTrace] = Field(default_factory=list)
    evaluators_found: list[str] = Field(default_factory=list)
    evaluator_stats: dict[str, EvaluatorStats] = Field(
        default_factory=dict,
        description="Per-evaluator stats keyed by evaluator name"
    )
    max_trace_timestamp: Optional[datetime] = Field(
        default=None,
        description="Max createdAt timestamp of traces in this batch (for watermark advancement)",
    )
    error: Optional[str] = None


# =============================================================================
# FEEDBACK AGENT MODELS
# =============================================================================


class FailurePattern(BaseModel):
    """A consolidated failure pattern identified across multiple traces."""
    pattern_id: str = Field(..., description="Unique identifier for this pattern")
    pattern_name: str = Field(..., description="Short name for the failure pattern")
    description: str = Field(..., description="Detailed description of the failure")
    evaluators_affected: list[str] = Field(
        ..., description="Evaluators (LLM-inferred) that flagged this pattern"
    )
    example_reasoning: list[str] = Field(
        default_factory=list,
        description="Example reasoning strings from evaluators"
    )
    severity: Literal["high", "medium", "low"] = Field(
        "medium", description="Severity of this failure pattern"
    )


class ResponsibleSection(BaseModel):
    """A prompt section identified as responsible for failures."""
    section_name: str = Field(..., description="Identifier for the section (e.g., 'GUARDRAILS')")
    section_header: str = Field(..., description="Actual header text from the prompt")
    line_start: int = Field(..., ge=1, description="Starting line number (1-indexed)")
    line_end: int = Field(..., ge=1, description="Ending line number (1-indexed)")
    issues: list[str] = Field(..., description="Issues identified in this section")
    related_patterns: list[str] = Field(
        default_factory=list, description="Pattern IDs related to this section"
    )
    confidence: float = Field(
        0.8, ge=0, le=1, description="Confidence score for this identification"
    )
    policy_prompt_name: Optional[str] = Field(
        None,
        description="Canonical prompt-section policy name, if the section maps to one",
    )
    section_type: Optional[str] = Field(
        None,
        description="Section policy type: LOCKED, HYBRID, or COMPANY",
    )
    policy_anchor_name: Optional[str] = Field(
        None,
        description="Top-level anchor section that owns the edit policy",
    )
    editable_line_start: Optional[int] = Field(
        None,
        description="First editable line for optimizer changes, if applicable",
    )
    editable_line_end: Optional[int] = Field(
        None,
        description="Last editable line for optimizer changes, if applicable",
    )
    edit_mode: Optional[str] = Field(
        None,
        description="Editability mode: none, full_section, company_block, append_company_block",
    )
    editable_notes: Optional[str] = Field(
        None,
        description="Human-readable edit constraints for this section",
    )
    recommended_action: Optional[Literal["add", "modify", "remove"]] = Field(
        None,
        description="Preferred change action for this section when known.",
    )
    change_strategy: Optional[
        Literal["modify_existing", "add_subsection", "remove_conflict", "update_fact", "flexible"]
    ] = Field(
        None,
        description="Preferred change strategy for this section when known.",
    )

    @model_validator(mode="after")
    def _line_end_gte_start(self) -> "ResponsibleSection":
        if self.line_end < self.line_start:
            self.line_end = self.line_start
        return self


class FeedbackOutput(BaseModel):
    """Output from the Feedback Agent."""
    failure_patterns: list[FailurePattern] = Field(
        ..., description="Consolidated failure themes"
    )
    responsible_sections: list[ResponsibleSection] = Field(
        ..., description="Prompt sections to modify"
    )
    severity_ranking: list[str] = Field(
        ..., description="Pattern IDs ranked by severity (most critical first)"
    )
    summary: str = Field(..., description="Executive summary of the analysis")
    total_traces_analyzed: int = Field(0)
    total_low_scores: int = Field(0)


# =============================================================================
# CORRECTION AGENT MODELS
# =============================================================================


class PromptChange(BaseModel):
    """A specific change to apply to the prompt."""
    change_id: str = Field(..., description="Unique identifier for this change")
    action: ChangeAction = Field(..., description="Type of change: add, remove, or modify")
    section_name: str = Field(..., description="Target section name")
    section_header: Optional[str] = Field(None, description="Section header if applicable")
    line_start: Optional[int] = Field(
        None,
        ge=1,
        description="Starting line hint for the change when available",
    )
    line_end: Optional[int] = Field(None, description="Ending line for remove/modify")
    anchor_text: Optional[str] = Field(
        None,
        description="Exact nearby text anchor used to locate the change in freeform prompts",
    )
    anchor_header: Optional[str] = Field(
        None,
        description="Markdown heading anchor used to locate a block in freeform prompts",
    )
    insertion_position: Optional[Literal["before", "after", "append"]] = Field(
        None,
        description="For ADD operations, where to insert relative to the anchor",
    )
    original_text: Optional[str] = Field(
        None, description="Original text being removed/modified"
    )
    new_text: Optional[str] = Field(
        None, description="New text for add/modify operations"
    )
    rationale: str = Field(..., description="Why this change is needed")
    related_patterns: list[str] = Field(
        default_factory=list, description="Pattern IDs this change addresses"
    )
    priority: int = Field(3, ge=1, le=5, description="Priority 1 (highest) to 5 (lowest)")

    @model_validator(mode="after")
    def _line_end_gte_start(self) -> "PromptChange":
        if self.line_start is not None and self.line_end is not None and self.line_end < self.line_start:
            self.line_end = self.line_start
        return self


class CorrectionOutput(BaseModel):
    """Output from the Correction Agent."""
    changes: list[PromptChange] = Field(..., description="List of changes to apply")
    summary: str = Field(..., description="Summary of all proposed changes")
    total_lines_affected: int = Field(0, description="Total lines to be changed")
    change_scope_percent: float = Field(
        0, ge=0, le=100, description="Percentage of prompt being modified"
    )
    warnings: list[str] = Field(
        default_factory=list, description="Warnings about the changes"
    )


# =============================================================================
# REWRITER AGENT MODELS
# =============================================================================


class PromptDiff(BaseModel):
    """A diff entry showing what changed."""
    line_number: int
    change_type: Literal["added", "removed", "modified", "context"]
    original_line: Optional[str] = None
    new_line: Optional[str] = None


class RewriterOutput(BaseModel):
    """Output from the Rewriter Agent."""
    original_prompt: str = Field(..., description="The original prompt text")
    updated_prompt: str = Field(..., description="The updated prompt text")
    changes_applied: list[str] = Field(
        ..., description="Change IDs that were successfully applied"
    )
    changes_skipped: list[str] = Field(
        default_factory=list, description="Change IDs that were skipped"
    )
    diff_summary: str = Field(..., description="Human-readable diff summary")
    diff_entries: list[PromptDiff] = Field(
        default_factory=list, description="Detailed diff entries"
    )
    validation_passed: bool = Field(True, description="Whether validation checks passed")
    validation_errors: list[str] = Field(
        default_factory=list, description="Validation errors if any"
    )


# =============================================================================
# PIPELINE CONFIGURATION AND RESULTS
# =============================================================================


class OptimizationConfig(BaseModel):
    """Configuration for an optimization run."""
    organization_id: str = Field(..., description="Organization UUID")
    company_name: Optional[str] = Field(None, description="Company name for prompt lookup")
    since_date: Optional[datetime] = Field(
        None, description="Fetch traces since this date (defaults to last run)"
    )
    until_date: Optional[datetime] = Field(
        None, description="Fetch traces until this date (defaults to now)"
    )
    score_threshold: float = Field(
        0.6, ge=0, le=1, description="Score threshold below which traces are considered low"
    )
    min_failed_traces: int = Field(
        10, ge=1, description="Minimum low-score traces to trigger optimization"
    )
    max_changes: int = Field(
        5, ge=1, le=20, description="Maximum number of changes per run"
    )
    max_change_scope_percent: float = Field(
        20.0, ge=1, le=50,
        description="Maximum percentage of prompt to modify. Passed to Correction Agent as a constraint in its LLM prompt."
    )
    target_label: str = Field(
        "staging", description="Langfuse label for the new prompt version"
    )
    evaluators_to_include: Optional[list[str]] = Field(
        None, description="Specific evaluators to analyze (None = all)"
    )
    evaluators_to_exclude: Optional[list[str]] = Field(
        None, description="Evaluators to exclude from analysis"
    )
    max_traces: int = Field(
        1000, ge=1, le=10000, description="Maximum traces to fetch from Langfuse"
    )
    enable_ab_test: bool = Field(
        True, description="Run A/B test after uploading the optimized prompt"
    )
    user_id: Optional[str] = Field(
        None, description="User ID of the person who triggered the run"
    )
    source_eval_batch_id: Optional[str] = Field(
        None, description="When set, loads scores from this eval batch instead of fetching Langfuse traces"
    )
    qualification_filter: bool = Field(
        False,
        description="If True, only fetch traces tagged qualification:qualified. If False, fetch all traces regardless of qualification."
    )
    trace_quality_filter: Optional[list[str]] = Field(
        None,
        description="Quality tiers to include (e.g. ['golden', 'silver']). None = no filter."
    )
    select_criteria_keys: Optional[list[str]] = Field(
        None,
        description="Limit the custom-eval preflight to these criterion keys. None = run all active criteria."
    )
    langfuse_tags: Optional[list[str]] = Field(
        None,
        description="Additional raw Langfuse tags for server-side trace filtering. Combined with qualification/quality tags."
    )
    dataset_names: Optional[list[str]] = Field(
        None,
        description="Explicit dataset names for A/B testing. When set, limits A/B test to these datasets only."
    )
    optimization_intent: Literal["score_driven", "targeted_revision"] = Field(
        "score_driven",
        description=(
            "Whether this run should only propose changes justified by evaluation evidence "
            "or should attempt a user-requested targeted revision even when evidence is weak."
        ),
    )
    improvement_request: Optional[str] = Field(
        None,
        description="User-facing summary of the prompt improvement request for this run.",
    )
    verbatim_content: Optional[str] = Field(
        None,
        max_length=4000,
        description="Exact wording provided by the user to use in the prompt, preserved verbatim.",
    )
    improvement_focus_summary: Optional[str] = Field(
        None,
        description="Human-readable summary of the prompt areas this run should focus on.",
    )
    unchanged_areas_summary: Optional[str] = Field(
        None,
        description="Human-readable summary of areas that should remain unchanged.",
    )
    target_policy_prompt_names: Optional[list[str]] = Field(
        None,
        description=(
            "Internal canonical policy prompt names that the optimizer is allowed to edit "
            "during this run."
        ),
    )
    requested_change_style: Optional[
        Literal["modify_existing", "add_subsection", "remove_conflict", "update_fact", "flexible"]
    ] = Field(
        None,
        description="Preferred structure of the requested change, if known.",
    )
    planner_reasoning_summary: Optional[str] = Field(
        None,
        description="Planner rationale describing why these sections and change style were selected.",
    )
    must_preserve: Optional[list[str]] = Field(
        None,
        description="Specific constraints or behaviors that should remain unchanged during the run.",
    )
    target_section_rationales: Optional[list[TargetSectionRationale]] = Field(
        None,
        description="Planner-selected target sections with rationale and confidence.",
    )
    pause_before_apply: bool = Field(
        False,
        description=(
            "If true, stop after generating the rewritten prompt preview so a user can "
            "review/edit before upload and A/B validation."
        ),
    )
    existing_run_id: Optional[str] = Field(
        None,
        description=(
            "Existing optimization run to resume/reuse. Used internally so workflow-level "
            "retries do not create duplicate optimization runs."
        ),
    )
    skip_trace_fetch: bool = Field(
        False,
        description=(
            "Internal flag for targeted-revision preview flows that should generate prompt "
            "changes without fetching traces or scores first."
        ),
    )
    base_prompt_version: Optional[int] = Field(
        None,
        description=(
            "When set, the pipeline fetches this specific Langfuse prompt version "
            "instead of the production label."
        ),
    )

    # Smart trace selection parameters
    min_session_turns: int = Field(
        0,
        ge=0,
        description=(
            "Minimum number of conversation turns required to include a trace. "
            "Traces with fewer turns are dropped. 0 = no filter."
        ),
    )
    exclude_errored: bool = Field(
        False,
        description="If True, exclude traces that ended in an error.",
    )
    max_traces_per_day: int = Field(
        0,
        ge=0,
        description=(
            "Per-day cap for stratified sampling. When set, traces are sampled "
            "evenly across calendar days to prevent high-volume days from "
            "dominating. 0 = no per-day cap."
        ),
    )

    @model_validator(mode="after")
    def _validate_preview_mode(self) -> "OptimizationConfig":
        if self.skip_trace_fetch and self.optimization_intent != "targeted_revision":
            raise ValueError("skip_trace_fetch is only supported for targeted_revision runs")
        return self


class OptimizationResult(BaseModel):
    """Result of an optimization run."""
    run_id: str = Field(..., description="UUID of the optimization run")
    organization_id: str
    prompt_name: str
    status: OptimizationRunStatus
    
    # Trace analysis
    traces_fetched: int = 0
    traces_with_low_scores: int = 0
    evaluators_analyzed: list[str] = Field(default_factory=list)
    
    # Agent outputs
    feedback_output: Optional[FeedbackOutput] = None
    correction_output: Optional[CorrectionOutput] = None
    rewriter_output: Optional[RewriterOutput] = None
    
    # Prompt texts for diff
    original_prompt: Optional[str] = Field(None, description="Original prompt text before optimization")
    new_prompt: Optional[str] = Field(None, description="New prompt text after optimization")
    original_prompt_version: Optional[str] = Field(
        None, description="Original Langfuse prompt version used for this run"
    )
    
    # Final state
    new_prompt_version: Optional[str] = None
    new_prompt_label: Optional[str] = None
    
    # Timing
    started_at: datetime
    completed_at: Optional[datetime] = None
    duration_seconds: Optional[float] = None
    
    # A/B test result (populated when enable_ab_test=True)
    ab_test_result: Optional[Any] = Field(
        None, description="ABTestResult from the A/B test step"
    )

    # Errors
    error: Optional[str] = None
    warnings: list[str] = Field(default_factory=list)
