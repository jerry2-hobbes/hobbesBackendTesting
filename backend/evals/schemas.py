"""
Schemas for evaluation datasets and runs.
"""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field


PersonaAgeRange = Literal["20-30", "30-40", "40-50", "50-60", "60+"]
PERSONA_AGE_RANGES: tuple[str, ...] = ("20-30", "30-40", "40-50", "50-60", "60+")


class EvalDatasetCreate(BaseModel):
    organization_id: UUID = Field(..., description="Organization ID")
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None
    prompt_name: str = Field(..., min_length=1, max_length=255)
    input_schema: Optional[Dict[str, Any]] = None
    output_schema: Optional[Dict[str, Any]] = None
    metadata: Optional[Dict[str, Any]] = None


class EvalDatasetResponse(BaseModel):
    id: UUID
    organization_id: UUID
    name: str
    description: Optional[str] = None
    prompt_name: str
    input_schema: Optional[Dict[str, Any]] = None
    output_schema: Optional[Dict[str, Any]] = None
    langfuse_dataset_id: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = Field(default=None, alias="extra_metadata")
    is_active: bool
    created_by_user_id: Optional[UUID] = None
    updated_by_user_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class EvalDatasetListResponse(BaseModel):
    datasets: List[EvalDatasetResponse]
    total: int


class EvalDatasetSyncResponse(BaseModel):
    dataset: EvalDatasetResponse
    created_items: int
    total_items: int


class EvalDatasetItemCreate(BaseModel):
    input_vars: Dict[str, Any]
    expected_output: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    order_index: Optional[int] = None


class EvalDatasetItemBulkCreate(BaseModel):
    items: List[EvalDatasetItemCreate]


class EvalDatasetItemResponse(BaseModel):
    id: UUID
    dataset_id: UUID
    input_vars: Dict[str, Any]
    expected_output: Optional[str] = None
    langfuse_item_id: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = Field(default=None, alias="extra_metadata")
    order_index: Optional[int] = None
    created_by_user_id: Optional[UUID] = None
    updated_by_user_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class EvalDatasetItemListResponse(BaseModel):
    items: List[EvalDatasetItemResponse]
    total: int


class EvalRunCreate(BaseModel):
    organization_id: UUID
    dataset_id: UUID
    custom_eval_set_version_id: Optional[UUID] = None
    prompt_name: str
    prompt_version: Optional[str] = None
    config: Optional[Dict[str, Any]] = None
    metadata: Optional[Dict[str, Any]] = None


class EvalRunUpdateRequest(BaseModel):
    """Request to update an eval run."""
    status: Optional[str] = None
    langfuse_run_id: Optional[str] = None
    metrics: Optional[Dict[str, Any]] = None
    completed_at: Optional[datetime] = None


class EvalRunResponse(BaseModel):
    id: UUID
    organization_id: UUID
    dataset_id: UUID
    custom_eval_set_version_id: Optional[UUID] = None
    prompt_name: str
    prompt_version: Optional[str] = None
    langfuse_run_id: Optional[str] = None
    status: str
    config: Optional[Dict[str, Any]] = None
    metrics: Optional[Dict[str, Any]] = None
    metadata: Optional[Dict[str, Any]] = Field(default=None, alias="extra_metadata")
    created_by_user_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class EvalRunListResponse(BaseModel):
    runs: List[EvalRunResponse]
    total: int


class EvalRunSyncResponse(BaseModel):
    run: EvalRunResponse


class EvalRunItemResponse(BaseModel):
    id: UUID
    run_id: UUID
    dataset_item_id: Optional[UUID] = None
    input_vars: Dict[str, Any]
    output: Optional[str] = None
    scores: Optional[Dict[str, Any]] = None
    status: str
    trace_id: Optional[str] = None
    langfuse_trace_id: Optional[str] = None
    error_message: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class EvalRunItemListResponse(BaseModel):
    items: List[EvalRunItemResponse]
    total: int


