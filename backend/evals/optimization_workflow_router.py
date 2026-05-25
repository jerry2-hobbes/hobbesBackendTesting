"""
Optimization Workflow Router.

Provides endpoints to trigger, poll, and list optimization workflows.
The batch (EvalSimulationBatch) serves as the workflow anchor — its status
tracks workflow progress, and the status endpoint JOINs across
batch → optimization_runs → ab_test_runs.
"""

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import make_transient

from auth.dependencies import get_auth_service
from auth.session_dependency import get_session
from auth.schemas import UserResponse
from evals.optimization_workflow_contracts import (
    OptimizationWorkflowRequest,
    PromptImprovementDraftRequest,
    PromptImprovementDraftPlan,
    PromptImprovementDraftResponse,
)
from evals.schemas import EvaluatorBuilderRequest, EvaluatorGenerateAndCreateRequest
from services.temporary_attachment_context_service import (
    MAX_FILES_PER_MESSAGE,
    TemporaryAttachmentContextService,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/evals/optimization-workflows",
    tags=["Optimization Workflows"],
)
_workflow_bearer = HTTPBearer(auto_error=False)


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

async def _get_workflow_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_workflow_bearer),
    auth_service=Depends(get_auth_service),
) -> UserResponse | None:
    if not credentials:
        if os.getenv("EVALS_ALLOW_UNAUTH", "false").lower() == "true":
            return None
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = credentials.credentials
    session_info = await auth_service.validate_session_token(token)
    if not session_info:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return await auth_service.get_current_user(token)


def _check_auth(user: UserResponse | None):
    if user is None and os.getenv("EVALS_ALLOW_UNAUTH", "false").lower() != "true":
        raise HTTPException(status_code=401, detail="Unauthorized")


def _check_org_access(user: UserResponse | None, organization_id: str):
    """Enforce org membership for org-scoped workflow operations."""
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization access cannot be verified without authentication",
        )
    from auth.dependencies import ensure_user_org_access
    ensure_user_org_access(user, organization_id)


def _normalize_score_threshold(score_threshold: float) -> float:
    """Convert user-facing 0-100 thresholds into internal 0-1 scale."""
    return max(0.0, min(float(score_threshold) / 100.0, 1.0))


