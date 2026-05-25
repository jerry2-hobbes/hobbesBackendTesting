"""
Optimization Workflow Service.

Orchestrates the full optimization loop as a single background workflow:
  1. Select/discover org-specific datasets
  2. Create simulation batch
  3. Run production prompt experiments
  4. Run custom evaluator scores
  5. Trigger optimizer pipeline (always, regardless of scores)
  6. A/B test staging vs production
  7. Update batch with all linked IDs
"""

import asyncio
import logging
import random
import time
from datetime import datetime, timedelta, timezone
from collections.abc import Awaitable, Callable
from typing import Optional, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# Retry settings for the optimizer pipeline
_RETRYABLE_EXCEPTIONS = (ConnectionError, TimeoutError, OSError, RuntimeError)
_PIPELINE_MAX_RETRIES = 3
_PIPELINE_RETRY_BASE_DELAY = 5
_INTERVIEWER_CONTEXT_TIMEOUT_SECONDS = 30
_PERSONA_GENERATION_TIMEOUT_SECONDS = 90
_DATASET_CREATE_TIMEOUT_SECONDS = 20
_PERSONA_UPLOAD_TIMEOUT_SECONDS = 20
_PERSONA_UPLOAD_CONCURRENCY = 5

# Concurrency guard — one active workflow per org at a time
_STALE_RUN_MINUTES = 60
_TERMINAL_STATUSES = frozenset({
    "workflow_complete",
    "workflow_complete_no_changes",
    "workflow_complete_regression",
    "workflow_complete_inconclusive",
    "completed",
    "failed",
    "cancelled",
})

# Statuses where the workflow is paused waiting for user input — these should
# not block a brand-new workflow from starting.
_USER_PAUSED_STATUSES = frozenset({
    "awaiting_review",
    "scores_ready",
})


async def _retry_pipeline(
    pipeline,
    config,
    max_retries=_PIPELINE_MAX_RETRIES,
    cancellation_check: Callable[[], Awaitable[None]] | None = None,
):
    """Run optimizer pipeline with retries for transient failures only.

    Uses exponential backoff with ±25% jitter to spread retries and avoid
    thundering-herd if multiple workers are retrying simultaneously.
    """
    last_err = None
    for attempt in range(max_retries + 1):
        try:
            return await pipeline.run(config, cancellation_check=cancellation_check)
        except _RETRYABLE_EXCEPTIONS as e:
            last_err = e
            if attempt < max_retries:
                base_delay = _PIPELINE_RETRY_BASE_DELAY * (2 ** attempt)
                jitter = base_delay * 0.25 * (2 * random.random() - 1)  # ±25%
                delay = max(1.0, base_delay + jitter)
                logger.warning(
                    "Pipeline attempt %d/%d failed: %s. Retrying in %.1fs",
                    attempt + 1, max_retries + 1, e, delay,
                )
                await asyncio.sleep(delay)
            else:
                raise
        except Exception:
            raise  # Don't retry non-transient errors
    raise last_err


from evals.concurrency_utils import (
    ConcurrencyConflictError,
    check_and_clean_in_flight,
)


class WorkflowCancelledError(Exception):
    """Raised when a background workflow detects it was cancelled externally."""


async def _check_cancelled(session: AsyncSession, batch_id: str) -> None:
    """Re-read batch status from DB and raise if it was cancelled externally.

    The cancel endpoint (or auto-cancel logic) sets ``status='cancelled'`` in
    a *different* DB session.  This helper lets the background task notice
    that change between long-running steps so it can exit early instead of
    overwriting the cancelled status.
    """
    from db.models.eval_dataset import EvalSimulationBatch

    result = await session.execute(
        select(EvalSimulationBatch.status).where(
            EvalSimulationBatch.id == batch_id,
        )
    )
    current_status = result.scalar_one_or_none()
    if current_status == "cancelled":
        raise WorkflowCancelledError(
            f"Workflow {batch_id} was cancelled externally"
        )


async def _concurrency_guard(
    session: AsyncSession,
    *,
    organization_id: str,
    now: datetime,
    exclude_batch_id: str | None = None,
) -> None:
    """Reject new run if a fresh workflow is running; mark stale ones as failed.

    Workflows paused waiting for user input (``awaiting_review``,
    ``scores_ready``) are auto-cancelled so they never block a new run.

    A batch is considered "stale" if its updated_at has not advanced in more
    than _STALE_RUN_MINUTES, which typically indicates a crashed worker.
    """
    from db.models.eval_dataset import EvalSimulationBatch

    result = await session.execute(
        select(EvalSimulationBatch).where(
            EvalSimulationBatch.organization_id == organization_id,
            EvalSimulationBatch.workflow_config.isnot(None),
            EvalSimulationBatch.status.notin_(_TERMINAL_STATUSES),
        )
    )
    in_flight = result.scalars().all()

    # Separate paused-for-user-input batches from actively-processing ones.
    # Paused batches should only be cancelled if no fresh active batch
    # blocks the new run (same two-pass logic as _queue_workflow_batch).
    remaining = []
    paused_batches = []
    for b in in_flight:
        if exclude_batch_id and str(b.id) == exclude_batch_id:
            remaining.append(b)
            continue
        if b.status in _USER_PAUSED_STATUSES:
            paused_batches.append(b)
            continue
        remaining.append(b)

    def _mark_stale(b):
        original_status = b.status
        b.status = "failed"
        b.aggregate_metrics = {
            **(b.aggregate_metrics or {}),
            "workflow_error": f"Stale '{original_status}' run forcefully terminated by concurrency guard",
        }
        logger.warning("Concurrency guard: marked stale batch %s as failed", b.id)

    # This raises ConcurrencyConflictError if a fresh active batch exists.
    await check_and_clean_in_flight(
        in_flight=remaining,
        stale_cutoff=now - timedelta(minutes=_STALE_RUN_MINUTES),
        get_reference_time=lambda b: b.updated_at or b.created_at,
        mark_stale=_mark_stale,
        build_conflict_message=lambda b: (
            f"A workflow is already in progress for org {organization_id} "
            f"(batch_id={b.id}, status={b.status})"
        ),
        session=session,
        exclude_id=exclude_batch_id,
    )

    # No fresh active batch blocked us — cancel any paused batches.
    for b in paused_batches:
        previous_status = b.status
        b.status = "cancelled"
        b.aggregate_metrics = {
            **(b.aggregate_metrics or {}),
            "workflow_error": f"Superseded by new workflow (was {previous_status})",
        }
        logger.info(
            "Concurrency guard: auto-cancelled paused batch %s (was %s)",
            b.id,
            previous_status,
        )
    if paused_batches:
        await session.flush()


def _normalize_score_threshold(value: float | int | None) -> float:
    """Accept legacy internal 0-1 or user-facing 0-100 thresholds."""
    if value is None:
        return 0.6
    numeric = float(value)
    if numeric > 1:
        numeric = numeric / 100.0
    return max(0.0, min(numeric, 1.0))


def _build_review_artifacts(opt_result) -> dict[str, Any]:
    from prompt_optimizer.services.prompt_to_db_extractor import build_impacted_db_fields

    feedback_output = getattr(opt_result, "feedback_output", None)
    correction_output = getattr(opt_result, "correction_output", None)
    rewriter_output = getattr(opt_result, "rewriter_output", None)

    proposed_changes = [
        change.model_dump(mode="json")
        for change in (getattr(correction_output, "changes", []) or [])
    ]

    # Map each proposed change to the DB field it would affect so the
    # apply step knows exactly which fields to update.
    impacted_db_fields = build_impacted_db_fields(proposed_changes)

    return {
        "feedback_summary": getattr(feedback_output, "summary", None),
        "failure_patterns": [
            pattern.model_dump(mode="json")
            for pattern in (getattr(feedback_output, "failure_patterns", []) or [])
        ],
        "changes_summary": getattr(correction_output, "summary", None),
        "correction_warnings": list(getattr(correction_output, "warnings", []) or []),
        "proposed_changes": proposed_changes,
        "impacted_db_fields": impacted_db_fields,
        "diff_summary": getattr(rewriter_output, "diff_summary", None),
        "diff_entries": [
            entry.model_dump(mode="json")
            for entry in (getattr(rewriter_output, "diff_entries", []) or [])
        ],
        "original_prompt": getattr(opt_result, "original_prompt", None),
        "updated_prompt": getattr(opt_result, "new_prompt", None),
        "original_prompt_version": getattr(opt_result, "original_prompt_version", None),
    }