# ============================================
# LangFuse Direct API Schemas
# ============================================

class LangfuseDatasetResponse(BaseModel):
    """Response from LangFuse dataset listing/fetching."""
    id: Optional[str] = None
    name: str
    description: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    created_at: Optional[str] = None
    item_count: Optional[int] = None
    # "ready" once any in-flight experiment batch + simulated KG run for this
    # dataset have terminated; "analyzing" while either is still pending or
    # running. Derived per-request by the list endpoint — not persisted.
    # Single-fetch endpoints leave this at the default ("ready") since they
    # don't need it.
    analysis_status: Optional[str] = "ready"


class LangfuseDatasetListResponse(BaseModel):
    """List of LangFuse datasets."""
    datasets: List[LangfuseDatasetResponse]
    total: int


class LangfuseDatasetItemResponse(BaseModel):
    """Individual item in a LangFuse dataset."""
    id: Optional[str] = None
    input: Dict[str, Any]
    expected_output: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    status: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class LangfuseDatasetDetailResponse(BaseModel):
    """Detailed dataset response with items."""
    id: Optional[str] = None
    name: str
    description: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    items: List[LangfuseDatasetItemResponse]
    item_count: int


class DatasetItemUpdateRequest(BaseModel):
    """Request to update a dataset item's input."""
    input: Dict[str, Any]


class LangfusePromptResponse(BaseModel):
    """LangFuse prompt info."""
    name: str
    type: str = "text"
    labels: List[str] = []
    created_at: Optional[str] = None


class LangfusePromptListResponse(BaseModel):
    """List of LangFuse prompts."""
    prompts: List[LangfusePromptResponse]
    total: int


PopulationKind = Literal["representative", "targeted"]


class PersonaGenerateRequest(BaseModel):
    """Request to generate personas using AI and add them to a LangFuse dataset."""
    dataset_name: str = Field(..., min_length=1, max_length=255, description="Name for the dataset (created if doesn't exist)")
    num_personas: int = Field(default=5, ge=1, le=20, description="Number of personas to generate")
    user_id: Optional[str] = Field(default=None, description="User ID for DB records (uses default if not provided)")
    organization_id: str = Field(..., min_length=1, description="Organization ID for dataset ownership")
    population_kind: PopulationKind = Field(
        default="representative",
        description="Whether this population is a representative sample or a targeted segment.",
    )
    description: Optional[str] = Field(
        default=None,
        max_length=2000,
        description="User-supplied guidance for persona generation. Required when population_kind='targeted'; ignored when 'representative'.",
    )


class GeneratedPersona(BaseModel):
    """A single generated structured persona (synthetic buyer)."""
    name: str = Field(..., min_length=1, max_length=120)
    title: str = Field(..., min_length=1, max_length=160)
    age_range: PersonaAgeRange
    company: str = Field(..., min_length=1, max_length=160)
    industry: str = Field(..., min_length=1, max_length=120)
    goal: str = Field(..., min_length=1, max_length=1000)
    pain_points: str = Field(..., min_length=1, max_length=1000)
    constraints: str = Field(default="", max_length=1000)


class PersonaGenerateResponse(BaseModel):
    """Response from AI persona generation."""
    success: bool
    dataset_id: Optional[str] = None
    dataset_name: str
    items_created: int = 0
    items: List[GeneratedPersona] = []
    message: str


class LangfuseDatasetCreateRequest(BaseModel):
    """Request to create a new dataset in LangFuse."""
    name: str = Field(..., min_length=1, max_length=255)
    description: str = Field(default="")
    organization_id: str = Field(..., min_length=1, description="Organization ID for dataset ownership")
    user_id: Optional[str] = Field(default=None, description="User ID for local database records")
    metadata: Optional[Dict[str, Any]] = None


class LangfuseDatasetCreateResponse(BaseModel):
    """Response from LangFuse dataset creation."""
    success: bool
    dataset_id: Optional[str] = None
    name: str
    message: str