def _truncate_section_excerpt(content: str, max_chars: int = 220) -> str:
    lines = []
    for raw_line in (content or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        lines.append(line)
    excerpt = " ".join(lines)
    if len(excerpt) <= max_chars:
        return excerpt
    return excerpt[: max_chars - 3].rstrip() + "..."


def _build_editable_section_catalog(prompt_sections: list[Any]) -> list[dict[str, Any]]:
    from services.prompt_section_policy import get_section_policy

    catalog_by_policy: dict[str, dict[str, Any]] = {}

    for section in prompt_sections:
        policy_name = getattr(section, "policy_prompt_name", None)
        edit_mode = getattr(section, "edit_mode", None)
        if not policy_name or edit_mode == "none":
            continue

        editable_line_start = getattr(section, "editable_line_start", None)
        line_start = getattr(section, "line_start", 0)
        heading_level = getattr(section, "heading_level", 99)
        rank = (
            0 if editable_line_start and line_start == editable_line_start else 1,
            heading_level,
            line_start,
        )
        current = catalog_by_policy.get(policy_name)
        if current and rank >= current["_rank"]:
            continue

        policy = get_section_policy(policy_name)
        catalog_by_policy[policy_name] = {
            "policy_prompt_name": policy_name,
            "section_header": getattr(section, "policy_anchor_header", None) or getattr(section, "header", ""),
            "section_name": getattr(section, "policy_anchor_name", None) or getattr(section, "name", ""),
            "section_type": getattr(section, "section_type", None),
            "edit_mode": edit_mode,
            "editable_notes": getattr(section, "editable_notes", None),
            "intent": getattr(policy, "locked_intent", None),
            "excerpt": _truncate_section_excerpt(getattr(section, "content", "") or ""),
            "_rank": rank,
            "_line_start": getattr(section, "policy_anchor_line_start", None) or line_start,
        }

    ordered_entries = sorted(
        catalog_by_policy.values(),
        key=lambda entry: (entry["_line_start"], entry["policy_prompt_name"]),
    )
    return [
        {key: value for key, value in entry.items() if not key.startswith("_")}
        for entry in ordered_entries
    ]


class EvaluatorComparison(BaseModel):
    evaluator_name: str
    production_avg: float
    staging_avg: float
    delta: float
    delta_pct: float


class ABTestSummary(BaseModel):
    """Structured A/B test results for display."""
    ab_test_id: Optional[str] = None
    result: Optional[str] = None  # passed | failed | inconclusive
    production_version: Optional[str] = None
    staging_version: Optional[str] = None
    production_overall_avg: Optional[float] = None
    staging_overall_avg: Optional[float] = None
    per_evaluator: List[EvaluatorComparison] = []


class BaselineScoreSummary(BaseModel):
    score_averages: Dict[str, Optional[float]] = Field(default_factory=dict)
    total_items: Optional[int] = None
    scored_items: Optional[int] = None
    trace_count: Optional[int] = None
    low_score_count: Optional[int] = None


class FailurePatternSummary(BaseModel):
    pattern_id: str
    pattern_name: str
    description: str
    evaluators_affected: List[str] = Field(default_factory=list)
    severity: Optional[str] = None
    example_reasoning: List[str] = Field(default_factory=list)


class PromptChangeSummary(BaseModel):
    change_id: str
    action: str
    section_name: str
    rationale: str
    original_text: Optional[str] = None
    new_text: Optional[str] = None


class PromptDiffEntrySummary(BaseModel):
    line_number: int
    change_type: str
    original_line: Optional[str] = None
    new_line: Optional[str] = None


class ReviewArtifacts(BaseModel):
    feedback_summary: Optional[str] = None
    conversational_summary: Optional[str] = None
    failure_patterns: List[FailurePatternSummary] = Field(default_factory=list)
    changes_summary: Optional[str] = None
    correction_warnings: List[str] = Field(default_factory=list)
    proposed_changes: List[PromptChangeSummary] = Field(default_factory=list)
    diff_summary: Optional[str] = None
    diff_entries: List[PromptDiffEntrySummary] = Field(default_factory=list)
    original_prompt: Optional[str] = None
    updated_prompt: Optional[str] = None
    original_prompt_version: Optional[str] = None


class OptimizationWorkflowStatusResponse(BaseModel):
    """Unified status response — JOINs batch + optimization_run + ab_test."""

    batch_id: str
    organization_id: str
    status: str
    dataset_names: List[str] = []

    # From optimization_runs (via batch.optimization_run_id)
    optimization_run_id: Optional[str] = None
    prompt_name: Optional[str] = None
    new_prompt_version: Optional[str] = None
    diff_summary: Optional[str] = None

    # From ab_test_runs (via optimization_run_id)
    ab_test_summary: Optional[ABTestSummary] = None

    # From batch
    aggregate_metrics: Optional[Dict[str, Any]] = None
    workflow_config: Optional[Dict[str, Any]] = None
    baseline_scores: Optional[BaselineScoreSummary] = None
    post_change_scores: Optional[BaselineScoreSummary] = None
    review_artifacts: Optional[ReviewArtifacts] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    error: Optional[str] = None

    # Knowledge-gap analysis triggered by this workflow (source_type="simulated",
    # source_batch_id=batch.id). Populated only if a KG run row exists for this
    # batch — absent when the auto-trigger feature flag is off or the org has
    # no KG schedule. Status is normalised to running|completed|failed so the
    # frontend doesn't depend on the internal KG run state machine.
    knowledge_gap_run_id: Optional[str] = None
    knowledge_gap_status: Optional[str] = None
    knowledge_gap_findings_count: Optional[int] = None


class OptimizationWorkflowStartResponse(BaseModel):
    """Response when triggering a workflow."""

    batch_id: str
    status: str
    message: str


class ApplyReviewedPromptRequest(BaseModel):
    updated_prompt: Optional[str] = Field(
        default=None,
        description="Optional user-edited prompt text to apply instead of the generated preview.",
    )
    summary: Optional[str] = Field(
        default=None,
        description="Optional short one-line summary override for the created prompt version.",
    )
    full_summary: Optional[str] = Field(
        default=None,
        description="Optional longer explanation override for the created prompt version.",
    )
    action: Optional[Literal["save", "run_scores", "run_ab_test"]] = Field(
        default=None,
        description=(
            "Optional explicit action for review flows. "
            "'save' uploads the reviewed prompt, 'run_scores' runs simulations and scores only, "
            "and 'run_ab_test' uploads then runs A/B validation."
        ),
    )
    enable_ab_test: Optional[bool] = Field(
        default=None,
        description="Override whether to run A/B validation after uploading the reviewed prompt.",
    )

    @model_validator(mode="after")
    def _validate_action(self):
        if self.action == "run_scores" and self.enable_ab_test is True:
            raise ValueError("run_scores action cannot enable A/B validation")
        if self.action == "save" and self.enable_ab_test is True:
            raise ValueError("save action cannot enable A/B validation")
        if self.action == "run_ab_test" and self.enable_ab_test is False:
            raise ValueError("run_ab_test action cannot disable A/B validation")
        if self.updated_prompt is not None and not self.updated_prompt.strip():
            raise ValueError("updated_prompt must not be blank when provided")
        if self.summary is not None and not self.summary.strip():
            raise ValueError("summary must not be blank when provided")
        if self.full_summary is not None and not self.full_summary.strip():
            raise ValueError("full_summary must not be blank when provided")
        return self


# ---------------------------------------------------------------------------
# Background task wrapper
# ---------------------------------------------------------------------------

async def _run_workflow_background(
    organization_id: str,
    config_dict: dict,
    user_id: str | None,
    batch_id: str | None = None,
):
    """
    Background task that creates its own DB session and runs the workflow.
    """
    from db.database_service import database_service

    await database_service._ensure_connected()
    session_factory = database_service.database.get_session_factory()
    session = session_factory()

    try:
        from .optimization_workflow_service import (
            ConcurrencyConflictError,
            WorkflowCancelledError,
            run_workflow,
        )

        await run_workflow(
            session=session,
            organization_id=organization_id,
            config=config_dict,
            user_id=user_id,
            batch_id=batch_id,
        )
        # run_workflow commits at each step internally; no outer commit needed.
    except ConcurrencyConflictError as e:
        # Another workflow is already running — not a crash, just a rejected duplicate.
        # The service's own error handler already marked the batch as failed; only warn here.
        logger.warning(
            "Workflow blocked by concurrency guard for org %s (batch=%s): %s",
            organization_id, batch_id, e,
        )
    except WorkflowCancelledError:
        # The workflow detected it was cancelled externally — clean exit.
        logger.info(
            "Background workflow for org %s (batch=%s) exited: cancelled",
            organization_id, batch_id,
        )
    except Exception as e:
        logger.error(
            f"Background workflow failed for org {organization_id}: {e}",
            exc_info=True,
        )
        # Attempt to mark the batch as failed so it doesn't stay stuck in an
        # intermediate state.  The run_workflow inner handler rolls back and
        # marks the batch itself, but if *that* also fails we clean up here.
        if batch_id:
            try:
                from db.models.eval_dataset import EvalSimulationBatch
                from .optimization_workflow_service import _TERMINAL_STATUSES

                safe_session = session_factory()
                result = await safe_session.execute(
                    select(EvalSimulationBatch).where(
                        EvalSimulationBatch.id == batch_id
                    )
                )
                batch = result.scalar_one_or_none()
                if batch and batch.status not in _TERMINAL_STATUSES:
                    batch.status = "failed"
                    batch.aggregate_metrics = {
                        **(batch.aggregate_metrics or {}),
                        "workflow_error": str(e),
                    }
                    await safe_session.commit()
                await safe_session.close()
            except Exception:
                logger.error("Failed to mark batch %s as failed", batch_id)
    finally:
        await session.close()


async def _load_prompt_for_org(
    org_id: str, version: int | None = None,
) -> tuple[str, str]:
    """Load the active org prompt text and name, raising on failure.

    Args:
        org_id: Organization ID.
        version: Optional specific prompt version number. When provided, that
                 exact version is fetched from Langfuse instead of the
                 production label.
    """
    import asyncio
    from .batch_eval_service import load_org_prompt

    prompt_text, _, prompt_name = await asyncio.to_thread(
        load_org_prompt, org_id, "production", version,
    )
    if not prompt_text:
        from evaluators.sync_sales_agent_loader import (
            get_sales_agent_by_org,
            build_prompt_for_agent,
        )

        agents = await asyncio.to_thread(get_sales_agent_by_org, org_id)
        if not agents:
            raise HTTPException(
                status_code=404, detail="No sales agent / prompt found for organization"
            )
        agent = agents[0]
        prompt_text, _ = await asyncio.to_thread(
            build_prompt_for_agent, agent["id"], use_langfuse=True
        )
        prompt_name = f"org-prompt-{org_id[:8]}"

    if not prompt_text:
        raise HTTPException(
            status_code=500, detail="Failed to load prompt for organization"
        )

    return prompt_text, prompt_name


async def _queue_workflow_batch(
    *,
    session: AsyncSession,
    background_tasks: BackgroundTasks,
    org_id: str,
    request: OptimizationWorkflowRequest,
    current_user: UserResponse | None,
    initial_status: str = "pending",
    message: str = "Workflow started. Poll status at GET /{org_id}/workflows/{batch_id}",
    internal_overrides: Optional[Dict[str, Any]] = None,
) -> OptimizationWorkflowStartResponse:
    from db.models.eval_dataset import EvalSimulationBatch
    from evals.concurrency_utils import acquire_org_advisory_lock
    from .optimization_workflow_service import (
        _STALE_RUN_MINUTES,
        _TERMINAL_STATUSES,
        _USER_PAUSED_STATUSES,
    )

    await acquire_org_advisory_lock(session, "opt_workflow", org_id)

    now = datetime.now(timezone.utc)
    stale_cutoff = now - timedelta(minutes=_STALE_RUN_MINUTES)
    all_active_result = await session.execute(
        select(EvalSimulationBatch).where(
            EvalSimulationBatch.organization_id == org_id,
            EvalSimulationBatch.workflow_config.isnot(None),
            EvalSimulationBatch.status.notin_(_TERMINAL_STATUSES),
        )
    )
    all_active = all_active_result.scalars().all()

    # Two-pass approach: first classify batches, then apply changes.
    # This avoids cancelling paused batches when a fresh active batch
    # would block the new workflow anyway.
    has_fresh_active = False
    stale_batches = []
    paused_batches = []
    dirty = False

    for batch in all_active:
        reference_time = batch.updated_at or batch.created_at
        if reference_time is not None and reference_time.tzinfo is None:
            reference_time = reference_time.replace(tzinfo=timezone.utc)
        is_fresh = reference_time is not None and reference_time > stale_cutoff

        if batch.status in _USER_PAUSED_STATUSES:
            paused_batches.append(batch)
            continue

        if is_fresh:
            has_fresh_active = True
            continue

        stale_batches.append(batch)

    # Always clean up stale batches (they crashed/hung).
    for batch in stale_batches:
        batch.status = "failed"
        batch.aggregate_metrics = {
            **(batch.aggregate_metrics or {}),
            "workflow_error": "Stale run forcefully terminated on new workflow start",
        }
        logger.warning(
            "queue_workflow_batch: marked stale batch %s as failed for org %s",
            batch.id,
            org_id,
        )
        dirty = True

    if has_fresh_active:
        # A non-paused workflow is actively processing — block the new start.
        # Do NOT cancel paused batches since the new workflow won't proceed.
        if dirty:
            await session.commit()
        raise HTTPException(409, "An active workflow is already running for this organization")

    # No fresh active batch blocking us — auto-cancel any paused batches
    # so the new workflow can proceed.
    for batch in paused_batches:
        previous_status = batch.status
        batch.status = "cancelled"
        batch.aggregate_metrics = {
            **(batch.aggregate_metrics or {}),
            "workflow_error": "Superseded by a new workflow start",
        }
        logger.info(
            "queue_workflow_batch: auto-cancelled paused batch %s (was %s) for org %s",
            batch.id,
            previous_status,
            org_id,
        )
        dirty = True

    # Persist stale/paused cleanup in its own commit so the retry loop
    # below (for the new batch INSERT) cannot lose these mutations on
    # rollback.
    if dirty:
        await session.commit()

    prompt_text, prompt_name = await _load_prompt_for_org(
        org_id, version=request.base_version,
    )

    config_dict = request.model_dump()
    for dt_field in ("override_since_date", "override_until_date"):
        if config_dict.get(dt_field):
            config_dict[dt_field] = config_dict[dt_field].isoformat()
    # UUIDs are not JSON-serializable; stringify KG fields before the JSON column write.
    kg_ids = config_dict.get("knowledge_gap_summary_ids")
    if kg_ids:
        config_dict["knowledge_gap_summary_ids"] = [str(sid) for sid in kg_ids]
    triggered_by = config_dict.get("knowledge_gap_triggered_by_user_id")
    if triggered_by is not None:
        config_dict["knowledge_gap_triggered_by_user_id"] = str(triggered_by)
    config_dict.setdefault("max_turns", 18)
    config_dict.setdefault("max_concurrency", 8)
    config_dict.setdefault("max_wait_seconds", 300)
    config_dict["score_threshold"] = request.score_threshold
    config_dict["_normalized_score_threshold"] = _normalize_score_threshold(request.score_threshold)
    config_dict["_prompt_text"] = prompt_text
    config_dict["_prompt_name"] = prompt_name
    if internal_overrides:
        config_dict.update(internal_overrides)

    user_id = str(current_user.id) if current_user else None
    persisted_internal_keys = {"_entrypoint"}
    config_for_db = {
        k: v
        for k, v in config_dict.items()
        if not k.startswith("_") or k in persisted_internal_keys
    }
    experiment_name = request.experiment_name or (
        f"workflow-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    )
    dataset_names = request.dataset_names or []

    batch = EvalSimulationBatch(
        organization_id=org_id,
        name=f"workflow-{experiment_name}",
        prompt_name=prompt_name,
        dataset_names=dataset_names,
        status=initial_status,
        workflow_config=config_for_db,
        prompt_text=prompt_text,
        created_by_user_id=user_id,
    )
    session.add(batch)

    # Retry once on transient asyncpg connection errors (e.g. Supavisor
    # dropping an idle connection or the asyncpg protocol race in #240)
    # so the Step Function dispatch that follows is not silently skipped.
    from db.utils import is_transient_connection_error

    for _attempt in range(2):
        try:
            await session.commit()
            break
        except Exception as exc:
            if _attempt == 0 and is_transient_connection_error(exc):
                logger.warning(
                    "Transient DB error persisting workflow batch for org %s, "
                    "retrying with fresh connection: %s",
                    org_id, exc,
                )
                # Detach the batch so it survives the rollback that follows.
                make_transient(batch)
                batch.id = None  # let the DB assign a new PK on retry
                try:
                    await session.rollback()
                except Exception:
                    pass
                session.add(batch)
                continue
            raise

    await session.refresh(batch)
    batch_id = str(batch.id)

    await _dispatch_workflow(
        background_tasks=background_tasks,
        org_id=org_id,
        config_dict=config_dict,
        user_id=user_id,
        batch_id=batch_id,
        batch=batch,
        session=session,
    )

    return OptimizationWorkflowStartResponse(
        batch_id=batch_id,
        status=initial_status,
        message=message,
    )


def _public_workflow_config(config: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not config:
        return config
    public_config = dict(config)
    public_config.pop("_review_artifacts", None)
    public_config.pop("_approved_prompt_text", None)
    public_config.pop("_approved_summary", None)
    public_config.pop("_approved_full_summary", None)
    public_config.pop("_post_review_action", None)
    public_config.pop("_entrypoint", None)
    public_config.pop("_sfn_execution_arn", None)
    return public_config


def _baseline_scores_from_sources(
    aggregate_metrics: Optional[Dict[str, Any]],
    run_data: Optional[Dict[str, Any]],
) -> Optional[BaselineScoreSummary]:
    if aggregate_metrics and isinstance(aggregate_metrics, dict):
        score_averages = aggregate_metrics.get("score_averages")
        if isinstance(score_averages, dict) and score_averages:
            return BaselineScoreSummary(
                score_averages={
                    str(name): (float(value) if value is not None else None)
                    for name, value in score_averages.items()
                },
                total_items=aggregate_metrics.get("total_items"),
                scored_items=aggregate_metrics.get("scored_items"),
            )

    if run_data:
        evaluator_stats = run_data.get("evaluators_analyzed") or {}
        if isinstance(evaluator_stats, dict) and evaluator_stats:
            averages: Dict[str, Optional[float]] = {}
            for name, stats in evaluator_stats.items():
                if isinstance(stats, dict):
                    avg = stats.get("avg")
                    averages[str(name)] = float(avg) if avg is not None else None
            if averages:
                return BaselineScoreSummary(
                    score_averages=averages,
                    trace_count=run_data.get("trace_count"),
                    low_score_count=run_data.get("low_score_count"),
                )
    return None


def _post_change_scores_from_sources(
    aggregate_metrics: Optional[Dict[str, Any]],
) -> Optional[BaselineScoreSummary]:
    if not aggregate_metrics or not isinstance(aggregate_metrics, dict):
        return None

    nested_scores = aggregate_metrics.get("post_change_scores")
    if not isinstance(nested_scores, dict):
        return None

    score_averages = nested_scores.get("score_averages")
    if not isinstance(score_averages, dict) or not score_averages:
        return None

    return BaselineScoreSummary(
        score_averages={
            str(name): (float(value) if value is not None else None)
            for name, value in score_averages.items()
        },
        total_items=nested_scores.get("total_items"),
        scored_items=nested_scores.get("scored_items"),
    )


def _review_artifacts_from_sources(
    workflow_config: Optional[Dict[str, Any]],
    run_data: Optional[Dict[str, Any]],
) -> Optional[ReviewArtifacts]:
    def _normalize_json_list(value: Any) -> list[dict[str, Any]]:
        if value is None:
            return []
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except Exception:
                return []
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        return []

    preview = {}
    if workflow_config and isinstance(workflow_config, dict):
        preview = workflow_config.get("_review_artifacts") or {}
    if not preview and not run_data:
        return None

    failure_patterns = preview.get("failure_patterns")
    if not failure_patterns and run_data:
        failure_patterns = run_data.get("failure_patterns") or []

    proposed_changes = preview.get("proposed_changes")
    if not proposed_changes and run_data:
        proposed_changes = run_data.get("changes_proposed") or []

    diff_summary = preview.get("diff_summary")
    if not diff_summary and run_data:
        diff_summary = run_data.get("prompt_diff")

    feedback_summary = preview.get("feedback_summary")
    changes_summary = preview.get("changes_summary")
    if not changes_summary and run_data:
        changes_summary = run_data.get("changes_summary")
    correction_warnings = preview.get("correction_warnings") or []

    if not any([
        failure_patterns,
        proposed_changes,
        feedback_summary,
        changes_summary,
        correction_warnings,
        diff_summary,
        preview.get("updated_prompt"),
    ]):
        return None

    return ReviewArtifacts(
        feedback_summary=feedback_summary,
        conversational_summary=preview.get("conversational_summary"),
        failure_patterns=[
            FailurePatternSummary.model_validate(item)
            for item in _normalize_json_list(failure_patterns)
        ],
        changes_summary=changes_summary,
        correction_warnings=[str(item) for item in correction_warnings if item],
        proposed_changes=[
            PromptChangeSummary.model_validate(item)
            for item in _normalize_json_list(proposed_changes)
        ],
        diff_summary=diff_summary,
        diff_entries=[
            PromptDiffEntrySummary.model_validate(item)
            for item in _normalize_json_list(preview.get("diff_entries"))
        ],
        original_prompt=preview.get("original_prompt"),
        updated_prompt=preview.get("updated_prompt"),
        original_prompt_version=preview.get("original_prompt_version"),
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/{org_id}/prompt-improvements/draft",
    response_model=PromptImprovementDraftResponse,
)
async def draft_prompt_improvement(
    org_id: str,
    request: PromptImprovementDraftRequest,
    current_user: UserResponse | None = Depends(_get_workflow_user),
):
    """
    Conversationally draft a prompt-improvement workflow request.

    This is a stateless planner step. The client resubmits message history plus
    the opaque planner state until the planner responds with status=ready.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from prompt_optimizer.services.prompt_service import PromptService
    from .prompt_improvement_planner import PromptImprovementPlanner

    prompt_text, _ = await _load_prompt_for_org(org_id, version=request.base_version)
    prompt_sections = PromptService().parse_sections(prompt_text)
    editable_section_catalog = _build_editable_section_catalog(prompt_sections)
    available_policy_prompt_names = [
        entry["policy_prompt_name"]
        for entry in editable_section_catalog
    ]

    planner = PromptImprovementPlanner()
    eval_scores_dicts = (
        [s.model_dump() for s in request.eval_scores]
        if request.eval_scores
        else None
    )
    result = await planner.plan(
        messages=[message.model_dump() for message in request.messages],
        prior_state=request.state,
        available_policy_prompt_names=available_policy_prompt_names,
        editable_section_catalog=editable_section_catalog,
        optimization_intent=request.optimization_intent,
        eval_scores=eval_scores_dicts,
        mode=request.mode,
        dataset_names=request.dataset_names,
        auto_discover_datasets=request.auto_discover_datasets,
        override_since_date=request.override_since_date,
        override_until_date=request.override_until_date,
        max_traces=request.max_traces,
        qualification_filter=request.qualification_filter,
        trace_quality_filter=request.trace_quality_filter,
        langfuse_tags=request.langfuse_tags,
        score_threshold=request.score_threshold,
        max_changes=request.max_changes,
        pause_before_apply=request.pause_before_apply,
        enable_ab_test=request.enable_ab_test,
        run_custom_evaluators=request.run_custom_evaluators,
        select_criteria_keys=request.select_criteria_keys,
    )

    return PromptImprovementDraftResponse.model_validate(result)


@router.post(
    "/{org_id}/prompt-improvements/draft-with-attachments",
    response_model=PromptImprovementDraftResponse,
)
async def draft_prompt_improvement_with_attachments(
    org_id: str,
    request: Request,
    current_user: UserResponse | None = Depends(_get_workflow_user),
):
    """
    Conversationally draft a prompt-improvement workflow request with temporary attachments.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    form = await request.form(max_files=MAX_FILES_PER_MESSAGE + 1, max_fields=4)
    attachment_bundle = None
    try:
        payload_raw = form.get("payload")
        if not isinstance(payload_raw, str) or not payload_raw.strip():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "missing_payload",
                    "message": "Multipart draft requests must include a payload field.",
                },
            )

        try:
            payload = json.loads(payload_raw)
            draft_request = PromptImprovementDraftRequest.model_validate(payload)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "invalid_payload",
                    "message": "The draft request payload is invalid.",
                },
            ) from exc

        files = [
            item
            for item in form.getlist("attachments")
            if hasattr(item, "read") and hasattr(item, "filename")
        ]
        attachment_bundle = await TemporaryAttachmentContextService().build_bundle(files)

        from prompt_optimizer.services.prompt_service import PromptService
        from .prompt_improvement_planner import PromptImprovementPlanner

        prompt_text, _ = await _load_prompt_for_org(org_id, version=draft_request.base_version)
        prompt_sections = PromptService().parse_sections(prompt_text)
        editable_section_catalog = _build_editable_section_catalog(prompt_sections)
        available_policy_prompt_names = [
            entry["policy_prompt_name"]
            for entry in editable_section_catalog
        ]

        planner = PromptImprovementPlanner()
        eval_scores_dicts = (
            [s.model_dump() for s in draft_request.eval_scores]
            if draft_request.eval_scores
            else None
        )
        result = await planner.plan(
            messages=[message.model_dump() for message in draft_request.messages],
            prior_state=draft_request.state,
            available_policy_prompt_names=available_policy_prompt_names,
            editable_section_catalog=editable_section_catalog,
            optimization_intent=draft_request.optimization_intent,
            eval_scores=eval_scores_dicts,
            mode=draft_request.mode,
            dataset_names=draft_request.dataset_names,
            auto_discover_datasets=draft_request.auto_discover_datasets,
            override_since_date=draft_request.override_since_date,
            override_until_date=draft_request.override_until_date,
            max_traces=draft_request.max_traces,
            qualification_filter=draft_request.qualification_filter,
            trace_quality_filter=draft_request.trace_quality_filter,
            langfuse_tags=draft_request.langfuse_tags,
            score_threshold=draft_request.score_threshold,
            max_changes=draft_request.max_changes,
            pause_before_apply=draft_request.pause_before_apply,
            enable_ab_test=draft_request.enable_ab_test,
            run_custom_evaluators=draft_request.run_custom_evaluators,
            select_criteria_keys=draft_request.select_criteria_keys,
            temporary_attachments=attachment_bundle,
        )

        return PromptImprovementDraftResponse.model_validate(result)
    finally:
        if attachment_bundle is not None:
            await attachment_bundle.release_capacity()
        await form.close()