_RESULTS_NARRATOR_PROMPT = """You are a helpful assistant summarizing the results of a prompt optimization run for a user.

The user asked for an improvement to their AI sales agent (called "Hobbes"). A pipeline analyzed their agent's recent conversations, identified issues, and generated prompt changes.

Your job is to write a brief, conversational summary (3-5 sentences) that:
1. References what the user originally asked for (if provided)
2. Explains the key findings in plain language
3. Briefly describes what changes were made
4. Suggests what the user should do next (review the changes, run simulations, etc.)

Write as if you're talking directly to the user. Be warm but concise. Don't use technical jargon like "evaluators", "traces", "pattern IDs", or "prompt sections."

User's original request: {improvement_request}
Focus areas: {focus_summary}
Areas to keep unchanged: {unchanged_summary}
Optimization intent: {optimization_intent}

Feedback summary from analysis:
{feedback_summary}

Number of changes proposed: {num_changes}
Changes summary:
{changes_summary}

Sections modified: {sections_modified}

Write ONLY the conversational summary — no JSON, no markdown headers, no extra formatting."""


async def _generate_conversational_summary(
    workflow_config: dict[str, Any],
    review_artifacts: dict[str, Any],
) -> str | None:
    """Generate a conversational summary of optimization results for the user."""
    from prompt_optimizer.config import get_optimizer_llm_client, generate_optimizer_text
    import os

    client = get_optimizer_llm_client()
    if not client:
        return None

    proposed_changes = review_artifacts.get("proposed_changes") or []
    sections_modified = list({
        c.get("section_name", "unknown") for c in proposed_changes
    })

    prompt = _RESULTS_NARRATOR_PROMPT.format(
        improvement_request=workflow_config.get("improvement_request") or "Not specified — system analyzed scores automatically",
        focus_summary=workflow_config.get("improvement_focus_summary") or "General improvement",
        unchanged_summary=workflow_config.get("unchanged_areas_summary") or "Not specified",
        optimization_intent=workflow_config.get("optimization_intent", "score_driven"),
        feedback_summary=review_artifacts.get("feedback_summary") or "No summary available",
        num_changes=len(proposed_changes),
        changes_summary=review_artifacts.get("changes_summary") or "No changes summary available",
        sections_modified=", ".join(sections_modified) if sections_modified else "None",
    )

    try:
        model = os.getenv("PROMPT_OPTIMIZER_MODEL", "gpt-5.4")
        text = await generate_optimizer_text(
            client,
            model=model,
            prompt=prompt,
            temperature=0.3,
            reasoning_effort="low",
        )
        return text.strip() if text else None
    except Exception as exc:
        logger.warning("Results narrator failed: %s", exc)
        return None


def _has_reviewable_changes(opt_result) -> bool:
    correction_output = getattr(opt_result, "correction_output", None)
    rewriter_output = getattr(opt_result, "rewriter_output", None)
    proposed_changes = getattr(correction_output, "changes", []) or []
    diff_entries = getattr(rewriter_output, "diff_entries", []) or []
    return bool(proposed_changes or diff_entries)


def _has_no_change_result(opt_result) -> bool:
    correction_output = getattr(opt_result, "correction_output", None)
    if correction_output is not None:
        proposed_changes = getattr(correction_output, "changes", []) or []
        if not proposed_changes:
            return True

    opt_warnings = getattr(opt_result, "warnings", []) or []
    return any("No changes proposed" in warning for warning in opt_warnings)


def _build_version_summary_context(
    *,
    workflow_config: dict[str, Any],
    review_artifacts: dict[str, Any],
    prompt_name: str,
    source_type: str,
) -> dict[str, Any]:
    return {
        "source_type": source_type,
        "prompt_name": prompt_name,
        "improvement_request": workflow_config.get("improvement_request"),
        "improvement_focus_summary": workflow_config.get("improvement_focus_summary"),
        "changes_summary": review_artifacts.get("changes_summary"),
        "diff_summary": review_artifacts.get("diff_summary"),
        "proposed_changes": list(review_artifacts.get("proposed_changes") or []),
        "original_prompt": review_artifacts.get("original_prompt"),
        "updated_prompt": workflow_config.get("_approved_prompt_text")
        or review_artifacts.get("updated_prompt"),
    }


async def _persist_apply_results(
    *,
    session: AsyncSession,
    batch,
    organization_id: str,
    prompt_name: str,
    prompt_text: str,
    original_prompt: Optional[str],
    version,
    user_id: Optional[str],
    workflow_config: dict,
    review_artifacts: dict,
    optimization_run_id: str,
) -> None:
    """DB writeback for an applied prompt.

    Does NOT upload to Langfuse — caller owns that and passes the uploaded
    `version`. Performs in order:
      1. PromptVersionMetadata upsert
      2. sales_agent prompt-field writeback
      3. (if KG-triggered) KnowledgeGapService.mark_resolved_by_prompt_version

    Failure semantics are conditional:
      - KG-triggered runs (workflow_config.knowledge_gap_summary_ids non-empty):
        metadata + KG resolution hook wrap in one savepoint, NO try/except.
        Exceptions propagate so the caller can mark the batch failed and the
        terminal-reconciliation helper can reopen the linked summaries.
      - Non-KG runs: preserve the historical warning-and-continue contract for
        the metadata write; sales_agent writeback still tolerates errors.
    """
    from services.prompt_version_metadata_service import PromptVersionMetadataService

    kg_summary_ids = workflow_config.get("knowledge_gap_summary_ids") or []
    is_kg_run = bool(kg_summary_ids)

    # ── 1 + (KG-only) 3: metadata upsert + KG resolution hook ─────────
    if is_kg_run:
        if version is None:
            # KG runs require a durable prompt version to FK back to.
            raise RuntimeError(
                "KG-triggered apply requires a non-null Langfuse version; got None"
            )
        async with session.begin_nested():
            metadata_service = PromptVersionMetadataService()
            metadata_row = await metadata_service.upsert_metadata(
                organization_id=organization_id,
                prompt_name=prompt_name,
                version=int(version),
                created_by_user_id=user_id,
                summary=workflow_config.get("_approved_summary"),
                full_summary=workflow_config.get("_approved_full_summary"),
                source_type="optimizer_apply",
                optimization_run_id=optimization_run_id,
                context=_build_version_summary_context(
                    workflow_config=workflow_config,
                    review_artifacts=review_artifacts,
                    prompt_name=prompt_name,
                    source_type="optimizer_apply",
                ),
                session=session,
            )
            metadata_id = getattr(metadata_row, "id", None)
            if metadata_id is None:
                raise RuntimeError(
                    "PromptVersionMetadataService.upsert_metadata did not return a row id"
                )

            from evals.knowledge_gap_service import KnowledgeGapService
            from uuid import UUID as _UUID

            kg_service = KnowledgeGapService(session)
            triggered_by = workflow_config.get("knowledge_gap_triggered_by_user_id")
            if not triggered_by:
                raise RuntimeError(
                    "KG-triggered apply is missing knowledge_gap_triggered_by_user_id in workflow_config"
                )
            await kg_service.mark_resolved_by_prompt_version(
                summary_ids=[_UUID(str(sid)) for sid in kg_summary_ids],
                organization_id=_UUID(organization_id),
                prompt_version_id=metadata_id,
                optimization_batch_id=batch.id,
                resolved_by_user_id=_UUID(str(triggered_by)),
            )
    elif version is not None:
        try:
            async with session.begin_nested():
                metadata_service = PromptVersionMetadataService()
                await metadata_service.upsert_metadata(
                    organization_id=organization_id,
                    prompt_name=prompt_name,
                    version=int(version),
                    created_by_user_id=user_id,
                    summary=workflow_config.get("_approved_summary"),
                    full_summary=workflow_config.get("_approved_full_summary"),
                    source_type="optimizer_apply",
                    optimization_run_id=optimization_run_id,
                    context=_build_version_summary_context(
                        workflow_config=workflow_config,
                        review_artifacts=review_artifacts,
                        prompt_name=prompt_name,
                        source_type="optimizer_apply",
                    ),
                    session=session,
                )
        except Exception as metadata_error:
            logger.warning(
                "Failed to persist prompt version metadata for '%s' v%s: %s",
                prompt_name,
                version,
                metadata_error,
            )
    else:
        logger.warning(
            "Reviewed prompt apply for org %s returned no version; skipping metadata write",
            organization_id,
        )

    # ── 2: sales_agent prompt-field writeback ──────────────────────────
    # DB stays the single source of truth so that subsequent
    # sync_sales_agent_prompt_snapshot() rebuilds include the optimizer's
    # changes instead of silently overwriting them.
    from prompt_optimizer.services.prompt_to_db_extractor import extract_db_field_updates
    from db.repositories.sales_agent_repository import SalesAgentRepository
    from uuid import UUID
    from voice_pipeline.services.sales_agent import (
        build_prompt_block_migration_metadata,
        extract_prompt_blocks_from_compiled_prompt,
    )

    impacted_db_fields = review_artifacts.get("impacted_db_fields")
    restrict_to_fields = set(impacted_db_fields.values()) if impacted_db_fields is not None else None

    try:
        field_updates = extract_db_field_updates(
            updated_prompt=prompt_text,
            original_prompt=original_prompt,
            restrict_to_fields=restrict_to_fields,
        )
    except Exception as extract_err:
        logger.warning(
            "Failed to extract DB field updates from optimizer prompt: %s",
            extract_err,
        )
        field_updates = {}

    prompt_block_updates = {}
    should_extract_prompt_blocks = bool(field_updates) or impacted_db_fields is None
    if should_extract_prompt_blocks:
        try:
            extracted_blocks = extract_prompt_blocks_from_compiled_prompt(prompt_text)
            company_block = extracted_blocks.get("company_prompt_body", "")
            tools_block = extracted_blocks.get("tools_policy_prompt", "")
            if not company_block and "company_prompt_body" in field_updates:
                company_block = field_updates["company_prompt_body"]
            if not tools_block and "tools_policy_prompt" in field_updates:
                tools_block = field_updates["tools_policy_prompt"]
            prompt_block_updates = {
                "company_prompt_body": company_block,
                "tools_policy_prompt": tools_block,
                "prompt_block_migration_metadata": build_prompt_block_migration_metadata(
                    source_prompt_name=prompt_name,
                    source_prompt_version=version or "unknown",
                    source_label="staging",
                    source_kind="prompt_optimizer",
                    company_prompt_body=company_block,
                    tools_policy_prompt=tools_block,
                    validation_passed=None,
                ),
            }
        except Exception as block_extract_err:
            logger.warning(
                "Failed to extract prompt block updates from optimizer prompt: %s",
                block_extract_err,
            )
            prompt_block_updates = {}

    if field_updates or prompt_block_updates:
        try:
            org_uuid = UUID(organization_id)
            sa_repo = SalesAgentRepository(session)
            sales_agent = await sa_repo.get_by_organization_id(org_uuid)
            if sales_agent:
                async with session.begin_nested():
                    for field_name, field_value in field_updates.items():
                        if hasattr(sales_agent, field_name):
                            setattr(sales_agent, field_name, field_value)
                    for field_name, field_value in prompt_block_updates.items():
                        if hasattr(sales_agent, field_name):
                            setattr(sales_agent, field_name, field_value)
                logger.info(
                    "Optimizer DB writeback for org %s: updated fields %s and prompt blocks=%s",
                    organization_id,
                    list(field_updates.keys()),
                    bool(prompt_block_updates),
                )
            else:
                logger.warning(
                    "No sales agent found for org %s; skipping DB writeback",
                    organization_id,
                )
        except Exception as db_err:
            logger.warning(
                "Failed to write optimizer changes back to DB for org %s: %s",
                organization_id,
                db_err,
            )