class LangfuseDeleteResponse(BaseModel):
    """Response from deleting a Langfuse dataset or dataset item."""
    success: bool
    message: str
    items_deleted: int = 0


class ExperimentRunRequest(BaseModel):
    """Request to run an experiment."""
    dataset_name: str = Field(..., description="Name of the LangFuse dataset")
    experiment_name: str = Field(..., description="Name for this experiment run")
    sales_agent_id: str = Field(..., description="ID of the sales agent to use")
    organization_id: str = Field(..., min_length=1, description="Organization ID")
    user_id: Optional[str] = Field(default=None, description="User ID for database records")
    use_single_shot: bool = Field(default=False, description="Use single-shot generation (faster) vs multi-turn (realistic)")
    max_turns: int = Field(default=18, ge=5, le=50, description="Maximum conversation turns for multi-turn mode")
    max_concurrency: int = Field(default=8, ge=1, le=10, description="Maximum concurrent executions")
    metadata: Optional[Dict[str, Any]] = Field(default=None, description="Additional metadata for the experiment")
    persist_to_db: bool = Field(default=True, description="Whether to create eval_run record in database")


class ExperimentRunResponse(BaseModel):
    """Response from experiment execution."""
    success: bool
    run_name: Optional[str] = None
    dataset_name: str
    experiment_name: str
    db_run_id: Optional[str] = None
    trace_ids: List[str] = []
    item_count: int = 0
    message: str


class ExperimentResultsRequest(BaseModel):
    """Request to fetch experiment results/scores."""
    dataset_name: str
    run_name: str
    wait_for_scores: bool = Field(default=True, description="Wait for async evaluators to complete")
    max_wait_seconds: int = Field(default=300, ge=10, le=600, description="Max seconds to wait for scores")


class ExperimentItemResult(BaseModel):
    """Individual item result from an experiment."""
    trace_id: Optional[str] = None
    input: Dict[str, Any] = {}
    output: Optional[str] = None
    scores: Dict[str, Any] = {}  # Nested: {"evaluator_name": {"score": 0.85, "reasoning": "..."}}


class ExperimentResultsResponse(BaseModel):
    """Response with experiment results and scores."""
    success: bool
    run_name: str
    dataset_name: str
    experiment_name: str
    db_run_id: Optional[str] = None  # DB run ID for score persistence
    trace_ids: List[str] = []
    item_results: List[ExperimentItemResult] = []
    aggregate_scores: Dict[str, float] = {}  # {"evaluator_name": average_score}


class SalesAgentResponse(BaseModel):
    """Sales agent info for selection."""
    id: str
    name: Optional[str] = None
    agent_name: Optional[str] = None
    company_name: Optional[str] = None
    organization_id: Optional[str] = None
    description: Optional[str] = None
    is_active: bool = True


class SalesAgentListResponse(BaseModel):
    """List of available sales agents."""
    agents: List[SalesAgentResponse]
    total: int


class EvalRunItemUpdateRequest(BaseModel):
    """Request to update a run item with output/scores."""
    output: Optional[str] = None
    trace_id: Optional[str] = None
    scores: Optional[Dict[str, Any]] = None
    status: Optional[str] = None
    error: Optional[str] = None


# ============================================================================
# Additional Schemas for LangFuse Integration
# ============================================================================


class TraceScoreDetail(BaseModel):
    """Individual score from a LangFuse trace."""
    name: str
    value: Optional[float] = None
    comment: Optional[str] = None
    source: Optional[str] = None
    created_at: Optional[str] = None


class TraceScoresResponse(BaseModel):
    """Response with scores for a specific trace."""
    trace_id: str
    scores: List[TraceScoreDetail]
    total: int