@router.post(
    "/{org_id}/prompt-improvements/generate-changes",
    response_model=OptimizationWorkflowStartResponse,
)
async def generate_prompt_changes(
    org_id: str,
    request: OptimizationWorkflowRequest,
    background_tasks: BackgroundTasks,
    current_user: UserResponse | None = Depends(_get_workflow_user),
    session: AsyncSession = Depends(get_session),
):
    """
    Start the targeted-revision preview flow that generates prompt changes first
    and pauses at review before any simulations, scoring, or A/B validation.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    if request.optimization_intent != "targeted_revision":
        raise HTTPException(
            status_code=400,
            detail="generate-changes only supports optimization_intent='targeted_revision'",
        )

    logger.info(
        "Starting generate-changes workflow for org %s: dataset_names=%s auto_discover_datasets=%s",
        org_id,
        request.dataset_names or [],
        request.auto_discover_datasets,
    )

    return await _queue_workflow_batch(
        session=session,
        background_tasks=background_tasks,
        org_id=org_id,
        request=request,
        current_user=current_user,
        initial_status="generating_changes",
        message="Prompt change generation started. Poll status at GET /{org_id}/workflows/{batch_id}",
        internal_overrides={"_entrypoint": "generate_changes"},
    )


@router.post("/{org_id}/start", response_model=OptimizationWorkflowStartResponse)
async def start_workflow(
    org_id: str,
    request: OptimizationWorkflowRequest,
    background_tasks: BackgroundTasks,
    current_user: UserResponse | None = Depends(_get_workflow_user),
    session: AsyncSession = Depends(get_session),
):
    """
    Trigger a full optimization workflow in the background.

    Creates a batch, runs experiments, scores, optimizes, and A/B tests.
    Returns immediately with a batch_id for polling.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    logger.info(
        "Starting optimization workflow for org %s: mode=%s dataset_names=%s "
        "auto_discover_datasets=%s pause_before_apply=%s",
        org_id,
        request.mode,
        request.dataset_names or [],
        request.auto_discover_datasets,
        request.pause_before_apply,
    )
    return await _queue_workflow_batch(
        session=session,
        background_tasks=background_tasks,
        org_id=org_id,
        request=request,
        current_user=current_user,
        initial_status="pending",
        message="Workflow started. Poll status at GET /{org_id}/workflows/{batch_id}",
    )


