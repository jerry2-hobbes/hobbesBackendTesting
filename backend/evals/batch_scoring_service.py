"""
Batch scoring service for custom eval scoring pipeline.

Scores real production Langfuse traces against org-specific custom eval criteria,
posts results back to Langfuse, and logs runs in the database.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.eval_dataset import CustomEvalScoringRun, CustomEvalScoringSchedule
from evals.custom_eval_service import CustomEvalService

logger = logging.getLogger(__name__)

# Hard caps
_MAX_DATE_RANGE_DAYS = 7
_DEFAULT_FIRST_RUN_LOOKBACK_HOURS = 24 * 7  # If no prior run, look back up to 7 days to find traces for initial run
_STALE_RUN_MINUTES = 30
_SCORE_CHECK_CONCURRENCY = 10
_TRACE_FETCH_TIMEOUT_SECONDS = 120.0  # End-to-end budget for the paginated trace-list fetch
_TRACE_FETCH_MAX_RETRIES = 2
_TRACE_GET_TIMEOUT_SECONDS = 30.0
_TRACE_GET_MAX_RETRIES = 3
_RETRY_BASE_DELAY_SECONDS = 0.8


class BatchScoringService:
    """Orchestrates batch scoring of real Langfuse traces with custom evaluators."""

    def __init__(self, session: AsyncSession):
        self.session = session

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def run_batch_scoring(
        self,
        *,
        organization_id: str,
        trigger_type: str = "on_demand",
        run_id: str | None = None,
        select_criteria_keys: list[str] | None = None,
        trace_ids: list[str] | None = None,
        max_traces: int = 200,
        user_id: str | None = None,
    ) -> CustomEvalScoringRun:
        """
        Execute the full batch scoring pipeline.

        Steps:
        1. Concurrency guard + upsert schedule
        2. Resolve active eval set versions
        3. Create scoring run log
        4. Determine date range + fetch traces
        5. Check existing scores + filter
        6. Score traces
        7. Post scores to Langfuse
        8. Update run log + CDC
        """
        now = datetime.now(timezone.utc)
        is_targeted_trace_run = bool(trace_ids)
        schedule = await self._upsert_schedule(organization_id, user_id=user_id)
        run: CustomEvalScoringRun | None = None
        if run_id:
            run = await self._get_existing_run(
                run_id=run_id,
                organization_id=organization_id,
            )

        try:
            # Step 1: Concurrency guard
            await self._concurrency_guard(
                organization_id=organization_id,
                now=now,
                exclude_run_id=str(run.id) if run else None,
            )

            # Step 2: Resolve active versions
            eval_service = CustomEvalService(self.session)
            active_pairs = await eval_service.list_active_versions_for_org(
                organization_id=organization_id,
            )

            versions_snapshot = {str(v.id): s.name for s, v in active_pairs}

            # Step 3: Reuse provided run row (trigger endpoint) or create a fresh run row.
            if run:
                run.schedule_id = schedule.id
                run.trigger_type = trigger_type
                run.status = "running"
                run.active_versions_used = versions_snapshot
                run.select_criteria_keys = select_criteria_keys
                run.trace_window_start = None
                run.trace_window_end = None
                run.traces_fetched = 0
                run.traces_already_scored = 0
                run.traces_scored = 0
                run.traces_failed = 0
                run.scores_posted = 0
                run.error_message = None
                run.extra_metadata = None
                run.started_at = now
                run.completed_at = None
            else:
                run = CustomEvalScoringRun(
                    organization_id=organization_id,
                    schedule_id=schedule.id,
                    trigger_type=trigger_type,
                    status="running",
                    active_versions_used=versions_snapshot,
                    select_criteria_keys=select_criteria_keys,
                    started_at=now,
                )
                self.session.add(run)

            # Update CDC
            schedule.last_run_status = "running"
            schedule.active_eval_set_versions = versions_snapshot
            if user_id:
                schedule.updated_by_user_id = user_id
            await self.session.flush()

            # Persist "running" state before long external calls so we do not
            # hold row-level locks on schedule/run for the full pipeline.
            if active_pairs:
                await self.session.commit()
                await self._set_run_phase(run=run, phase="fetching_traces")

            if not active_pairs:
                # Nothing to score
                completed_at = datetime.now(timezone.utc)
                self._mark_run_completed(
                    run=run,
                    schedule=schedule,
                    completed_at=completed_at,
                    watermark=completed_at,
                    should_advance_watermark=not is_targeted_trace_run,
                )
                await self.session.commit()
                return run

            # Step 4: Fetch traces
            traces = await self._fetch_traces(
                organization_id=organization_id,
                trigger_type=trigger_type,
                schedule=schedule,
                trace_ids=trace_ids,
                max_traces=max_traces,
                now=now,
                run=run,
            )

            traces_fetched = len(traces)
            trace_window_start = run.trace_window_start
            trace_window_end = run.trace_window_end
            run.traces_fetched = traces_fetched

            # Compute watermark from the max trace timestamp of the
            # processed batch to avoid skipping traces.
            watermark = self._compute_trace_watermark(traces) or now

            if not traces:
                completed_at = datetime.now(timezone.utc)
                self._mark_run_completed(
                    run=run,
                    schedule=schedule,
                    completed_at=completed_at,
                    watermark=completed_at,
                    should_advance_watermark=not is_targeted_trace_run,
                )
                await self.session.commit()
                return run

            await self._set_run_phase(
                run=run,
                phase="scoring_traces",
                extra={"traces_fetched": traces_fetched},
            )
            # _set_run_phase may rollback the primary session on commit failures.
            # Re-apply key run fields so final persisted run state remains accurate.
            run.trace_window_start = trace_window_start
            run.trace_window_end = trace_window_end
            run.traces_fetched = traces_fetched

            # Step 5: Check existing scores + filter
            expected_score_names = await self._get_expected_score_names_full(
                active_pairs, eval_service, select_criteria_keys
            )
            unscored_traces, already_scored_count = await self._filter_unscored_traces(
                traces, expected_score_names
            )
            run.traces_already_scored = already_scored_count

            if not unscored_traces:
                completed_at = datetime.now(timezone.utc)
                self._mark_run_completed(
                    run=run,
                    schedule=schedule,
                    completed_at=completed_at,
                    watermark=watermark,
                    should_advance_watermark=not is_targeted_trace_run,
                )
                await self.session.commit()
                return run

            # Step 6 & 7: Score traces and post to Langfuse
            scored, failed, total_scores_posted, failed_trace_ids = (
                await self._score_and_post(
                    unscored_traces=unscored_traces,
                    organization_id=organization_id,
                    eval_service=eval_service,
                    select_criteria_keys=select_criteria_keys,
                    run_id=str(run.id),
                )
            )
            run.traces_scored = scored
            run.traces_failed = failed
            run.scores_posted = total_scores_posted
            if failed_trace_ids:
                metadata = dict(run.extra_metadata or {})
                metadata["failed_trace_ids"] = failed_trace_ids
                metadata["failed_trace_count"] = len(failed_trace_ids)
                run.extra_metadata = metadata

            # Step 8: Finalize
            # Recompute watermark excluding failed traces so they remain in
            # the next run's date-range window and get retried.
            if failed_trace_ids:
                failed_set = set(failed_trace_ids)
                succeeded_traces = [
                    t for t in traces if t.get("id") not in failed_set
                ]
                watermark = (
                    self._compute_trace_watermark(succeeded_traces) or watermark
                )
            completed_at = datetime.now(timezone.utc)
            self._mark_run_completed(
                run=run,
                schedule=schedule,
                completed_at=completed_at,
                watermark=watermark,
                should_advance_watermark=not is_targeted_trace_run,
            )
            await self.session.commit()
            return run

        except ConcurrencyConflictError as exc:
            # Expected race when another run starts first. Treat this as a
            # non-fatal skip for ad-hoc/background callers.
            if run:
                try:
                    await self.session.rollback()
                except Exception:
                    pass
                run.status = "failed"
                run.error_message = str(exc)[:2000]
                run.completed_at = datetime.now(timezone.utc)
                try:
                    await self.session.commit()
                except Exception:
                    logger.warning(
                        "Primary session commit failed for concurrency-conflict "
                        "run %s; attempting fallback session",
                        run.id,
                    )
                    try:
                        await self.session.rollback()
                    except Exception:
                        pass
                    await self._mark_run_failed_fallback(
                        run_id=run.id,
                        error_message=str(exc)[:2000],
                    )
                return run
            raise

        except Exception as exc:
            logger.exception(
                "Batch scoring pipeline failed for org %s: %s",
                organization_id,
                exc,
            )
            # Ensure we are out of any aborted transaction state (e.g. statement timeout)
            # before attempting to persist failure status.
            try:
                await self.session.rollback()
            except Exception:
                pass

            if run:
                run.status = "failed"
                run.error_message = str(exc)[:2000]
                run.completed_at = datetime.now(timezone.utc)
            if schedule:
                schedule.last_run_status = "failed"
            try:
                await self.session.commit()
            except Exception:
                logger.warning(
                    "Primary session commit failed for failed run %s; "
                    "attempting fallback session",
                    run.id if run else "N/A",
                )
                try:
                    await self.session.rollback()
                except Exception:
                    pass
                if run:
                    await self._mark_run_failed_fallback(
                        run_id=run.id,
                        error_message=str(exc)[:2000],
                    )
            if run:
                return run
            raise

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _upsert_schedule(
        self, organization_id: str, *, user_id: str | None = None
    ) -> CustomEvalScoringSchedule:
        """Get or create the CDC schedule row for this org."""
        result = await self.session.execute(
            select(CustomEvalScoringSchedule).where(
                CustomEvalScoringSchedule.organization_id == organization_id,
            )
        )
        schedule = result.scalar_one_or_none()
        if schedule:
            return schedule

        schedule = CustomEvalScoringSchedule(
            organization_id=organization_id,
            is_enabled=True,
            created_by_user_id=user_id,
            updated_by_user_id=user_id,
        )
        self.session.add(schedule)
        await self.session.flush()
        return schedule

    async def _get_existing_run(
        self,
        *,
        run_id: str,
        organization_id: str,
    ) -> CustomEvalScoringRun:
        result = await self.session.execute(
            select(CustomEvalScoringRun).where(
                CustomEvalScoringRun.id == run_id,
                CustomEvalScoringRun.organization_id == organization_id,
            )
        )
        run = result.scalar_one_or_none()
        if not run:
            raise ValueError(
                f"Scoring run {run_id} not found for organization {organization_id}"
            )
        return run

    async def _concurrency_guard(
        self,
        *,
        organization_id: str,
        now: datetime,
        exclude_run_id: str | None = None,
    ) -> None:
        """Reject if a recent run is still in progress; mark stale runs as failed."""
        from evals.concurrency_utils import check_and_clean_in_flight

        result = await self.session.execute(
            select(CustomEvalScoringRun).where(
                CustomEvalScoringRun.organization_id == organization_id,
                CustomEvalScoringRun.status.in_(["pending", "running"]),
            )
        )
        in_flight = result.scalars().all()

        def _mark_stale(r):
            original_status = r.status
            r.status = "failed"
            r.error_message = f"Stale {original_status} run forcefully terminated"
            r.completed_at = now
            logger.info("Concurrency guard: marked stale run %s as failed", r.id)

        await check_and_clean_in_flight(
            in_flight=in_flight,
            stale_cutoff=now - timedelta(minutes=_STALE_RUN_MINUTES),
            get_reference_time=lambda r: r.started_at or r.created_at,
            mark_stale=_mark_stale,
            build_conflict_message=lambda r: (
                f"A scoring run is already in progress for org {organization_id} "
                f"(run_id={r.id}, status={r.status})"
            ),
            session=self.session,
            exclude_id=exclude_run_id,
        )

    async def _fetch_traces(
        self,
        *,
        organization_id: str,
        trigger_type: str,
        schedule: CustomEvalScoringSchedule,
        trace_ids: list[str] | None,
        max_traces: int,
        now: datetime,
        run: CustomEvalScoringRun,
    ) -> list[dict[str, Any]]:
        """Fetch traces from Langfuse — either by ID list or date range."""
        from prompt_optimizer.services.trace_fetcher import TraceFetcher

        if trace_ids:
            # Fetch individual traces by ID
            run.trace_window_start = None
            run.trace_window_end = None
            traces, failed_trace_ids = await self._fetch_traces_by_ids(trace_ids)
            metadata = {
                **(run.extra_metadata or {}),
                "trace_ids": trace_ids,
                "trace_ids_requested_count": len(trace_ids),
                "trace_fetch_failed_ids": failed_trace_ids,
                "trace_fetch_failed_count": len(failed_trace_ids),
                "trace_fetch_succeeded_count": len(traces),
            }
            run.extra_metadata = metadata
            return traces

        # Date range logic
        if schedule.last_run_at:
            since = schedule.last_run_at
            # Safety cap: don't go beyond 7 days
            if (now - since) > timedelta(days=_MAX_DATE_RANGE_DAYS):
                since = now - timedelta(days=_MAX_DATE_RANGE_DAYS)
        else:
            since = now - timedelta(hours=_DEFAULT_FIRST_RUN_LOOKBACK_HOURS)

        run.trace_window_start = since
        run.trace_window_end = now

        fetcher = TraceFetcher()
        timeout_seconds = self._get_float_env(
            "BATCH_SCORING_TRACE_FETCH_TIMEOUT_SECONDS",
            _TRACE_FETCH_TIMEOUT_SECONDS,
            min_value=1.0,
            max_value=1800.0,
        )
        max_retries = self._get_int_env(
            "BATCH_SCORING_TRACE_FETCH_MAX_RETRIES",
            _TRACE_FETCH_MAX_RETRIES,
            min_value=1,
            max_value=10,
        )

        for attempt in range(1, max_retries + 1):
            try:
                result = await asyncio.wait_for(
                    fetcher.fetch_traces(
                        since_date=since,
                        until_date=now,
                        organization_id=organization_id,
                        limit=max_traces,
                    ),
                    timeout=timeout_seconds,
                )
                return result
            except asyncio.TimeoutError as exc:
                if attempt >= max_retries:
                    raise TimeoutError(
                        f"Timed out fetching traces from Langfuse after {timeout_seconds:.0f}s"
                    ) from exc
                delay = self._retry_delay_seconds(attempt)
                logger.warning(
                    "Langfuse trace-list timeout for org %s (attempt %s/%s). Retrying in %.1fs...",
                    organization_id,
                    attempt,
                    max_retries,
                    delay,
                )
                await asyncio.sleep(delay)
            except Exception as exc:
                if attempt >= max_retries or not self._is_transient_langfuse_error(exc):
                    raise
                delay = self._retry_delay_seconds(attempt)
                logger.warning(
                    "Langfuse trace-list transient error for org %s (attempt %s/%s): %s. Retrying in %.1fs...",
                    organization_id,
                    attempt,
                    max_retries,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

        return []

    async def _fetch_traces_by_ids(
        self, trace_ids: list[str]
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Fetch individual traces by ID from Langfuse."""
        from evaluators.langfuse_evaluator_service import _get_langfuse_client

        client = _get_langfuse_client()
        if not client:
            logger.warning("Langfuse client not available for trace fetch")
            return [], list(trace_ids)

        traces: list[dict[str, Any]] = []
        failed_trace_ids: list[str] = []
        for tid in trace_ids:
            try:
                trace_obj = await self._fetch_trace_by_id_with_retry(
                    client=client,
                    trace_id=tid,
                )
                traces.append(
                    {
                        "id": trace_obj.id,
                        "name": getattr(trace_obj, "name", None),
                        "input": getattr(trace_obj, "input", None),
                        "output": getattr(trace_obj, "output", None),
                        "metadata": getattr(trace_obj, "metadata", None) or {},
                        "tags": getattr(trace_obj, "tags", None) or [],
                    }
                )
            except Exception as exc:
                logger.warning("Failed to fetch trace %s: %s", tid, exc)
                failed_trace_ids.append(tid)
        return traces, failed_trace_ids

    async def _fetch_trace_by_id_with_retry(
        self,
        *,
        client: Any,
        trace_id: str,
    ) -> Any:
        timeout_seconds = self._get_float_env(
            "BATCH_SCORING_TRACE_GET_TIMEOUT_SECONDS",
            _TRACE_GET_TIMEOUT_SECONDS,
            min_value=1.0,
            max_value=300.0,
        )
        max_retries = self._get_int_env(
            "BATCH_SCORING_TRACE_GET_MAX_RETRIES",
            _TRACE_GET_MAX_RETRIES,
            min_value=1,
            max_value=10,
        )

        for attempt in range(1, max_retries + 1):
            try:
                return await asyncio.to_thread(
                    client.api.trace.get,
                    trace_id,
                    request_options={"timeout_in_seconds": timeout_seconds},
                )
            except Exception as exc:
                if attempt >= max_retries or not self._is_transient_langfuse_error(exc):
                    raise
                delay = self._retry_delay_seconds(attempt)
                logger.warning(
                    "Langfuse trace.get failed for %s (attempt %s/%s): %s. Retrying in %.1fs...",
                    trace_id,
                    attempt,
                    max_retries,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

        raise RuntimeError(f"Failed to fetch trace {trace_id}")

    async def _get_expected_score_names_full(
        self,
        active_pairs: list[tuple],
        eval_service: CustomEvalService,
        select_criteria_keys: list[str] | None = None,
    ) -> set[str]:
        """Build the set of expected score names by loading criteria.

        When *select_criteria_keys* is provided, only criteria whose key
        appears in the list are included.  This keeps the dedup filter
        aligned with the subset actually being scored.
        """
        key_filter = set(select_criteria_keys) if select_criteria_keys else None
        expected: set[str] = set()
        for custom_set, version in active_pairs:
            criteria = await eval_service.get_criteria_for_version(str(version.id))
            for criterion in criteria:
                if key_filter and criterion.key not in key_filter:
                    continue
                name = eval_service._build_trace_score_name(
                    set_name=custom_set.name,
                    criterion_key=criterion.key,
                )
                expected.add(name)
        return expected

    async def _filter_unscored_traces(
        self,
        traces: list[dict[str, Any]],
        expected_score_names: set[str],
    ) -> tuple[list[dict[str, Any]], int]:
        """
        Check existing Langfuse scores for each trace.
        Returns (unscored_traces, already_scored_count).
        """
        from prompt_optimizer.services.trace_fetcher import TraceFetcher

        if not expected_score_names:
            # If we couldn't determine expected names, score everything
            return traces, 0

        fetcher = TraceFetcher()
        sem = asyncio.Semaphore(_SCORE_CHECK_CONCURRENCY)

        async def _check_trace(trace: dict[str, Any]) -> tuple[dict[str, Any], bool]:
            trace_id = trace.get("id")
            if not trace_id:
                return trace, False
            async with sem:
                scores = await fetcher.get_scores_for_trace(trace_id)
            existing_names = {s.evaluator_name for s in scores}
            # Trace is fully scored if ALL expected names are present
            if expected_score_names.issubset(existing_names):
                return trace, True
            return trace, False

        results = await asyncio.gather(
            *[_check_trace(t) for t in traces],
            return_exceptions=True,
        )

        unscored: list[dict[str, Any]] = []
        already_scored = 0
        for r in results:
            if isinstance(r, Exception):
                logger.warning("Error checking trace scores: %s", r)
                continue
            trace, is_scored = r
            if is_scored:
                already_scored += 1
            else:
                unscored.append(trace)

        return unscored, already_scored

    async def _score_and_post(
        self,
        *,
        unscored_traces: list[dict[str, Any]],
        organization_id: str,
        eval_service: CustomEvalService,
        select_criteria_keys: list[str] | None = None,
        run_id: str | None = None,
    ) -> tuple[int, int, int, list[str]]:
        """
        Score each trace and post results to Langfuse.

        Returns:
            (scored_count, failed_count, total_scores_posted, failed_trace_ids)
        """
        from evaluators.langfuse_evaluator_service import _get_langfuse_client

        scored = 0
        failed = 0
        total_posted = 0
        failed_ids: list[str] = []
        analytics_events: list[dict[str, Any]] = []

        lf_client = _get_langfuse_client()
        score_fn = None
        if lf_client:
            score_fn = getattr(lf_client, "score", None) or getattr(
                lf_client, "create_score", None
            )

        for trace in unscored_traces:
            trace_id = trace.get("id")
            if not trace_id:
                failed += 1
                continue

            try:
                output_text = self._extract_output_text(trace)
                input_vars = trace.get("input") or {}
                if not isinstance(input_vars, dict):
                    input_vars = {}

                trace_scores = (
                    await eval_service.evaluate_trace_with_active_evaluators(
                        organization_id=organization_id,
                        output_text=output_text,
                        input_vars=input_vars,
                        select_criteria_keys=select_criteria_keys,
                    )
                )

                if not trace_scores:
                    # No criteria matched or no scores produced — skip without
                    # counting as "scored" so counters stay accurate.
                    continue

                trace_created_at = self._parse_trace_created_at(trace)
                for score_entry in trace_scores:
                    score_value = score_entry.get("score_value")
                    if score_value is None:
                        continue
                    analytics_events.append(
                        {
                            "trace_id": trace_id,
                            "score_name": score_entry.get("score_name"),
                            "score_value": score_value,
                            "reasoning": score_entry.get("reasoning"),
                            "criterion_key": score_entry.get("criterion_key"),
                            "criterion_name": score_entry.get("criterion_name"),
                            "set_id": score_entry.get("custom_eval_set_id"),
                            "version_id": score_entry.get("custom_eval_set_version_id"),
                            "pass_threshold": score_entry.get("pass_threshold"),
                            "trace_created_at": trace_created_at,
                            "data_source": "live",
                            "source_run_id": run_id,
                        }
                    )

                # Post to Langfuse
                posted_for_trace = 0
                if score_fn:
                    for score_entry in trace_scores:
                        value = score_entry.get("score_value")
                        if value is None:
                            continue
                        score_name = str(
                            score_entry.get("score_name") or ""
                        ).strip()
                        if not score_name:
                            continue
                        try:
                            await asyncio.to_thread(
                                score_fn,
                                trace_id=trace_id,
                                name=score_name,
                                value=value,
                                data_type="NUMERIC",
                                comment=(
                                    score_entry.get("reasoning") or ""
                                )[:500],
                                score_id=f"{trace_id}:{score_name}",
                            )
                            posted_for_trace += 1
                        except Exception as post_exc:
                            logger.warning(
                                "Failed to post score %s for trace %s: %s",
                                score_name,
                                trace_id,
                                post_exc,
                            )

                    # Flush Langfuse after each trace batch
                    try:
                        lf_client.flush()
                    except Exception:
                        pass

                total_posted += posted_for_trace
                scored += 1

            except Exception as exc:
                logger.warning(
                    "Failed to score trace %s: %s", trace_id, exc
                )
                failed += 1
                failed_ids.append(trace_id)

        if analytics_events:
            from evals.performance_service import PerformanceService

            performance_service = PerformanceService(self.session)
            await performance_service.persist_score_events(
                organization_id=organization_id,
                score_events=analytics_events,
            )

        return scored, failed, total_posted, failed_ids

    @staticmethod
    def _extract_output_text(trace: dict[str, Any]) -> str:
        """Extract transcript text from a Langfuse trace output."""
        output = trace.get("output")
        if output is None:
            return ""
        if isinstance(output, dict):
            return output.get("transcript_text") or json.dumps(output)
        return str(output)

    @staticmethod
    def _parse_trace_created_at(trace: dict[str, Any]) -> datetime:
        raw = trace.get("createdAt")
        if isinstance(raw, datetime):
            return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
        if raw:
            try:
                parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
            except ValueError:
                logger.warning("Failed to parse trace createdAt value '%s'", raw)
        return datetime.now(timezone.utc)

    @staticmethod
    def _get_int_env(
        name: str,
        default: int,
        *,
        min_value: int,
        max_value: int,
    ) -> int:
        raw = (os.getenv(name) or "").strip()
        if not raw:
            return default
        try:
            parsed = int(raw)
        except (TypeError, ValueError):
            return default
        return max(min_value, min(parsed, max_value))

    @staticmethod
    def _get_float_env(
        name: str,
        default: float,
        *,
        min_value: float,
        max_value: float,
    ) -> float:
        raw = (os.getenv(name) or "").strip()
        if not raw:
            return default
        try:
            parsed = float(raw)
        except (TypeError, ValueError):
            return default
        return max(min_value, min(parsed, max_value))

    @staticmethod
    def _is_transient_langfuse_error(exc: Exception) -> bool:
        text = str(exc or "").lower()
        transient_markers = (
            "timeout",
            "timed out",
            "read operation timed out",
            "temporarily",
            "connection",
            "503",
            "unavailable",
            "429",
        )
        return any(marker in text for marker in transient_markers)

    @classmethod
    def _retry_delay_seconds(cls, attempt: int) -> float:
        base = cls._get_float_env(
            "BATCH_SCORING_RETRY_BASE_DELAY_SECONDS",
            _RETRY_BASE_DELAY_SECONDS,
            min_value=0.0,
            max_value=30.0,
        )
        if base <= 0:
            return 0.0
        return base * (2 ** max(0, attempt - 1)) + random.uniform(0.0, 0.4)

    @staticmethod
    def _compute_trace_watermark(traces: list[dict[str, Any]]) -> datetime | None:
        """Compute watermark from the max createdAt timestamp of a trace batch."""
        timestamps: list[datetime] = []
        for t in traces:
            raw = t.get("createdAt")
            if not raw:
                continue
            if isinstance(raw, datetime):
                dt = raw
            else:
                try:
                    dt = datetime.fromisoformat(str(raw))
                except (ValueError, TypeError):
                    continue
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            timestamps.append(dt)
        return max(timestamps) if timestamps else None

    @staticmethod
    def _mark_run_completed(
        *,
        run: CustomEvalScoringRun,
        schedule: CustomEvalScoringSchedule,
        completed_at: datetime,
        watermark: datetime,
        should_advance_watermark: bool,
    ) -> None:
        run.status = "completed"
        run.completed_at = completed_at
        schedule.last_run_status = "completed"
        if should_advance_watermark:
            schedule.last_run_at = watermark
            if not schedule.first_run_at:
                schedule.first_run_at = completed_at

    async def _set_run_phase(
        self,
        *,
        run: CustomEvalScoringRun,
        phase: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        metadata: dict[str, Any] = dict(run.extra_metadata or {})
        metadata["phase"] = phase
        metadata["phase_updated_at"] = datetime.now(timezone.utc).isoformat()
        if extra:
            metadata.update(extra)
        run.extra_metadata = metadata
        try:
            await self.session.commit()
        except Exception as exc:
            await self.session.rollback()
            logger.warning(
                "Failed to persist run phase '%s' for run %s on primary session: %s",
                phase,
                run.id,
                exc,
                exc_info=True,
            )
            await self._persist_run_metadata_fallback(
                run_id=run.id,
                metadata=metadata,
                phase=phase,
            )

    async def _persist_run_metadata_fallback(
        self,
        *,
        run_id: Any,
        metadata: dict[str, Any],
        phase: str,
    ) -> None:
        """Best-effort metadata write using a fresh session if primary session is unhealthy."""
        try:
            from db.postgres.postgres_session import get_postgres_session

            async with get_postgres_session() as fallback_session:
                await fallback_session.execute(
                    update(CustomEvalScoringRun)
                    .where(CustomEvalScoringRun.id == run_id)
                    .values(
                        extra_metadata=metadata,
                        updated_at=datetime.now(timezone.utc),
                    )
                )
                await fallback_session.commit()
        except Exception as fallback_exc:
            logger.error(
                "Fallback run metadata persist failed for run %s phase '%s': %s",
                run_id,
                phase,
                fallback_exc,
                exc_info=True,
            )

    async def _mark_run_failed_fallback(
        self,
        *,
        run_id: Any,
        error_message: str,
    ) -> None:
        """Mark a run as failed using a fresh DB session when the primary session is unhealthy.

        This prevents runs from being permanently stuck in 'running' status
        when the primary session's commit fails after a pipeline error.
        """
        try:
            from db.postgres.postgres_session import get_postgres_session

            async with get_postgres_session() as fallback_session:
                now = datetime.now(timezone.utc)
                await fallback_session.execute(
                    update(CustomEvalScoringRun)
                    .where(CustomEvalScoringRun.id == run_id)
                    .values(
                        status="failed",
                        error_message=error_message,
                        completed_at=now,
                        updated_at=now,
                    )
                )
                await fallback_session.commit()
                logger.info(
                    "Fallback session successfully marked run %s as failed", run_id
                )
        except Exception as fallback_exc:
            logger.error(
                "CRITICAL: Fallback session also failed to mark run %s as failed: %s. "
                "Run may be permanently stuck in 'running' status.",
                run_id,
                fallback_exc,
                exc_info=True,
            )


from evals.concurrency_utils import ConcurrencyConflictError


__all__ = ["BatchScoringService", "ConcurrencyConflictError"]