class TraceScoreTriggerRequest(BaseModel):
    """Request to trigger evaluator scoring for existing traces."""
    organization_id: str = Field(..., min_length=1, description="Organization ID")
    trace_ids: List[str] = Field(..., min_length=1, description="Existing Langfuse trace IDs")
    score_config_ids: Optional[List[str]] = Field(
        default=None,
        description="Optional score config IDs; defaults to EVAL_LANGFUSE_SCORE_CONFIG_IDS",
    )
    wait_for_scores: bool = Field(default=True, description="Poll until scores arrive")
    max_wait_seconds: int = Field(default=180, ge=10, le=900)
    poll_interval: int = Field(default=5, ge=1, le=30)
    min_evaluators_per_trace: int = Field(default=1, ge=1, le=20)
    persist_to_run_items: bool = Field(
        default=True,
        description="Persist fetched scores into matching eval_run_items when trace_id matches",
    )


class TraceScoreTriggerTraceResult(BaseModel):
    trace_id: str
    queued: bool = False
    queue_count: int = 0
    score_count: int = 0
    scores: List[TraceScoreDetail] = []
    status: str = "pending"
    error: Optional[str] = None


class TraceScoreTriggerResponse(BaseModel):
    organization_id: str
    requested: int
    queued: int
    completed: int
    all_scored: bool
    traces: List[TraceScoreTriggerTraceResult]


class ExperimentScoresRequest(BaseModel):
    """Request to run custom scores for an experiment."""
    dataset_name: str
    run_name: str
    organization_id: str = Field(..., min_length=1, description="Organization ID")
    expected_items: int = Field(default=0, description="Number of items to expect (0 = any)")
    max_wait_seconds: int = Field(default=180, ge=10, le=600, description="Legacy no-op; custom scoring does not poll")
    poll_interval: int = Field(default=5, ge=1, le=30, description="Legacy no-op; custom scoring does not poll")
    min_evaluators_per_item: int = Field(default=1, ge=1, le=10, description="Legacy no-op for Langfuse score polling")
    db_run_id: Optional[str] = Field(default=None, description="If provided, persist scores to this eval_run record")


class ExperimentScoresResponse(BaseModel):
    """Response with custom experiment scores."""
    items: List[Dict[str, Any]]
    all_scored: bool
    total: int


# ============================================================================
# Batch Schemas (Multi-Dataset Simulation)
# ============================================================================


class BatchCreateRequest(BaseModel):
    """Request to create a simulation batch grouping multiple datasets."""
    name: str = Field(..., min_length=1, max_length=255, description="Human-readable batch name")
    organization_id: str = Field(..., min_length=1, description="Organization ID")
    prompt_name: str = Field(..., min_length=1, description="Langfuse prompt name being evaluated")
    prompt_version: Optional[int] = Field(default=None, ge=1, description="Prompt version to evaluate")
    dataset_names: List[str] = Field(..., min_length=1, description="List of Langfuse dataset names to include")
    user_id: Optional[str] = Field(default=None, description="User who created the batch")


class BatchRunRequest(BaseModel):
    """Request to execute experiments for all datasets in a batch."""
    organization_id: str = Field(..., min_length=1, description="Organization ID")
    experiment_name: str = Field(default="batch-eval", description="Base experiment name")
    prompt_version: Optional[int] = Field(default=None, ge=1, description="Prompt version to evaluate")
    max_turns: int = Field(default=18, ge=5, le=50, description="Max conversation turns")
    use_single_shot: bool = Field(default=False, description="Use single-shot generation")
    max_concurrency: int = Field(default=8, ge=1, le=10, description="Max concurrent executions per dataset")
    custom_eval_set_version_id: Optional[UUID] = Field(
        default=None,
        description="Optional custom evaluator set version ID to apply for all runs in the batch",
    )
    user_id: Optional[str] = Field(default=None, description="User ID for records")