@router.get(
    "/{org_id}/workflows/{batch_id}",
    response_model=OptimizationWorkflowStatusResponse,
)
async def get_workflow_status(
    org_id: str,
    batch_id: str,
    current_user: UserResponse | None = Depends(_get_workflow_user),
    session: AsyncSession = Depends(get_session),
):
    """
    Get unified workflow status by JOINing batch, optimization_run, and ab_test.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from db.models.eval_dataset import EvalSimulationBatch

    result = await session.execute(
        select(EvalSimulationBatch).where(
            EvalSimulationBatch.id == batch_id,
            EvalSimulationBatch.organization_id == org_id,
        )
    )
    batch = result.scalar_one_or_none()
    if not batch:
        raise HTTPException(status_code=404, detail="Workflow batch not found")

    # Build base response from batch
    response = OptimizationWorkflowStatusResponse(
        batch_id=str(batch.id),
        organization_id=str(batch.organization_id),
        status=batch.status,
        dataset_names=batch.dataset_names or [],
        aggregate_metrics=batch.aggregate_metrics,
        workflow_config=_public_workflow_config(batch.workflow_config),
        started_at=batch.created_at,
    )

    # Extract workflow error if present
    if batch.aggregate_metrics and isinstance(batch.aggregate_metrics, dict):
        response.error = batch.aggregate_metrics.get("workflow_error")

    # JOIN optimization_run data if linked
    if batch.optimization_run_id:
        response.optimization_run_id = str(batch.optimization_run_id)

        run_data = None
        try:
            from prompt_optimizer.services.tracking_service import TrackingService

            tracking = TrackingService()
            run_data = await tracking.get_run(str(batch.optimization_run_id))

            if run_data:
                response.prompt_name = run_data.get("prompt_name")
                response.new_prompt_version = run_data.get("new_prompt_version")
                response.diff_summary = run_data.get("diff_summary")
                response.completed_at = run_data.get("completed_at")
        except Exception as e:
            logger.warning(f"Failed to fetch optimization run data: {e}")

        # Fetch A/B test data independently — always attempt even if run_data lookup failed
        try:
            from prompt_optimizer.services.ab_test_tracking import ABTestTrackingService
            ab_tracking = ABTestTrackingService()
            ab_data = await ab_tracking.get_ab_test_for_optimization_run(
                str(batch.optimization_run_id)
            )
            if ab_data:
                # Compute per-evaluator comparisons from stored score dicts
                # (the DB stores production_scores / staging_scores, not per_evaluator)
                prod_scores = ab_data.get("production_scores") or {}
                stag_scores = ab_data.get("staging_scores") or {}
                all_eval_names = sorted(
                    set(prod_scores.keys()) | set(stag_scores.keys())
                )
                per_eval = []
                for ev_name in all_eval_names:
                    p_stat = prod_scores.get(ev_name) or {}
                    s_stat = stag_scores.get(ev_name) or {}
                    p_avg = float(p_stat.get("avg_score", 0))
                    s_avg = float(s_stat.get("avg_score", 0))
                    delta = s_avg - p_avg
                    delta_pct = (delta / p_avg * 100) if p_avg else 0.0
                    per_eval.append(EvaluatorComparison(
                        evaluator_name=ev_name,
                        production_avg=round(p_avg, 2),
                        staging_avg=round(s_avg, 2),
                        delta=round(delta, 2),
                        delta_pct=round(delta_pct, 1),
                    ))
                response.ab_test_summary = ABTestSummary(
                    ab_test_id=str(ab_data.get("id", "")),
                    result=ab_data.get("result"),
                    production_version=ab_data.get("production_prompt_version")
                        or ab_data.get("production_version"),
                    staging_version=ab_data.get("staging_prompt_version")
                        or ab_data.get("staging_version"),
                    production_overall_avg=ab_data.get("production_overall_avg"),
                    staging_overall_avg=ab_data.get("staging_overall_avg"),
                    per_evaluator=per_eval,
                )
        except Exception as e:
            logger.warning(f"Failed to fetch A/B test data: {e}")

        response.baseline_scores = _baseline_scores_from_sources(
            batch.aggregate_metrics, run_data
        )
        response.review_artifacts = _review_artifacts_from_sources(
            batch.workflow_config, run_data
        )
    else:
        response.baseline_scores = _baseline_scores_from_sources(
            batch.aggregate_metrics, None
        )
    response.post_change_scores = _post_change_scores_from_sources(
        batch.aggregate_metrics
    )

    # Knowledge-gap analysis surface — fetch the run linked to this batch
    # (source_type="simulated", source_batch_id=batch.id). Wrapped in
    # try/except so a query failure here cannot break the main workflow
    # status response (KG is non-essential for the user reviewing prompt
    # changes).
    try:
        from db.models.knowledge_gap import (
            KnowledgeGapAnalysisRun,
            KnowledgeGapAnalysisSchedule,
            KnowledgeGapSummary,
        )

        kg_result = await session.execute(
            select(KnowledgeGapAnalysisRun)
            .where(
                KnowledgeGapAnalysisRun.organization_id == org_id,
                KnowledgeGapAnalysisRun.source_type == "simulated",
                KnowledgeGapAnalysisRun.source_batch_id == batch_id,
            )
            .order_by(KnowledgeGapAnalysisRun.created_at.desc())
            .limit(1)
        )
        kg_run = kg_result.scalar_one_or_none()
        if kg_run:
            response.knowledge_gap_run_id = str(kg_run.id)
            kg_raw_status = (kg_run.status or "").lower()
            if kg_raw_status == "completed":
                response.knowledge_gap_status = "completed"
            elif kg_raw_status == "failed":
                response.knowledge_gap_status = "failed"
            else:
                response.knowledge_gap_status = "running"
            # Count the same active simulated summaries the user lands on from
            # the Knowledge Gaps page. Do not use run.summaries_created here:
            # consolidation preserves summary IDs and only increments that
            # metric for genuinely new inserts.
            count_result = await session.execute(
                select(func.count())
                .select_from(KnowledgeGapSummary)
                .where(
                    KnowledgeGapSummary.organization_id == org_id,
                    KnowledgeGapSummary.source_type == "simulated",
                    KnowledgeGapSummary.status == "active",
                )
            )
            response.knowledge_gap_findings_count = int(count_result.scalar() or 0)
        else:
            # No run row yet — surface a "queued" placeholder so the
            # frontend can render the KG step from the moment the progress
            # card first appears (the run row is only created after scoring
            # completes, which is mid-workflow). Only set "queued" when KG
            # is actually configured to fire for this org; otherwise leave
            # the field null so the frontend hides the row entirely.
            workflow_config = batch.workflow_config or {}
            if workflow_config.get("run_knowledge_gap_analysis", False):
                sched_result = await session.execute(
                    select(KnowledgeGapAnalysisSchedule.is_enabled).where(
                        KnowledgeGapAnalysisSchedule.organization_id == org_id
                    )
                )
                if sched_result.scalar_one_or_none():
                    response.knowledge_gap_status = "queued"
    except Exception as exc:
        logger.warning(
            "Failed to fetch knowledge-gap status for workflow batch %s: %s",
            batch_id,
            exc,
        )

    return response


@router.post(
    "/{org_id}/workflows/{batch_id}/apply",
    response_model=OptimizationWorkflowStartResponse,
)
async def apply_reviewed_prompt(
    org_id: str,
    batch_id: str,
    request: ApplyReviewedPromptRequest,
    background_tasks: BackgroundTasks,
    current_user: UserResponse | None = Depends(_get_workflow_user),
    session: AsyncSession = Depends(get_session),
):
    """
    Apply a reviewed prompt preview and continue the workflow with the user-selected
    next action.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from db.models.eval_dataset import EvalSimulationBatch

    result = await session.execute(
        select(EvalSimulationBatch).where(
            EvalSimulationBatch.id == batch_id,
            EvalSimulationBatch.organization_id == org_id,
        )
    )
    batch = result.scalar_one_or_none()
    if not batch:
        raise HTTPException(status_code=404, detail="Workflow batch not found")

    workflow_config = dict(batch.workflow_config or {})
    review_artifacts = workflow_config.get("_review_artifacts") or {}
    generated_prompt = review_artifacts.get("updated_prompt")
    approved_prompt = workflow_config.get("_approved_prompt_text")
    final_prompt = request.updated_prompt or approved_prompt or generated_prompt
    if not final_prompt:
        raise HTTPException(status_code=400, detail="No reviewed prompt available to apply")
    final_summary = request.summary or workflow_config.get("_approved_summary")
    final_full_summary = request.full_summary or workflow_config.get("_approved_full_summary")

    action = request.action
    if action is None:
        if batch.status != "awaiting_review":
            raise HTTPException(
                status_code=409,
                detail=f"Workflow batch is not awaiting review (status={batch.status})",
            )
        workflow_config["_approved_prompt_text"] = final_prompt
        workflow_config["_approved_summary"] = final_summary
        workflow_config["_approved_full_summary"] = final_full_summary
        workflow_config.pop("_post_review_action", None)
        if request.enable_ab_test is not None:
            workflow_config["enable_ab_test"] = request.enable_ab_test
        batch.workflow_config = workflow_config
        batch.status = "applying_changes"

        from db.utils import is_transient_connection_error

        for _attempt in range(2):
            try:
                await session.commit()
                break
            except Exception as exc:
                if _attempt == 0 and is_transient_connection_error(exc):
                    logger.warning(
                        "Transient DB error updating batch %s status, "
                        "retrying with fresh connection: %s",
                        batch_id, exc,
                    )
                    try:
                        await session.rollback()
                    except Exception:
                        pass
                    # Re-apply modifications reverted by rollback
                    batch.workflow_config = workflow_config
                    batch.status = "applying_changes"
                    continue
                raise

        # Refresh after commit so ORM attributes are loaded eagerly —
        # avoids MissingGreenlet when _dispatch_workflow reads batch.workflow_config.
        await session.refresh(batch)

        user_id = str(current_user.id) if current_user else None
        await _dispatch_workflow(
            background_tasks=background_tasks,
            org_id=org_id,
            config_dict=workflow_config,
            user_id=user_id,
            batch_id=batch_id,
            batch=batch,
            session=session,
        )

        return OptimizationWorkflowStartResponse(
            batch_id=batch_id,
            status="applying_changes",
            message="Applying reviewed prompt and continuing validation",
        )

    valid_actions_by_status = {
        "awaiting_review": {"save", "run_scores"},
        "scores_ready": {"save", "run_ab_test"},
    }
    allowed_actions = valid_actions_by_status.get(batch.status, set())
    if action not in allowed_actions:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Action '{action}' is not allowed when workflow batch status is "
                f"'{batch.status}'"
            ),
        )

    if batch.status == "scores_ready" and request.updated_prompt is not None:
        if request.updated_prompt.strip() != (approved_prompt or "").strip():
            raise HTTPException(
                status_code=409,
                detail="Prompt edits are not allowed after scores are generated",
            )

    workflow_config["_approved_prompt_text"] = final_prompt
    workflow_config["_approved_summary"] = final_summary
    workflow_config["_approved_full_summary"] = final_full_summary
    workflow_config["_post_review_action"] = action
    if action == "save":
        workflow_config["enable_ab_test"] = False
        next_status = "applying_changes"
        message = "Applying reviewed prompt and saving the new version"
    elif action == "run_scores":
        next_status = "running_preview_experiments"
        message = "Running simulations and scores for the reviewed prompt"
    else:
        workflow_config["enable_ab_test"] = True
        next_status = "applying_changes"
        message = "Applying reviewed prompt and running A/B validation"

    batch.workflow_config = workflow_config
    batch.status = next_status

    from db.utils import is_transient_connection_error

    for _attempt in range(2):
        try:
            await session.commit()
            break
        except Exception as exc:
            if _attempt == 0 and is_transient_connection_error(exc):
                logger.warning(
                    "Transient DB error updating batch %s for action '%s', "
                    "retrying with fresh connection: %s",
                    batch_id, action, exc,
                )
                try:
                    await session.rollback()
                except Exception:
                    pass
                # Re-apply modifications reverted by rollback
                batch.workflow_config = workflow_config
                batch.status = next_status
                continue
            raise

    # Refresh after commit so ORM attributes are loaded eagerly —
    # avoids MissingGreenlet when _dispatch_workflow reads batch.workflow_config.
    await session.refresh(batch)

    user_id = str(current_user.id) if current_user else None
    await _dispatch_workflow(
        background_tasks=background_tasks,
        org_id=org_id,
        config_dict=workflow_config,
        user_id=user_id,
        batch_id=batch_id,
        batch=batch,
        session=session,
    )

    return OptimizationWorkflowStartResponse(
        batch_id=batch_id,
        status=next_status,
        message=message,
    )