async def _apply_reviewed_prompt_and_validate(
    *,
    session: AsyncSession,
    batch,
    organization_id: str,
    user_id: Optional[str],
):
    from prompt_optimizer.services.prompt_uploader import PromptUploader
    from prompt_optimizer.services.ab_test_service import ABTestService
    from prompt_optimizer.services.tracking_service import TrackingService
    from prompt_optimizer.schemas.models import OptimizationRunStatus
    from .batch_eval_service import load_org_prompt

    workflow_config = dict(batch.workflow_config or {})
    review_artifacts = workflow_config.get("_review_artifacts") or {}
    prompt_text = workflow_config.get("_approved_prompt_text") or review_artifacts.get("updated_prompt")
    if not prompt_text:
        raise ValueError("No reviewed prompt text available to apply")

    optimization_run_id = str(batch.optimization_run_id) if batch.optimization_run_id else None
    if not optimization_run_id:
        raise ValueError("Workflow batch is missing an optimization run id")

    _production_prompt, prompt_obj, prompt_name = await asyncio.to_thread(
        load_org_prompt, organization_id
    )
    production_version = (
        review_artifacts.get("original_prompt_version")
        or str(getattr(prompt_obj, "version", "unknown"))
    )

    uploader = PromptUploader()
    success, version = await uploader.upload_prompt(
        prompt_name=prompt_name,
        prompt_text=prompt_text,
        label="staging",
        metadata={"optimization_run_id": optimization_run_id},
        config={
            "source": "prompt-optimizer",
            "organization_id": organization_id,
        },
    )
    if not success:
        raise RuntimeError("Failed to upload reviewed prompt to Langfuse")

    original_prompt = review_artifacts.get("original_prompt") or _production_prompt

    # Unified DB writeback (metadata upsert + sales_agent fields + KG hook if KG-triggered).
    # For KG runs this raises on any atomicity violation; the caller (run_workflow)
    # translates the exception into a failed batch + KG reconciliation.
    await _persist_apply_results(
        session=session,
        batch=batch,
        organization_id=organization_id,
        prompt_name=prompt_name,
        prompt_text=prompt_text,
        original_prompt=original_prompt,
        version=version,
        user_id=user_id,
        workflow_config=workflow_config,
        review_artifacts=review_artifacts,
        optimization_run_id=optimization_run_id,
    )

    tracking = TrackingService()
    await tracking.update_run_prompt(
        run_id=optimization_run_id,
        original_version=production_version,
        new_version=version or "unknown",
        prompt_diff=review_artifacts.get("diff_summary") or "",
    )

    # Snapshot everything we need from the ORM batch into plain locals
    # BEFORE releasing the session. After ``session.close()`` the batch
    # instance is detached, and even with ``expire_on_commit=False`` it's
    # safer not to touch its ORM attributes across the long A/B test.
    batch_id_str = str(batch.id)
    batch_dataset_names = list(batch.dataset_names) if batch.dataset_names else None
    existing_aggregate_metrics = dict(batch.aggregate_metrics or {})

    # Persist early DB work (prompt-version metadata, sales-agent writeback)
    # and release the connection back to the pool before the long-running
    # A/B test. Holding the session idle through a multi-minute
    # ``run_ab_test`` call causes Supavisor / asyncpg to close the socket
    # underneath us, which breaks the next UPDATE with
    # ``ConnectionDoesNotExistError: connection was closed in the middle
    # of operation``. Mirrors the pattern used in ``step_optimize`` and
    # ``step_post_review._generate_changes``.
    #
    # NOTE: no retry here — a rollback would discard the staged writes
    # from _persist_apply_results (metadata upsert, sales_agent writeback,
    # KG resolution) and the retry would commit an empty transaction.
    # Callers (run_workflow, SFN Lambda) already handle errors by marking
    # the batch as failed.
    await session.commit()
    await session.close()

    ab_dataset_names = list(
        batch_dataset_names or workflow_config.get("dataset_names") or []
    )
    enable_ab_test = workflow_config.get("enable_ab_test", True)
    ab_result = None
    if enable_ab_test:
        ab_test_service = ABTestService()
        use_full_ab_test = workflow_config.get("_entrypoint") == "generate_changes"
        if (
            not use_full_ab_test
            and workflow_config.get("mode", "batch_simulation") == "batch_simulation"
        ):
            ab_result = await ab_test_service.run_ab_test_staging_only(
                optimization_run_id=optimization_run_id,
                organization_id=organization_id,
                prompt_name=prompt_name,
                staging_prompt_text=prompt_text,
                staging_version=version,
                production_version=production_version,
                source_eval_batch_id=batch_id_str,
                user_id=user_id,
                dataset_names=batch_dataset_names,
            )
        else:
            ab_result = await ab_test_service.run_ab_test(
                optimization_run_id=optimization_run_id,
                organization_id=organization_id,
                prompt_name=prompt_name,
                production_prompt_text=review_artifacts.get("original_prompt") or _production_prompt,
                staging_prompt_text=prompt_text,
                production_version=production_version,
                staging_version=version,
                user_id=user_id,
                dataset_names=ab_dataset_names or None,
            )

    result_value = ab_result.result if ab_result is not None else None
    if enable_ab_test and ab_result is not None:
        if result_value == "passed":
            final_status = "workflow_complete"
            final_run_status = OptimizationRunStatus.AB_PASSED
        elif result_value == "failed":
            final_status = "workflow_complete_regression"
            final_run_status = OptimizationRunStatus.AB_FAILED
        else:
            final_status = "workflow_complete_inconclusive"
            final_run_status = OptimizationRunStatus.REVIEW
    else:
        final_status = "workflow_complete"
        final_run_status = OptimizationRunStatus.REVIEW

    final_aggregate_metrics = {
        **existing_aggregate_metrics,
        "applied_prompt_version": version,
        "review_apply_completed_at": datetime.now(timezone.utc).isoformat(),
    }
    workflow_config.pop("_approved_prompt_text", None)
    workflow_config.pop("_approved_summary", None)
    workflow_config.pop("_approved_full_summary", None)
    workflow_config.pop("_post_review_action", None)
    final_workflow_config = workflow_config

    # Mutate the (detached) in-memory batch object so callers that keep a
    # reference to it see the final state without re-hydrating from the
    # DB. These are pure attribute assignments — no lazy loads triggered.
    batch.status = final_status
    batch.aggregate_metrics = final_aggregate_metrics
    batch.workflow_config = final_workflow_config

    # Persist the final state on a fresh session — the original session
    # was released before the A/B test so that its connection could be
    # recycled rather than dying idle in Supavisor.
    from evals.workflow_steps.base import get_db_session, load_batch

    from db.utils import is_transient_connection_error

    for _persist_attempt in range(2):
        persist_session = await get_db_session()
        try:
            persist_batch = await load_batch(
                persist_session, batch_id_str, organization_id
            )
            persist_batch.status = final_status
            persist_batch.aggregate_metrics = final_aggregate_metrics
            persist_batch.workflow_config = final_workflow_config
            await persist_session.commit()
            break
        except Exception as exc:
            if _persist_attempt == 0 and is_transient_connection_error(exc):
                logger.warning(
                    "Transient DB error persisting final state for batch %s, "
                    "retrying with fresh session: %s",
                    batch_id_str, exc,
                )
                continue
            raise
        finally:
            await persist_session.close()

    await tracking.update_run_status(optimization_run_id, final_run_status)

    logger.info(
        "Workflow batch %s: reviewed prompt applied (version=%s, ab_result=%s)",
        batch_id_str,
        version,
        result_value or "skipped",
    )


