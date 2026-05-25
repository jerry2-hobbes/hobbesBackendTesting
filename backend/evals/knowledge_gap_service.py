"""
Knowledge Gap Analysis Service.

Three-agent pipeline that analyses Langfuse conversation traces to surface
knowledge gaps, segment mismatches, repeated questions, and other issues.

Agent 1 (Flagging)       — fast triage with Claude Sonnet 4.6
Agent 2 (Gap Analysis)   — deep analysis with Claude Opus 4.6
Agent 3 (Consolidation)  — merges new findings with Claude Opus 4.6
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid as _uuid_mod
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

from anthropic import AsyncAnthropic
from pydantic import BaseModel as PydanticBase, Field, ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from db.models.knowledge_gap import (
    KnowledgeGapAnalysisRun,
    KnowledgeGapAnalysisSchedule,
    KnowledgeGapRawFinding,
    KnowledgeGapSummary,
)

logger = logging.getLogger(__name__)

# ── Defaults ──────────────────────────────────────────────────────────────

_FLAGGING_MODEL = "claude-sonnet-4-6"
_ANALYSIS_MODEL = "claude-opus-4-6"
_CONSOLIDATION_MODEL = "claude-opus-4-6"
_FLAGGING_CONCURRENCY = 10
_ANALYSIS_CONCURRENCY = 3
_MAX_TRACES_DEFAULT = 100
_MAX_DATE_RANGE_DAYS = 7
_DEFAULT_FIRST_RUN_LOOKBACK_HOURS = 24 * 7
_STALE_RUN_MINUTES = 30
_API_TIMEOUT = 120
_MAX_ATTEMPTS = 2
_RETRY_BASE_DELAY = 0.8
_STRUCTURED_OUTPUT_RETRY_ATTEMPTS = max(
    int(os.getenv("KNOWLEDGE_GAP_STRUCTURED_OUTPUT_RETRY_ATTEMPTS", "1")),
    0,
)
_STRUCTURED_OUTPUT_RETRY_DELAY_SECONDS = max(
    float(os.getenv("KNOWLEDGE_GAP_STRUCTURED_OUTPUT_RETRY_DELAY_SECONDS", "0.35")),
    0.0,
)
_CLAUDE_JSON_SYSTEM_PROMPT = (
    "Return only valid JSON matching the provided schema. "
    "Do not add markdown fences, prose, or commentary."
)


# ── Pydantic structured output models ────────────────────────────────────


class FlaggingResult(PydanticBase):
    flagged: bool
    flag_reasons: list[str] = Field(default_factory=list)


_FINDING_TYPES = Literal[
    "unanswered_question",
    "missing_knowledge",
    "segment_mismatch",
    "repeated_question",
    "user_dissatisfaction",
]

_RESOLUTION_TYPES = Literal["prompt_update", "other", "config_change", "product_capture"]


class GapFinding(PydanticBase):
    finding_type: _FINDING_TYPES
    topic: str
    evidence: str
    details: str
    suggested_action: Optional[str] = None


class GapAnalysisResult(PydanticBase):
    findings: list[GapFinding] = Field(default_factory=list)


class ConsolidatedGap(PydanticBase):
    topic: str
    category: _FINDING_TYPES
    summary: str
    occurrence_count: int
    raw_finding_ids: list[str] = Field(default_factory=list)
    suggested_action: Optional[str] = None
    # Required signal for whether a fix lives in the system prompt vs somewhere
    # else. Consumed by the KG-driven prompt-update flow; a malformed/missing
    # value fails loud at parse time rather than silently defaulting.
    resolution_type: _RESOLUTION_TYPES
    resolution_type_confidence: float = Field(ge=0.0, le=1.0)


class ConsolidationResult(PydanticBase):
    summaries: list[ConsolidatedGap] = Field(default_factory=list)


# ── Service ───────────────────────────────────────────────────────────────


def _normalize_topic(topic: str | None) -> str:
    """Deterministic dedup key for consolidation match-and-update.

    Agent 3's prompt instructs it to keep wording consistent across runs, so
    exact-equality after lowercase+strip is sufficient and avoids fuzzy-match
    surprises.
    """
    return (topic or "").strip().lower()


class KnowledgeGapService:
    """Orchestrates the knowledge gap analysis pipeline."""

    def __init__(self, session: AsyncSession):
        self.session = session
        self._anthropic_client: AsyncAnthropic | None = None

    # ── Anthropic client ──────────────────────────────────────────────

    def _get_anthropic_client(self) -> AsyncAnthropic:
        if self._anthropic_client:
            return self._anthropic_client
        api_key = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY not configured")
        self._anthropic_client = AsyncAnthropic(api_key=api_key)
        return self._anthropic_client

    async def close(self) -> None:
        """Close the underlying Anthropic HTTP client.

        Must be called before the event loop shuts down (e.g. in a Lambda
        ``finally`` block) to avoid ``RuntimeError('Event loop is closed')``
        from httpx connection cleanup.
        """
        if self._anthropic_client is not None:
            try:
                await self._anthropic_client.close()
            except Exception:
                pass
            self._anthropic_client = None

    @staticmethod
    def _extract_anthropic_text(response: Any) -> str:
        content_blocks = getattr(response, "content", None) or []
        text_parts = [
            str(block.text)
            for block in content_blocks
            if getattr(block, "type", None) == "text" and getattr(block, "text", None)
        ]
        return "".join(text_parts).strip()

    @staticmethod
    def _strip_json_fences(raw_text: str) -> str:
        cleaned = raw_text.strip()
        if cleaned.startswith("```json"):
            cleaned = cleaned[7:]
        elif cleaned.startswith("```"):
            cleaned = cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        return cleaned.strip()

    async def _call_structured_claude(
        self,
        *,
        prompt: str,
        model: str,
        schema_model: type[PydanticBase],
        max_output_tokens: int = 32768,
        log_label: str,
        empty_response: PydanticBase,
        timeout_seconds: int,
    ) -> PydanticBase:
        client = self._get_anthropic_client()
        schema_json = json.dumps(schema_model.model_json_schema(), indent=2)
        full_prompt = (
            f"{prompt}\n\n"
            "Return ONLY valid JSON matching this schema:\n"
            f"<json_schema>\n{schema_json}\n</json_schema>\n"
        )
        attempts = _STRUCTURED_OUTPUT_RETRY_ATTEMPTS + 1
        last_error: Exception | None = None

        for attempt in range(attempts):
            try:
                async with client.messages.stream(
                    model=model,
                    max_tokens=max_output_tokens,
                    system=_CLAUDE_JSON_SYSTEM_PROMPT,
                    messages=[{"role": "user", "content": full_prompt}],
                ) as stream:
                    response = await asyncio.wait_for(
                        stream.get_final_message(),
                        timeout=timeout_seconds,
                    )
                raw_text = self._extract_anthropic_text(response)
                if getattr(response, "stop_reason", None) == "max_tokens":
                    logger.warning(
                        "%s output truncated (max_tokens) on attempt %s",
                        log_label,
                        attempt + 1,
                    )
                    if attempt < attempts - 1:
                        await asyncio.sleep(_STRUCTURED_OUTPUT_RETRY_DELAY_SECONDS)
                        continue
                    return empty_response
                if not raw_text:
                    raise RuntimeError(f"{log_label} returned empty text")
                return schema_model.model_validate(
                    json.loads(self._strip_json_fences(raw_text))
                )
            except Exception as exc:
                last_error = exc
                should_retry = isinstance(
                    exc,
                    (json.JSONDecodeError, ValidationError, asyncio.TimeoutError, RuntimeError),
                )
                if attempt < attempts - 1 and should_retry:
                    logger.warning(
                        "%s structured output retry (attempt %s): %s",
                        log_label,
                        attempt + 1,
                        exc,
                    )
                    await asyncio.sleep(_STRUCTURED_OUTPUT_RETRY_DELAY_SECONDS)
                    continue
                break

        if isinstance(last_error, (json.JSONDecodeError, ValidationError, asyncio.TimeoutError, RuntimeError)):
            return empty_response
        raise last_error or RuntimeError(f"{log_label} failed")

    # ══════════════════════════════════════════════════════════════════
    # MAIN PIPELINE
    # ══════════════════════════════════════════════════════════════════

    async def run_analysis(
        self,
        *,
        organization_id: str,
        trigger_type: str = "on_demand",
        run_id: str | None = None,
        max_traces: int | None = None,
        skip_consolidation: bool = False,
        consolidation_since: datetime | None = None,
        reprocess_all: bool = False,
        user_id: str | None = None,
        source_type: str = "real_session",
        source_batch_id: str | None = None,
        trace_window_override: tuple[datetime, datetime] | None = None,
    ) -> KnowledgeGapAnalysisRun:
        """
        Full pipeline:
        1. Upsert schedule + concurrency guard (scoped by source_type)
        2. Fetch traces (CDC for real_session, explicit window for simulated)
        3. Flag traces (Agent 1)
        4. Analyse flagged traces (Agent 2)
        5. Store raw findings
        6. Consolidate/re-consolidate (Agent 3) — unless skip_consolidation
        7. Finalise run + advance watermark (real_session only)

        Source attribution:
        ``source_type`` and ``source_batch_id`` are persisted on the run row
        and propagated to summaries during consolidation. Only validated
        values are accepted; an unknown source_type raises ValueError.
        """
        if source_type not in ("real_session", "simulated"):
            raise ValueError(
                f"Unsupported source_type {source_type!r}; "
                "expected 'real_session' or 'simulated'"
            )
        if source_type == "simulated" and not source_batch_id:
            raise ValueError(
                "source_batch_id is required when source_type='simulated'"
            )
        if skip_consolidation and (reprocess_all or consolidation_since is not None):
            raise ValueError(
                "consolidation options cannot be used when skip_consolidation is true"
            )

        if max_traces is None:
            max_traces = int(
                os.getenv("KNOWLEDGE_GAP_MAX_TRACES", str(_MAX_TRACES_DEFAULT))
            )

        now = datetime.now(timezone.utc)
        schedule = await self._upsert_schedule(organization_id, user_id=user_id)

        # TTL cleanup of old consolidated raw findings
        ttl_days = int(os.getenv("KNOWLEDGE_GAP_RAW_FINDINGS_TTL_DAYS", "90"))
        ttl_cutoff = now - timedelta(days=ttl_days)
        await self.session.execute(
            delete(KnowledgeGapRawFinding).where(
                KnowledgeGapRawFinding.organization_id == organization_id,
                KnowledgeGapRawFinding.created_at < ttl_cutoff,
                KnowledgeGapRawFinding.is_consolidated == True,  # noqa: E712
            )
        )

        # Load or create run
        run: KnowledgeGapAnalysisRun | None = None
        if run_id:
            run = await self._get_existing_run(run_id, organization_id)

        try:
            # Step 1 — concurrency guard (scoped by source_type so a real-session
            # run and a simulated run for the same org can proceed in parallel).
            await self._concurrency_guard(
                organization_id,
                now,
                exclude_run_id=str(run.id) if run else None,
                source_type=source_type,
            )

            # Step 2 — create / update run row
            if run:
                run.schedule_id = schedule.id
                run.trigger_type = trigger_type
                run.status = "running"
                run.started_at = now
                run.traces_fetched = 0
                run.traces_flagged = 0
                run.traces_analyzed = 0
                run.findings_created = 0
                run.consolidation_status = None
                run.summaries_created = 0
                run.error_message = None
                run.extra_metadata = None
                run.completed_at = None
                # Source attribution is set at run creation; refresh in case the
                # placeholder row was inserted without these fields.
                run.source_type = source_type
                run.source_batch_id = source_batch_id
            else:
                run = KnowledgeGapAnalysisRun(
                    organization_id=organization_id,
                    schedule_id=schedule.id,
                    trigger_type=trigger_type,
                    status="running",
                    started_at=now,
                    source_type=source_type,
                    source_batch_id=source_batch_id,
                )
                self.session.add(run)

            # See _mark_run_completed: schedule status mirrors only the cron
            # (real-session) lifecycle so the cron cooldown stays accurate.
            if source_type == "real_session":
                schedule.last_run_status = "running"
            if user_id:
                schedule.created_by_user_id = user_id
            await self.session.flush()
            await self.session.commit()

            # Step 3 — fetch traces
            traces = await self._fetch_traces(
                organization_id=organization_id,
                schedule=schedule,
                max_traces=max_traces,
                now=now,
                run=run,
                source_type=source_type,
                source_batch_id=source_batch_id,
                trace_window_override=trace_window_override,
            )
            run.traces_fetched = len(traces)
            watermark = self._compute_trace_watermark(traces) or now

            if not traces:
                await self._run_requested_consolidation(
                    run=run,
                    organization_id=organization_id,
                    since=consolidation_since,
                    reprocess_all=reprocess_all,
                    skip_consolidation=skip_consolidation,
                )
                self._mark_run_completed(run, schedule, now, watermark)
                await self.session.commit()
                return run

            await self._set_run_phase(run, "flagging")

            # Step 4 — flag traces (Agent 1)
            flagged_traces = await self._run_flagging_agent(traces)
            run.traces_flagged = len(flagged_traces)

            if not flagged_traces:
                await self._run_requested_consolidation(
                    run=run,
                    organization_id=organization_id,
                    since=consolidation_since,
                    reprocess_all=reprocess_all,
                    skip_consolidation=skip_consolidation,
                )
                self._mark_run_completed(run, schedule, now, watermark)
                await self.session.commit()
                return run

            await self._set_run_phase(
                run, "analyzing", extra={"traces_flagged": len(flagged_traces)}
            )

            # Step 5 — deep analysis (Agent 2) + store findings
            org_context = await self._build_org_context(organization_id)
            total_findings = 0
            failed_trace_ids: set[str] = set()
            analysis_concurrency = int(
                os.getenv(
                    "KNOWLEDGE_GAP_ANALYSIS_CONCURRENCY",
                    str(_ANALYSIS_CONCURRENCY),
                )
            )
            analysis_semaphore = asyncio.Semaphore(analysis_concurrency)

            async def _analyse_one(trace: dict) -> GapAnalysisResult:
                """Analyse a single trace; return the agent result.

                DB writes are deferred to the sequential loop below because
                the shared AsyncSession is not safe for concurrent use —
                concurrent flushes from sibling tasks raised
                "Session is already flushing" errors.
                """
                async with analysis_semaphore:
                    return await asyncio.wait_for(
                        self._run_gap_analysis_agent(trace, org_context),
                        timeout=_API_TIMEOUT,
                    )

            tasks = [_analyse_one(t) for t in flagged_traces]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            # Persist sequentially after the concurrent analysis stage so
            # the shared AsyncSession is only written by one coroutine at
            # a time.
            for trace, result in zip(flagged_traces, results):
                tid = str(trace.get("id", ""))
                if isinstance(result, Exception):
                    logger.exception(
                        "Gap analysis failed for trace %s: %s", tid, result
                    )
                    failed_trace_ids.add(tid)
                    continue
                if not result.findings:
                    continue
                try:
                    total_findings += await self._store_raw_findings(
                        result.findings, run, trace
                    )
                except Exception:
                    logger.exception(
                        "Failed to persist findings for trace %s", tid
                    )
                    failed_trace_ids.add(tid)

            run.traces_analyzed = len(flagged_traces) - len(failed_trace_ids)
            run.findings_created = total_findings

            # Record which trace IDs were successfully processed
            successful_trace_ids = [
                str(t.get("id", ""))
                for t in flagged_traces
                if str(t.get("id", "")) not in failed_trace_ids
            ]
            run.processed_trace_ids = successful_trace_ids

            # Recompute watermark excluding traces that failed analysis
            if failed_trace_ids:
                successful_traces = [
                    t for t in traces if str(t.get("id", "")) not in failed_trace_ids
                ]
                if successful_traces:
                    watermark = self._compute_trace_watermark(successful_traces) or watermark
                else:
                    # All flagged traces failed — exclude them from watermark so
                    # they can be re-fetched on the next run.
                    unflagged_traces = [
                        t for t in traces
                        if t not in flagged_traces
                    ]
                    if unflagged_traces:
                        watermark = self._compute_trace_watermark(unflagged_traces) or watermark
                    else:
                        # Every trace was flagged and every one failed — don't
                        # advance the watermark at all.
                        watermark = run.trace_window_start or watermark

            # Step 6 — consolidation / re-consolidation (Agent 3)
            await self._run_requested_consolidation(
                run=run,
                organization_id=organization_id,
                since=consolidation_since,
                reprocess_all=reprocess_all,
                skip_consolidation=skip_consolidation,
                org_context=org_context,
            )

            # Step 7 — finalise
            completed_at = datetime.now(timezone.utc)
            self._mark_run_completed(run, schedule, completed_at, watermark)
            await self.session.commit()
            return run

        except Exception as exc:
            logger.exception(
                "Knowledge gap pipeline failed for org %s: %s",
                organization_id,
                exc,
            )
            if run:
                run.status = "failed"
                run.error_message = str(exc)[:2000]
                run.completed_at = datetime.now(timezone.utc)
            # Only mirror failure status to the schedule for real-session runs;
            # simulated runs are off-cron and must not stomp the cron's status.
            if source_type == "real_session":
                schedule.last_run_status = "failed"
            try:
                await self.session.commit()
            except Exception:
                await self.session.rollback()
            raise

    # ══════════════════════════════════════════════════════════════════
    # STANDALONE CONSOLIDATION
    # ══════════════════════════════════════════════════════════════════

    async def run_consolidation_standalone(
        self,
        *,
        organization_id: str,
        run_id: str | None = None,
        since: datetime | None = None,
        reprocess_all: bool = False,
    ) -> KnowledgeGapAnalysisRun:
        """
        Re-consolidate from raw findings.

        - Default: processes only is_consolidated=False findings.
        - since: optional time filter.
        - reprocess_all: reset is_consolidated on all matching findings
          and re-consolidate from scratch.
        - run_id: reuse an existing placeholder run created by the router.
        """
        now = datetime.now(timezone.utc)
        schedule = await self._upsert_schedule(organization_id)

        if run_id:
            run = await self._get_existing_run(run_id, organization_id)
            run.schedule_id = schedule.id
            run.status = "running"
            run.started_at = now
            run.extra_metadata = {"standalone_consolidation": True}
        else:
            run = KnowledgeGapAnalysisRun(
                organization_id=organization_id,
                schedule_id=schedule.id,
                trigger_type="on_demand",
                status="running",
                started_at=now,
                extra_metadata={"standalone_consolidation": True},
            )
            self.session.add(run)
        await self.session.flush()
        await self.session.commit()

        try:
            if reprocess_all:
                await self._reset_findings_for_consolidation(
                    organization_id=organization_id,
                    source_type=run.source_type or "real_session",
                    since=since,
                )

            org_context = await self._build_org_context(organization_id)
            await self._run_consolidation(run, org_context, since=since)

            run.status = "completed"
            run.completed_at = datetime.now(timezone.utc)
            await self.session.commit()
            return run

        except Exception as exc:
            logger.exception(
                "Standalone consolidation failed for org %s: %s",
                organization_id,
                exc,
            )
            run.status = "failed"
            run.error_message = str(exc)[:2000]
            run.completed_at = datetime.now(timezone.utc)
            try:
                await self.session.commit()
            except Exception:
                await self.session.rollback()
            raise

    # ══════════════════════════════════════════════════════════════════
    # QUERY METHODS
    # ══════════════════════════════════════════════════════════════════

    async def get_gap_report(self, organization_id: str) -> dict:
        """Aggregated overview of knowledge gaps for an org.

        Includes a ``by_source`` breakdown of active summary counts keyed by
        source_type so the frontend sidebar can show a "simulated" count badge
        without a second round-trip.
        """
        # Active summary counts by category
        result = await self.session.execute(
            select(
                KnowledgeGapSummary.category,
                func.count().label("count"),
                func.sum(KnowledgeGapSummary.occurrence_count).label("total_occurrences"),
            )
            .where(
                KnowledgeGapSummary.organization_id == organization_id,
                KnowledgeGapSummary.status == "active",
            )
            .group_by(KnowledgeGapSummary.category)
        )
        categories = [
            {
                "category": row.category,
                "count": row.count,
                "total_occurrences": row.total_occurrences,
            }
            for row in result.all()
        ]

        # Total active summaries
        total_active = sum(c["count"] for c in categories)

        # Active summary counts by source_type (sidebar badge driver)
        by_source_result = await self.session.execute(
            select(
                KnowledgeGapSummary.source_type,
                func.count().label("count"),
            )
            .where(
                KnowledgeGapSummary.organization_id == organization_id,
                KnowledgeGapSummary.status == "active",
            )
            .group_by(KnowledgeGapSummary.source_type)
        )
        by_source: dict[str, int] = {"real_session": 0, "simulated": 0}
        for row in by_source_result.all():
            key = row.source_type or "real_session"
            by_source[key] = int(row.count or 0)

        # Latest run
        latest_run_result = await self.session.execute(
            select(KnowledgeGapAnalysisRun)
            .where(KnowledgeGapAnalysisRun.organization_id == organization_id)
            .order_by(KnowledgeGapAnalysisRun.created_at.desc())
            .limit(1)
        )
        latest_run = latest_run_result.scalar_one_or_none()

        return {
            "organization_id": organization_id,
            "total_active_summaries": total_active,
            "categories": categories,
            "by_source": by_source,
            "latest_run": latest_run.to_dict() if latest_run else None,
        }

    async def get_summaries(
        self,
        organization_id: str,
        *,
        status_filter: str | Sequence[str] | None = "active",
        category: str | None = None,
        resolution_type: str | None = None,
        sort_by: str = "occurrence_count_desc",
        limit: int = 50,
        offset: int = 0,
        include_findings: bool = False,
        source_type: str | None = None,
    ) -> tuple[list[KnowledgeGapSummary], int]:
        """Paginated summaries for an org.

        ``source_type`` accepts ``"real_session"`` or ``"simulated"`` to filter
        the bucket; ``None`` returns both (current default behaviour).

        `status_filter` accepts a single status, a comma-separated string
        (e.g. ``"active,resolving_via_prompt"``), or any Sequence[str]. Empty
        or ``None`` disables the filter entirely.
        """
        base = select(KnowledgeGapSummary).where(
            KnowledgeGapSummary.organization_id == organization_id
        )
        if status_filter:
            if isinstance(status_filter, str):
                statuses = [s.strip() for s in status_filter.split(",") if s.strip()]
            else:
                statuses = [s for s in status_filter if s]
            if len(statuses) == 1:
                base = base.where(KnowledgeGapSummary.status == statuses[0])
            elif len(statuses) > 1:
                base = base.where(KnowledgeGapSummary.status.in_(statuses))
        if category:
            base = base.where(KnowledgeGapSummary.category == category)
        if source_type:
            base = base.where(KnowledgeGapSummary.source_type == source_type)
        if resolution_type:
            base = base.where(KnowledgeGapSummary.resolution_type == resolution_type)

        count_result = await self.session.execute(
            select(func.count()).select_from(base.subquery())
        )
        total = count_result.scalar() or 0

        if sort_by == "first_seen_desc":
            base_ordered = base.order_by(KnowledgeGapSummary.first_seen_at.desc().nulls_last())
        else:
            base_ordered = base.order_by(KnowledgeGapSummary.occurrence_count.desc())

        result = await self.session.execute(
            base_ordered.limit(limit).offset(offset)
        )
        summaries = list(result.scalars().all())

        if include_findings and summaries:
            # Flatten all raw_finding_ids
            all_finding_ids = []
            for s in summaries:
                if s.raw_finding_ids:
                    all_finding_ids.extend(s.raw_finding_ids)

            if all_finding_ids:
                # Fetch findings in bulk
                findings_res = await self.session.execute(
                    select(KnowledgeGapRawFinding).where(
                        KnowledgeGapRawFinding.id.in_(all_finding_ids),
                        KnowledgeGapRawFinding.organization_id == organization_id
                    )
                )
                findings_map = {str(f.id): f for f in findings_res.scalars().all()}

                # Attach to summaries (as transient attribute for Pydantic to pick up)
                for s in summaries:
                    s_findings = []
                    if s.raw_finding_ids:
                        for fid in s.raw_finding_ids:
                            if fid in findings_map:
                                s_findings.append(findings_map[fid])
                    s.findings = s_findings

        if summaries:
            await self._attach_in_progress_prompt_update(summaries)
            await self._attach_resolved_by_display_name(summaries)
            await self._attach_resolved_by_prompt_version_number(summaries)
            await self._attach_resolved_by_asset_info(summaries)
            await self._attach_resolved_by_training_session_interviewer_id(summaries)
            await self._attach_auto_regen_prompt_version_number(summaries)

        return summaries, total

    async def get_summary_by_id(
        self, organization_id: str, summary_id: str
    ) -> Optional[KnowledgeGapSummary]:
        """Fetch a single summary by id, regardless of status.

        Used by the detail panel when the selected summary has dropped off the
        list filter (e.g. just transitioned to ``resolved``) so the UI can
        still render State 3/4 in place. Attaches the same
        ``in_progress_prompt_update`` enrichment as the list endpoint.
        """
        result = await self.session.execute(
            select(KnowledgeGapSummary).where(
                KnowledgeGapSummary.organization_id == organization_id,
                KnowledgeGapSummary.id == summary_id,
            )
        )
        row = result.scalar_one_or_none()
        if row is not None:
            await self._attach_in_progress_prompt_update([row])
            await self._attach_resolved_by_display_name([row])
            await self._attach_resolved_by_prompt_version_number([row])
            await self._attach_resolved_by_asset_info([row])
            await self._attach_resolved_by_training_session_interviewer_id([row])
            await self._attach_auto_regen_prompt_version_number([row])
        return row

    async def _attach_resolved_by_asset_info(
        self, summaries: list[KnowledgeGapSummary]
    ) -> None:
        """Populate transient ``resolved_by_asset_type`` and
        ``resolved_by_asset_title`` for asset-attached resolutions.

        Delegates to :class:`KnowledgeGapAssetService` so the bulk-load logic
        stays in one place. Best-effort: any failure leaves the attributes
        ``None`` and the resolved banner falls back to the date-only form.
        """
        try:
            from evals.knowledge_gap_asset_service import KnowledgeGapAssetService

            asset_service = KnowledgeGapAssetService(self.session)
            await asset_service.attach_resolved_by_asset_info(summaries)
        except Exception:
            logger.debug(
                "Could not enrich resolved_by_asset info for %d summary row(s)",
                len(summaries),
            )
            for s in summaries:
                if not hasattr(s, "resolved_by_asset_type"):
                    s.resolved_by_asset_type = None
                if not hasattr(s, "resolved_by_asset_title"):
                    s.resolved_by_asset_title = None

    async def _attach_resolved_by_display_name(
        self, summaries: list[KnowledgeGapSummary]
    ) -> None:
        """Populate a transient ``resolved_by_display_name`` attr on each summary.

        Lets the detail panel render the "Resolved · by {name} on {date}"
        attribution inline with no extra round-trip. Best-effort: on any
        error the attribute stays ``None`` and the UI falls back to the
        date-only form.
        """
        for s in summaries:
            s.resolved_by_display_name = None

        user_ids = {
            str(s.resolved_by_user_id)
            for s in summaries
            if s.resolved_by_user_id
        }
        if not user_ids:
            return
        try:
            from db.models.user import User  # type: ignore

            result = await self.session.execute(
                select(User).where(User.id.in_(user_ids))
            )
            name_map: dict[str, Optional[str]] = {}
            for row in result.scalars().all():
                name_map[str(row.id)] = (
                    getattr(row, "display_name", None)
                    or getattr(row, "full_name", None)
                    or getattr(row, "email", None)
                )
            for s in summaries:
                if s.resolved_by_user_id:
                    s.resolved_by_display_name = name_map.get(
                        str(s.resolved_by_user_id)
                    )
        except Exception:
            # Model location varies across environments; fall back silently.
            logger.debug(
                "Could not resolve display names for %d user id(s)",
                len(user_ids),
            )

    async def _attach_resolved_by_prompt_version_number(
        self, summaries: list[KnowledgeGapSummary]
    ) -> None:
        """Populate a transient ``resolved_by_prompt_version_number`` attr.

        Lets the detail-panel modal call the ``/prompt-versions/.../diff``
        endpoint directly, keyed by integer version numbers, without a
        second round-trip to translate ``resolved_by_prompt_version_id``
        (UUID) → version (int). Best-effort: on any error the attribute
        stays ``None`` and the UI gracefully hides the "View changes"
        action.
        """
        for s in summaries:
            s.resolved_by_prompt_version_number = None

        version_ids = {
            s.resolved_by_prompt_version_id
            for s in summaries
            if s.resolved_by_prompt_version_id is not None
        }
        if not version_ids:
            return
        try:
            from db.models.prompt_version_metadata import PromptVersionMetadata

            result = await self.session.execute(
                select(
                    PromptVersionMetadata.id,
                    PromptVersionMetadata.version,
                ).where(PromptVersionMetadata.id.in_(version_ids))
            )
            version_map: dict[str, int] = {
                str(row.id): row.version for row in result.all()
            }
            for s in summaries:
                if s.resolved_by_prompt_version_id is not None:
                    s.resolved_by_prompt_version_number = version_map.get(
                        str(s.resolved_by_prompt_version_id)
                    )
        except Exception:
            logger.debug(
                "Could not resolve version numbers for %d prompt-version id(s)",
                len(version_ids),
            )

    async def _attach_auto_regen_prompt_version_number(
        self, summaries: list[KnowledgeGapSummary]
    ) -> None:
        """Populate transient ``auto_regen_prompt_version_number`` attr.

        Lets the resolved-banner modal call ``/prompt-versions/.../diff``
        directly for training-resolved gaps, keyed by integer version
        numbers, without a second round-trip to translate
        ``auto_regen_prompt_version_id`` (UUID) → version (int).
        Best-effort: on any error the attribute stays ``None`` and the UI
        gracefully hides the "View prompt changes" action.
        """
        for s in summaries:
            s.auto_regen_prompt_version_number = None

        version_ids = {
            s.auto_regen_prompt_version_id
            for s in summaries
            if s.auto_regen_prompt_version_id is not None
        }
        if not version_ids:
            return
        try:
            from db.models.prompt_version_metadata import PromptVersionMetadata

            result = await self.session.execute(
                select(
                    PromptVersionMetadata.id,
                    PromptVersionMetadata.version,
                ).where(PromptVersionMetadata.id.in_(version_ids))
            )
            version_map: dict[str, int] = {
                str(row.id): row.version for row in result.all()
            }
            for s in summaries:
                if s.auto_regen_prompt_version_id is not None:
                    s.auto_regen_prompt_version_number = version_map.get(
                        str(s.auto_regen_prompt_version_id)
                    )
        except Exception:
            logger.debug(
                "Could not resolve version numbers for %d auto-regen prompt-version id(s)",
                len(version_ids),
            )

    async def _attach_resolved_by_training_session_interviewer_id(
        self, summaries: list[KnowledgeGapSummary]
    ) -> None:
        """Populate transient ``resolved_by_training_session_interviewer_id``.

        Lets the resolved-banner modal call
        ``/interviewers/{interviewer_id}/sessions/{session_id}`` directly,
        without a second lookup to translate session_id → interviewer_id.
        Best-effort: on any error the attribute stays ``None`` and the UI
        gracefully hides the "View training session" action.
        """
        for s in summaries:
            s.resolved_by_training_session_interviewer_id = None

        session_ids = {
            s.resolved_by_training_session_id
            for s in summaries
            if s.resolved_by_training_session_id is not None
        }
        if not session_ids:
            return
        try:
            from db.models.onboarding_interviewer_session import (
                OnboardingInterviewerSession,
            )

            result = await self.session.execute(
                select(
                    OnboardingInterviewerSession.id,
                    OnboardingInterviewerSession.interviewer_id,
                ).where(OnboardingInterviewerSession.id.in_(session_ids))
            )
            interviewer_map: dict[str, Any] = {
                str(row.id): row.interviewer_id for row in result.all()
            }
            for s in summaries:
                if s.resolved_by_training_session_id is not None:
                    s.resolved_by_training_session_interviewer_id = interviewer_map.get(
                        str(s.resolved_by_training_session_id)
                    )
        except Exception:
            logger.debug(
                "Could not resolve interviewer ids for %d training session id(s)",
                len(session_ids),
            )

    async def _attach_in_progress_prompt_update(
        self, summaries: list[KnowledgeGapSummary]
    ) -> None:
        """Populate a transient `in_progress_prompt_update` attr on each summary.

        Resolves `EvalSimulationBatch` rows whose `workflow_config.knowledge_gap_summary_ids`
        JSON array contains a given summary id AND whose status is non-terminal.
        Attribute stays None when no in-flight batch exists.
        """
        from db.models.eval_dataset import EvalSimulationBatch
        from evals.optimization_workflow_service import _TERMINAL_STATUSES
        from sqlalchemy import cast, literal, or_
        from sqlalchemy.dialects.postgresql import JSONB

        for s in summaries:
            s.in_progress_prompt_update = None  # default — must be set even if no match

        # A summary is only interesting if it's currently active or locked.
        candidate_ids = [
            str(s.id)
            for s in summaries
            if s.status in ("active", "resolving_via_prompt")
        ]
        if not candidate_ids:
            return

        # Root-level JSONB containment:
        #   workflow_config::jsonb @> '{"knowledge_gap_summary_ids": ["<id>"]}'::jsonb
        # We OR across candidate ids; in practice candidate_ids is small (page size).
        # `json.dumps` + cast-to-JSONB on the bind parameter avoids the double-
        # encoding trap of passing a raw Python string to `cast(..., JSONB)`.
        conditions = [
            cast(EvalSimulationBatch.workflow_config, JSONB).op("@>")(
                cast(
                    literal(json.dumps({"knowledge_gap_summary_ids": [sid]})),
                    JSONB,
                )
            )
            for sid in candidate_ids
        ]

        batch_result = await self.session.execute(
            select(EvalSimulationBatch)
            .where(
                EvalSimulationBatch.organization_id == summaries[0].organization_id,
                ~EvalSimulationBatch.status.in_(_TERMINAL_STATUSES),
                or_(*conditions),
            )
            .order_by(EvalSimulationBatch.created_at.desc())
        )
        batches = list(batch_result.scalars().all())
        if not batches:
            return

        # Map summary id -> most-recent in-flight batch (defensive: there should be
        # at most one under the §5 idempotency guard).
        by_summary: dict[str, EvalSimulationBatch] = {}
        for batch in batches:
            kg_ids = (batch.workflow_config or {}).get("knowledge_gap_summary_ids") or []
            for kg_id in kg_ids:
                kg_id_str = str(kg_id)
                prior = by_summary.get(kg_id_str)
                if prior is None:
                    by_summary[kg_id_str] = batch
                else:
                    logger.warning(
                        "Multiple in-flight KG prompt-update batches for summary %s "
                        "(ids=%s, %s) — idempotency guard may be leaking",
                        kg_id_str,
                        str(prior.id),
                        str(batch.id),
                    )
                    # Keep the most-recent (query is ordered desc, so prior is newer).

        for s in summaries:
            match = by_summary.get(str(s.id))
            if match is not None:
                s.in_progress_prompt_update = {
                    "batch_id": match.id,
                    "status": match.status,
                    "started_at": match.created_at,
                }

    async def get_raw_findings(
        self,
        organization_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[KnowledgeGapRawFinding], int]:
        """Paginated raw findings (debug/audit)."""
        base = select(KnowledgeGapRawFinding).where(
            KnowledgeGapRawFinding.organization_id == organization_id
        )
        count_result = await self.session.execute(
            select(func.count()).select_from(base.subquery())
        )
        total = count_result.scalar() or 0

        result = await self.session.execute(
            base.order_by(KnowledgeGapRawFinding.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all()), total

    async def get_raw_findings_for_summary(
        self,
        organization_id: str,
        summary_id: str,
    ) -> tuple[list[KnowledgeGapRawFinding], dict[str, str]]:
        """Fetch the raw findings that contributed to a summary.

        Returns a tuple of (findings, session_map) where session_map
        maps langfuse trace_id -> session_recording.id.
        """
        summary = await self.session.execute(
            select(KnowledgeGapSummary).where(
                KnowledgeGapSummary.id == summary_id,
                KnowledgeGapSummary.organization_id == organization_id,
            )
        )
        summary_row = summary.scalar_one_or_none()
        if not summary_row or not summary_row.raw_finding_ids:
            return [], {}

        findings_result = await self.session.execute(
            select(KnowledgeGapRawFinding).where(
                KnowledgeGapRawFinding.id.in_(summary_row.raw_finding_ids),
                KnowledgeGapRawFinding.organization_id == organization_id,
            ).order_by(KnowledgeGapRawFinding.created_at.desc())
        )
        findings = list(findings_result.scalars().all())

        # Resolve trace_id -> session_recording.id
        session_map: dict[str, str] = {}
        trace_ids = list({f.trace_id for f in findings if f.trace_id})
        if trace_ids:
            from db.models.session_recording import SessionRecording

            sr_result = await self.session.execute(
                select(
                    SessionRecording.langfuse_trace_id,
                    SessionRecording.id,
                ).where(
                    SessionRecording.langfuse_trace_id.in_(trace_ids),
                    SessionRecording.organization_id == organization_id,
                )
            )
            for row in sr_result.all():
                if row[0]:
                    session_map[row[0]] = str(row[1])

        return findings, session_map

    async def dismiss_summary(
        self, summary_id: str, organization_id: str
    ) -> KnowledgeGapSummary:
        result = await self.session.execute(
            select(KnowledgeGapSummary).where(
                KnowledgeGapSummary.id == summary_id,
                KnowledgeGapSummary.organization_id == organization_id,
            )
        )
        summary = result.scalar_one_or_none()
        if not summary:
            raise ValueError("Summary not found")
        summary.status = "dismissed"
        summary.dismissed_at = datetime.now(timezone.utc)
        await self.session.flush()
        await self.session.commit()
        await self.session.refresh(summary)
        return summary

    async def mark_resolved_by_prompt_version(
        self,
        *,
        summary_ids: list,
        organization_id,
        prompt_version_id,
        optimization_batch_id,
        resolved_by_user_id,
    ) -> None:
        """Close-the-loop hook: transition KG summaries to resolved with full attribution.

        Invoked by the apply-time writeback helper (_persist_apply_results) inside
        the same savepoint as the prompt_version_metadata upsert, so the entire
        apply is atomic on the KG flow.

        Defensive: every linked summary MUST currently be in resolving_via_prompt.
        Any other status indicates the §2 identity invariants were violated (e.g.
        consolidation touched a locked row). Raise to trigger savepoint rollback.
        """
        if not summary_ids:
            return

        from uuid import UUID as _UUID

        normalized_ids = [str(sid) for sid in summary_ids]
        normalized_org = str(organization_id)

        result = await self.session.execute(
            select(KnowledgeGapSummary).where(
                KnowledgeGapSummary.id.in_(normalized_ids),
                KnowledgeGapSummary.organization_id == normalized_org,
            )
        )
        rows = list(result.scalars().all())

        # Fail loudly if any ids are missing — the caller relies on these FKs
        # being populated and a silent no-op would dangle the gap.
        found_ids = {str(r.id) for r in rows}
        missing = set(normalized_ids) - found_ids
        if missing:
            raise RuntimeError(
                f"mark_resolved_by_prompt_version: summaries not found for org "
                f"{normalized_org}: {sorted(missing)}"
            )

        now = datetime.now(timezone.utc)
        for row in rows:
            if row.status != "resolving_via_prompt":
                raise RuntimeError(
                    f"mark_resolved_by_prompt_version: summary {row.id} is in "
                    f"status={row.status!r}, expected 'resolving_via_prompt'. "
                    f"This indicates a consolidation or concurrency invariant was "
                    f"violated; aborting to keep the apply atomic."
                )
            row.status = "resolved"
            row.resolved_at = now
            row.resolved_by_user_id = (
                resolved_by_user_id
                if isinstance(resolved_by_user_id, _UUID)
                else _UUID(str(resolved_by_user_id))
            )
            row.resolved_by_prompt_version_id = (
                prompt_version_id
                if isinstance(prompt_version_id, _UUID)
                else _UUID(str(prompt_version_id))
            )
            row.resolved_by_optimization_batch_id = (
                optimization_batch_id
                if isinstance(optimization_batch_id, _UUID)
                else _UUID(str(optimization_batch_id))
            )
            # Clear any prior failure outcome — this attempt succeeded.
            row.last_prompt_update_outcome = None
        await self.session.flush()

    async def mark_resolved_by_training_session(
        self,
        *,
        summary_id,
        organization_id,
        training_session_id,
        resolved_by_user_id,
    ) -> Optional[KnowledgeGapSummary]:
        """Idempotently mark a gap resolved with training-session attribution.

        Called from the centralized completion hook
        (``onboarding.services.gap_resolution_hook.resolve_linked_gaps_for_session``).
        No-op if the gap is no longer ``active`` (e.g. dismissed or resolved
        by a parallel manual action between session start and completion).

        Caller is responsible for committing the surrounding transaction —
        this method only flushes so the change rides the same commit as the
        rest of session completion.
        """
        from uuid import UUID as _UUID

        result = await self.session.execute(
            select(KnowledgeGapSummary)
            .where(
                KnowledgeGapSummary.id == str(summary_id),
                KnowledgeGapSummary.organization_id == str(organization_id),
            )
            .with_for_update()
        )
        summary = result.scalar_one_or_none()
        if not summary:
            return None
        if summary.status != "active":
            # Already resolved / dismissed / in-progress — leave it alone.
            # The session still completes normally; only the gap-attribution
            # piece is skipped.
            return summary

        summary.status = "resolved"
        summary.resolved_at = datetime.now(timezone.utc)
        summary.resolved_by_training_session_id = (
            training_session_id
            if isinstance(training_session_id, _UUID)
            else _UUID(str(training_session_id))
        )
        if resolved_by_user_id is not None:
            summary.resolved_by_user_id = (
                resolved_by_user_id
                if isinstance(resolved_by_user_id, _UUID)
                else _UUID(str(resolved_by_user_id))
            )
        await self.session.flush()
        return summary

    async def resolve_summary(
        self, summary_id: str, organization_id: str
    ) -> KnowledgeGapSummary:
        result = await self.session.execute(
            select(KnowledgeGapSummary).where(
                KnowledgeGapSummary.id == summary_id,
                KnowledgeGapSummary.organization_id == organization_id,
            )
        )
        summary = result.scalar_one_or_none()
        if not summary:
            raise ValueError("Summary not found")
        summary.status = "resolved"
        summary.resolved_at = datetime.now(timezone.utc)
        await self.session.flush()
        await self.session.commit()
        await self.session.refresh(summary)
        return summary

    async def get_runs(
        self,
        organization_id: str,
        *,
        limit: int = 20,
        offset: int = 0,
        source_type: str | None = None,
    ) -> tuple[list[KnowledgeGapAnalysisRun], int]:
        """Paginated run list.

        ``source_type`` filters by ``"real_session"`` or ``"simulated"``;
        ``None`` returns both.
        """
        base = select(KnowledgeGapAnalysisRun).where(
            KnowledgeGapAnalysisRun.organization_id == organization_id
        )
        if source_type:
            base = base.where(KnowledgeGapAnalysisRun.source_type == source_type)
        count_result = await self.session.execute(
            select(func.count()).select_from(base.subquery())
        )
        total = count_result.scalar() or 0

        result = await self.session.execute(
            base.order_by(KnowledgeGapAnalysisRun.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all()), total

    async def get_run(
        self, run_id: str, organization_id: str
    ) -> KnowledgeGapAnalysisRun | None:
        result = await self.session.execute(
            select(KnowledgeGapAnalysisRun).where(
                KnowledgeGapAnalysisRun.id == run_id,
                KnowledgeGapAnalysisRun.organization_id == organization_id,
            )
        )
        return result.scalar_one_or_none()

    # ══════════════════════════════════════════════════════════════════
    # INTERNAL: Pipeline steps
    # ══════════════════════════════════════════════════════════════════

    # ── Trace fetching ────────────────────────────────────────────────

    async def _fetch_traces(
        self,
        *,
        organization_id: str,
        schedule: KnowledgeGapAnalysisSchedule,
        max_traces: int,
        now: datetime,
        run: KnowledgeGapAnalysisRun,
        source_type: str = "real_session",
        source_batch_id: str | None = None,
        trace_window_override: tuple[datetime, datetime] | None = None,
    ) -> list[dict[str, Any]]:
        from prompt_optimizer.services.trace_fetcher import TraceFetcher

        if trace_window_override is not None:
            # Simulation runs (and any future explicit-window callers) bypass
            # the CDC watermark — the caller has already computed the exact
            # time range that contains the conversations of interest.
            since, until = trace_window_override
            if since.tzinfo is None:
                since = since.replace(tzinfo=timezone.utc)
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
        else:
            # Derive CDC watermark from the latest completed run's
            # last_trace_created_at, scoped to runs of the same source_type so
            # real-session and simulated watermarks don't pollute each other.
            latest_run_result = await self.session.execute(
                select(KnowledgeGapAnalysisRun.last_trace_created_at)
                .where(
                    KnowledgeGapAnalysisRun.organization_id == organization_id,
                    KnowledgeGapAnalysisRun.status == "completed",
                    KnowledgeGapAnalysisRun.source_type == source_type,
                    KnowledgeGapAnalysisRun.last_trace_created_at.isnot(None),
                )
                .order_by(KnowledgeGapAnalysisRun.last_trace_created_at.desc())
                .limit(1)
            )
            last_watermark = latest_run_result.scalar_one_or_none()

            if last_watermark:
                since = last_watermark
                if (now - since) > timedelta(days=_MAX_DATE_RANGE_DAYS):
                    since = now - timedelta(days=_MAX_DATE_RANGE_DAYS)
            else:
                since = now - timedelta(hours=_DEFAULT_FIRST_RUN_LOOKBACK_HOURS)
            until = now

        run.trace_window_start = since
        run.trace_window_end = until

        # Map run source_type to the TraceFetcher source filter. "simulated"
        # additionally pins the fetch to a specific batch_id so we never pull
        # in traces from other personas/runs in the same org.
        source_filter = "simulated" if source_type == "simulated" else "real"

        fetcher = TraceFetcher()
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                result = await asyncio.wait_for(
                    fetcher.fetch_traces(
                        since_date=since,
                        until_date=until,
                        organization_id=organization_id,
                        limit=max_traces,
                        source_filter=source_filter,
                        batch_id=source_batch_id,
                    ),
                    timeout=_API_TIMEOUT,
                )
                if not result and source_type == "simulated" and source_batch_id:
                    fallback = await self._fetch_simulated_traces_from_eval_run_items(
                        source_batch_id
                    )
                    if fallback:
                        logger.info(
                            "Fetched %d simulated traces for batch %s from eval_run_items fallback",
                            len(fallback),
                            source_batch_id,
                        )
                        return fallback[:max_traces]
                return result
            except asyncio.TimeoutError as exc:
                if attempt >= _MAX_ATTEMPTS:
                    raise TimeoutError(
                        f"Timed out fetching traces from Langfuse after {_API_TIMEOUT}s"
                    ) from exc
                delay = _RETRY_BASE_DELAY * (2 ** (attempt - 1))
                logger.warning(
                    "Langfuse trace-list timeout (attempt %s/%s). Retrying in %.1fs...",
                    attempt,
                    _MAX_ATTEMPTS,
                    delay,
                )
                await asyncio.sleep(delay)
            except Exception as exc:
                if attempt >= _MAX_ATTEMPTS:
                    raise
                delay = _RETRY_BASE_DELAY * (2 ** (attempt - 1))
                logger.warning(
                    "Langfuse trace-list error (attempt %s/%s): %s. Retrying in %.1fs...",
                    attempt,
                    _MAX_ATTEMPTS,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)
        return []

    async def _fetch_simulated_traces_from_eval_run_items(
        self,
        source_batch_id: str,
    ) -> list[dict[str, Any]]:
        """Build KG trace records from stored eval items for simulated batches.

        The optimization workflow persists every simulation item's trace id and
        output in Postgres. In production we have seen Langfuse trace listing by
        ``metadata.batch_id`` return no rows even when those eval item records
        exist, so simulated KG analysis treats the eval batch rows as the source
        of truth and optionally uses Langfuse only as enrichment.
        """
        from db.models.eval_dataset import EvalRun, EvalRunItem

        try:
            batch_uuid = _uuid_mod.UUID(str(source_batch_id))
        except (TypeError, ValueError):
            logger.warning(
                "Cannot load simulated eval_run_items fallback for invalid batch id %r",
                source_batch_id,
            )
            return []

        result = await self.session.execute(
            select(EvalRunItem, EvalRun)
            .join(EvalRun, EvalRun.id == EvalRunItem.run_id)
            .where(EvalRun.batch_id == batch_uuid)
            .order_by(EvalRun.created_at.asc(), EvalRunItem.created_at.asc())
        )
        traces: list[dict[str, Any]] = []
        for item, run in result.all():
            trace_id = item.langfuse_trace_id or item.trace_id or f"eval-run-item:{item.id}"
            traces.append(
                {
                    "id": str(trace_id),
                    "name": "experiment-item-run",
                    "input": item.input_vars,
                    "output": item.output,
                    "metadata": {
                        "organization_id": str(run.organization_id),
                        "batch_id": str(run.batch_id),
                        "eval_run_id": str(run.id),
                        "eval_run_item_id": str(item.id),
                        "source": "eval_run_items",
                    },
                    "tags": [],
                    "createdAt": item.created_at.isoformat() if item.created_at else "",
                }
            )
        return traces

    # ── Agent 1: Flagging ─────────────────────────────────────────────

    async def _run_flagging_agent(
        self, traces: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Flag traces that may have knowledge gaps (fast triage)."""
        model = os.getenv("KNOWLEDGE_GAP_FLAGGING_MODEL", _FLAGGING_MODEL)
        concurrency = int(
            os.getenv("KNOWLEDGE_GAP_FLAGGING_CONCURRENCY", str(_FLAGGING_CONCURRENCY))
        )
        semaphore = asyncio.Semaphore(concurrency)

        async def _flag_one(trace: dict) -> dict | None:
            async with semaphore:
                try:
                    result = await self._call_flagging_llm(trace, model)
                    if result.flagged:
                        return trace
                except Exception:
                    logger.exception(
                        "Flagging failed for trace %s — flagging by default",
                        trace.get("id"),
                    )
                    return trace  # Flag on error (safer default)
            return None

        tasks = [_flag_one(t) for t in traces]
        results = await asyncio.gather(*tasks)
        return [r for r in results if r is not None]

    async def _call_flagging_llm(
        self, trace: dict, model: str
    ) -> FlaggingResult:
        conversation = self._extract_conversation(trace)

        prompt = f"""You are a conversation quality triage agent. Your PRIMARY GOAL is to identify conversations where the AI assistant failed to adequately serve the user.

Flag this conversation as true ONLY if at least one of these signals is CLEARLY present:
1. [CRITICAL] The user asked a specific question the assistant could not answer, refused to answer, or answered incorrectly or incompletely.
2. The user asked the same question more than once because the first answer was unsatisfactory.
3. The assistant gave a generic, vague, or deflecting response when a specific answer was available.
4. The user expressed explicit frustration, disappointment, or dissatisfaction with the response quality.
5. The assistant's response clearly suggests information is missing from its knowledge base.

Do NOT flag if:
- The conversation is a greeting, small talk, or pure discovery exchange with no substantive question.
- The user's question was answered correctly and the user appeared satisfied with the response.
- The transcript is very short (fewer than 3 meaningful turns) with no real question asked.
- Apparent confusion is likely from ASR/transcription noise, filler words, or crosstalk rather than a genuine failure.

For flag_reasons, use only these concise labels (list only those that clearly apply):
  unanswered_question | repeated_question | vague_response | user_frustration | missing_knowledge

<conversation>
{conversation}
</conversation>
"""
        result = await self._call_structured_claude(
            prompt=prompt,
            model=model,
            schema_model=FlaggingResult,
            log_label="Flagging",
            empty_response=FlaggingResult(
                flagged=True,
                flag_reasons=["parse_failure"],
            ),
            timeout_seconds=_API_TIMEOUT,
        )
        return result

    # ── Agent 2: Gap Analysis ─────────────────────────────────────────

    async def _run_gap_analysis_agent(
        self, trace: dict, org_context: dict
    ) -> GapAnalysisResult:
        model = os.getenv("KNOWLEDGE_GAP_ANALYSIS_MODEL", _ANALYSIS_MODEL)
        conversation = self._extract_conversation(trace)
        context_str = json.dumps(org_context, default=str)

        prompt = f"""You are a knowledge gap analysis agent. Analyse the following conversation and identify specific gaps between what the user needed and what the assistant provided.

<conversation>
{conversation}
</conversation>

<org_context>
{context_str}
</org_context>

<instructions>
If the conversation contains no genuine gap, return an empty findings list. Do not fabricate issues.

For each distinct gap found, create one finding. Use ONLY these exact strings for finding_type:
- unanswered_question  — user asked a question the assistant could not or did not answer correctly
- missing_knowledge    — assistant gave a poor or generic answer because information was absent from the knowledge base
- segment_mismatch     — assistant showed or described content irrelevant to this user's segment or use case
- repeated_question    — user asked the same question 2+ times due to unsatisfactory prior answers
- user_dissatisfaction — user explicitly expressed frustration or disappointment about response quality

Field format rules (follow exactly):
- topic: concise noun phrase, 3–8 words, Title Case. Example: "HubSpot Integration Setup", "Pricing for Enterprise Plan".
- evidence: exactly one sentence quoting or paraphrasing the specific user message or assistant response that reveals the gap.
- details: 1–2 sentences explaining why this is a gap and what impact it had on the conversation.
- suggested_action: one concrete sentence describing what content should be added or fixed. Always populate this field — never leave it null.

Deduplication: if multiple issues share the same root cause, emit a SINGLE finding for the most specific one.
</instructions>
"""
        result = await self._call_structured_claude(
            prompt=prompt,
            model=model,
            schema_model=GapAnalysisResult,
            log_label="Gap analysis",
            empty_response=GapAnalysisResult(findings=[]),
            timeout_seconds=_API_TIMEOUT,
        )
        return result

    # ── Store raw findings ────────────────────────────────────────────

    async def _store_raw_findings(
        self,
        findings: list[GapFinding],
        run: KnowledgeGapAnalysisRun,
        trace: dict,
    ) -> int:
        trace_id = trace.get("id", "")
        trace_created = trace.get("createdAt")
        trace_dt = None
        if trace_created:
            try:
                trace_dt = datetime.fromisoformat(str(trace_created).replace("Z", "+00:00"))
            except (ValueError, TypeError):
                pass

        count = 0
        for finding in findings:
            self.session.add(
                KnowledgeGapRawFinding(
                    organization_id=str(run.organization_id),
                    run_id=str(run.id),
                    trace_id=trace_id,
                    trace_created_at=trace_dt,
                    finding_data=finding.model_dump(),
                    is_consolidated=False,
                )
            )
            count += 1
        await self.session.flush()
        return count

    # ── Agent 3: Consolidation ────────────────────────────────────────

    async def _reset_findings_for_consolidation(
        self,
        *,
        organization_id: str,
        source_type: str,
        since: datetime | None = None,
    ) -> int:
        """Make matching raw findings eligible for a fresh consolidation pass.

        KnowledgeGapRawFinding has no source_type column, so source scoping is
        derived from the parent run row. Keeping that filter here prevents a
        real-session rebuild from flipping simulated findings (or vice versa)
        into an unconsolidated state that this run will never process.
        """
        run_ids_subq = select(KnowledgeGapAnalysisRun.id).where(
            KnowledgeGapAnalysisRun.organization_id == organization_id,
            KnowledgeGapAnalysisRun.source_type == source_type,
        )
        stmt = (
            update(KnowledgeGapRawFinding)
            .where(
                KnowledgeGapRawFinding.organization_id == organization_id,
                KnowledgeGapRawFinding.run_id.in_(run_ids_subq),
            )
            .values(is_consolidated=False)
        )
        if since:
            stmt = stmt.where(KnowledgeGapRawFinding.created_at >= since)

        result = await self.session.execute(stmt)
        return int(result.rowcount or 0)

    async def _run_requested_consolidation(
        self,
        *,
        run: KnowledgeGapAnalysisRun,
        organization_id: str,
        since: datetime | None,
        reprocess_all: bool,
        skip_consolidation: bool,
        org_context: dict | None = None,
    ) -> None:
        """Run the consolidation behavior requested for an analysis pipeline.

        Consolidation failures are recorded on the run but do not fail the
        analysis itself, preserving the existing pipeline contract while still
        surfacing the failed consolidation status in run history.
        """
        if skip_consolidation:
            run.consolidation_status = "skipped"
            return

        extra: dict[str, Any] = {"reprocess_all": reprocess_all}
        if since:
            extra["consolidation_since"] = since.isoformat()
        await self._set_run_phase(run, "consolidating", extra=extra)

        try:
            if reprocess_all:
                reset_count = await self._reset_findings_for_consolidation(
                    organization_id=organization_id,
                    source_type=run.source_type or "real_session",
                    since=since,
                )
                await self._set_run_phase(
                    run,
                    "consolidating",
                    extra={
                        **extra,
                        "consolidation_reset_count": reset_count,
                    },
                )

            if org_context is None:
                org_context = await self._build_org_context(organization_id)
            await self._run_consolidation(run, org_context, since=since)
        except Exception:
            logger.exception("Consolidation failed for run %s", run.id)
            run.consolidation_status = "failed"

    async def _run_consolidation(
        self,
        run: KnowledgeGapAnalysisRun,
        org_context: dict,
        *,
        since: datetime | None = None,
    ) -> None:
        org_id = str(run.organization_id)
        # Source-scoped consolidation: real-session and simulated summaries
        # live in separate buckets and are never merged. Within "simulated",
        # findings consolidate cross-batch so a recurring gap rolls up across
        # all simulation batches for the org.
        source_type = run.source_type or "real_session"

        # 1. Fetch existing active summaries (same source bucket only)
        existing_result = await self.session.execute(
            select(KnowledgeGapSummary).where(
                KnowledgeGapSummary.organization_id == org_id,
                KnowledgeGapSummary.status == "active",
                KnowledgeGapSummary.source_type == source_type,
            )
        )
        existing_summaries = list(existing_result.scalars().all())

        # 2. Fetch unconsolidated raw findings whose parent run is the same
        # source_type. Joining via the run table keeps source attribution at
        # one source-of-truth (the run row) without duplicating it onto every
        # finding.
        stmt = (
            select(KnowledgeGapRawFinding)
            .join(
                KnowledgeGapAnalysisRun,
                KnowledgeGapAnalysisRun.id == KnowledgeGapRawFinding.run_id,
            )
            .where(
                KnowledgeGapRawFinding.organization_id == org_id,
                KnowledgeGapRawFinding.is_consolidated == False,  # noqa: E712
                KnowledgeGapAnalysisRun.source_type == source_type,
            )
        )
        if since:
            stmt = stmt.where(KnowledgeGapRawFinding.created_at >= since)

        unconsolidated_result = await self.session.execute(stmt)
        new_findings = list(unconsolidated_result.scalars().all())

        if not new_findings:
            run.consolidation_status = "skipped"
            return

        # 3. Call Agent 3
        existing_data = [
            {
                "id": str(s.id),
                "topic": s.topic,
                "category": s.category,
                "summary": s.summary,
                "occurrence_count": s.occurrence_count,
                "raw_finding_ids": s.raw_finding_ids or [],
                "suggested_action": s.suggested_action,
                # Pass current classification so Agent 3 can honor the
                # stability clause (merge rule #6) and preserve it unless the
                # new findings clearly point to a different fix surface.
                "resolution_type": s.resolution_type,
                "resolution_type_confidence": s.resolution_type_confidence,
            }
            for s in existing_summaries
        ]
        new_findings_data = []
        for f in new_findings:
            raw = dict(f.finding_data) if f.finding_data else {}
            # Trim verbose text fields to keep prompt size manageable
            data = {
                "id": str(f.id),
                "finding_type": raw.get("finding_type", ""),
                "topic": raw.get("topic", ""),
                "evidence": (raw.get("evidence") or "")[:300],
                "details": (raw.get("details") or "")[:300],
                "suggested_action": raw.get("suggested_action"),
            }
            new_findings_data.append(data)

        result = await self._call_consolidation_agent(
            existing_summaries=existing_data,
            new_findings=new_findings_data,
            org_context=org_context,
        )

        # 4. Guard: if agent returned nothing, keep existing summaries intact
        if not result.summaries:
            logger.warning(
                "Consolidation agent returned 0 summaries for org %s — "
                "keeping existing %d summaries, marking findings consolidated",
                org_id,
                len(existing_summaries),
            )
            for f in new_findings:
                f.is_consolidated = True
            run.consolidation_status = "completed"
            run.summaries_created = 0
            await self.session.flush()
            return

        # Collect all referenced finding IDs and validate against DB
        all_referenced_ids: set[str] = set()
        for gap in result.summaries:
            for fid in (gap.raw_finding_ids or []):
                all_referenced_ids.add(fid)

        # Filter out malformed UUIDs before querying — the consolidation LLM
        # occasionally hallucinates placeholder or truncated IDs that would
        # crash the asyncpg UUID cast.
        sanitized_ids: set[str] = set()
        malformed_ids: list[str] = []
        for fid in all_referenced_ids:
            try:
                _uuid_mod.UUID(fid)
                sanitized_ids.add(fid)
            except (ValueError, AttributeError):
                malformed_ids.append(fid)
        if malformed_ids:
            logger.warning(
                "Consolidation agent returned %d malformed (non-UUID) finding IDs — "
                "discarding: %s",
                len(malformed_ids),
                malformed_ids[:10],
            )

        valid_ids: set[str] = set()
        if sanitized_ids:
            valid_result = await self.session.execute(
                select(KnowledgeGapRawFinding.id).where(
                    KnowledgeGapRawFinding.id.in_(list(sanitized_ids)),
                )
            )
            valid_ids = {str(r[0]) for r in valid_result.all()}
            hallucinated = sanitized_ids - valid_ids
            if hallucinated:
                logger.warning(
                    "Consolidation agent hallucinated %d finding IDs — stripping: %s",
                    len(hallucinated),
                    list(hallucinated)[:10],
                )

        # Batch-fetch timestamps for all valid finding IDs
        ts_map: dict[str, datetime] = {}
        if valid_ids:
            ts_result = await self.session.execute(
                select(
                    KnowledgeGapRawFinding.id,
                    KnowledgeGapRawFinding.trace_created_at,
                ).where(
                    KnowledgeGapRawFinding.id.in_(list(valid_ids)),
                )
            )
            for row in ts_result.all():
                ts_map[str(row[0])] = row[1]

        # Match-and-update pass — preserves summary.id across consolidation runs so
        # downstream FKs (resolved_by_prompt_version_id, batch.workflow_config refs)
        # remain durable. Dismissed/resolved rows untouched. Rows in
        # "resolving_via_prompt" or "resolving_via_product_capture" are locked by
        # an in-flight resolution attempt and must not be updated, duplicated, or
        # deleted — they reappear as active or resolved when the attempt
        # terminates. Scoped by source_type so a real-session consolidation never
        # touches simulated summaries and vice versa.
        existing_result = await self.session.execute(
            select(KnowledgeGapSummary).where(
                KnowledgeGapSummary.organization_id == org_id,
                KnowledgeGapSummary.status.in_(
                    [
                        "active",
                        "resolving_via_prompt",
                        "resolving_via_product_capture",
                    ]
                ),
                KnowledgeGapSummary.source_type == source_type,
            )
        )
        existing_by_topic: dict[str, KnowledgeGapSummary] = {}
        # Full list of every active/locked row we considered. Used as the
        # universe for the aged-out delete pass below so that rows excluded
        # from `existing_by_topic` by topic-collision dedup aren't silently
        # orphaned when their topic key is matched to a different row.
        all_existing_rows: list[KnowledgeGapSummary] = []
        for existing_row in existing_result.scalars().all():
            all_existing_rows.append(existing_row)
            key = _normalize_topic(existing_row.topic)
            # On topic collision, prefer a locked row (resolving_via_prompt or
            # resolving_via_product_capture) so the locked invariant holds even
            # under unexpected data.
            prior = existing_by_topic.get(key)
            if prior is not None and prior.status in (
                "resolving_via_prompt",
                "resolving_via_product_capture",
            ):
                continue
            existing_by_topic[key] = existing_row

        matched_active_ids: set[str] = set()
        summaries_created = 0
        # Finding IDs that Agent 3 grouped under a locked topic
        # (resolving_via_prompt or resolving_via_product_capture). We skip
        # persisting those updates, but we must ALSO leave the findings
        # unconsolidated so the next consolidation run (after the attempt
        # terminates) can re-attempt them. Otherwise they'd be silently lost —
        # marked is_consolidated=True without ever landing on a row.
        skipped_finding_ids: set[str] = set()

        async with self.session.begin_nested():
            now = datetime.now(timezone.utc)
            for gap in result.summaries:
                finding_ids = [fid for fid in (gap.raw_finding_ids or []) if fid in valid_ids]
                first_seen = now
                last_seen = now
                if finding_ids:
                    timestamps = [ts_map[fid] for fid in finding_ids if fid in ts_map]
                    if timestamps:
                        first_seen = min(timestamps)
                        last_seen = max(timestamps)

                key = _normalize_topic(gap.topic)
                existing = existing_by_topic.get(key)

                if existing is not None and existing.status in (
                    "resolving_via_prompt",
                    "resolving_via_product_capture",
                ):
                    # Locked row — skip entirely; do not update or duplicate.
                    skipped_finding_ids.update(finding_ids)
                    continue

                if existing is not None:
                    # Preserve id and first_seen_at so cross-run refs stay durable.
                    existing.run_id = str(run.id)
                    existing.topic = gap.topic[:255]
                    existing.category = gap.category[:32]
                    existing.summary = gap.summary
                    existing.occurrence_count = gap.occurrence_count
                    existing.raw_finding_ids = finding_ids
                    existing.suggested_action = gap.suggested_action
                    existing.last_seen_at = last_seen
                    existing.resolution_type = gap.resolution_type
                    existing.resolution_type_confidence = gap.resolution_type_confidence
                    matched_active_ids.add(str(existing.id))
                else:
                    self.session.add(
                        KnowledgeGapSummary(
                            organization_id=org_id,
                            run_id=str(run.id),
                            topic=gap.topic[:255],
                            category=gap.category[:32],
                            summary=gap.summary,
                            occurrence_count=gap.occurrence_count,
                            raw_finding_ids=finding_ids,
                            suggested_action=gap.suggested_action,
                            status="active",
                            first_seen_at=first_seen,
                            last_seen_at=last_seen,
                            source_type=source_type,
                            resolution_type=gap.resolution_type,
                            resolution_type_confidence=gap.resolution_type_confidence,
                        )
                    )
                    # Only increment for genuine inserts so the run-level metric
                    # keeps its original "newly created summaries" meaning under
                    # the match-and-update consolidation strategy.
                    summaries_created += 1

            # Delete aged-out active rows (not matched by any gap this run).
            # Never delete resolving_via_prompt rows. Iterate `all_existing_rows`
            # rather than `existing_by_topic.values()` so that rows excluded by
            # topic-collision dedup are still considered for deletion when stale.
            active_ids_to_delete = [
                str(row.id)
                for row in all_existing_rows
                if row.status == "active" and str(row.id) not in matched_active_ids
            ]
            if active_ids_to_delete:
                # Re-check status in the WHERE clause: between the SELECT above
                # and this DELETE, a concurrent resolve_with_prompt_update could
                # have flipped a row to 'resolving_via_prompt'. Without this
                # guard the DELETE would clobber the locked row and break the
                # mark_resolved_by_prompt_version invariant on completion.
                await self.session.execute(
                    delete(KnowledgeGapSummary).where(
                        KnowledgeGapSummary.id.in_(active_ids_to_delete),
                        KnowledgeGapSummary.status == "active",
                        KnowledgeGapSummary.source_type == source_type,
                    )
                )

        # 5. Mark processed findings as consolidated — except those that Agent 3
        # grouped under a locked (resolving_via_prompt) row whose updates we
        # deliberately skipped. Leaving those unconsolidated lets the next run
        # re-attempt them once the in-flight batch terminates.
        for f in new_findings:
            if str(f.id) not in skipped_finding_ids:
                f.is_consolidated = True

        run.consolidation_status = "completed"
        run.summaries_created = summaries_created
        await self.session.flush()

    async def _call_consolidation_agent(
        self,
        *,
        existing_summaries: list[dict],
        new_findings: list[dict],
        org_context: dict,
    ) -> ConsolidationResult:
        model = os.getenv("KNOWLEDGE_GAP_CONSOLIDATION_MODEL", _CONSOLIDATION_MODEL)

        prompt = f"""You are a knowledge gap consolidation agent. You receive two inputs:

1. EXISTING SUMMARIES — previously consolidated gap summaries that are
   currently active. These represent gaps already identified from past runs.
2. NEW FINDINGS — raw findings just extracted from the latest batch of
   conversations.

Your job: MERGE both into a single updated set of summaries.

<existing_summaries>
{json.dumps(existing_summaries, default=str)}
</existing_summaries>

<new_findings>
{json.dumps(new_findings, default=str)}
</new_findings>

<org_context>
{json.dumps(org_context, default=str)}
</org_context>

<instructions>
CRITICAL — IDs: You MUST only use IDs that literally appear in the inputs above.
  - Existing summaries: carry forward raw_finding_ids lists exactly as given.
  - New findings: the "id" field of each new finding IS the raw_finding_id to include.
  - NEVER invent, shorten, or guess an ID. A fabricated ID silently corrupts the audit trail.

category field: must be exactly one of these values —
  unanswered_question | missing_knowledge | segment_mismatch | repeated_question | user_dissatisfaction
  Use the category matching the majority finding_type of the findings that make up the summary.

topic field: concise noun phrase, 3–8 words, Title Case. Keep wording consistent when updating an existing summary.

summary field: exactly 2–3 sentences. Describe the gap pattern, how frequently it occurs, and what typically triggers it. Do not exceed 3 sentences.

suggested_action field: one concrete sentence. Always populate this — never leave it null.

resolution_type field: must be exactly one of — prompt_update | other | config_change | product_capture

- prompt_update: the fix requires editing the system prompt / agent
  instructions. Examples: agent's tone, answer style, targeting logic,
  how it handles specific scenarios, what it refuses to do, its fallback
  behavior when it lacks information.
- other: the fix requires adding to the agent's knowledge base by
  attaching an existing asset — uploading a previously-recorded video,
  deck, or document the team already has, or refreshing an outdated
  demo recording with a re-upload.
- product_capture: the missing material is a UI flow or feature
  demonstration that cannot be conveyed by attaching existing docs or
  videos; the right fix is to record a *new* demo capture of that flow
  (e.g. "how do I create a team in settings", "show me the workflow
  for X", "where do I configure Y in the product"). Choose this when
  the gap is specifically about *seeing how to do something in the
  product UI* that no existing asset covers.
- config_change: the fix requires updating the agent's runtime
  configuration — wiring up an integration (calendar booking URL,
  webhook, scheduling link), enabling a feature toggle, providing an
  API credential, setting a contact email, or any other settings-level
  change. Choose this when neither prompt edits nor knowledge content
  could fix the gap.

If the gap could be addressed in multiple ways, prefer the most
specific value. resolution_type_confidence < 0.6 when the gap straddles
two types.

Merge rules:
1. If a new finding matches an existing summary's topic (same root issue), MERGE:
   - occurrence_count = existing occurrence_count + the number of new raw_finding_ids being added (each new finding ID counts as 1)
   - raw_finding_ids = existing list UNION new finding IDs (no duplicates)
   - Refresh summary text only if new findings add meaningful nuance.
2. If a new finding represents a genuinely new gap, create a new summary entry.
3. Carry forward ALL existing summaries that have no new matching findings completely unchanged (same count, same IDs, same text).
4. Group semantically related findings into one summary: e.g. "webhook setup", "configure webhooks", "how to use webhooks" → single summary.
5. Sort output by occurrence_count descending.
6. When merging new findings into an existing summary, keep the existing
   resolution_type unless the new findings clearly point to a different fix
   surface. If you change it, set confidence no higher than 0.7.
</instructions>
"""
        result = await self._call_structured_claude(
            prompt=prompt,
            model=model,
            schema_model=ConsolidationResult,
            log_label="Consolidation",
            empty_response=ConsolidationResult(summaries=[]),
            timeout_seconds=_API_TIMEOUT * 2,
        )
        return result

    # ══════════════════════════════════════════════════════════════════
    # INTERNAL: Helpers
    # ══════════════════════════════════════════════════════════════════

    async def _upsert_schedule(
        self, organization_id: str, user_id: str | None = None
    ) -> KnowledgeGapAnalysisSchedule:
        result = await self.session.execute(
            select(KnowledgeGapAnalysisSchedule).where(
                KnowledgeGapAnalysisSchedule.organization_id == organization_id
            )
        )
        schedule = result.scalar_one_or_none()
        if not schedule:
            schedule = KnowledgeGapAnalysisSchedule(
                organization_id=organization_id,
                is_enabled=True,
                created_by_user_id=user_id,
            )
            self.session.add(schedule)
            await self.session.flush()
        return schedule

    async def _get_existing_run(
        self, run_id: str, organization_id: str
    ) -> KnowledgeGapAnalysisRun:
        result = await self.session.execute(
            select(KnowledgeGapAnalysisRun).where(
                KnowledgeGapAnalysisRun.id == run_id,
                KnowledgeGapAnalysisRun.organization_id == organization_id,
            )
        )
        run = result.scalar_one_or_none()
        if not run:
            raise ValueError(f"Run {run_id} not found for org {organization_id}")
        return run

    async def _concurrency_guard(
        self,
        organization_id: str,
        now: datetime,
        exclude_run_id: str | None = None,
        source_type: str = "real_session",
    ) -> None:
        """Prevent overlapping runs *of the same source_type*; mark stale runs as failed.

        Real-session and simulated runs are tracked separately so a scheduled
        cron run and a simulation auto-trigger run can execute concurrently
        for the same org. Within a single source_type, only one run may be in
        flight at a time (consolidation reads/writes the active-summaries set
        for that source bucket).
        """
        from evals.concurrency_utils import ConcurrencyConflictError, check_and_clean_in_flight

        stmt = select(KnowledgeGapAnalysisRun).where(
            KnowledgeGapAnalysisRun.organization_id == organization_id,
            KnowledgeGapAnalysisRun.status.in_(["pending", "running"]),
            KnowledgeGapAnalysisRun.source_type == source_type,
        )
        if exclude_run_id:
            stmt = stmt.where(KnowledgeGapAnalysisRun.id != exclude_run_id)

        result = await self.session.execute(stmt)
        inflight = list(result.scalars().all())

        def _mark_stale(r):
            r.status = "failed"
            r.error_message = "Terminated: stale run exceeded time limit"
            r.completed_at = now
            logger.warning("Marked stale run %s as failed", r.id)

        try:
            await check_and_clean_in_flight(
                in_flight=inflight,
                stale_cutoff=now - timedelta(minutes=_STALE_RUN_MINUTES),
                get_reference_time=lambda r: r.started_at,
                mark_stale=_mark_stale,
                build_conflict_message=lambda r: (
                    f"Another {source_type} knowledge gap run ({r.id}) is already "
                    f"in progress for org {organization_id}"
                ),
                session=self.session,
            )
        except ConcurrencyConflictError as exc:
            # Re-raise as RuntimeError for backward compatibility with the router
            raise RuntimeError(str(exc)) from exc

    def _mark_run_completed(
        self,
        run: KnowledgeGapAnalysisRun,
        schedule: KnowledgeGapAnalysisSchedule,
        completed_at: datetime,
        watermark: datetime,
    ) -> None:
        run.status = "completed"
        run.completed_at = completed_at
        run.last_trace_created_at = watermark
        # Schedule.last_run_at drives the cron's cooldown and is the watermark
        # used by the real-session CDC fetch. Simulated runs must not advance
        # it — otherwise the next cron-driven real-session run would skip
        # legitimate customer traffic that arrived before the simulation.
        if (run.source_type or "real_session") == "real_session":
            schedule.last_run_at = watermark
            schedule.last_run_status = "completed"
            if not schedule.first_run_at:
                schedule.first_run_at = completed_at

    def _compute_trace_watermark(
        self, traces: list[dict[str, Any]]
    ) -> datetime | None:
        """Return the max createdAt among all traces."""
        max_dt: datetime | None = None
        for t in traces:
            raw = t.get("createdAt")
            if not raw:
                continue
            try:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                if max_dt is None or dt > max_dt:
                    max_dt = dt
            except (ValueError, TypeError):
                pass
        return max_dt

    async def _set_run_phase(
        self,
        run: KnowledgeGapAnalysisRun,
        phase: str,
        extra: dict | None = None,
    ) -> None:
        """Update metadata with current phase for observability."""
        metadata = dict(run.extra_metadata or {})
        metadata["current_phase"] = phase
        if extra:
            metadata.update(extra)
        run.extra_metadata = metadata
        await self.session.flush()

    async def _build_org_context(self, organization_id: str) -> dict:
        """Build organisation context for gap analysis agents."""
        from db.models.organization import Organization
        from db.models.knowledge_source import KnowledgeSource
        from db.models.sales_agent import SalesAgent

        context: dict[str, Any] = {}

        # Org name
        org_result = await self.session.execute(
            select(Organization).where(Organization.id == organization_id)
        )
        org = org_result.scalar_one_or_none()
        if org:
            context["organization_name"] = getattr(org, "name", None)

        # Knowledge sources (names only — not full content)
        ks_result = await self.session.execute(
            select(KnowledgeSource.name, KnowledgeSource.type)
            .where(KnowledgeSource.organization_id == organization_id)
            .limit(50)
        )
        context["knowledge_sources"] = [
            {"title": row.name, "type": row.type}
            for row in ks_result.all()
        ]

        # SalesAgent fields and block-native prompt context
        # Eagerly load prompt_config to avoid lazy-load inside async session
        # (lazy access triggers "greenlet_spawn has not been called" errors).
        agent_result = await self.session.execute(
            select(SalesAgent)
            .where(SalesAgent.organization_id == organization_id)
            .options(selectinload(SalesAgent.prompt_config))
        )
        agent = agent_result.scalar_one_or_none()
        if agent:
            if agent.company_prompt_body:
                context["company_prompt_body"] = agent.company_prompt_body
            if agent.tools_policy_prompt:
                context["tools_policy_prompt"] = agent.tools_policy_prompt
            if agent.features:
                context["features"] = agent.features
            if agent.use_cases:
                context["use_cases"] = agent.use_cases
            if agent.pricing_summary:
                context["pricing_summary"] = agent.pricing_summary

        # Video segment catalog
        try:
            from voice_pipeline.services.search.local_video_search_service import LocalVideoSearchService

            video_service = LocalVideoSearchService()
            segments = await video_service.get_segment_catalog_for_organization(
                organization_id
            )
            if segments:
                context["segment_catalog"] = (
                    video_service.format_segment_catalog_for_prompt(segments)
                )
                context["segment_count"] = len(segments)
        except Exception:
            logger.warning(
                "Failed to load segment catalog for org %s", organization_id
            )

        return context

    @staticmethod
    def _truncate(text: str, limit: int = 8000) -> str:
        """Truncate text to *limit* chars and append an indicator if trimmed."""
        if len(text) <= limit:
            return text
        return text[:limit] + "\n[...truncated...]"

    @staticmethod
    def _extract_conversation(trace: dict) -> str:
        """Extract a human-readable conversation from a trace dict."""
        # Try output first (usually the full conversation)
        output = trace.get("output")
        if isinstance(output, str) and output.strip():
            return KnowledgeGapService._truncate(output)
        if isinstance(output, dict):
            text = output.get("transcript_text")
            if text:
                return KnowledgeGapService._truncate(str(text))
            return KnowledgeGapService._truncate(json.dumps(output, default=str))

        # Fall back to input
        inp = trace.get("input")
        if isinstance(inp, str) and inp.strip():
            return KnowledgeGapService._truncate(inp)
        if isinstance(inp, dict):
            return KnowledgeGapService._truncate(json.dumps(inp, default=str))

        # Last resort: dump the whole trace
        return KnowledgeGapService._truncate(
            json.dumps(
                {k: v for k, v in trace.items() if k not in ("metadata",)},
                default=str,
            )
        )