async def _dispatch_workflow(
    *,
    background_tasks: BackgroundTasks,
    org_id: str,
    config_dict: dict,
    user_id: Optional[str],
    batch_id: str,
    batch,
    session: AsyncSession,
) -> None:
    """Dispatch workflow to Step Functions or background task based on feature flag."""
    import asyncio
    from db.utils import is_transient_connection_error
    from evals.step_functions_client import STEP_FUNCTIONS_ENABLED

    if STEP_FUNCTIONS_ENABLED:
        from evals.step_functions_client import start_workflow_execution

        try:
            execution_arn = await asyncio.to_thread(
                start_workflow_execution,
                organization_id=org_id,
                batch_id=batch_id,
                config=config_dict,
                user_id=user_id,
            )
        except Exception as exc:
            # Mark batch as failed so it doesn't stay orphaned in a non-terminal state
            batch.status = "failed"
            batch.aggregate_metrics = {
                **(batch.aggregate_metrics or {}),
                "failure_error": "Failed to start Step Functions execution",
            }
            try:
                await session.commit()
            except Exception as commit_exc:
                # Best-effort — the batch will be cleaned up by the stale-run
                # timeout if this commit also fails.
                logger.warning(
                    "Failed to mark batch %s as failed after SFN error: %s",
                    batch_id, commit_exc,
                )
            logger.exception(
                "Failed to start Step Functions execution for batch %s: %s",
                batch_id, exc,
            )
            raise HTTPException(
                status_code=502,
                detail="Failed to start workflow execution. Please try again.",
            )

        logger.info(
            "Started Step Functions execution for batch %s: %s",
            batch_id, execution_arn,
        )
        batch.workflow_config = {
            **(batch.workflow_config or {}),
            "_sfn_execution_arn": execution_arn,
        }
        # Best-effort persist of the SFN ARN — the execution is already
        # started, so a transient DB error here is non-fatal.
        for _attempt in range(2):
            try:
                await session.commit()
                break
            except Exception as exc:
                if _attempt == 0 and is_transient_connection_error(exc):
                    logger.warning(
                        "Transient DB error saving SFN ARN for batch %s, "
                        "retrying: %s",
                        batch_id, exc,
                    )
                    try:
                        await session.rollback()
                    except Exception:
                        pass
                    batch.workflow_config = {
                        **(batch.workflow_config or {}),
                        "_sfn_execution_arn": execution_arn,
                    }
                    continue
                logger.warning(
                    "Failed to persist SFN ARN for batch %s (non-fatal): %s",
                    batch_id, exc,
                )
                break  # non-fatal — SFN already started
    else:
        background_tasks.add_task(
            _run_workflow_background,
            organization_id=org_id,
            config_dict=config_dict,
            user_id=user_id,
            batch_id=batch_id,
        )