async def run_workflow(
    session: AsyncSession,
    organization_id: str,
    config: dict,
    user_id: Optional[str] = None,
    batch_id: Optional[str] = None,
):
    """
    Execute the full optimization workflow.

    Args:
        session: Async DB session
        organization_id: Organization UUID
        config: Workflow configuration dict (from OptimizationWorkflowRequest)
        user_id: Optional user ID for tracking
        batch_id: Optional pre-created batch ID (from the router start endpoint)
    """
    from db.models.eval_dataset import EvalSimulationBatch
    from .batch_eval_service import (
        load_org_prompt,
        run_batch_experiments_core,
        poll_batch_scores_core,
    )

    now = datetime.now(timezone.utc)
    await _concurrency_guard(
        session,
        organization_id=organization_id,
        now=now,
        exclude_batch_id=batch_id,
    )

    mode = config.get("mode", "batch_simulation")

    # Determine resume point — if the batch exists and has a recorded
    # last_completed_step, skip already-finished steps (#12).
    _STEP_ORDER = [
        "generating_dataset",
        "selecting_datasets",
        "prepare_batch",
        "running_experiments",
        "polling_scores",
        "optimizing",
    ]
    resume_after: str | None = None
    existing_batch = None
    if batch_id:
        result = await session.execute(
            select(EvalSimulationBatch).where(
                EvalSimulationBatch.id == batch_id,
                EvalSimulationBatch.organization_id == organization_id,
            )
        )
        existing_batch = result.scalar_one_or_none()
        if existing_batch:
            wc = existing_batch.workflow_config or {}
            resume_after = wc.get("last_completed_step")
            if resume_after:
                logger.info(
                    f"Resuming workflow batch {batch_id} after step '{resume_after}'"
                )

    if existing_batch:
        existing_workflow_config = dict(existing_batch.workflow_config or {})
        post_review_action = existing_workflow_config.get("_post_review_action")
        is_initial_generate_changes_pass = (
            config.get("_entrypoint") == "generate_changes"
            and post_review_action is None
            and existing_batch.status in {"pending", "generating_changes"}
            and not existing_workflow_config.get("_approved_prompt_text")
        )

        if is_initial_generate_changes_pass:
            from prompt_optimizer.schemas.models import OptimizationConfig, OptimizationRunStatus
            from prompt_optimizer.pipeline import PromptOptimizationPipeline

            await _check_cancelled(session, batch_id)

            existing_batch.status = "generating_changes"
            await session.commit()

            async def _cancel_ck() -> None:
                await _check_cancelled(session, batch_id)

            opt_config = OptimizationConfig(
                organization_id=organization_id,
                optimization_intent="targeted_revision",
                score_threshold=_normalize_score_threshold(
                    config.get("_normalized_score_threshold", config.get("score_threshold", 60))
                ),
                max_changes=config.get("max_changes", 5),
                enable_ab_test=config.get("enable_ab_test", True),
                user_id=user_id,
                improvement_request=config.get("improvement_request"),
                verbatim_content=config.get("verbatim_content"),
                improvement_focus_summary=config.get("improvement_focus_summary"),
                unchanged_areas_summary=config.get("unchanged_areas_summary"),
                requested_change_style=config.get("requested_change_style"),
                planner_reasoning_summary=config.get("planner_reasoning_summary"),
                must_preserve=config.get("must_preserve"),
                target_section_rationales=config.get("target_section_rationales"),
                target_policy_prompt_names=config.get("target_policy_prompt_names"),
                pause_before_apply=True,
                existing_run_id=(
                    str(existing_batch.optimization_run_id)
                    if existing_batch.optimization_run_id
                    else None
                ),
                skip_trace_fetch=True,
                base_prompt_version=config.get("base_version"),
            )

            pipeline = PromptOptimizationPipeline()
            pipeline_timeout = config.get("pipeline_timeout", 2700)
            opt_result = await asyncio.wait_for(
                _retry_pipeline(pipeline, opt_config, cancellation_check=_cancel_ck),
                timeout=pipeline_timeout,
            )

            if opt_result.status == OptimizationRunStatus.FAILED:
                raise RuntimeError(
                    opt_result.error or "Optimization pipeline returned failed status"
                )

            # Re-check cancellation before writing the final status so we
            # never overwrite a concurrent cancel with awaiting_review.
            await _check_cancelled(session, batch_id)

            existing_batch.optimization_run_id = opt_result.run_id

            if opt_result.feedback_output or opt_result.correction_output:
                review_artifacts = _build_review_artifacts(opt_result)
                conversational_summary = await _generate_conversational_summary(
                    existing_workflow_config, review_artifacts,
                )
                if conversational_summary:
                    review_artifacts["conversational_summary"] = conversational_summary
                existing_workflow_config["_review_artifacts"] = review_artifacts
                existing_batch.workflow_config = existing_workflow_config

            if opt_result.rewriter_output and _has_reviewable_changes(opt_result):
                existing_batch.status = "awaiting_review"
            elif _has_no_change_result(opt_result):
                existing_batch.status = "workflow_complete_no_changes"
            else:
                existing_batch.status = "workflow_complete"

            await session.commit()

            return {
                "batch_id": str(existing_batch.id),
                "status": existing_batch.status,
                "optimization_run_id": opt_result.run_id,
                "prompt_name": opt_result.prompt_name,
            }

        if post_review_action == "run_scores" or existing_batch.status == "running_preview_experiments":
            workflow_config = existing_workflow_config
            review_artifacts = workflow_config.get("_review_artifacts") or {}
            approved_prompt = (
                workflow_config.get("_approved_prompt_text")
                or review_artifacts.get("updated_prompt")
            )
            if not approved_prompt:
                raise ValueError("No reviewed prompt text available for simulations and scoring")

            dataset_names = list(
                existing_batch.dataset_names or workflow_config.get("dataset_names") or []
            )
            if not dataset_names and workflow_config.get("auto_discover_datasets", False):
                from prompt_optimizer.services.ab_test_service import ABTestService

                ab_svc = ABTestService()
                discovered = await ab_svc._find_org_datasets(organization_id)
                dataset_names = [item.dataset_name for item in (discovered or [])]

            if not dataset_names:
                raise ValueError(
                    "No datasets available for simulations and scoring — provide dataset_names "
                    "or enable auto_discover_datasets"
                )

            from evaluators.langfuse_evaluator_service import get_dataset as lf_get_dataset

            async def _validate_dataset(ds_name: str):
                lf_ds = await asyncio.to_thread(lf_get_dataset, ds_name)
                if not lf_ds:
                    raise ValueError(f"Dataset '{ds_name}' not found in Langfuse")
                ds_metadata = getattr(lf_ds, "metadata", {}) or {}
                ds_org = ds_metadata.get("organization_id")
                if ds_org != organization_id:
                    raise ValueError(
                        f"Dataset '{ds_name}' does not belong to organization {organization_id}"
                    )

            await asyncio.gather(*[_validate_dataset(ds_name) for ds_name in dataset_names])

            existing_batch.dataset_names = dataset_names
            workflow_config["dataset_names"] = dataset_names
            existing_batch.workflow_config = workflow_config
            await session.commit()

            aggregate_before = dict(existing_batch.aggregate_metrics or {})
            experiment_name = (
                config.get("experiment_name") or existing_batch.name or "workflow-preview"
            )
            prompt_name = (
                existing_batch.prompt_name or config.get("_prompt_name") or "unknown-prompt"
            )

            existing_batch.status = "running_preview_experiments"
            await session.commit()

            all_run_items, completed_count = await run_batch_experiments_core(
                session=session,
                batch=existing_batch,
                organization_id=organization_id,
                prompt_text=approved_prompt,
                prompt_obj=None,
                prompt_name=prompt_name,
                experiment_name=f"{experiment_name}-preview",
                max_turns=config.get("max_turns", 18),
                use_single_shot=config.get("use_single_shot", False),
                max_concurrency=config.get("max_concurrency", 8),
                user_id=user_id,
                prompt_version_label="preview",
                run_custom_evaluators=config.get("run_custom_evaluators", True),
                is_workflow=True,
            )

            if completed_count == 0:
                raise RuntimeError("All preview experiments failed — no completed runs")

            existing_batch.status = "scoring_preview"
            await session.commit()

            score_result = await poll_batch_scores_core(
                session=session,
                batch=existing_batch,
                organization_id=organization_id,
                max_wait_seconds=config.get("max_wait_seconds", 180),
                run_custom_evaluators=config.get("run_custom_evaluators", True),
                is_workflow=True,
            )

            preview_scores = score_result.get("aggregate_metrics") or {}
            existing_batch.aggregate_metrics = {
                **aggregate_before,
                "post_change_scores": preview_scores,
                "preview_runs_completed": completed_count,
            }
            workflow_config.pop("_post_review_action", None)
            existing_batch.workflow_config = workflow_config
            existing_batch.status = "scores_ready"
            await session.commit()

            logger.info(
                "Workflow batch %s: preview scoring complete (%s/%s items scored)",
                existing_batch.id,
                preview_scores.get("scored_items"),
                preview_scores.get("total_items"),
            )

            return {
                "batch_id": str(existing_batch.id),
                "status": existing_batch.status,
                "completed_runs": len(all_run_items),
                "scored_items": preview_scores.get("scored_items"),
            }

        should_apply_reviewed_prompt = (
            existing_batch.status == "applying_changes"
            or post_review_action in {"save", "run_ab_test"}
            or (
                post_review_action is None
                and existing_workflow_config.get("_approved_prompt_text")
            )
        )
        if should_apply_reviewed_prompt:
            await _apply_reviewed_prompt_and_validate(
                session=session,
                batch=existing_batch,
                organization_id=organization_id,
                user_id=user_id,
            )
            return {
                "batch_id": batch_id,
                "status": existing_batch.status,
                "optimization_run_id": str(existing_batch.optimization_run_id)
                if existing_batch.optimization_run_id
                else None,
            }

    # Stages the KG auto-apply flow bypasses entirely — the gap itself is the
    # evidence, so dataset generation/selection and running/polling evals add no
    # signal. generate_changes already uses skip_trace_fetch=True at the optimizer
    # level; skip_baseline_scoring here prevents this wrapper from even setting
    # those stages up.
    _BASELINE_SCORING_STEPS: frozenset = frozenset(
        {
            "generating_dataset",
            "selecting_datasets",
            "running_experiments",
            "polling_scores",
        }
    )
    _skip_baseline_scoring = bool(config.get("skip_baseline_scoring"))

    def _should_skip(step_name: str) -> bool:
        """Return True if the step should be skipped.

        A step is skipped when either:
          - skip_baseline_scoring is set and the step is a baseline-scoring stage, OR
          - the step was already completed in a previous attempt (resume-after).
        """
        if _skip_baseline_scoring and step_name in _BASELINE_SCORING_STEPS:
            return True
        if not resume_after:
            return False
        try:
            return _STEP_ORDER.index(step_name) <= _STEP_ORDER.index(resume_after)
        except ValueError:
            return False

    async def _mark_step_complete(batch_obj, step_name: str):
        """Persist the last completed step in workflow_config for resumability."""
        wc = batch_obj.workflow_config or {}
        wc["last_completed_step"] = step_name
        batch_obj.workflow_config = wc
        await session.commit()

    step_timings: dict[str, float] = {}

    try:
        step_start = time.monotonic()

        # ─────────────────────────────────────────────────────────────
        # LIVE TRACES MODE — skip batch sim, go to optimizer pipeline
        # ─────────────────────────────────────────────────────────────
        if mode == "live_traces":
            from prompt_optimizer.schemas.models import OptimizationConfig, OptimizationRunStatus
            from prompt_optimizer.pipeline import PromptOptimizationPipeline

            # Reuse batch loaded during resume logic, or create new one
            if batch_id and existing_batch:
                batch = existing_batch
            elif batch_id:
                raise ValueError(f"Batch {batch_id} not found for org {organization_id}")
            else:
                batch = EvalSimulationBatch(
                    organization_id=organization_id,
                    name=f"live-traces-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}",
                    prompt_name=config.get("_prompt_name", ""),
                    dataset_names=[],
                    status="fetching_traces",
                    workflow_config={k: v for k, v in config.items() if not k.startswith("_")},
                    created_by_user_id=user_id,
                )
                session.add(batch)
                await session.flush()
                batch_id = str(batch.id)

            batch.status = "fetching_traces"
            await session.commit()

            # Parse optional date overrides
            since_date = config.get("override_since_date")
            until_date = config.get("override_until_date")
            if isinstance(since_date, str):
                since_date = datetime.fromisoformat(since_date)
            if isinstance(until_date, str):
                until_date = datetime.fromisoformat(until_date)

            opt_config = OptimizationConfig(
                organization_id=organization_id,
                optimization_intent=config.get("optimization_intent") or "score_driven",
                since_date=since_date,
                until_date=until_date,
                max_traces=config.get("max_traces", 500),
                score_threshold=_normalize_score_threshold(
                    config.get("_normalized_score_threshold", config.get("score_threshold", 60))
                ),
                max_changes=config.get("max_changes", 5),
                enable_ab_test=config.get("enable_ab_test", True),
                user_id=user_id,
                qualification_filter=config.get("qualification_filter", False),
                trace_quality_filter=config.get("trace_quality_filter"),
                select_criteria_keys=config.get("select_criteria_keys"),
                langfuse_tags=config.get("langfuse_tags"),
                improvement_request=config.get("improvement_request"),
                verbatim_content=config.get("verbatim_content"),
                improvement_focus_summary=config.get("improvement_focus_summary"),
                unchanged_areas_summary=config.get("unchanged_areas_summary"),
                requested_change_style=config.get("requested_change_style"),
                planner_reasoning_summary=config.get("planner_reasoning_summary"),
                must_preserve=config.get("must_preserve"),
                target_section_rationales=config.get("target_section_rationales"),
                target_policy_prompt_names=config.get("target_policy_prompt_names"),
                pause_before_apply=config.get("pause_before_apply", False),
                base_prompt_version=config.get("base_version"),
                # Smart trace selection (threaded from scheduled pipeline config)
                min_session_turns=config.get("min_session_turns", 0),
                exclude_errored=config.get("exclude_errored", False),
                max_traces_per_day=config.get("max_traces_per_day", 0),
                # source_eval_batch_id NOT set → pipeline uses live trace fetch
            )

            step_timings["fetching_traces"] = time.monotonic() - step_start

            step_start = time.monotonic()
            if batch_id:
                await _check_cancelled(session, batch_id)
            batch.status = "optimizing"
            await session.commit()

            # Build cancellation callback for live-traces pipeline
            _lt_cancel_ck = None
            if batch_id:
                async def _lt_cancel_ck() -> None:
                    await _check_cancelled(session, batch_id)

            pipeline = PromptOptimizationPipeline()
            pipeline_timeout = config.get("pipeline_timeout", 2700)  # 45 min default
            opt_result = await asyncio.wait_for(
                _retry_pipeline(pipeline, opt_config, cancellation_check=_lt_cancel_ck),
                timeout=pipeline_timeout,
            )

            if opt_result.status == OptimizationRunStatus.FAILED:
                raise RuntimeError(
                    opt_result.error or "Optimization pipeline returned failed status"
                )

            step_timings["optimizing"] = time.monotonic() - step_start

            batch.optimization_run_id = opt_result.run_id
            batch.aggregate_metrics = {
                **(batch.aggregate_metrics or {}),
                "step_timings": {k: round(v, 2) for k, v in step_timings.items()},
            }
            workflow_config = dict(batch.workflow_config or {})
            if opt_result.feedback_output or opt_result.correction_output:
                review_artifacts = _build_review_artifacts(opt_result)
                conversational_summary = await _generate_conversational_summary(
                    workflow_config, review_artifacts,
                )
                if conversational_summary:
                    review_artifacts["conversational_summary"] = conversational_summary
                workflow_config["_review_artifacts"] = review_artifacts
                batch.workflow_config = workflow_config

            if (
                config.get("pause_before_apply")
                and opt_result.rewriter_output
                and _has_reviewable_changes(opt_result)
            ):
                batch.status = "awaiting_review"
                await session.commit()

                logger.info(
                    "Live-traces workflow %s paused for review before apply",
                    batch_id,
                )
                return {
                    "batch_id": batch_id,
                    "status": batch.status,
                    "optimization_run_id": opt_result.run_id,
                }

            # Check for no-changes scenario (pipeline completed with warnings)
            has_no_changes = _has_no_change_result(opt_result)

            if has_no_changes:
                batch.status = "workflow_complete_no_changes"
            elif opt_result.ab_test_result:
                ab_result = opt_result.ab_test_result.result
                if ab_result == "passed":
                    batch.status = "workflow_complete"
                elif ab_result == "failed":
                    batch.status = "workflow_complete_regression"
                else:
                    batch.status = "workflow_complete_inconclusive"
            else:
                batch.status = "workflow_complete"

            await session.commit()

            logger.info(
                f"Live-traces workflow {batch_id}: complete. "
                f"Run ID: {opt_result.run_id}, "
                f"AB result: {opt_result.ab_test_result.result if opt_result.ab_test_result else 'N/A'}"
            )

            return {
                "batch_id": batch_id,
                "status": batch.status,
                "optimization_run_id": opt_result.run_id,
                "prompt_name": opt_result.prompt_name,
                "new_prompt_version": opt_result.new_prompt_version,
                "ab_test_result": (
                    opt_result.ab_test_result.result
                    if opt_result.ab_test_result
                    else None
                ),
            }

        # ─────────────────────────────────────────────────────────────
        # BATCH SIMULATION MODE
        # ─────────────────────────────────────────────────────────────

        # Step 0: Generate dataset if requested (Component 3)
        # ─────────────────────────────────────────────────────────────
        generate_config = config.get("generate_dataset")
        if generate_config and not _should_skip("generating_dataset"):
            from evals.services import (
                generate_personas_with_gemini,
                gather_persona_generation_interviewer_context,
            )
            from evaluators.eval_db_service import create_langfuse_dataset, add_persona_input_to_langfuse

            # Update batch status if batch exists
            if batch_id:
                result = await session.execute(
                    select(EvalSimulationBatch).where(
                        EvalSimulationBatch.id == batch_id,
                    )
                )
                batch_for_gen = result.scalar_one_or_none()
                if batch_for_gen:
                    batch_for_gen.status = "generating_dataset"
                    await session.commit()

            logger.info(f"Generating dataset for org {organization_id}")
            ds_name = generate_config["dataset_name"]
            interviewer_context = await asyncio.wait_for(
                gather_persona_generation_interviewer_context(
                    session=session,
                    organization_id=organization_id,
                ),
                timeout=_INTERVIEWER_CONTEXT_TIMEOUT_SECONDS,
            )
            personas = await asyncio.wait_for(
                asyncio.to_thread(
                    generate_personas_with_gemini,
                    num_personas=generate_config.get("num_personas", 10),
                    dataset_name=ds_name,
                    interviewer_context=interviewer_context,
                ),
                timeout=_PERSONA_GENERATION_TIMEOUT_SECONDS,
            )
            if not personas:
                raise RuntimeError(
                    f"Dataset generation produced 0 personas for org {organization_id} — "
                    f"check Gemini API quota/configuration"
                )
            await asyncio.wait_for(
                asyncio.to_thread(
                    create_langfuse_dataset,
                    name=ds_name,
                    description="Auto-generated for workflow",
                    metadata={"organization_id": organization_id, "source": "workflow"},
                ),
                timeout=_DATASET_CREATE_TIMEOUT_SECONDS,
            )

            upload_semaphore = asyncio.Semaphore(_PERSONA_UPLOAD_CONCURRENCY)

            async def _upload_persona(persona: Any) -> None:
                async with upload_semaphore:
                    await asyncio.wait_for(
                        asyncio.to_thread(
                            add_persona_input_to_langfuse,
                            dataset_name=ds_name,
                            input_data=persona.model_dump(),
                            metadata={"organization_id": organization_id},
                        ),
                        timeout=_PERSONA_UPLOAD_TIMEOUT_SECONDS,
                    )

            await asyncio.gather(*[_upload_persona(p) for p in personas])
            # Prepend generated dataset to the list
            existing_ds = config.get("dataset_names") or []
            config["dataset_names"] = [ds_name] + existing_ds
            logger.info(f"Generated dataset '{ds_name}' with {len(personas)} personas")

            step_timings["generating_dataset"] = time.monotonic() - step_start

        step_start = time.monotonic()
        # ─────────────────────────────────────────────────────────────
        # Step 1: Select / discover datasets
        # ─────────────────────────────────────────────────────────────
        # Normalize to [] so downstream len()/iteration is always safe.
        # KG auto-apply runs set skip_baseline_scoring=True and never provide
        # dataset_names, which would leave this None and crash at line ~1340.
        dataset_names = config.get("dataset_names") or []
        logger.info(
            "Workflow dataset selection for org %s: mode=%s dataset_names=%s "
            "auto_discover_datasets=%s",
            organization_id,
            mode,
            dataset_names,
            config.get("auto_discover_datasets", False),
        )

        if not _should_skip("selecting_datasets"):
            auto_discover = config.get("auto_discover_datasets", False)

            if auto_discover:
                logger.info(f"Auto-discovering datasets for org {organization_id}")
                from prompt_optimizer.services.ab_test_service import ABTestService

                ab_svc = ABTestService()
                discovered = await ab_svc._find_org_datasets(organization_id)
                dataset_names = [d.dataset_name for d in discovered] if discovered else []
                logger.info(f"Discovered {len(dataset_names)} datasets: {dataset_names}")

            if not dataset_names:
                raise ValueError("No datasets available — provide dataset_names or enable auto_discover_datasets")

            # Validate datasets are org-specific (parallel)
            from evaluators.langfuse_evaluator_service import get_dataset as lf_get_dataset

            async def _validate_dataset(ds_name: str):
                lf_ds = await asyncio.to_thread(lf_get_dataset, ds_name)
                if not lf_ds:
                    raise ValueError(f"Dataset '{ds_name}' not found in Langfuse")
                ds_metadata = getattr(lf_ds, "metadata", {}) or {}
                ds_org = ds_metadata.get("organization_id")
                if ds_org != organization_id:
                    raise ValueError(
                        f"Dataset '{ds_name}' does not belong to organization {organization_id}"
                    )

            await asyncio.gather(*[_validate_dataset(ds) for ds in dataset_names])

        step_timings["selecting_datasets"] = time.monotonic() - step_start

        step_start = time.monotonic()
        # ─────────────────────────────────────────────────────────────
        # Step 2: Load prompt and prepare / reuse batch
        # ─────────────────────────────────────────────────────────────
        logger.info(f"Preparing batch for org {organization_id} with {len(dataset_names)} datasets")

        # Re-use prompt info passed from router (avoids duplicate Langfuse call, see #9)
        prompt_text = config.get("_prompt_text")
        prompt_name = config.get("_prompt_name")
        prompt_obj = None

        if not _should_skip("prepare_batch"):
            if not prompt_text:
                prompt_text, prompt_obj, prompt_name = await asyncio.to_thread(
                    load_org_prompt, organization_id
                )

            if not prompt_text:
                from evaluators.sync_sales_agent_loader import (
                    get_sales_agent_by_org,
                    build_prompt_for_agent,
                )

                agents = await asyncio.to_thread(get_sales_agent_by_org, organization_id)
                if not agents:
                    raise ValueError("No sales agent found for organization")
                agent = agents[0]
                prompt_text, prompt_obj = await asyncio.to_thread(
                    build_prompt_for_agent, agent["id"], use_langfuse=True
                )
                prompt_name = f"org-prompt-{organization_id[:8]}"

            if not prompt_text:
                raise ValueError("Failed to load prompt for organization")

            experiment_name = config.get("experiment_name") or (
                f"workflow-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
            )

            # Reuse pre-created batch or create new one
            if batch_id:
                result = await session.execute(
                    select(EvalSimulationBatch).where(
                        EvalSimulationBatch.id == batch_id,
                        EvalSimulationBatch.organization_id == organization_id,
                    )
                )
                batch = result.scalar_one_or_none()
                if not batch:
                    raise ValueError(f"Pre-created batch {batch_id} not found")
                # Update batch with resolved dataset names and config
                batch.dataset_names = dataset_names
                batch.status = "selecting_datasets"
                batch.workflow_config = {k: v for k, v in config.items() if not k.startswith("_")}
                await session.commit()
            else:
                batch = EvalSimulationBatch(
                    organization_id=organization_id,
                    name=f"workflow-{experiment_name}",
                    prompt_name=prompt_name,
                    dataset_names=dataset_names,
                    status="selecting_datasets",
                    workflow_config={k: v for k, v in config.items() if not k.startswith("_")},
                    created_by_user_id=user_id,
                )
                session.add(batch)
                await session.flush()
                batch_id = str(batch.id)
                await session.commit()

            # Retroactively mark early steps now that batch exists
            if generate_config and not _should_skip("generating_dataset"):
                await _mark_step_complete(batch, "generating_dataset")
            if not _should_skip("selecting_datasets"):
                await _mark_step_complete(batch, "selecting_datasets")
            await _mark_step_complete(batch, "prepare_batch")
        else:
            # Resuming — reload the batch, prompt, and experiment name
            result = await session.execute(
                select(EvalSimulationBatch).where(
                    EvalSimulationBatch.id == batch_id,
                    EvalSimulationBatch.organization_id == organization_id,
                )
            )
            batch = result.scalar_one_or_none()
            if not batch:
                raise ValueError(f"Batch {batch_id} not found on resume")
            if not prompt_text:
                prompt_text, prompt_obj, prompt_name = await asyncio.to_thread(
                    load_org_prompt, organization_id
                )
            if not prompt_name:
                prompt_name = batch.prompt_name
            experiment_name = config.get("experiment_name") or batch.name or "workflow"

        logger.info(f"Workflow: using batch {batch_id}")
        step_timings["prepare_batch"] = time.monotonic() - step_start

        # ─────────────────────────────────────────────────────────────
        # Step 3: Run experiments
        # ─────────────────────────────────────────────────────────────
        step_start = time.monotonic()

        if batch_id:
            await _check_cancelled(session, batch_id)

        if not _should_skip("running_experiments"):
            batch.status = "running_experiments"
            await session.commit()

            all_run_items, completed_count = await run_batch_experiments_core(
                session=session,
                batch=batch,
                organization_id=organization_id,
                prompt_text=prompt_text,
                prompt_obj=prompt_obj,
                prompt_name=prompt_name,
                experiment_name=experiment_name,
                max_turns=config.get("max_turns", 18),
                use_single_shot=config.get("use_single_shot", False),
                max_concurrency=config.get("max_concurrency", 8),
                user_id=user_id,
                run_custom_evaluators=config.get("run_custom_evaluators", True),
                is_workflow=True,
            )

            if completed_count == 0:
                raise RuntimeError("All experiments failed — no completed runs")

            logger.info(
                f"Workflow batch {batch_id}: "
                f"{completed_count}/{len(dataset_names)} experiments completed"
            )
            await _mark_step_complete(batch, "running_experiments")
        else:
            logger.info(f"Skipping step running_experiments (already completed)")

        step_timings["running_experiments"] = time.monotonic() - step_start

        # ─────────────────────────────────────────────────────────────
        # Step 4: Run custom evaluator scores
        # ─────────────────────────────────────────────────────────────
        step_start = time.monotonic()

        if batch_id:
            await _check_cancelled(session, batch_id)

        if not _should_skip("polling_scores"):
            batch.status = "scoring"
            await session.commit()

            score_result = await poll_batch_scores_core(
                session=session,
                batch=batch,
                organization_id=organization_id,
                max_wait_seconds=config.get("max_wait_seconds", 180),
                run_custom_evaluators=config.get("run_custom_evaluators", True),
                is_workflow=True,
            )

            logger.info(
                f"Workflow batch {batch_id}: scored "
                f"{score_result.get('scored_items', 0)}/{score_result.get('total_items', 0)} items"
            )
            await _mark_step_complete(batch, "polling_scores")
        else:
            logger.info(f"Skipping step polling_scores (already completed)")

        step_timings["polling_scores"] = time.monotonic() - step_start

        # ─────────────────────────────────────────────────────────────
        # Step 4.5: Knowledge-gap analysis (parallel, fire-and-forget)
        # ─────────────────────────────────────────────────────────────
        # Gated by the per-run `run_knowledge_gap_analysis` flag, set when
        # the user opts in via the simulations launch card on the Create
        # Version page. Kicked off after scoring so traces are guaranteed
        # to exist in Langfuse. Runs concurrently with optimization (which
        # depends only on scored traces, not on KG output) — keeps "Ready
        # for review" latency unchanged. Surfaces through the workflow
        # status endpoint via source_batch_id=batch.id.
        #
        # Wrapped in try/except so any failure here cannot abort the
        # workflow. The helper itself is idempotent (per-org advisory lock
        # plus in-flight check on source_type=simulated).
        if config.get("run_knowledge_gap_analysis", False):
            try:
                from evals.knowledge_gap_dispatch import (
                    maybe_trigger_simulation_kg_analysis,
                )
                await maybe_trigger_simulation_kg_analysis(
                    session=session,
                    batch=batch,
                    user_id=user_id,
                    bypass_status_check=True,
                )
            except Exception:
                logger.exception(
                    "KG auto-trigger failed for workflow batch %s — workflow continues",
                    batch_id,
                )

        # ─────────────────────────────────────────────────────────────
        # Step 5: Trigger optimizer (always, regardless of scores)
        # ─────────────────────────────────────────────────────────────
        step_start = time.monotonic()
        opt_result = None

        if batch_id:
            await _check_cancelled(session, batch_id)

        if not _should_skip("optimizing"):
            batch.status = "optimizing"
            await session.commit()

            from prompt_optimizer.schemas.models import (
                OptimizationConfig,
                OptimizationRunStatus,
            )
            from prompt_optimizer.pipeline import PromptOptimizationPipeline

            opt_config = OptimizationConfig(
                organization_id=organization_id,
                optimization_intent=config.get("optimization_intent") or "score_driven",
                score_threshold=_normalize_score_threshold(
                    config.get("_normalized_score_threshold", config.get("score_threshold", 60))
                ),
                max_changes=config.get("max_changes", 5),
                pause_before_apply=config.get("pause_before_apply", False),
                enable_ab_test=config.get("enable_ab_test", True),
                user_id=user_id,
                source_eval_batch_id=batch_id,
                select_criteria_keys=config.get("select_criteria_keys"),
                dataset_names=dataset_names,
                improvement_request=config.get("improvement_request"),
                verbatim_content=config.get("verbatim_content"),
                improvement_focus_summary=config.get("improvement_focus_summary"),
                unchanged_areas_summary=config.get("unchanged_areas_summary"),
                requested_change_style=config.get("requested_change_style"),
                planner_reasoning_summary=config.get("planner_reasoning_summary"),
                must_preserve=config.get("must_preserve"),
                target_section_rationales=config.get("target_section_rationales"),
                target_policy_prompt_names=config.get("target_policy_prompt_names"),
                base_prompt_version=config.get("base_version"),
                # When skip_baseline_scoring is set (KG flow), the optimizer has no
                # eval evidence to read and must work from improvement_request only.
                # Matches the behavior of the /generate-changes entrypoint.
                skip_trace_fetch=_skip_baseline_scoring,
            )

            # Build cancellation callback for batch-sim pipeline
            _bs_cancel_ck = None
            if batch_id:
                async def _bs_cancel_ck() -> None:
                    await _check_cancelled(session, batch_id)

            pipeline = PromptOptimizationPipeline()
            pipeline_timeout = config.get("pipeline_timeout", 2700)  # 45 min default
            opt_result = await asyncio.wait_for(
                _retry_pipeline(pipeline, opt_config, cancellation_check=_bs_cancel_ck),
                timeout=pipeline_timeout,
            )

            if opt_result.status == OptimizationRunStatus.FAILED:
                raise RuntimeError(
                    opt_result.error or "Optimization pipeline returned failed status"
                )

            await _mark_step_complete(batch, "optimizing")
        else:
            logger.info("Skipping step optimizing (already completed)")

        step_timings["optimizing"] = time.monotonic() - step_start

        # Link optimization run to batch
        batch.optimization_run_id = opt_result.run_id if opt_result else None

        # Persist step timings in aggregate_metrics
        batch.aggregate_metrics = {
            **(batch.aggregate_metrics or {}),
            "step_timings": {k: round(v, 2) for k, v in step_timings.items()},
        }
        if opt_result and (opt_result.feedback_output or opt_result.correction_output):
            workflow_config = dict(batch.workflow_config or {})
            review_artifacts = _build_review_artifacts(opt_result)
            conversational_summary = await _generate_conversational_summary(
                workflow_config, review_artifacts,
            )
            if conversational_summary:
                review_artifacts["conversational_summary"] = conversational_summary
            workflow_config["_review_artifacts"] = review_artifacts
            batch.workflow_config = workflow_config

        if (
            config.get("pause_before_apply")
            and opt_result
            and opt_result.rewriter_output
            and _has_reviewable_changes(opt_result)
        ):
            batch.status = "awaiting_review"
            await session.commit()

            logger.info("Workflow batch %s paused for review before apply", batch_id)
            return {
                "batch_id": batch_id,
                "status": batch.status,
                "optimization_run_id": opt_result.run_id,
                "prompt_name": opt_result.prompt_name,
            }

        # Check for no-changes scenario (pipeline completed with warnings)
        has_no_changes = _has_no_change_result(opt_result) if opt_result else False

        # KG auto-apply path: when the pipeline produced a rewriter_output and
        # already uploaded to Langfuse (pause_before_apply=False), and this run
        # was triggered by the KG flow, call _persist_apply_results directly to
        # complete the DB writeback chain (metadata + sales_agent + KG resolution)
        # — NO second Langfuse upload.
        workflow_config_live = dict(batch.workflow_config or {})
        kg_summary_ids = workflow_config_live.get("knowledge_gap_summary_ids") or []
        # Tracks whether the KG auto-apply DB writeback actually completed.
        # Drives reconciliation routing below: only fire terminal reconciliation
        # when summaries are still locked (i.e. apply was skipped or failed).
        kg_auto_apply_succeeded = False
        if (
            kg_summary_ids
            and not has_no_changes
            and opt_result
            and opt_result.rewriter_output
            and opt_result.new_prompt_version is not None
            and opt_result.prompt_name
        ):
            review_artifacts = workflow_config_live.get("_review_artifacts") or {}
            rewriter_prompt_text = getattr(
                opt_result.rewriter_output, "updated_prompt", None
            ) or review_artifacts.get("updated_prompt")
            original_prompt = (
                review_artifacts.get("original_prompt")
                or batch.prompt_text
                or config.get("_prompt_text")
            )
            optimization_run_id_str = (
                str(opt_result.run_id)
                if opt_result.run_id
                else (str(batch.optimization_run_id) if batch.optimization_run_id else None)
            )
            try:
                if not rewriter_prompt_text:
                    raise RuntimeError(
                        "KG auto-apply has no rewritten prompt text to persist"
                    )
                if optimization_run_id_str is None:
                    raise RuntimeError(
                        "KG auto-apply has no optimization_run_id to persist"
                    )
                await _persist_apply_results(
                    session=session,
                    batch=batch,
                    organization_id=organization_id,
                    prompt_name=opt_result.prompt_name,
                    prompt_text=rewriter_prompt_text,
                    original_prompt=original_prompt,
                    version=opt_result.new_prompt_version,
                    user_id=user_id,
                    workflow_config=workflow_config_live,
                    review_artifacts=review_artifacts,
                    optimization_run_id=optimization_run_id_str,
                )
                kg_auto_apply_succeeded = True
            except Exception as apply_err:
                logger.exception(
                    "KG auto-apply writeback failed for batch %s; marking failed "
                    "and reconciling linked summaries",
                    batch_id,
                )
                batch.status = "failed"
                batch.aggregate_metrics = {
                    **(batch.aggregate_metrics or {}),
                    "workflow_error": f"KG auto-apply persist failed: {apply_err}",
                }
                await session.commit()
                await _reconcile_kg_summary_on_terminal_failure(session, batch)
                raise

        # Determine final status based on AB test outcome
        if has_no_changes:
            batch.status = "workflow_complete_no_changes"
        elif opt_result and opt_result.ab_test_result:
            ab_result = opt_result.ab_test_result.result
            if ab_result == "passed":
                batch.status = "workflow_complete"
            elif ab_result == "failed":
                batch.status = "workflow_complete_regression"
            else:
                batch.status = "workflow_complete_inconclusive"
        else:
            batch.status = "workflow_complete"

        await session.commit()

        # Terminal reconciliation: if this was a KG-triggered run that did NOT
        # end up persisting a prompt version (workflow_complete_no_changes) or
        # any other state that left summaries locked in resolving_via_prompt,
        # free those summaries back to active so the user can retry or dismiss.
        # Skip when the KG auto-apply already succeeded — the summaries are
        # already 'resolved' and reconciliation would be a misleading no-op.
        if (
            kg_summary_ids
            and not kg_auto_apply_succeeded
            and batch.status in (
                "workflow_complete",
                "workflow_complete_no_changes",
                "workflow_complete_regression",
                "workflow_complete_inconclusive",
            )
        ):
            await _reconcile_kg_summary_on_terminal_failure(session, batch)

        logger.info(
            f"Workflow batch {batch_id}: optimization complete. "
            f"Run ID: {opt_result.run_id if opt_result else 'N/A'}, "
            f"Status: {opt_result.status.value if opt_result else 'skipped'}, "
            f"AB result: {opt_result.ab_test_result.result if opt_result and opt_result.ab_test_result else 'N/A'}"
        )

        return {
            "batch_id": batch_id,
            "status": batch.status,
            "optimization_run_id": opt_result.run_id if opt_result else None,
            "prompt_name": opt_result.prompt_name if opt_result else None,
            "new_prompt_version": opt_result.new_prompt_version if opt_result else None,
            "ab_test_result": (
                opt_result.ab_test_result.result
                if opt_result and opt_result.ab_test_result
                else None
            ),
            "diff_summary": (
                opt_result.rewriter_output.diff_summary
                if opt_result and opt_result.rewriter_output
                else None
            ),
        }

    except WorkflowCancelledError:
        logger.info(
            "Workflow %s for org %s exiting early: cancelled externally",
            batch_id,
            organization_id,
        )
        # Status is already 'cancelled' in the DB — nothing to update.
        # Free any KG summaries locked in resolving_via_prompt so the user
        # can retry or dismiss them. Without this, externally-cancelled KG
        # runs would strand their linked summaries forever.
        if batch_id:
            try:
                await session.rollback()
                result = await session.execute(
                    select(EvalSimulationBatch).where(
                        EvalSimulationBatch.id == batch_id
                    )
                )
                batch = result.scalar_one_or_none()
                if batch is not None:
                    await _reconcile_kg_summary_on_terminal_failure(session, batch)
            except Exception:
                logger.exception(
                    "Failed to reconcile KG summaries after cancel for batch %s",
                    batch_id,
                )
        return {
            "batch_id": batch_id,
            "status": "cancelled",
        }

    except Exception as e:
        logger.error(f"Workflow failed for org {organization_id}: {e}", exc_info=True)

        # Update batch status if it exists
        if batch_id:
            try:
                await session.rollback()
                result = await session.execute(
                    select(EvalSimulationBatch).where(
                        EvalSimulationBatch.id == batch_id
                    )
                )
                batch = result.scalar_one_or_none()
                if batch and batch.status not in _TERMINAL_STATUSES:
                    batch.status = "failed"
                    # Store error in aggregate_metrics for visibility
                    batch.aggregate_metrics = {
                        **(batch.aggregate_metrics or {}),
                        "workflow_error": str(e),
                    }
                    await session.commit()
                    # Free any KG summaries locked in resolving_via_prompt for this batch.
                    await _reconcile_kg_summary_on_terminal_failure(session, batch)
            except Exception:
                logger.error("Failed to update batch status after workflow error")

        raise