class BatchScoresRequest(BaseModel):
    """Request to poll scores for all runs in a batch."""
    organization_id: str = Field(..., min_length=1, description="Organization ID")
    max_wait_seconds: int = Field(default=300, ge=10, le=600, description="Max seconds to poll per run")
    poll_interval: int = Field(default=5, ge=1, le=30, description="Seconds between polls")
    min_evaluators_per_item: int = Field(default=1, ge=1, le=10, description="Min evaluator scores per item")
    run_custom_evaluators: bool = Field(
        default=True,
        description="Whether to run custom evaluator criteria for completed batch runs",
    )


class BatchRunItemResponse(BaseModel):
    """Summary of an eval_run within a batch."""
    run_id: str
    dataset_name: str
    status: str
    trace_ids: List[str] = []
    run_name: Optional[str] = None
    metrics: Optional[Dict[str, Any]] = None
    prompt_version: Optional[str] = None


class BatchConversationItemResponse(BaseModel):
    """One generated conversation within an eval simulation run."""
    id: str
    run_id: str
    dataset_name: str
    status: str
    input_vars: Dict[str, Any] = Field(default_factory=dict)
    output: Optional[str] = None
    scores: Optional[Dict[str, Any]] = None
    trace_id: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


class BatchResponse(BaseModel):
    """Response for a simulation batch."""
    id: str
    organization_id: str
    name: str
    prompt_name: str
    prompt_version: Optional[str] = None
    dataset_names: List[str] = []
    status: str
    aggregate_metrics: Optional[Dict[str, Any]] = None
    optimization_run_id: Optional[str] = None
    runs: List[BatchRunItemResponse] = []
    conversations: List[BatchConversationItemResponse] = []
    created_by_user_id: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class BatchListResponse(BaseModel):
    """List of simulation batches."""
    batches: List[BatchResponse]
    total: int


class ResolveToolCallRequest(BaseModel):
    """Request to resolve a tool call's arguments into displayable asset data."""
    organization_id: str = Field(..., min_length=1, description="Organization ID for asset lookup")
    tool_name: str = Field(..., min_length=1, description="Name of the tool call")
    arguments: Dict[str, Any] = Field(..., description="Tool call arguments from the transcript")


class ResolveToolCallResponse(BaseModel):
    """Response with resolved asset data for a tool call."""
    tool_name: str
    resolved: bool
    data: Optional[Dict[str, Any]] = None


# ============================================================================
# Custom Evaluator Set Schemas
# ============================================================================


class CustomEvalCriterionCreate(BaseModel):
    key: str = Field(..., min_length=1, max_length=128, description="Stable criterion key")
    name: str = Field(..., min_length=1, max_length=255, description="Display name")
    rubric: str = Field(..., min_length=1, description="Evaluation rubric/instructions")
    score_type: str = Field(default="integer_0_100", description="Scoring type")
    pass_threshold: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    weight: float = Field(default=1.0, gt=0.0)
    order_index: int = Field(default=0, ge=0)
    is_required: bool = Field(default=True)
    metadata: Optional[Dict[str, Any]] = None


class CustomEvalCriterionResponse(BaseModel):
    id: UUID
    set_version_id: UUID
    key: str
    name: str
    rubric: str
    score_type: str
    pass_threshold: Optional[float] = None
    weight: float
    order_index: int
    is_required: bool
    metadata: Optional[Dict[str, Any]] = Field(default=None, alias="extra_metadata")
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class CustomEvalSetVersionCreateRequest(BaseModel):
    notes: Optional[str] = None
    model_name: str = Field(default="gemini-2.5-flash", min_length=1, max_length=128)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    criteria: List[CustomEvalCriterionCreate] = Field(
        default_factory=list,
        max_length=10,
        description="Evaluation criteria (max 10 per version)",
    )
    copy_from_active: bool = Field(
        default=False,
        description="Copy criteria from the currently active version when true and criteria are omitted",
    )
    remove_keys: List[str] = Field(
        default_factory=list,
        description="Keys of criteria to remove when copy_from_active is True",
    )