@router.post(
    "/{org_id}/workflows/{batch_id}/cancel",
    response_model=OptimizationWorkflowStartResponse,
)
async def cancel_workflow(
    org_id: str,
    batch_id: str,
    current_user: UserResponse | None = Depends(_get_workflow_user),
    session: AsyncSession = Depends(get_session),
):
    """
    Cancel a non-terminal workflow, marking it as cancelled so the user can
    start a new one without waiting for the stale-run timeout.
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from db.models.eval_dataset import EvalSimulationBatch
    from .optimization_workflow_service import _TERMINAL_STATUSES

    result = await session.execute(
        select(EvalSimulationBatch).where(
            EvalSimulationBatch.id == batch_id,
            EvalSimulationBatch.organization_id == org_id,
        )
    )
    batch = result.scalar_one_or_none()
    if not batch:
        raise HTTPException(status_code=404, detail="Workflow batch not found")

    if batch.status in _TERMINAL_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"Workflow is already in a terminal state ({batch.status})",
        )

    previous_status = batch.status
    batch.status = "cancelled"
    batch.aggregate_metrics = {
        **(batch.aggregate_metrics or {}),
        "workflow_error": f"Cancelled by user (was {previous_status})",
    }
    await session.commit()

    # Stop the Step Functions execution if one is running
    import asyncio
    from evals.step_functions_client import STEP_FUNCTIONS_ENABLED

    if STEP_FUNCTIONS_ENABLED:
        sfn_arn = (batch.workflow_config or {}).get("_sfn_execution_arn")
        if sfn_arn:
            try:
                from evals.step_functions_client import stop_execution

                await asyncio.to_thread(
                    stop_execution, sfn_arn, f"Cancelled by user (was {previous_status})"
                )
            except Exception:
                logger.warning(
                    "Failed to stop SFN execution %s for batch %s",
                    sfn_arn, batch_id, exc_info=True,
                )

    logger.info(
        "Workflow batch %s cancelled by user (was %s) for org %s",
        batch_id,
        previous_status,
        org_id,
    )

    return OptimizationWorkflowStartResponse(
        batch_id=batch_id,
        status="cancelled",
        message=f"Workflow cancelled (was {previous_status})",
    )


@router.get("/{org_id}/workflows", response_model=List[OptimizationWorkflowStatusResponse])
async def list_workflows(
    org_id: str,
    limit: int = Query(default=10, ge=1, le=50),
    current_user: UserResponse | None = Depends(_get_workflow_user),
    session: AsyncSession = Depends(get_session),
):
    """
    List recent optimization workflows for an organization.

    Only returns batches that have a workflow_config (i.e., were started
    via the workflow endpoint, not manual batch creation).
    """
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from db.models.eval_dataset import EvalSimulationBatch

    result = await session.execute(
        select(EvalSimulationBatch)
        .where(
            EvalSimulationBatch.organization_id == org_id,
            EvalSimulationBatch.workflow_config.isnot(None),
        )
        .order_by(EvalSimulationBatch.created_at.desc())
        .limit(limit)
    )
    batches = result.scalars().all()

    workflows = []
    for batch in batches:
        resp = OptimizationWorkflowStatusResponse(
            batch_id=str(batch.id),
            organization_id=str(batch.organization_id),
            status=batch.status,
            dataset_names=batch.dataset_names or [],
            aggregate_metrics=batch.aggregate_metrics,
            workflow_config=_public_workflow_config(batch.workflow_config),
            started_at=batch.created_at,
        )

        if batch.optimization_run_id:
            resp.optimization_run_id = str(batch.optimization_run_id)

        if batch.aggregate_metrics and isinstance(batch.aggregate_metrics, dict):
            resp.error = batch.aggregate_metrics.get("workflow_error")
        resp.post_change_scores = _post_change_scores_from_sources(
            batch.aggregate_metrics
        )

        workflows.append(resp)

    return workflows


# ---------------------------------------------------------------------------
# Dataset discovery
# ---------------------------------------------------------------------------


class OrgDatasetInfo(BaseModel):
    name: str
    item_count: int


@router.get("/{org_id}/datasets", response_model=List[OrgDatasetInfo])
async def list_org_datasets(
    org_id: str,
    current_user: UserResponse | None = Depends(_get_workflow_user),
):
    """List Langfuse datasets belonging to this organization."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from prompt_optimizer.services.ab_test_service import ABTestService

    ab_svc = ABTestService()
    datasets = await ab_svc._find_org_datasets(org_id)
    return [
        OrgDatasetInfo(name=d.dataset_name, item_count=d.item_count)
        for d in (datasets or [])
    ]