async def _reconcile_kg_summary_on_terminal_failure(
    session: AsyncSession, batch
) -> None:
    """Release KG summaries locked in resolving_via_prompt back to active.

    Fires on `workflow_complete_no_changes`, `failed`, or any other terminal
    outcome where the prompt version was NOT successfully written. Runs in its
    own transaction so it persists even when the outer apply flow rolled back.
    """
    try:
        workflow_config = dict(batch.workflow_config or {})
    except Exception:
        workflow_config = {}
    kg_ids = workflow_config.get("knowledge_gap_summary_ids") or []
    if not kg_ids:
        return

    try:
        from db.models.knowledge_gap import KnowledgeGapSummary

        # Scope to the batch's org to avoid cross-org writes in pathological cases.
        result = await session.execute(
            select(KnowledgeGapSummary).where(
                KnowledgeGapSummary.organization_id == batch.organization_id,
                KnowledgeGapSummary.id.in_([str(sid) for sid in kg_ids]),
                KnowledgeGapSummary.status == "resolving_via_prompt",
            )
        )
        rows = list(result.scalars().all())
        if not rows:
            return
        # Surface the outcome so State 5 on the detail panel can render the
        # right badge + "Try again" affordance on the next summary fetch.
        # `failed` and `cancelled` are genuine failures; `*_no_changes` means
        # the optimizer ran but produced nothing applicable; everything else
        # (e.g. workflow_complete reached without the KG auto-apply block
        # firing — rewriter_output missing, or A/B regression) is an
        # `incomplete` outcome where the workflow technically finished but
        # didn't resolve the gap.
        if batch.status == "workflow_complete_no_changes":
            outcome_status = "no_changes"
        elif batch.status in ("failed", "cancelled"):
            outcome_status = "failed"
        else:
            outcome_status = "incomplete"
        outcome = {
            "status": outcome_status,
            "batch_id": str(batch.id),
            "failed_at": datetime.now(timezone.utc).isoformat(),
            "error": (batch.aggregate_metrics or {}).get("workflow_error"),
        }
        for row in rows:
            row.status = "active"
            row.last_prompt_update_outcome = outcome
        await session.commit()
        logger.info(
            "Reconciled %d KG summary row(s) from resolving_via_prompt back to active "
            "for batch %s (outcome=%s)",
            len(rows),
            batch.id,
            outcome_status,
        )
    except Exception:
        # Reconciliation is best-effort — never re-raise, or we'd mask the
        # original workflow failure the caller is about to re-raise.
        logger.exception(
            "Failed to reconcile KG summaries for terminal batch %s", batch.id
        )
