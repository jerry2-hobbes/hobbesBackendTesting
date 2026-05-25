"""Shared request/response contracts for optimization workflow planning and execution."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

# `TargetSectionRationale` is defined in `prompt_optimizer.schemas.models` so that
# the foundational schema module does not have to import from `evals`. Re-exported
# here so existing callers that import it from this contracts module keep working.
from prompt_optimizer.schemas.models import TargetSectionRationale

__all__ = [
    "DatasetGenerationConfig",
    "EvalScoreInput",
    "PlannerMessage",
    "TargetSectionRationale",
    "PromptImprovementDraftRequest",
    "OptimizationWorkflowRequest",
    "PromptImprovementDraftPlan",
    "PromptImprovementDraftResponse",
]


class DatasetGenerationConfig(BaseModel):
    """Inline dataset generation config."""

    dataset_name: str = Field(..., min_length=1)
    num_personas: int = Field(default=10, ge=1, le=50)


class EvalScoreInput(BaseModel):
    """A single rubric score passed from the frontend to seed suggestion labels."""

    name: str
    score: float


class PlannerMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1)


class PromptImprovementDraftRequest(BaseModel):
    messages: List[PlannerMessage] = Field(
        ..., min_length=1, description="Conversation history between the user and planner"
    )
    state: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Opaque planner state returned by a prior draft step",
    )
    optimization_intent: Optional[Literal["score_driven", "targeted_revision"]] = None
    base_version: Optional[int] = Field(
        default=None,
        description="Optional prompt version number to coach against. When omitted, the live (production) prompt is used.",
    )
    mode: Literal["batch_simulation", "live_traces"] = "batch_simulation"
    dataset_names: Optional[List[str]] = Field(
        default=None, description="Optional dataset names to use when running the workflow"
    )
    auto_discover_datasets: bool = Field(
        default=True,
        description="If true and no dataset_names are provided, let the workflow discover datasets",
    )
    override_since_date: Optional[datetime] = Field(
        default=None,
        description="Optional start date for live-trace optimization runs",
    )
    override_until_date: Optional[datetime] = Field(
        default=None,
        description="Optional end date for live-trace optimization runs",
    )
    max_traces: int = Field(default=500, ge=1, le=5000)
    qualification_filter: bool = Field(
        default=False,
        description="Only include traces tagged as qualified in Langfuse",
    )
    trace_quality_filter: Optional[List[str]] = Field(
        default=None,
        description="Quality tiers to include for live-trace runs",
    )
    langfuse_tags: Optional[List[str]] = Field(
        default=None,
        description="Additional Langfuse tags to include for live-trace runs",
    )
    score_threshold: float = Field(
        default=60.0,
        ge=0,
        le=100,
        description="Minimum acceptable score on a 0-100 scale before a trace is treated as needing improvement",
    )
    max_changes: int = Field(default=5, ge=1, le=20)
    pause_before_apply: bool = Field(
        default=True,
        description="Pause after generating prompt changes so the user can review/edit before applying them",
    )
    enable_ab_test: bool = True
    run_custom_evaluators: bool = True
    select_criteria_keys: Optional[List[str]] = None
    eval_scores: Optional[List[EvalScoreInput]] = Field(
        default=None,
        description="Eval rubric scores to seed the score_driven flow with suggestion labels",
    )
    # Knowledge-gap integration fields are reserved for a future planner-driven
    # KG flow. The live KG path uses the knowledge-gap router directly.
    knowledge_gap_summary_ids: Optional[List[UUID]] = None
    knowledge_gap_triggered_by_user_id: Optional[UUID] = None
    skip_baseline_scoring: bool = False
    skip_ab_test_on_apply: bool = False


class OptimizationWorkflowRequest(BaseModel):
    """Request to start an optimization workflow."""

    optimization_intent: Optional[Literal["score_driven", "targeted_revision"]] = None
    base_version: Optional[int] = Field(
        default=None,
        description="Optional prompt version number to use as the base. When omitted, the live (production) prompt is used.",
    )
    mode: Literal["batch_simulation", "live_traces"] = "batch_simulation"
    dataset_names: Optional[List[str]] = Field(
        default=None, description="Langfuse dataset names to run against"
    )
    auto_discover_datasets: bool = False
    generate_dataset: Optional[DatasetGenerationConfig] = Field(
        default=None, description="Inline dataset generation config"
    )
    override_since_date: Optional[datetime] = Field(
        default=None, description="Advanced: override CDC watermark start"
    )
    override_until_date: Optional[datetime] = Field(
        default=None, description="Advanced: override CDC watermark end"
    )
    max_traces: int = Field(default=500, ge=1, le=5000)
    qualification_filter: bool = Field(
        default=False,
        description="Only include traces tagged 'qualification:qualified' in Langfuse",
    )
    trace_quality_filter: Optional[List[str]] = Field(
        default=None,
        description=(
            "Quality tiers to include (e.g. ['golden', 'silver']). "
            "Maps to Langfuse tags 'trace_quality:<tier>'. None = no filter."
        ),
    )
    langfuse_tags: Optional[List[str]] = Field(
        default=None,
        description=(
            "Additional raw Langfuse tags for server-side trace filtering "
            "(e.g. ['team:sales', 'region:us']). Combined with qualification/quality tags."
        ),
    )
    experiment_name: Optional[str] = Field(
        default=None, description="Base experiment name (auto-generated if omitted)"
    )
    use_single_shot: bool = Field(default=False, description="Use single-shot generation")
    run_custom_evaluators: bool = Field(
        default=True, description="Run custom evaluator criteria for scoring"
    )
    score_threshold: float = Field(
        default=60.0,
        ge=0,
        le=100,
        description="Minimum acceptable score on a 0-100 scale before a trace is treated as needing improvement",
    )
    max_changes: int = Field(default=5, ge=1, le=20, description="Max prompt changes")
    pause_before_apply: bool = Field(
        default=True,
        description="Pause after generating prompt changes so the user can review/edit before applying them",
    )
    enable_ab_test: bool = Field(
        default=True,
        description="Run A/B test after generating the new prompt.",
    )
    select_criteria_keys: Optional[List[str]] = Field(
        default=None,
        description="Limit custom-eval preflight to these criterion keys.",
    )
    improvement_request: Optional[str] = Field(
        default=None,
        description="User-facing summary of the prompt improvement request driving this run.",
    )
    verbatim_content: Optional[str] = Field(
        default=None,
        max_length=4000,
        description="Exact wording provided by the user to use in the prompt (e.g. a specific opening line or greeting). Preserved verbatim from the user's input.",
    )
    improvement_focus_summary: Optional[str] = Field(
        default=None,
        description="User-facing summary of what this run should focus on improving.",
    )
    unchanged_areas_summary: Optional[str] = Field(
        default=None,
        description="User-facing summary of the areas that should remain unchanged.",
    )
    target_policy_prompt_names: Optional[List[str]] = Field(
        default=None,
        description="Internal canonical prompt-section names the optimizer is allowed to edit.",
    )
    requested_change_style: Optional[
        Literal["modify_existing", "add_subsection", "remove_conflict", "update_fact", "flexible"]
    ] = Field(
        default=None,
        description="Preferred structure of the requested change, if known.",
    )
    planner_reasoning_summary: Optional[str] = Field(
        default=None,
        description="Short rationale from the planner describing why these sections and change style were selected.",
    )
    must_preserve: Optional[List[str]] = Field(
        default=None,
        description="Specific constraints or areas that must remain unchanged during this run.",
    )
    target_section_rationales: Optional[List[TargetSectionRationale]] = Field(
        default=None,
        description="Planner-selected editable target sections with rationale and confidence.",
    )
    run_knowledge_gap_analysis: bool = Field(
        default=False,
        description=(
            "When true, the workflow triggers a knowledge-gap analysis run "
            "on the simulated traces in parallel with the optimizer after "
            "the polling_scores step."
        ),
    )
    knowledge_gap_summary_ids: Optional[List[UUID]] = Field(
        default=None,
        description="Stable KnowledgeGapSummary ids this run is targeting. When set, the "
        "request switches to the KG auto-apply flow (no awaiting_review, no A/B test).",
    )
    knowledge_gap_triggered_by_user_id: Optional[UUID] = Field(
        default=None,
        description="Server-populated attribution of the user who triggered the KG flow. "
        "Required when knowledge_gap_summary_ids is set; external callers cannot set it directly.",
    )
    skip_baseline_scoring: bool = Field(
        default=False,
        description="Skip generating_dataset / selecting_datasets / running_experiments / "
        "polling_scores. Used by the KG flow since the gap is its own evidence.",
    )
    skip_ab_test_on_apply: bool = Field(
        default=False,
        description="Skip A/B validation during apply (implied by enable_ab_test=False; "
        "mirrored explicitly for clarity in KG-initiated runs).",
    )

    @model_validator(mode="after")
    def _validate_mode_fields(self):
        if self.knowledge_gap_summary_ids:
            if self.knowledge_gap_triggered_by_user_id is None:
                raise ValueError(
                    "knowledge_gap_summary_ids requires knowledge_gap_triggered_by_user_id "
                    "(server-populated by the KG endpoint)."
                )
            self.skip_baseline_scoring = True
            self.skip_ab_test_on_apply = True
            self.pause_before_apply = False
            self.enable_ab_test = False
            if self.optimization_intent is None:
                self.optimization_intent = "targeted_revision"
        elif self.skip_baseline_scoring:
            raise ValueError(
                "skip_baseline_scoring is reserved for the KG-triggered flow; "
                "set knowledge_gap_summary_ids to enable it."
            )

        if self.mode == "batch_simulation" and not self.skip_baseline_scoring:
            has_datasets = self.dataset_names and len(self.dataset_names) > 0
            if not has_datasets and not self.auto_discover_datasets and not self.generate_dataset:
                raise ValueError(
                    "batch_simulation mode requires dataset_names, auto_discover_datasets, or generate_dataset"
                )
        return self


class PromptImprovementDraftPlan(BaseModel):
    request_summary: str
    verbatim_content: Optional[str] = None
    focus_summary: str
    unchanged_summary: str
    target_areas: List[str] = Field(default_factory=list)
    reasoning_summary: Optional[str] = None
    must_preserve: List[str] = Field(default_factory=list)
    target_section_rationales: List[TargetSectionRationale] = Field(default_factory=list)
    workflow_request: OptimizationWorkflowRequest


class PromptImprovementDraftResponse(BaseModel):
    status: Literal["clarifying", "ready", "out_of_scope", "error"]
    assistant_message: str
    state: Dict[str, Any]
    draft_plan: Optional[PromptImprovementDraftPlan] = None
    suggestion_labels: Optional[List[str]] = Field(
        default=None,
        description="Short action-oriented labels for suggestion pills (score_driven flow)",
    )