# ---------------------------------------------------------------------------
# Custom eval proxy endpoints (Components 4+5)
# ---------------------------------------------------------------------------


@router.post("/{org_id}/custom-evals/generate-preview")
async def generate_eval_criteria_preview(
    org_id: str,
    request: EvaluatorBuilderRequest,
    current_user: UserResponse | None = Depends(_get_workflow_user),
    session: AsyncSession = Depends(get_session),
):
    """Proxy to evaluator builder agent for preview."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    try:
        from .schemas import EvaluatorBuilderResponse
        from .evaluator_builder_agent import EvaluatorBuilderAgent
        from .training_eval_context_service import (
            TrainingEvalContextService,
            build_training_context_metadata,
        )

        request.organization_id = org_id
        training_context = None
        if request.use_training_context:
            training_context = await TrainingEvalContextService(session).build_context(
                organization_id=org_id,
                interviewer_id=request.interviewer_id,
            )
        agent = EvaluatorBuilderAgent()
        result = await agent.generate(
            description=request.description,
            name_hint=request.name_hint,
            training_context=training_context,
            optimization_goal=request.optimization_goal,
            desired_outcome=request.desired_outcome,
            target_audience=request.target_audience,
        )
        generation_context = build_training_context_metadata(
            training_context=training_context,
            optimization_goal=request.optimization_goal,
            desired_outcome=request.desired_outcome,
            target_audience=request.target_audience,
        )
        return EvaluatorBuilderResponse(
            suggested_name=result.suggested_name,
            suggested_slug=result.suggested_slug,
            suggested_description=result.suggested_description,
            rubric=result.rubric,
            key_checkpoints=result.key_checkpoints,
            diagnostic_tags=result.diagnostic_tags,
            generation_context=generation_context,
        )
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        await session.rollback()
        logger.exception("Workflow custom eval preview failed")
        raise HTTPException(status_code=500, detail=f"Builder agent error: {exc}")


@router.post("/{org_id}/custom-evals/generate-and-create")
async def generate_and_create_eval_set(
    org_id: str,
    request: EvaluatorGenerateAndCreateRequest,
    current_user: UserResponse | None = Depends(_get_workflow_user),
    session: AsyncSession = Depends(get_session),
):
    """Proxy to evaluator builder agent + create eval set."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from .evaluator_builder_agent import EvaluatorBuilderAgent
    from .custom_eval_service import CustomEvalService
    from .training_eval_context_service import (
        TrainingEvalContextService,
        build_training_context_metadata,
    )
    import asyncio as _asyncio

    try:
        # Override org_id from path to prevent mismatches
        request.organization_id = org_id
        agent = EvaluatorBuilderAgent()
        training_context = None
        if request.use_training_context:
            training_context = await TrainingEvalContextService(session).build_context(
                organization_id=org_id,
                interviewer_id=request.interviewer_id,
            )
        provenance = build_training_context_metadata(
            training_context=training_context,
            optimization_goal=request.optimization_goal,
            desired_outcome=request.desired_outcome,
            target_audience=request.target_audience,
        )

        primary_coro = agent.generate(
            description=request.description,
            name_hint=request.name,
            training_context=training_context,
            optimization_goal=request.optimization_goal,
            desired_outcome=request.desired_outcome,
            target_audience=request.target_audience,
        )
        additional_coros = [
            agent.generate(
                description=extra.description,
                name_hint=extra.name_hint,
                training_context=training_context,
                optimization_goal=request.optimization_goal,
                desired_outcome=request.desired_outcome,
                target_audience=request.target_audience,
            )
            for extra in request.additional_criteria
        ]

        all_results = await _asyncio.gather(primary_coro, *additional_coros)
        primary_result = all_results[0]
        additional_results = all_results[1:]

        set_name = request.name or primary_result.suggested_name
        user_id = request.user_id or (str(current_user.id) if current_user else None)

        service = CustomEvalService(session)
        custom_set = await service.create_eval_set(
            organization_id=org_id,
            name=set_name,
            description=primary_result.suggested_description,
            user_id=user_id,
        )

        criteria_payload = [
            {
                "key": primary_result.suggested_slug,
                "name": primary_result.suggested_name,
                "rubric": primary_result.rubric,
                "score_type": "integer_0_100",
                "weight": 1.0,
                "order_index": 0,
                "is_required": True,
                "metadata": {
                    "generated_by": "evaluator_builder_agent",
                    "user_description": request.description,
                    "key_checkpoints": primary_result.key_checkpoints,
                    "diagnostic_tags": primary_result.diagnostic_tags,
                    "generation_context": provenance,
                },
            }
        ]

        for idx, (extra_input, extra_result) in enumerate(
            zip(request.additional_criteria, additional_results), start=1
        ):
            criteria_payload.append({
                "key": extra_result.suggested_slug,
                "name": extra_result.suggested_name,
                "rubric": extra_result.rubric,
                "score_type": "integer_0_100",
                "weight": 1.0,
                "order_index": idx,
                "is_required": True,
                "metadata": {
                    "generated_by": "evaluator_builder_agent",
                    "user_description": extra_input.description,
                    "key_checkpoints": extra_result.key_checkpoints,
                    "diagnostic_tags": extra_result.diagnostic_tags,
                    "generation_context": provenance,
                },
            })

        notes_desc = request.description[:150]
        if request.additional_criteria:
            notes_desc += f" (+{len(request.additional_criteria)} more)"

        notes_prefix = "Auto-generated from training context" if training_context else "Auto-generated"
        await service.create_set_version(
            custom_set=custom_set,
            notes=f"{notes_prefix}: {notes_desc}",
            model_name=request.model_name,
            temperature=request.temperature,
            criteria_payloads=criteria_payload,
            user_id=user_id,
        )

        await session.commit()
        await session.refresh(custom_set)

        # Return versions with criteria so the Streamlit app can display them
        versions_data = []
        set_versions = await service.get_versions_for_set(str(custom_set.id))
        for sv in set_versions:
            sv_criteria = await service.get_criteria_for_version(str(sv.id))
            versions_data.append({
                "id": str(sv.id),
                "version_number": sv.version_number,
                "status": sv.status,
                "criteria": [
                    {
                        "key": c.key,
                        "name": c.name,
                        "rubric": c.rubric,
                        "score_type": c.score_type,
                    }
                    for c in sv_criteria
                ],
            })
        return {"id": str(custom_set.id), "name": custom_set.name, "versions": versions_data}
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc))
    except IntegrityError:
        await session.rollback()
        logger.warning("Workflow generated custom evaluator set conflict: %s", request.name)
        raise HTTPException(
            status_code=409,
            detail=(
                "A custom evaluator set with this name already exists, or generated "
                "criteria keys conflicted. Please choose a different name or regenerate."
            ),
        )
    except Exception as exc:
        await session.rollback()
        logger.exception("Workflow custom eval create failed")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to generate and create custom evaluator set: {exc}",
        )


