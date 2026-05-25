"""
Pipeline Orchestrator.

Main entry point for running the prompt optimization pipeline.
"""

import asyncio
import json
import logging
from datetime import datetime, timezone, timedelta
from collections.abc import Awaitable, Callable
from typing import Optional
from uuid import uuid4

from prompt_optimizer.schemas.models import (
    OptimizationConfig,
    OptimizationResult,
    OptimizationRunStatus,
    TraceFetchResult,
    LowScoreTrace,
    EvaluatorScore,
    EvaluatorStats,
    FailurePattern,
    FeedbackOutput,
    ResponsibleSection,
)
from prompt_optimizer.services.trace_fetcher import TraceFetcher
from prompt_optimizer.services.prompt_service import PromptService, PromptSection
from prompt_optimizer.services.tracking_service import TrackingService
from prompt_optimizer.services.prompt_uploader import PromptUploader
from prompt_optimizer.services.ab_test_service import ABTestService
from prompt_optimizer.agents.feedback_agent import FeedbackAgent
from prompt_optimizer.agents.correction_agent import CorrectionAgent
from prompt_optimizer.agents.rewriter_agent import RewriterAgent

logger = logging.getLogger(__name__)


class PromptOptimizationPipeline:
    """
    Orchestrates the full prompt optimization pipeline.
    
    Pipeline steps:
    1. Fetch traces from Langfuse since last run
    2. Filter for low-scoring traces
    3. Run Feedback Agent to analyze failures
    4. Run Correction Agent to generate change directives
    5. Run Rewriter Agent to apply changes
    6. Upload new prompt to Langfuse (staging label)
    7. Track results in Supabase
    """
    
    def __init__(self):
        """Initialize the pipeline components."""
        self.trace_fetcher = TraceFetcher()
        self.prompt_service = PromptService()
        self.tracking_service = TrackingService()
        self.prompt_uploader = PromptUploader()
        self.ab_test_service = ABTestService()
        self.feedback_agent = FeedbackAgent()
        self.correction_agent = CorrectionAgent()
        self.rewriter_agent = RewriterAgent()

    def _build_requested_change_feedback(
        self,
        *,
        config: OptimizationConfig,
        prompt_sections: list[PromptSection],
    ) -> FeedbackOutput | None:
        requested_summary = (
            config.improvement_request
            or config.improvement_focus_summary
            or "Apply the requested prompt revision."
        ).strip()
        allowed_policy_order = list(config.target_policy_prompt_names or [])
        allowed_policies = set(allowed_policy_order)

        candidate_sections = [
            section
            for section in prompt_sections
            if section.section_type != "LOCKED"
            and section.edit_mode != "none"
            and (not allowed_policies or section.policy_prompt_name in allowed_policies)
        ]
        if allowed_policy_order:
            ordered_sections: list[PromptSection] = []
            for policy_name in allowed_policy_order:
                ordered_sections.extend(
                    section
                    for section in candidate_sections
                    if section.policy_prompt_name == policy_name
                )
            candidate_sections = ordered_sections
        if not candidate_sections:
            candidate_sections = [
                section
                for section in prompt_sections
                if section.section_type != "LOCKED" and section.edit_mode != "none"
            ]
        if not candidate_sections:
            return None

        pattern_id = "requested_change"
        limited_sections = candidate_sections if allowed_policy_order else candidate_sections[: min(len(candidate_sections), 3)]

        return FeedbackOutput(
            failure_patterns=[
                FailurePattern(
                    pattern_id=pattern_id,
                    pattern_name="User-requested prompt revision",
                    description=requested_summary,
                    evaluators_affected=["user_request"],
                    example_reasoning=[requested_summary],
                    severity="medium",
                )
            ],
            responsible_sections=[
                ResponsibleSection(
                    section_name=section.name,
                    section_header=section.header,
                    line_start=section.line_start,
                    line_end=section.line_end,
                    issues=[requested_summary],
                    related_patterns=[pattern_id],
                    confidence=0.95,
                    policy_prompt_name=section.policy_prompt_name,
                    section_type=section.section_type,
                    policy_anchor_name=section.policy_anchor_name,
                    editable_line_start=section.editable_line_start,
                    editable_line_end=section.editable_line_end,
                    edit_mode=section.edit_mode,
                    editable_notes=section.editable_notes,
                    recommended_action=(
                        "add"
                        if config.requested_change_style == "add_subsection"
                        else "remove"
                        if config.requested_change_style == "remove_conflict"
                        else "modify"
                    ),
                    change_strategy=config.requested_change_style or "flexible",
                )
                for section in limited_sections
            ],
            severity_ranking=[pattern_id],
            summary=f"Requested revision for this run: {requested_summary}",
            total_traces_analyzed=0,
            total_low_scores=0,
        )

    def _merge_targeted_revision_feedback(
        self,
        *,
        requested_feedback: FeedbackOutput,
        evidence_feedback: FeedbackOutput,
    ) -> FeedbackOutput:
        allowed_policies = {
            section.policy_prompt_name
            for section in requested_feedback.responsible_sections
            if section.policy_prompt_name
        }
        if allowed_policies:
            filtered_evidence_sections = [
                section
                for section in evidence_feedback.responsible_sections
                if section.policy_prompt_name in allowed_policies
            ]
            allowed_pattern_ids = {
                pattern_id
                for section in filtered_evidence_sections
                for pattern_id in section.related_patterns
            }
            filtered_evidence_patterns = [
                pattern
                for pattern in evidence_feedback.failure_patterns
                if pattern.pattern_id in allowed_pattern_ids
            ]
            evidence_feedback = FeedbackOutput(
                failure_patterns=filtered_evidence_patterns,
                responsible_sections=filtered_evidence_sections,
                severity_ranking=[
                    pattern_id
                    for pattern_id in evidence_feedback.severity_ranking
                    if pattern_id in allowed_pattern_ids
                ],
                summary=evidence_feedback.summary,
                total_traces_analyzed=evidence_feedback.total_traces_analyzed,
                total_low_scores=evidence_feedback.total_low_scores,
            )

        requested_pattern_ids = {
            pattern.pattern_id for pattern in requested_feedback.failure_patterns
        }
        merged_patterns = list(requested_feedback.failure_patterns)
        merged_patterns.extend(
            pattern
            for pattern in evidence_feedback.failure_patterns
            if pattern.pattern_id not in requested_pattern_ids
        )

        seen_sections: set[tuple[str, str | None]] = set()
        merged_sections = []
        for section in [
            *requested_feedback.responsible_sections,
            *evidence_feedback.responsible_sections,
        ]:
            key = (section.section_name, section.policy_prompt_name)
            if key in seen_sections:
                continue
            seen_sections.add(key)
            merged_sections.append(section)

        merged_ranking = list(dict.fromkeys([
            *requested_feedback.severity_ranking,
            *evidence_feedback.severity_ranking,
        ]))

        evidence_summary = (evidence_feedback.summary or "").strip()
        requested_summary = (requested_feedback.summary or "").strip()
        merged_summary = requested_summary
        if not allowed_policies and evidence_summary and evidence_summary != requested_summary:
            merged_summary = f"{requested_summary}\n\nSupporting evidence: {evidence_summary}"

        return FeedbackOutput(
            failure_patterns=merged_patterns,
            responsible_sections=merged_sections,
            severity_ranking=merged_ranking,
            summary=merged_summary,
            total_traces_analyzed=evidence_feedback.total_traces_analyzed,
            total_low_scores=evidence_feedback.total_low_scores,
        )
    
    async def _preflight_custom_eval_scoring(
        self,
        *,
        organization_id: str,
        score_threshold: float = 0.6,
        select_criteria_keys: list[str] | None = None,
    ):
        """
        Return an async callback for use as ``preflight_callback`` in
        ``fetch_traces_with_scores``.

        The returned coroutine inspects **all** fetched traces (not just those
        already below the score threshold) for missing ``custom::`` scores,
        triggers the batch scoring service for those traces, and then
        re-fetches their scores into *scores_by_trace* so the downstream
        filtering can take the new custom eval scores into account.
        """

        # Hard cap on how many traces we send for preflight scoring.  Each
        # trace × criterion requires an LLM call, so scoring 100+ traces can
        # take 30+ minutes.  We cap at 100 to keep the preflight well under the
        # pipeline timeout while still covering the most recent conversations.
        _MAX_PREFLIGHT_TRACES = 100
        _PREFLIGHT_SCORING_TIMEOUT = 1200  # 20 min cap

        async def _callback(
            traces: list[dict],
            scores_by_trace: dict[str, list[EvaluatorScore]],
        ) -> None:
            # Collect trace IDs that have NO custom:: scores
            trace_ids_missing: list[str] = []
            for trace in traces:
                tid = trace.get("id")
                if not tid:
                    continue
                has_custom = any(
                    s.evaluator_name.startswith("custom::")
                    for s in scores_by_trace.get(tid, [])
                )
                if not has_custom:
                    trace_ids_missing.append(tid)

            if not trace_ids_missing:
                return

            # Cap the number of traces to score to avoid timeout
            total_missing = len(trace_ids_missing)
            if total_missing > _MAX_PREFLIGHT_TRACES:
                logger.info(
                    "Custom eval preflight: capping from %d to %d traces",
                    total_missing,
                    _MAX_PREFLIGHT_TRACES,
                )
                trace_ids_missing = trace_ids_missing[:_MAX_PREFLIGHT_TRACES]

            logger.info(
                "Custom eval preflight: %d / %d traces missing custom scores "
                "(scoring %d), triggering batch scoring",
                total_missing,
                len(traces),
                len(trace_ids_missing),
            )

            from db.postgres.postgres_session import get_postgres_session
            from evals.batch_scoring_service import BatchScoringService

            scoring_completed = False
            try:
                async with get_postgres_session() as session:
                    service = BatchScoringService(session)
                    await asyncio.wait_for(
                        service.run_batch_scoring(
                            organization_id=organization_id,
                            trigger_type="optimizer_preflight",
                            trace_ids=trace_ids_missing,
                            select_criteria_keys=select_criteria_keys,
                        ),
                        timeout=_PREFLIGHT_SCORING_TIMEOUT,
                    )
                scoring_completed = True
            except (TimeoutError, asyncio.CancelledError):
                logger.warning(
                    "Custom eval preflight scoring timed out / cancelled after %ds "
                    "for %d traces; continuing with available scores",
                    _PREFLIGHT_SCORING_TIMEOUT,
                    len(trace_ids_missing),
                )
            except Exception as exc:
                logger.warning(
                    "Custom eval preflight scoring failed (non-fatal): %s", exc
                )

            # Brief delay so Langfuse scores become queryable (eventual consistency).
            # Skip the delay if we never started scoring (saves time on failures).
            if scoring_completed:
                await asyncio.sleep(2)

            # Re-fetch scores for the traces we attempted to score and merge
            # into scores_by_trace.  Even on a timeout, some traces may have
            # been scored before the cancellation.
            try:
                _REFETCH_CONCURRENCY = 15
                sem = asyncio.Semaphore(_REFETCH_CONCURRENCY)

                async def _refetch(tid: str) -> tuple[str, list[EvaluatorScore]]:
                    async with sem:
                        new_scores = await self.trace_fetcher.get_scores_for_trace(tid)
                        return tid, new_scores

                refetch_results = await asyncio.gather(
                    *[_refetch(tid) for tid in trace_ids_missing],
                    return_exceptions=True,
                )
                for r in refetch_results:
                    if isinstance(r, Exception):
                        logger.debug("Score refetch failed: %s", r)
                        continue
                    tid, new_scores = r
                    if new_scores:
                        scores_by_trace[tid] = new_scores
            except Exception as exc:
                logger.warning("Score refetch phase failed (non-fatal): %s", exc)

            logger.info(
                "Custom eval preflight completed for %d traces (scoring_ok=%s)",
                len(trace_ids_missing),
                scoring_completed,
            )

        return _callback

    async def _load_traces_from_eval_batch(
        self,
        batch_id: str,
        prompt_name: str,
        score_threshold: float = 0.6,
    ) -> TraceFetchResult:
        """
        Load traces and scores from an eval simulation batch instead of Langfuse.

        Queries eval_runs and eval_run_items from the database, normalises the
        0-100 eval scores to 0-1, and fetches full trace content from Langfuse
        for each item that has a ``langfuse_trace_id``.

        Args:
            batch_id: UUID of the eval_simulation_batches row.
            prompt_name: Prompt name (for TraceFetchResult context).
            score_threshold: Score below which items are flagged (0-1 scale).

        Returns:
            TraceFetchResult compatible with the rest of the pipeline.
        """
        pool = await self.tracking_service._get_pool()
        if not pool:
            return TraceFetchResult(
                organization_id="",
                prompt_name=prompt_name,
                since_date=datetime.now(timezone.utc),
                until_date=datetime.now(timezone.utc),
                error="Database connection unavailable",
            )

        now = datetime.now(timezone.utc)

        # 1) Fetch all eval_runs belonging to this batch
        async with pool.acquire() as conn:
            runs = await conn.fetch(
                "SELECT id, organization_id FROM eval_runs WHERE batch_id = $1",
                batch_id,
            )
            if not runs:
                return TraceFetchResult(
                    organization_id="",
                    prompt_name=prompt_name,
                    since_date=now,
                    until_date=now,
                    error=f"No eval_runs found for batch {batch_id}",
                )

            org_id = str(runs[0]["organization_id"])
            run_ids = [r["id"] for r in runs]

            # 2) Fetch all items for those runs
            items = await conn.fetch(
                """
                SELECT ri.id, ri.run_id, ri.input_vars, ri.output,
                       ri.scores, ri.trace_id, ri.langfuse_trace_id, ri.status
                FROM eval_run_items ri
                WHERE ri.run_id = ANY($1::uuid[])
                  AND ri.status IN ('scored', 'completed')
                """,
                run_ids,
            )

        # 3) Build per-evaluator accumulators and identify low-score items
        evaluator_scores: dict[str, list[float]] = {}
        low_score_items: list[dict] = []
        all_scored_items: list[dict] = []   # fallback when no items are below threshold
        processed_trace_ids: list[str] = []
        total_scored = 0

        for item in items:
            raw_scores = item["scores"]
            # asyncpg with statement_cache_size=0 returns JSONB as a string
            if isinstance(raw_scores, str):
                raw_scores = json.loads(raw_scores)
            if not raw_scores or not isinstance(raw_scores, dict):
                continue

            total_scored += 1
            trace_id = item["langfuse_trace_id"] or item["trace_id"]
            if trace_id:
                processed_trace_ids.append(str(trace_id))
            item_evaluator_scores: list[EvaluatorScore] = []
            item_low_scores: list[EvaluatorScore] = []

            for evaluator_name, score_data in raw_scores.items():
                if not isinstance(score_data, dict):
                    continue
                raw_val = score_data.get("score")
                if raw_val is None:
                    continue

                # Normalise from 0-100 to 0-1
                normalised = min(float(raw_val) / 100.0, 1.0) if float(raw_val) > 1 else max(0.0, min(float(raw_val), 1.0))

                ev_score = EvaluatorScore(
                    evaluator_name=evaluator_name,
                    score=normalised,
                    raw_score=float(raw_val),
                    reasoning=score_data.get("reasoning"),
                    source="eval_batch",
                )
                item_evaluator_scores.append(ev_score)

                # Track per-evaluator stats
                evaluator_scores.setdefault(evaluator_name, []).append(normalised)

                if normalised < score_threshold:
                    item_low_scores.append(ev_score)

            if item_low_scores:
                low_score_items.append({
                    "trace_id": trace_id,
                    "low_scores": item_low_scores,
                    "all_scores": item_evaluator_scores,
                    "output": item["output"],
                    "input_vars": json.loads(item["input_vars"]) if isinstance(item["input_vars"], str) else item["input_vars"],
                })
            else:
                # Keep ALL items so the feedback agent has data even when
                # nothing falls below threshold (eval-batch path always runs).
                all_scored_items.append({
                    "trace_id": trace_id,
                    "low_scores": item_evaluator_scores,  # treat all scores as input
                    "all_scores": item_evaluator_scores,
                    "output": item["output"],
                    "input_vars": json.loads(item["input_vars"]) if isinstance(item["input_vars"], str) else item["input_vars"],
                })

        # If nothing scored below threshold, use ALL items so the pipeline
        # still has data for the feedback / correction agents.
        items_for_analysis = low_score_items if low_score_items else all_scored_items

        # 4) Fetch full trace content from Langfuse for analysis items
        low_score_traces: list[LowScoreTrace] = []
        lf = self.trace_fetcher.langfuse

        async def _fetch_trace_content(item_data: dict) -> LowScoreTrace:
            trace_id = item_data["trace_id"]
            transcript = item_data.get("output")
            input_data = item_data.get("input_vars")

            # Try to enrich from Langfuse if we have a trace_id
            if trace_id and lf:
                try:
                    trace_obj = await asyncio.to_thread(lf.api.trace.get, trace_id)
                    lf_output = getattr(trace_obj, "output", None)
                    lf_input = getattr(trace_obj, "input", None)
                    if lf_output:
                        if isinstance(lf_output, dict):
                            transcript = json.dumps(lf_output, indent=2)
                        else:
                            transcript = str(lf_output)
                    if lf_input and isinstance(lf_input, dict):
                        input_data = lf_input
                except Exception as e:
                    logger.debug(f"Could not fetch trace {trace_id} from Langfuse: {e}")

            return LowScoreTrace(
                trace_id=trace_id or f"eval-item-{item_data.get('id', 'unknown')}",
                low_score_evaluators=item_data["low_scores"],
                all_scores=item_data["all_scores"],
                transcript=transcript,
                input_data=input_data if isinstance(input_data, dict) else None,
                output_data=transcript,
            )

        # Fetch in batches of 10
        for i in range(0, len(items_for_analysis), 10):
            batch = items_for_analysis[i:i + 10]
            results = await asyncio.gather(
                *[_fetch_trace_content(it) for it in batch],
                return_exceptions=True,
            )
            for r in results:
                if isinstance(r, LowScoreTrace):
                    low_score_traces.append(r)
                elif isinstance(r, Exception):
                    logger.warning(f"Failed to build LowScoreTrace: {r}")

        # 5) Compute evaluator stats
        evaluator_stats: dict[str, EvaluatorStats] = {}
        for ev_name, scores_list in evaluator_scores.items():
            below = sum(1 for s in scores_list if s < score_threshold)
            evaluator_stats[ev_name] = EvaluatorStats(
                count=len(scores_list),
                avg=sum(scores_list) / len(scores_list),
                min=min(scores_list),
                max=max(scores_list),
                below_threshold=below,
                below_threshold_pct=(below / len(scores_list)) * 100 if scores_list else 0,
            )

        result = TraceFetchResult(
            organization_id=org_id,
            prompt_name=prompt_name,
            since_date=now - timedelta(days=30),  # Nominal range
            until_date=now,
            total_traces=total_scored,
            traces_with_scores=total_scored,
            processed_trace_ids=list(dict.fromkeys(processed_trace_ids)),
            low_score_traces=low_score_traces,
            evaluators_found=list(evaluator_scores.keys()),
            evaluator_stats=evaluator_stats,
        )

        logger.info(
            f"Loaded {total_scored} scored items from eval batch {batch_id}, "
            f"{len(low_score_traces)} with low scores"
        )
        return result

    async def run(
        self,
        config: OptimizationConfig,
        cancellation_check: Callable[[], Awaitable[None]] | None = None,
    ) -> OptimizationResult:
        """
        Run the full optimization pipeline.
        
        Args:
            config: Optimization configuration
            cancellation_check: Optional async callback that raises if the
                workflow was cancelled externally.  Called between major
                pipeline steps so long-running runs can exit early.
            
        Returns:
            OptimizationResult with all outputs
        """
        started_at = datetime.now(timezone.utc)
        
        # Get company name from database if not provided
        company_name = config.company_name
        if not company_name:
            company_name = await self.tracking_service.get_organization_name(config.organization_id)
            if company_name:
                logger.info(f"Fetched organization name from database: {company_name}")
        
        # Get prompt name - try to find actual prompt first, fall back to generated name
        prompt_name = self.prompt_service.find_org_prompt_name(config.organization_id)
        if not prompt_name:
            prompt_name = self.prompt_service.get_org_prompt_name(
                config.organization_id,
                company_name,
            )
        
        # Create tracking record first to get the run_id. Reuse the same run id
        # across workflow-level retries so a late transient failure does not
        # create duplicate optimization runs.
        run_id = config.existing_run_id
        if run_id:
            logger.info(
                "Resuming optimization run %s for prompt '%s'",
                run_id,
                prompt_name,
            )
        else:
            run_id = await self.tracking_service.create_run(
                organization_id=config.organization_id,
                prompt_name=prompt_name,
                config=config,
                user_id=config.user_id,
            )

            # Fallback to generated UUID if tracking failed
            if not run_id:
                run_id = str(uuid4())

            logger.info(f"Starting optimization run {run_id} for prompt '{prompt_name}'")
            config.existing_run_id = run_id
        
        result = OptimizationResult(
            run_id=run_id,
            organization_id=config.organization_id,
            prompt_name=prompt_name,
            status=OptimizationRunStatus.RUNNING,
            started_at=started_at,
        )
        
        try:
            # Update status to running
            await self.tracking_service.update_run_status(run_id, OptimizationRunStatus.RUNNING)
            targeted_revision_mode = config.optimization_intent == "targeted_revision"
            
            # Step 1: Determine date range
            if config.skip_trace_fetch:
                since_date = config.since_date or started_at
                until_date = config.until_date or started_at
                logger.info(
                    "Skipping trace fetch for targeted revision preview run %s",
                    run_id,
                )
            else:
                since_date = config.since_date
                if not since_date:
                    since_date = await self.tracking_service.get_last_run_date(
                        config.organization_id,
                        prompt_name,
                    )
                    if not since_date:
                        # Default to 7 days ago
                        since_date = datetime.now(timezone.utc) - timedelta(days=7)

                until_date = config.until_date or datetime.now(timezone.utc)

                logger.info(f"Fetching traces from {since_date} to {until_date}")

            # Step 2: Fetch traces with scores
            if config.skip_trace_fetch:
                fetch_result = TraceFetchResult(
                    organization_id=config.organization_id,
                    prompt_name=prompt_name,
                    since_date=since_date,
                    until_date=until_date,
                    total_traces=0,
                    traces_with_scores=0,
                    processed_trace_ids=[],
                    low_score_traces=[],
                    evaluators_found=[],
                    evaluator_stats={},
                    max_trace_timestamp=until_date,
                )
            elif config.source_eval_batch_id:
                # ---------- Eval-batch shortcut ----------
                logger.info(
                    f"Loading traces from eval batch {config.source_eval_batch_id} "
                    f"(skipping Langfuse trace fetch)"
                )
                fetch_result = await self._load_traces_from_eval_batch(
                    batch_id=config.source_eval_batch_id,
                    prompt_name=prompt_name,
                    score_threshold=config.score_threshold,
                )
            else:
                # ---------- Standard Langfuse trace fetch ----------
                processed_trace_ids = await self.tracking_service.get_processed_trace_ids(
                    organization_id=config.organization_id,
                    prompt_name=prompt_name,
                )
                if processed_trace_ids:
                    logger.info(
                        "Excluding %s previously processed traces for org=%s prompt=%s",
                        len(processed_trace_ids),
                        config.organization_id,
                        prompt_name,
                    )
                else:
                    logger.info("No previously processed traces found for this prompt context")

                # Build server-side tag filter.
                # Qualification tags are safe to push down, but multiple quality tiers
                # must be applied client-side because Langfuse tag filters behave like AND.
                qualification_tags = None
                if config.qualification_filter:
                    qualification_tags = ["qualification:qualified"]
                    logger.info("Qualification filter ON — only fetching traces tagged 'qualification:qualified'")
                else:
                    logger.info("Qualification filter OFF — fetching all traces regardless of qualification tag")

                if config.trace_quality_filter:
                    logger.info(f"Trace quality filter ON — including tiers: {config.trace_quality_filter}")

                # Append any additional raw Langfuse tags
                if config.langfuse_tags:
                    if qualification_tags is None:
                        qualification_tags = []
                    qualification_tags.extend(config.langfuse_tags)
                    logger.info(f"Additional Langfuse tags: {config.langfuse_tags}")

                # Build the custom-eval preflight callback so it runs inside
                # fetch_traces_with_scores BEFORE low-score filtering.  This
                # ensures traces that only fail custom evals are not dropped.
                preflight_cb = await self._preflight_custom_eval_scoring(
                    organization_id=config.organization_id,
                    score_threshold=config.score_threshold,
                    select_criteria_keys=config.select_criteria_keys,
                )

                # Filter by organization_id (primary) and company_name (fallback)
                fetch_result = await self.trace_fetcher.fetch_traces_with_scores(
                    organization_id=config.organization_id,
                    prompt_name=prompt_name,
                    since_date=since_date,
                    until_date=until_date,
                    score_threshold=config.score_threshold,
                    evaluators_to_include=config.evaluators_to_include,
                    evaluators_to_exclude=config.evaluators_to_exclude,
                    limit=config.max_traces,
                    company_name=company_name,
                    tags=qualification_tags,
                    trace_quality_filter=config.trace_quality_filter,
                    exclude_trace_ids=processed_trace_ids,
                    preflight_callback=preflight_cb,
                    # Smart trace selection
                    min_session_turns=config.min_session_turns,
                    exclude_errored=config.exclude_errored,
                    max_traces_per_day=config.max_traces_per_day,
                )
            
            result.traces_fetched = fetch_result.total_traces
            result.traces_with_low_scores = len(fetch_result.low_score_traces)
            result.evaluators_analyzed = fetch_result.evaluators_found
            
            if fetch_result.error:
                result.warnings.append(f"Trace fetch warning: {fetch_result.error}")
            
            logger.info(
                f"Fetched {fetch_result.total_traces} traces, "
                f"{len(fetch_result.low_score_traces)} with low scores"
            )
            
            # Update tracking
            await self.tracking_service.update_run_traces(
                run_id=run_id,
                trace_count=fetch_result.total_traces,
                low_score_count=len(fetch_result.low_score_traces),
                trace_ids=fetch_result.processed_trace_ids,
                last_trace_date=fetch_result.max_trace_timestamp or until_date,
                evaluators_analyzed=fetch_result.evaluator_stats,
            )

            # Step 3: Check if we have enough low-score traces
            # Skip this gate when triggered from an eval batch — the batch
            # already ran real experiments and we should always optimize.
            if (
                not config.source_eval_batch_id
                and not targeted_revision_mode
                and len(fetch_result.low_score_traces) < config.min_failed_traces
            ):
                logger.info(
                    f"Only {len(fetch_result.low_score_traces)} low-score traces "
                    f"(minimum: {config.min_failed_traces}). Skipping optimization."
                )
                result.status = OptimizationRunStatus.COMPLETED
                result.completed_at = datetime.now(timezone.utc)
                result.warnings.append(
                    f"Insufficient low-score traces ({len(fetch_result.low_score_traces)} < {config.min_failed_traces})"
                )
                
                await self.tracking_service.update_run_status(
                    run_id, OptimizationRunStatus.COMPLETED
                )
                
                return result
            
            # ── Cancellation checkpoint: after trace fetch ──
            if cancellation_check:
                await cancellation_check()

            # Step 4: Get original prompt
            prompt_text, prompt_obj = self.prompt_service.get_prompt_from_langfuse(
                prompt_name=prompt_name,
                label="production",
                version=config.base_prompt_version,
            )
            
            if not prompt_text:
                raise ValueError(f"Could not fetch prompt '{prompt_name}' from Langfuse")
            
            # Store original prompt for diff output
            original_prompt_text = prompt_text
            production_version = str(getattr(prompt_obj, "version", "unknown"))
            result.original_prompt_version = production_version
            
            prompt_sections = self.prompt_service.parse_sections(prompt_text)
            logger.info(f"Parsed {len(prompt_sections)} sections from prompt")
            requested_feedback = None
            if targeted_revision_mode:
                requested_feedback = self._build_requested_change_feedback(
                    config=config,
                    prompt_sections=prompt_sections,
                )
            
            # Step 5: Run Feedback Agent
            used_requested_change_feedback = False
            if targeted_revision_mode and config.skip_trace_fetch and requested_feedback is not None:
                logger.info(
                    "Skipping Feedback Agent for targeted revision preview run %s; "
                    "using requested-change guidance directly",
                    run_id,
                )
                feedback_output = requested_feedback
                result.feedback_output = feedback_output
                used_requested_change_feedback = True
            else:
                logger.info("Running Feedback Agent...")
                feedback_output = await self.feedback_agent.analyze(
                    low_score_traces=fetch_result.low_score_traces,
                    prompt_sections=prompt_sections,
                    score_threshold=config.score_threshold,
                    improvement_request=config.improvement_request,
                    improvement_focus_summary=config.improvement_focus_summary,
                    unchanged_areas_summary=config.unchanged_areas_summary,
                    optimization_intent=config.optimization_intent,
                    requested_change_style=config.requested_change_style,
                    planner_reasoning_summary=config.planner_reasoning_summary,
                    must_preserve=config.must_preserve,
                    target_section_rationales=config.target_section_rationales,
                )
                result.feedback_output = feedback_output
                
                logger.info(
                    f"Feedback Agent identified {len(feedback_output.failure_patterns)} patterns "
                    f"across {len(feedback_output.responsible_sections)} sections"
                )
            
            if (
                targeted_revision_mode
                and requested_feedback is not None
                and not (config.skip_trace_fetch and used_requested_change_feedback)
            ):
                feedback_output = self._merge_targeted_revision_feedback(
                    requested_feedback=requested_feedback,
                    evidence_feedback=feedback_output,
                )
                result.feedback_output = feedback_output
                used_requested_change_feedback = True
                logger.info(
                    "Targeted revision: prioritized requested-change guidance across %s requested sections",
                    len(requested_feedback.responsible_sections),
                )
            
            if not feedback_output.failure_patterns:
                if targeted_revision_mode:
                    if requested_feedback is not None:
                        logger.info(
                            "No failure patterns identified. Falling back to requested-change guidance for targeted revision."
                        )
                        feedback_output = requested_feedback
                        result.feedback_output = feedback_output
                        result.warnings.append(
                            "Targeted revision used requested-change guidance because evaluation evidence was limited"
                        )
                        used_requested_change_feedback = True
                    else:
                        logger.info("No failure patterns identified and no editable target sections could be resolved.")
                        result.status = OptimizationRunStatus.COMPLETED
                        result.completed_at = datetime.now(timezone.utc)
                        result.warnings.append("No actionable target sections identified for targeted revision")

                        await self.tracking_service.update_run_status(
                            run_id, OptimizationRunStatus.COMPLETED
                        )

                        return result
                else:
                    logger.info("No failure patterns identified. Skipping optimization.")
                    result.status = OptimizationRunStatus.COMPLETED
                    result.completed_at = datetime.now(timezone.utc)
                    result.warnings.append("No actionable failure patterns identified")
                    
                    await self.tracking_service.update_run_status(
                        run_id, OptimizationRunStatus.COMPLETED
                    )
                    
                    return result
            
            # ── Cancellation checkpoint: after feedback agent ──
            if cancellation_check:
                await cancellation_check()

            # Step 6: Run Correction Agent
            logger.info("Running Correction Agent...")
            correction_output = await self.correction_agent.generate_corrections(
                feedback=feedback_output,
                original_prompt=prompt_text,
                prompt_sections=prompt_sections,
                max_changes=config.max_changes,
                max_scope_percent=config.max_change_scope_percent,
                optimization_intent=config.optimization_intent,
                improvement_request=config.improvement_request,
                verbatim_content=config.verbatim_content,
                improvement_focus_summary=config.improvement_focus_summary,
                unchanged_areas_summary=config.unchanged_areas_summary,
                target_policy_prompt_names=config.target_policy_prompt_names,
                requested_change_style=config.requested_change_style,
                planner_reasoning_summary=config.planner_reasoning_summary,
                must_preserve=config.must_preserve,
                target_section_rationales=config.target_section_rationales,
                lightweight_mode=bool(targeted_revision_mode and config.skip_trace_fetch),
            )
            result.correction_output = correction_output
            if correction_output.warnings:
                result.warnings.extend(correction_output.warnings)
            
            logger.info(f"Correction Agent proposed {len(correction_output.changes)} changes")

            should_retry_requested_change = (
                not correction_output.changes
                and targeted_revision_mode
                and requested_feedback is not None
                and feedback_output != requested_feedback
            )
            if should_retry_requested_change:
                requested_feedback = self._build_requested_change_feedback(
                    config=config,
                    prompt_sections=prompt_sections,
                )
                if requested_feedback is not None:
                    logger.info(
                        "No changes proposed from evidence-driven correction pass. Retrying with requested-change guidance."
                    )
                    feedback_output = requested_feedback
                    result.feedback_output = feedback_output
                    correction_output = await self.correction_agent.generate_corrections(
                        feedback=feedback_output,
                        original_prompt=prompt_text,
                        prompt_sections=prompt_sections,
                        max_changes=config.max_changes,
                        max_scope_percent=config.max_change_scope_percent,
                        optimization_intent="targeted_revision",
                        improvement_request=config.improvement_request,
                        verbatim_content=config.verbatim_content,
                        improvement_focus_summary=config.improvement_focus_summary,
                        unchanged_areas_summary=config.unchanged_areas_summary,
                        target_policy_prompt_names=config.target_policy_prompt_names,
                        requested_change_style=config.requested_change_style,
                        planner_reasoning_summary=config.planner_reasoning_summary,
                        must_preserve=config.must_preserve,
                        target_section_rationales=config.target_section_rationales,
                        lightweight_mode=bool(config.skip_trace_fetch),
                    )
                    result.correction_output = correction_output
                    result.warnings.append(
                        "Targeted revision retried using requested-change guidance"
                    )
                    logger.info(
                        "Targeted revision retry proposed %s changes",
                        len(correction_output.changes),
                    )
            
            if not correction_output.changes:
                await self.tracking_service.update_run_analysis(
                    run_id=run_id,
                    feedback_output=feedback_output,
                    correction_output=correction_output,
                )
                logger.info(
                    "Correction Agent produced no changes. Summary=%s warnings=%s",
                    correction_output.summary,
                    correction_output.warnings,
                )
                logger.info("No changes proposed. Skipping optimization.")
                result.status = OptimizationRunStatus.COMPLETED
                result.completed_at = datetime.now(timezone.utc)
                result.warnings.append(
                    "No changes proposed for targeted revision request"
                    if targeted_revision_mode
                    else "No changes proposed by Correction Agent"
                )
                
                await self.tracking_service.update_run_status(
                    run_id, OptimizationRunStatus.COMPLETED
                )
                
                return result
            
            # Update tracking with analysis
            await self.tracking_service.update_run_analysis(
                run_id=run_id,
                feedback_output=feedback_output,
                correction_output=correction_output,
            )
            
            # ── Cancellation checkpoint: after correction agent ──
            if cancellation_check:
                await cancellation_check()

            # Step 7: Run Rewriter Agent
            logger.info("Running Rewriter Agent...")
            rewriter_output = self.rewriter_agent.apply_changes(
                original_prompt=prompt_text,
                corrections=correction_output,
            )
            result.rewriter_output = rewriter_output
            
            logger.info(
                f"Rewriter Agent applied {len(rewriter_output.changes_applied)} changes, "
                f"skipped {len(rewriter_output.changes_skipped)}"
            )
            
            # Store prompts for diff output
            result.original_prompt = original_prompt_text
            result.new_prompt = rewriter_output.updated_prompt
            
            if rewriter_output.validation_errors:
                result.warnings.extend(rewriter_output.validation_errors)

            # ── Cancellation checkpoint: after rewriter agent ──
            if cancellation_check:
                await cancellation_check()

            if config.pause_before_apply:
                result.status = OptimizationRunStatus.REVIEW
                result.completed_at = datetime.now(timezone.utc)
                result.duration_seconds = (result.completed_at - started_at).total_seconds()

                await self.tracking_service.update_run_preview(
                    run_id=run_id,
                    prompt_diff=rewriter_output.diff_summary,
                )
                await self.tracking_service.update_run_status(
                    run_id, OptimizationRunStatus.REVIEW
                )

                logger.info(
                    "Optimization run paused for review before prompt upload/A-B testing"
                )
                return result

            # Step 8: Upload optimized prompt to Langfuse
            # Upload as a new version of the SAME prompt (not a new prompt name)
            logger.info(
                f"Uploading optimized prompt '{prompt_name}' "
                f"with label '{config.target_label}'"
            )
            
            metadata = {}
            if run_id:
                metadata["optimization_run_id"] = run_id
            upload_config = {
                "source": "prompt-optimizer",
                "organization_id": config.organization_id,
            }
            if company_name:
                upload_config["company_name"] = company_name

            success, version = await self.prompt_uploader.upload_prompt(
                prompt_name=prompt_name,
                prompt_text=rewriter_output.updated_prompt,
                label=config.target_label,
                metadata=metadata,
                config=upload_config,
            )
            
            if success:
                result.new_prompt_version = version
                result.new_prompt_label = config.target_label
                result.status = OptimizationRunStatus.REVIEW

                if version is not None:
                    try:
                        from services.prompt_version_metadata_service import (
                            PromptVersionMetadataService,
                        )

                        metadata_service = PromptVersionMetadataService()
                        await metadata_service.upsert_metadata(
                            organization_id=config.organization_id,
                            prompt_name=prompt_name,
                            version=int(version),
                            created_by_user_id=config.user_id,
                            source_type="optimizer_auto",
                            optimization_run_id=run_id,
                            context={
                                "source_type": "optimizer_auto",
                                "prompt_name": prompt_name,
                                "organization_name": company_name,
                                "label": config.target_label,
                                "improvement_request": config.improvement_request,
                                "improvement_focus_summary": config.improvement_focus_summary,
                                "changes_summary": getattr(correction_output, "summary", None),
                                "diff_summary": getattr(rewriter_output, "diff_summary", None),
                                "proposed_changes": [
                                    change.model_dump(mode="json")
                                    for change in (getattr(correction_output, "changes", []) or [])
                                ],
                                "original_prompt": original_prompt_text,
                                "updated_prompt": rewriter_output.updated_prompt,
                            },
                        )
                    except Exception as metadata_error:
                        logger.warning(
                            "Failed to persist prompt version metadata for '%s' v%s: %s",
                            prompt_name,
                            version,
                            metadata_error,
                        )
                
                await self.tracking_service.update_run_prompt(
                    run_id=run_id,
                    original_version=production_version,
                    new_version=version or "unknown",
                    prompt_diff=rewriter_output.diff_summary,
                )
                
                logger.info(f"Uploaded prompt version {version} with label '{config.target_label}'")
                
                # Step 9: A/B Test (optional)
                if config.enable_ab_test:
                    logger.info("Starting A/B test — comparing production vs staging prompt")
                    
                    await self.tracking_service.update_run_status(
                        run_id, OptimizationRunStatus.AB_TESTING
                    )
                    result.status = OptimizationRunStatus.AB_TESTING
                    
                    if config.source_eval_batch_id:
                        # ---------- Staging-only A/B test ----------
                        # Production scores already exist from the eval batch;
                        # only run the staging prompt against the same datasets.
                        logger.info(
                            "Using staging-only A/B test (production scores from eval batch)"
                        )
                        ab_result = await self.ab_test_service.run_ab_test_staging_only(
                            optimization_run_id=run_id,
                            organization_id=config.organization_id,
                            prompt_name=prompt_name,
                            staging_prompt_text=rewriter_output.updated_prompt,
                            staging_version=version,
                            production_version=production_version,
                            source_eval_batch_id=config.source_eval_batch_id,
                            company_name=company_name,
                            user_id=config.user_id,
                            dataset_names=config.dataset_names,
                        )
                    else:
                        # ---------- Full A/B test ----------
                        ab_result = await self.ab_test_service.run_ab_test(
                            optimization_run_id=run_id,
                            organization_id=config.organization_id,
                            prompt_name=prompt_name,
                            production_prompt_text=original_prompt_text,
                            staging_prompt_text=rewriter_output.updated_prompt,
                            production_version=production_version,
                            staging_version=version,
                            company_name=company_name,
                            user_id=config.user_id,
                            dataset_names=config.dataset_names,
                        )
                    result.ab_test_result = ab_result
                    
                    if ab_result.result == "passed":
                        result.status = OptimizationRunStatus.AB_PASSED
                        await self.tracking_service.update_run_status(
                            run_id, OptimizationRunStatus.AB_PASSED
                        )
                        logger.info("A/B test PASSED — staging prompt outperforms production")
                    elif ab_result.result == "failed":
                        result.status = OptimizationRunStatus.AB_FAILED
                        await self.tracking_service.update_run_status(
                            run_id, OptimizationRunStatus.AB_FAILED
                        )
                        logger.info("A/B test FAILED — staging prompt did not outperform production")
                    else:
                        # inconclusive → keep REVIEW status
                        result.status = OptimizationRunStatus.REVIEW
                        await self.tracking_service.update_run_status(
                            run_id, OptimizationRunStatus.REVIEW
                        )
                        logger.info("A/B test inconclusive — manual review recommended")
            else:
                result.status = OptimizationRunStatus.FAILED
                result.error = "Failed to upload prompt to Langfuse"
                
                await self.tracking_service.update_run_status(
                    run_id, OptimizationRunStatus.FAILED, error_message=result.error
                )
            
            result.completed_at = datetime.now(timezone.utc)
            result.duration_seconds = (result.completed_at - started_at).total_seconds()
            
            logger.info(
                f"Optimization run {run_id} completed in {result.duration_seconds:.1f}s "
                f"with status {result.status.value}"
            )
            
            return result
            
        except Exception as e:
            # Let cancellation errors propagate cleanly so the workflow
            # service's WorkflowCancelledError handler can exit without
            # marking the optimization run as FAILED.
            from evals.optimization_workflow_service import WorkflowCancelledError

            if isinstance(e, WorkflowCancelledError):
                raise

            logger.error(f"Optimization pipeline failed: {e}", exc_info=True)
            result.status = OptimizationRunStatus.FAILED
            result.error = str(e)
            result.completed_at = datetime.now(timezone.utc)
            result.duration_seconds = (result.completed_at - started_at).total_seconds()
            
            await self.tracking_service.update_run_status(
                run_id, OptimizationRunStatus.FAILED, error_message=str(e)
            )
            
            return result


async def run_optimization(
    organization_id: str,
    company_name: Optional[str] = None,
    since_date: Optional[datetime] = None,
    min_failed_traces: int = 10,
    score_threshold: float = 0.6,
    max_changes: int = 5,
) -> OptimizationResult:
    """
    Convenience function to run the optimization pipeline.
    
    Args:
        organization_id: Organization UUID
        company_name: Optional company name
        since_date: Start date for trace fetch
        min_failed_traces: Minimum low-score traces to trigger optimization
        score_threshold: Score threshold (0-1)
        max_changes: Maximum changes to apply
        
    Returns:
        OptimizationResult
    """
    config = OptimizationConfig(
        organization_id=organization_id,
        company_name=company_name,
        since_date=since_date,
        score_threshold=score_threshold,
        min_failed_traces=min_failed_traces,
        max_changes=max_changes,
    )
    
    pipeline = PromptOptimizationPipeline()
    return await pipeline.run(config)