class CustomEvalSetVersionUpdateRequest(BaseModel):
    """Request to update a draft version's metadata and/or criteria."""
    notes: Optional[str] = None
    model_name: Optional[str] = Field(None, min_length=1, max_length=128)
    temperature: Optional[float] = Field(None, ge=0.0, le=2.0)
    criteria: List[CustomEvalCriterionCreate] = Field(
        ...,
        max_length=10,
        description="Full replacement list of criteria (max 10)",
    )


class CustomEvalSetVersionResponse(BaseModel):
    id: UUID
    set_id: UUID
    version_number: int
    status: str
    model_name: str
    temperature: float
    notes: Optional[str] = None
    published_at: Optional[datetime] = None
    archived_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    criteria: List[CustomEvalCriterionResponse] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


class CustomEvalSetCreateRequest(BaseModel):
    organization_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None
    user_id: Optional[str] = None
    initial_version: Optional[CustomEvalSetVersionCreateRequest] = None


class CustomEvalSetResponse(BaseModel):
    id: UUID
    organization_id: UUID
    name: str
    description: Optional[str] = None
    active_version_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime
    active_version: Optional[CustomEvalSetVersionResponse] = None
    versions: List[CustomEvalSetVersionResponse] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


class CustomEvalSetListResponse(BaseModel):
    sets: List[CustomEvalSetResponse]
    total: int


class CustomEvalVersionPublishRequest(BaseModel):
    organization_id: str = Field(..., min_length=1)
    user_id: Optional[str] = None


# ============================================================================
# Evaluator Builder Agent Schemas
# ============================================================================


class EvaluatorBuilderRequest(BaseModel):
    """Request to generate a judge rubric from a plain-English description."""

    organization_id: Optional[str] = Field(
        default=None,
        min_length=1,
        description="Organization ID used to load onboarding/training context when available",
    )
    description: str = Field(
        ..., min_length=10, description="Plain-English description of what to evaluate"
    )
    name_hint: Optional[str] = Field(
        default=None, max_length=255, description="Optional name or topic hint"
    )
    use_training_context: bool = Field(
        default=True,
        description="When true, ground generation in the org's interviewer/training context if available",
    )
    interviewer_id: Optional[UUID] = Field(
        default=None,
        description="Specific interviewer/training workspace to use. Defaults to the org primary interviewer.",
    )
    optimization_goal: Optional[str] = Field(
        default=None,
        max_length=1000,
        description="Customer goal the evaluator should optimize around",
    )
    desired_outcome: Optional[str] = Field(
        default=None,
        max_length=1000,
        description="Desired visitor/customer outcome this evaluator should measure",
    )
    target_audience: Optional[str] = Field(
        default=None,
        max_length=1000,
        description="Target persona or audience segment for the evaluator",
    )


class EvaluatorBuilderResponse(BaseModel):
    """Preview response from the builder agent (no DB save)."""

    suggested_name: str
    suggested_slug: str
    suggested_description: str
    rubric: str
    key_checkpoints: List[str] = Field(default_factory=list)
    diagnostic_tags: List[str] = Field(default_factory=list)
    generation_context: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Provenance for the training context used to generate the preview",
    )


class CriterionGenerateInput(BaseModel):
    """One criterion to auto-generate inside a multi-criteria generate-and-create call."""

    description: str = Field(
        ..., min_length=10, description="Plain-English description of what to evaluate"
    )
    name_hint: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Optional display-name hint for this criterion. Passed to the LLM as guidance.",
    )