@router.get("/{org_id}/custom-evals/active-criteria")
async def list_active_criteria(
    org_id: str,
    current_user: UserResponse | None = Depends(_get_workflow_user),
    session: AsyncSession = Depends(get_session),
):
    """List criteria from the org's active eval set version."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from .custom_eval_service import CustomEvalService

    service = CustomEvalService(session)
    active_pairs = await service.list_active_versions_for_org(organization_id=org_id)
    if not active_pairs:
        return {"organization_id": org_id, "criteria": []}

    custom_set, version = active_pairs[0]
    criteria = await service.get_criteria_for_version(str(version.id))

    return {
        "organization_id": org_id,
        "eval_set_name": custom_set.name,
        "version_id": str(version.id),
        "criteria": [
            {
                "id": str(c.id),
                "key": c.key,
                "name": c.name,
                "rubric": c.rubric,
                "score_type": c.score_type,
                "pass_threshold": c.pass_threshold,
                "weight": c.weight,
            }
            for c in criteria
        ],
    }


@router.get("/{org_id}/custom-evals/sets")
async def list_eval_sets(
    org_id: str,
    current_user: UserResponse | None = Depends(_get_workflow_user),
    session: AsyncSession = Depends(get_session),
):
    """List custom eval sets for org."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from .custom_eval_service import CustomEvalService

    service = CustomEvalService(session)
    sets = await service.list_eval_sets_for_org(org_id)
    return [
        {"id": str(s.id), "name": s.name, "description": s.description}
        for s in sets
    ]


@router.post("/{org_id}/custom-evals/sets/{set_id}/versions/{version_id}/publish")
async def publish_eval_version(
    org_id: str,
    set_id: str,
    version_id: str,
    current_user: UserResponse | None = Depends(_get_workflow_user),
    session: AsyncSession = Depends(get_session),
):
    """Publish a draft version."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from .custom_eval_service import CustomEvalService

    service = CustomEvalService(session)

    custom_set = await service.get_eval_set_for_org(set_id=set_id, organization_id=org_id)
    if not custom_set:
        raise HTTPException(status_code=404, detail="Eval set not found")

    version_data = await service.get_version_for_org(version_id=version_id, organization_id=org_id)
    if version_data[0] is None:
        raise HTTPException(status_code=404, detail="Version not found")
    _, version_obj, _ = version_data

    user_id = str(current_user.id) if current_user else None
    await service.publish_version(custom_set=custom_set, version=version_obj, user_id=user_id)
    await session.commit()
    return {"status": "published", "version_id": version_id}


# ---------------------------------------------------------------------------
# Dataset generation endpoint (Component 5)
# ---------------------------------------------------------------------------


class DatasetGenerationRequest(BaseModel):
    dataset_name: str = Field(..., min_length=1)
    num_personas: int = Field(default=10, ge=1, le=50)


@router.post("/{org_id}/datasets/generate")
async def generate_dataset(
    org_id: str,
    request: DatasetGenerationRequest,
    current_user: UserResponse | None = Depends(_get_workflow_user),
    session: AsyncSession = Depends(get_session),
):
    """Generate a dataset with AI personas."""
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    from evals.services import (
        generate_personas_with_gemini,
        gather_persona_generation_interviewer_context,
    )
    from evaluators.eval_db_service import create_langfuse_dataset, add_persona_input_to_langfuse

    interviewer_context = await gather_persona_generation_interviewer_context(
        session=session, organization_id=org_id,
    )
    personas = generate_personas_with_gemini(
        num_personas=request.num_personas,
        dataset_name=request.dataset_name,
        interviewer_context=interviewer_context,
    )
    ds_id = create_langfuse_dataset(
        name=request.dataset_name,
        description=f"Auto-generated dataset for org {org_id}",
        metadata={"organization_id": org_id, "source": "workflow_router"},
    )
    if not ds_id:
        raise HTTPException(status_code=500, detail="Failed to create Langfuse dataset")

    added = 0
    for p in personas:
        result = add_persona_input_to_langfuse(
            dataset_name=request.dataset_name,
            input_data=p.model_dump(),
            metadata={"organization_id": org_id},
        )
        if result:
            added += 1

    return {
        "dataset_name": request.dataset_name,
        "dataset_id": ds_id,
        "personas_added": added,
        "personas_requested": request.num_personas,
    }