class EvaluatorGenerateAndCreateRequest(BaseModel):
    """Generate rubric(s) via the builder agent AND create an eval set + draft version in one call.

    - ``description`` / ``name`` are the **primary** (required) criterion.
    - ``additional_criteria`` is an optional list of extra criteria to generate in the same
      version (max 9 additional, 10 total).  Each entry accepts its own ``description`` and
      optional ``name_hint``.
    """

    organization_id: str = Field(..., min_length=1)
    description: str = Field(
        ..., min_length=10, description="Plain-English description of the primary criterion"
    )
    name: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Override the suggested name for the primary criterion. If omitted, uses the LLM suggestion.",
    )
    additional_criteria: List[CriterionGenerateInput] = Field(
        default_factory=list,
        max_length=9,
        description="Up to 9 additional criteria to auto-generate in the same version (10 total).",
    )
    use_training_context: bool = Field(
        default=True,
        description="When true, ground generation in the org's interviewer/training context if available",
    )
    interviewer_id: Optional[UUID] = Field(
        default=None,
        description="Specific interviewer/training workspace to use. Defaults to the org primary interviewer.",
    )
    optimization_goal: Optional[str] = Field(
        default=None,
        max_length=1000,
        description="Customer goal the evaluator set should optimize around",
    )
    desired_outcome: Optional[str] = Field(
        default=None,
        max_length=1000,
        description="Desired visitor/customer outcome this evaluator set should measure",
    )
    target_audience: Optional[str] = Field(
        default=None,
        max_length=1000,
        description="Target persona or audience segment for the evaluator set",
    )
    user_id: Optional[str] = None
    model_name: str = Field(default="gemini-2.5-flash", min_length=1, max_length=128)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)


# ============================================================================
# Batch Custom Eval Scoring Schemas
# ============================================================================


class BatchScoringTriggerRequest(BaseModel):
    """Request body for triggering on-demand batch scoring."""

    select_criteria_keys: Optional[List[str]] = Field(
        default=None,
        description="Only score these criteria keys from the active set (null = all criteria)",
    )
    trace_ids: Optional[List[str]] = Field(
        default=None, description="Score specific trace IDs instead of date-range fetch"
    )
    max_traces: int = Field(default=200, ge=1, le=1000)


class BatchScoringTriggerResponse(BaseModel):
    """Response returned immediately after triggering batch scoring."""

    run_id: UUID
    organization_id: str
    status: str
    message: str


class BatchScoringScheduleResponse(BaseModel):
    """CDC / schedule configuration for an org."""

    id: UUID
    organization_id: UUID
    is_enabled: bool
    cron_expressions: List[str] = Field(default_factory=list)
    active_eval_set_versions: Dict[str, str] = Field(default_factory=dict)
    first_run_at: Optional[datetime] = None
    last_run_at: Optional[datetime] = None
    last_run_status: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class BatchScoringScheduleUpdateRequest(BaseModel):
    """Update schedule configuration (cron, enabled)."""

    is_enabled: Optional[bool] = None
    cron_expressions: Optional[List[str]] = None


class BatchScoringRunResponse(BaseModel):
    """Single scoring run detail."""

    id: UUID
    organization_id: UUID
    trigger_type: str
    status: str
    active_versions_used: Dict[str, str] = Field(default_factory=dict)
    select_criteria_keys: Optional[List[str]] = None
    trace_window_start: Optional[datetime] = None
    trace_window_end: Optional[datetime] = None
    traces_fetched: int = 0
    traces_already_scored: int = 0
    traces_scored: int = 0
    traces_failed: int = 0
    scores_posted: int = 0
    error_message: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = Field(default=None, alias="extra_metadata")
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class BatchScoringRunListResponse(BaseModel):
    """Paginated list of scoring runs."""

    runs: List[BatchScoringRunResponse]
    total: int


# ============================================================================
# Active Criteria Listing Schemas
# ============================================================================


class ActiveCriterionItem(BaseModel):
    """Single criterion summary for the active-criteria endpoint."""

    id: UUID
    key: str
    name: str
    rubric: str
    score_type: str
    pass_threshold: Optional[float] = None
    weight: float


class ActiveCriteriaResponse(BaseModel):
    """Active criteria for an org's current eval set."""

    organization_id: str
    eval_set_name: Optional[str] = None
    version_id: Optional[str] = None
    criteria: List[ActiveCriterionItem] = Field(default_factory=list)
