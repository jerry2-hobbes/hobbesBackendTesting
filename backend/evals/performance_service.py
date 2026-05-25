from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from typing import Any, Iterable, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.eval_dataset import (
    BaselineScoreAggregate,
    BaselineTraceScore,
    CustomEvalCriterion,
    CustomEvalScoreAggregate,
    CustomEvalSet,
    CustomEvalSetVersion,
    CustomEvalTraceScore,
    EvalRun,
)
from db.models.organization import Organization
from db.models.user import User

from .performance_schemas import (
    PerformanceDataSource,
    PerformanceGranularity,
    PerformanceOverviewResponse,
    PerformanceRange,
    PerformanceSource,
    PerformanceWindow,
    RubricChangeEvent,
    RubricChangesResponse,
    RubricDetailResponse,
    RubricHistoryResponse,
    RubricOverviewItem,
    RubricTrendSeries,
    ScorePoint,
)

logger = logging.getLogger(__name__)


@dataclass
class CriterionContext:
    custom_set: CustomEvalSet
    version: CustomEvalSetVersion
    criterion: CustomEvalCriterion

    @property
    def status(self) -> str:
        return "active" if self.version.status == "published" else "draft"

    @property
    def description(self) -> str:
        metadata = self.criterion.extra_metadata or {}
        description = metadata.get("user_description") if isinstance(metadata, dict) else None
        return str(description or self.custom_set.description or "")

    @property
    def last_modified_at(self) -> datetime | None:
        candidates = [
            getattr(self.criterion, "updated_at", None),
            getattr(self.version, "updated_at", None),
            getattr(self.custom_set, "updated_at", None),
            getattr(self.version, "published_at", None),
        ]
        candidates = [item for item in candidates if item is not None]
        return max(candidates) if candidates else None


class PerformanceService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_overview(
        self,
        *,
        organization_id: str,
        range_name: PerformanceRange,
        granularity: Optional[PerformanceGranularity],
        source: PerformanceSource = "custom",
        data_source: PerformanceDataSource | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        set_id: str | None = None,
        active_only: bool = False,
    ) -> PerformanceOverviewResponse:
        resolved_data_source = self._resolve_data_source(
            source=source,
            data_source=data_source,
        )
        window = await self.resolve_window(
            organization_id=organization_id,
            range_name=range_name,
            granularity=granularity,
            start=start,
            end=end,
        )
        if source == "baseline":
            return await self._get_baseline_overview(
                organization_id=organization_id,
                window=window,
                data_source=resolved_data_source,
            )

        contexts = await self._load_visible_criteria(
            organization_id=organization_id,
            set_id=set_id,
            active_only=active_only,
        )
        trend_points = await self._query_trend_points(
            organization_id=organization_id,
            contexts=contexts,
            start=window.start,
            end=window.end,
            granularity=window.granularity,
            data_source=resolved_data_source,
        )
        window_metrics = await self._query_window_metrics(
            organization_id=organization_id,
            contexts=contexts,
            start=window.start,
            end=window.end,
            granularity=window.granularity,
            data_source=resolved_data_source,
        )
        seven_day_end = datetime.now(timezone.utc)
        seven_day_start = seven_day_end - timedelta(days=7)
        seven_day_metrics = await self._query_window_metrics(
            organization_id=organization_id,
            contexts=contexts,
            start=seven_day_start,
            end=seven_day_end,
            granularity="day",
            data_source=resolved_data_source,
        )

        trend_series = [
            RubricTrendSeries(
                key=context.criterion.key,
                name=context.criterion.name,
                status=context.status,
                points=trend_points.get(self._context_key(context), []),
            )
            for context in contexts
        ]
        rubrics = [
            self._build_overview_item(
                context=context,
                window_metrics=window_metrics.get(self._context_key(context)),
                seven_day_metrics=seven_day_metrics.get(self._context_key(context)),
            )
            for context in contexts
        ]
        eval_set_name = contexts[0].custom_set.name if len({str(c.custom_set.id) for c in contexts}) == 1 and contexts else None
        return PerformanceOverviewResponse(
            organization_id=organization_id,
            eval_set_name=eval_set_name,
            range=window,
            trend_series=trend_series,
            rubrics=rubrics,
        )

    async def get_rubric_detail(
        self,
        *,
        organization_id: str,
        criterion_key: str,
        source: PerformanceSource = "custom",
        data_source: PerformanceDataSource | None = None,
        set_id: str | None = None,
        active_only: bool = False,
    ) -> RubricDetailResponse:
        if source == "baseline":
            raise ValueError("Baseline evaluators do not support rubric detail")

        resolved_data_source = self._resolve_data_source(
            source=source,
            data_source=data_source,
        )

        context = await self._resolve_context(
            organization_id=organization_id,
            criterion_key=criterion_key,
            set_id=set_id,
            active_only=active_only,
        )
        if not context:
            raise ValueError("Rubric not found")

        now = datetime.now(timezone.utc)
        seven_day_metrics = await self._query_window_metrics(
            organization_id=organization_id,
            contexts=[context],
            start=now - timedelta(days=7),
            end=now,
            granularity="day",
            data_source=resolved_data_source,
        )
        thirty_day_metrics = await self._query_window_metrics(
            organization_id=organization_id,
            contexts=[context],
            start=now - timedelta(days=30),
            end=now,
            granularity="day",
            data_source=resolved_data_source,
        )
        key = self._context_key(context)
        score_7d, sample_count_7d = seven_day_metrics.get(key, (None, 0))
        score_window, sample_count = thirty_day_metrics.get(key, (None, 0))
        return RubricDetailResponse(
            organization_id=organization_id,
            criterion_key=context.criterion.key,
            name=context.criterion.name,
            description=context.description,
            status=context.status,
            score_window=score_window,
            score_7d=score_7d,
            sample_count=sample_count,
            sample_count_7d=sample_count_7d,
            last_modified_at=context.last_modified_at,
            evaluation_prompt=context.criterion.rubric,
            set_id=str(context.custom_set.id),
            version_id=str(context.version.id),
        )

    async def get_rubric_history(
        self,
        *,
        organization_id: str,
        criterion_key: str,
        range_name: PerformanceRange,
        granularity: Optional[PerformanceGranularity],
        source: PerformanceSource = "custom",
        data_source: PerformanceDataSource | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        set_id: str | None = None,
        active_only: bool = False,
    ) -> RubricHistoryResponse:
        resolved_data_source = self._resolve_data_source(
            source=source,
            data_source=data_source,
        )
        if source == "baseline":
            window = await self.resolve_window(
                organization_id=organization_id,
                range_name=range_name,
                granularity=granularity,
                start=start,
                end=end,
            )
            return await self._get_baseline_history(
                organization_id=organization_id,
                criterion_key=criterion_key,
                window=window,
                data_source=resolved_data_source,
            )

        context = await self._resolve_context(
            organization_id=organization_id,
            criterion_key=criterion_key,
            set_id=set_id,
            active_only=active_only,
        )
        if not context:
            raise ValueError("Rubric not found")

        window = await self.resolve_window(
            organization_id=organization_id,
            range_name=range_name,
            granularity=granularity,
            start=start,
            end=end,
        )
        points = await self._query_trend_points(
            organization_id=organization_id,
            contexts=[context],
            start=window.start,
            end=window.end,
            granularity=window.granularity,
            data_source=resolved_data_source,
        )
        current_avg, _ = (
            await self._query_window_metrics(
                organization_id=organization_id,
                contexts=[context],
                start=window.start,
                end=window.end,
                granularity=window.granularity,
                data_source=resolved_data_source,
            )
        ).get(self._context_key(context), (None, 0))

        window_span = window.end - window.start
        previous_end = window.start
        previous_start = previous_end - window_span
        previous_avg, _ = (
            await self._query_window_metrics(
                organization_id=organization_id,
                contexts=[context],
                start=previous_start,
                end=previous_end,
                granularity=window.granularity,
                data_source=resolved_data_source,
            )
        ).get(self._context_key(context), (None, 0))
        delta = None
        if current_avg is not None and previous_avg is not None:
            delta = round(current_avg - previous_avg, 2)

        return RubricHistoryResponse(
            organization_id=organization_id,
            criterion_key=criterion_key,
            range=window,
            points=points.get(self._context_key(context), []),
            summary={
                "current_avg": current_avg,
                "previous_avg": previous_avg,
                "delta": delta,
            },
        )

    async def get_rubric_changes(
        self,
        *,
        organization_id: str,
        criterion_key: str,
        source: PerformanceSource = "custom",
        data_source: PerformanceDataSource | None = None,
        set_id: str | None = None,
        active_only: bool = False,
    ) -> RubricChangesResponse:
        if source == "baseline":
            raise ValueError("Baseline evaluators do not support change history")

        context = await self._resolve_context(
            organization_id=organization_id,
            criterion_key=criterion_key,
            set_id=set_id,
            active_only=active_only,
        )
        if not context:
            raise ValueError("Rubric not found")

        result = await self.session.execute(
            select(CustomEvalSetVersion, CustomEvalCriterion, User)
            .join(
                CustomEvalCriterion,
                CustomEvalCriterion.set_version_id == CustomEvalSetVersion.id,
            )
            .outerjoin(
                User,
                User.id == CustomEvalSetVersion.created_by_user_id,
            )
            .where(
                CustomEvalSetVersion.set_id == context.custom_set.id,
                CustomEvalCriterion.key == criterion_key,
            )
            .order_by(CustomEvalSetVersion.version_number.asc())
        )
        rows = list(result.all())
        changes: list[RubricChangeEvent] = []
        previous_criterion: CustomEvalCriterion | None = None
        for version, criterion, user in rows:
            timestamp = (
                version.published_at
                or getattr(version, "updated_at", None)
                or getattr(version, "created_at", None)
            )
            author = None
            author_user_id = None
            if user is not None:
                author = user.display_name or user.email
                author_user_id = str(user.id)
            changes.append(
                RubricChangeEvent(
                    version_id=str(version.id),
                    version_number=version.version_number,
                    status=version.status,
                    timestamp=timestamp,
                    author=author,
                    author_user_id=author_user_id,
                    change_summary=self._build_change_summary(
                        criterion=criterion,
                        previous_criterion=previous_criterion,
                        version=version,
                    ),
                    notes=version.notes,
                )
            )
            previous_criterion = criterion

        changes.sort(key=lambda item: item.timestamp, reverse=True)
        return RubricChangesResponse(
            organization_id=organization_id,
            criterion_key=criterion_key,
            changes=changes,
        )

    async def persist_score_events(
        self,
        *,
        organization_id: str,
        score_events: list[dict],
    ) -> None:
        if not score_events:
            return

        normalized_events = [self._normalize_score_event(organization_id, event) for event in score_events]
        normalized_events = [event for event in normalized_events if event is not None]
        if not normalized_events:
            return

        trace_ids = {event["trace_id"] for event in normalized_events}
        version_ids = {event["version_id"] for event in normalized_events}
        criterion_keys = {event["criterion_key"] for event in normalized_events}

        existing_result = await self.session.execute(
            select(CustomEvalTraceScore).where(
                CustomEvalTraceScore.organization_id == organization_id,
                CustomEvalTraceScore.trace_id.in_(trace_ids),
                CustomEvalTraceScore.version_id.in_(version_ids),
                CustomEvalTraceScore.criterion_key.in_(criterion_keys),
                CustomEvalTraceScore.data_source.in_(
                    {event["data_source"] for event in normalized_events}
                ),
            )
        )
        existing_map = {
            (
                row.trace_id,
                row.criterion_key,
                str(row.version_id),
                row.data_source,
            ): row
            for row in existing_result.scalars().all()
        }

        affected_keys: dict[str, set[tuple[str, str, str, str, str, str, datetime]]] = {
            "hour": set(),
            "day": set(),
        }
        for event in normalized_events:
            row = existing_map.get(
                (
                    event["trace_id"],
                    event["criterion_key"],
                    event["version_id"],
                    event["data_source"],
                )
            )
            if row is None:
                row = CustomEvalTraceScore(
                    organization_id=organization_id,
                    trace_id=event["trace_id"],
                    score_name=event["score_name"],
                    criterion_key=event["criterion_key"],
                    criterion_name=event["criterion_name"],
                    set_id=event["set_id"],
                    version_id=event["version_id"],
                    data_source=event["data_source"],
                    score_value=event["score_value"],
                    pass_threshold=event["pass_threshold"],
                    reasoning=event["reasoning"],
                    trace_created_at=event["trace_created_at"],
                    source_run_id=event["source_run_id"],
                )
                self.session.add(row)
            else:
                row.score_name = event["score_name"]
                row.criterion_name = event["criterion_name"]
                row.set_id = event["set_id"]
                row.data_source = event["data_source"]
                row.score_value = event["score_value"]
                row.pass_threshold = event["pass_threshold"]
                row.reasoning = event["reasoning"]
                row.trace_created_at = event["trace_created_at"]
                row.source_run_id = event["source_run_id"]

            for granularity in ("hour", "day"):
                affected_keys[granularity].add(
                    (
                        event["set_id"],
                        event["version_id"],
                        event["criterion_key"],
                        event["criterion_name"],
                        event["data_source"],
                        granularity,
                        self.truncate_bucket(event["trace_created_at"], granularity),
                    )
                )

        await self.session.flush()
        for granularity, bucket_keys in affected_keys.items():
            await self._refresh_aggregates_for_keys(
                organization_id=organization_id,
                granularity=granularity,
                bucket_keys=bucket_keys,
            )

    async def persist_baseline_score_events(
        self,
        *,
        organization_id: str,
        score_events: list[dict],
    ) -> None:
        if not score_events:
            return

        normalized_events = [self._normalize_baseline_score_event(organization_id, event) for event in score_events]
        normalized_events = [event for event in normalized_events if event is not None]
        if not normalized_events:
            return

        trace_ids = {event["trace_id"] for event in normalized_events}
        evaluator_names = {event["evaluator_name"] for event in normalized_events}
        data_sources = {event["data_source"] for event in normalized_events}

        existing_result = await self.session.execute(
            select(BaselineTraceScore).where(
                BaselineTraceScore.organization_id == organization_id,
                BaselineTraceScore.trace_id.in_(trace_ids),
                BaselineTraceScore.evaluator_name.in_(evaluator_names),
                BaselineTraceScore.data_source.in_(data_sources),
            )
        )
        existing_map = {
            (row.trace_id, row.evaluator_name, row.data_source): row
            for row in existing_result.scalars().all()
        }

        affected_keys: dict[str, set[tuple[str, str, str, datetime]]] = {
            "hour": set(),
            "day": set(),
        }
        for event in normalized_events:
            row = existing_map.get(
                (event["trace_id"], event["evaluator_name"], event["data_source"])
            )
            if row is None:
                row = BaselineTraceScore(
                    organization_id=organization_id,
                    trace_id=event["trace_id"],
                    evaluator_name=event["evaluator_name"],
                    data_source=event["data_source"],
                    score_value=event["score_value"],
                    reasoning=event["reasoning"],
                    trace_created_at=event["trace_created_at"],
                    score_created_at=event["score_created_at"],
                )
                self.session.add(row)
            else:
                row.score_value = event["score_value"]
                row.reasoning = event["reasoning"]
                row.trace_created_at = event["trace_created_at"]
                row.score_created_at = event["score_created_at"]
                row.data_source = event["data_source"]

            for granularity in ("hour", "day"):
                affected_keys[granularity].add(
                    (
                        event["evaluator_name"],
                        event["data_source"],
                        granularity,
                        self.truncate_bucket(event["trace_created_at"], granularity),
                    )
                )

        await self.session.flush()
        for granularity, bucket_keys in affected_keys.items():
            await self._refresh_baseline_aggregates_for_keys(
                organization_id=organization_id,
                granularity=granularity,
                bucket_keys=bucket_keys,
            )

    async def resolve_window(
        self,
        *,
        organization_id: str,
        range_name: PerformanceRange,
        granularity: Optional[PerformanceGranularity],
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> PerformanceWindow:
        timezone_name = await self._get_org_timezone(organization_id)
        org_tz = ZoneInfo(timezone_name)
        now_local = datetime.now(org_tz)

        resolved_granularity: PerformanceGranularity = granularity or (
            "hour" if range_name in {"today", "yesterday"} else "day"
        )

        if range_name == "custom":
            if start is None or end is None:
                raise ValueError("Custom range requires both start and end")
            start_dt = self.ensure_aware(start).astimezone(org_tz)
            end_dt = self.ensure_aware(end).astimezone(org_tz)
        elif range_name == "today":
            start_dt = datetime.combine(now_local.date(), time.min, tzinfo=org_tz)
            end_dt = now_local
        elif range_name == "yesterday":
            today_start = datetime.combine(now_local.date(), time.min, tzinfo=org_tz)
            start_dt = today_start - timedelta(days=1)
            end_dt = today_start
        elif range_name == "7d":
            start_dt = now_local - timedelta(days=7)
            end_dt = now_local
        elif range_name == "30d":
            start_dt = now_local - timedelta(days=30)
            end_dt = now_local
        else:
            raise ValueError(f"Unsupported range '{range_name}'")

        start_utc = start_dt.astimezone(timezone.utc)
        end_utc = end_dt.astimezone(timezone.utc)
        if end_utc <= start_utc:
            raise ValueError("Range end must be after range start")

        return PerformanceWindow(
            start=start_utc,
            end=end_utc,
            granularity=resolved_granularity,
            range=range_name,
        )

    @staticmethod
    def ensure_aware(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    @staticmethod
    def truncate_bucket(value: datetime, granularity: str) -> datetime:
        dt = PerformanceService.ensure_aware(value).astimezone(timezone.utc)
        if granularity == "hour":
            return dt.replace(minute=0, second=0, microsecond=0)
        if granularity == "day":
            return dt.replace(hour=0, minute=0, second=0, microsecond=0)
        raise ValueError(f"Unsupported granularity '{granularity}'")

    async def _get_org_timezone(self, organization_id: str) -> str:
        result = await self.session.execute(
            select(Organization.timezone).where(Organization.id == organization_id)
        )
        timezone_name = result.scalar_one_or_none() or "UTC"
        try:
            ZoneInfo(timezone_name)
        except Exception:
            return "UTC"
        return timezone_name

    async def _load_visible_criteria(
        self,
        *,
        organization_id: str,
        set_id: str | None = None,
        active_only: bool = False,
    ) -> list[CriterionContext]:
        stmt = (
            select(CustomEvalSet, CustomEvalSetVersion, CustomEvalCriterion)
            .join(CustomEvalSetVersion, CustomEvalSetVersion.set_id == CustomEvalSet.id)
            .join(CustomEvalCriterion, CustomEvalCriterion.set_version_id == CustomEvalSetVersion.id)
            .where(CustomEvalSet.organization_id == organization_id)
            .order_by(
                CustomEvalSet.id.asc(),
                CustomEvalSetVersion.version_number.desc(),
                CustomEvalCriterion.order_index.asc(),
                CustomEvalCriterion.created_at.asc(),
            )
        )
        if set_id:
            stmt = stmt.where(CustomEvalSet.id == set_id)

        result = await self.session.execute(stmt)
        rows = list(result.all())
        contexts: list[CriterionContext] = []
        seen: set[tuple[str, str]] = set()
        for custom_set, version, criterion in rows:
            key = (str(custom_set.id), criterion.key)
            if active_only:
                if str(version.id) != str(custom_set.active_version_id) or version.status != "published":
                    continue
            elif key in seen:
                continue

            contexts.append(
                CriterionContext(
                    custom_set=custom_set,
                    version=version,
                    criterion=criterion,
                )
            )
            seen.add(key)

        if active_only:
            contexts.sort(key=lambda item: (item.custom_set.name.lower(), item.criterion.order_index, item.criterion.name.lower()))
            return contexts

        contexts.sort(
            key=lambda item: (
                item.custom_set.name.lower(),
                0 if item.status == "active" else 1,
                item.criterion.order_index,
                item.criterion.name.lower(),
            )
        )
        return contexts

    async def _resolve_context(
        self,
        *,
        organization_id: str,
        criterion_key: str,
        set_id: str | None = None,
        active_only: bool = False,
    ) -> CriterionContext | None:
        contexts = await self._load_visible_criteria(
            organization_id=organization_id,
            set_id=set_id,
            active_only=active_only,
        )
        matches = [context for context in contexts if context.criterion.key == criterion_key]
        if not matches and not active_only:
            contexts = await self._load_visible_criteria(
                organization_id=organization_id,
                set_id=set_id,
                active_only=True,
            )
            matches = [context for context in contexts if context.criterion.key == criterion_key]
        if not matches:
            return None
        matches.sort(
            key=lambda item: (
                0 if item.status == "active" else 1,
                -item.version.version_number,
            )
        )
        return matches[0]

    async def _query_trend_points(
        self,
        *,
        organization_id: str,
        contexts: list[CriterionContext],
        start: datetime,
        end: datetime,
        granularity: str,
        data_source: str,
    ) -> dict[tuple[str, str], list[ScorePoint]]:
        if not contexts:
            return {}

        version_ids = [str(context.version.id) for context in contexts]
        criterion_keys = [context.criterion.key for context in contexts]
        result = await self.session.execute(
            select(
                CustomEvalScoreAggregate.version_id,
                CustomEvalScoreAggregate.criterion_key,
                CustomEvalScoreAggregate.bucket_start,
                func.sum(
                    CustomEvalScoreAggregate.avg_score * CustomEvalScoreAggregate.sample_count
                ).label("weighted_score"),
                func.sum(CustomEvalScoreAggregate.sample_count).label("sample_count"),
            )
            .where(
                CustomEvalScoreAggregate.organization_id == organization_id,
                CustomEvalScoreAggregate.version_id.in_(version_ids),
                CustomEvalScoreAggregate.criterion_key.in_(criterion_keys),
                CustomEvalScoreAggregate.data_source == data_source,
                CustomEvalScoreAggregate.bucket_granularity == granularity,
                CustomEvalScoreAggregate.bucket_start >= start,
                CustomEvalScoreAggregate.bucket_start < end,
            )
            .group_by(
                CustomEvalScoreAggregate.version_id,
                CustomEvalScoreAggregate.criterion_key,
                CustomEvalScoreAggregate.bucket_start,
            )
            .order_by(CustomEvalScoreAggregate.bucket_start.asc())
        )
        grouped: dict[tuple[str, str], list[ScorePoint]] = {}
        for version_id, criterion_key, bucket_start, weighted_score, sample_count in result.all():
            key = (str(version_id), criterion_key)
            count = int(sample_count or 0)
            avg_score = round(float(weighted_score) / count, 2) if count else 0.0
            grouped.setdefault(key, []).append(
                ScorePoint(
                    ts=bucket_start,
                    avg_score=avg_score,
                    sample_count=count,
                )
            )
        return grouped

    async def _query_window_metrics(
        self,
        *,
        organization_id: str,
        contexts: list[CriterionContext],
        start: datetime,
        end: datetime,
        granularity: str,
        data_source: str,
    ) -> dict[tuple[str, str], tuple[float | None, int]]:
        if not contexts:
            return {}

        version_ids = [str(context.version.id) for context in contexts]
        criterion_keys = [context.criterion.key for context in contexts]
        result = await self.session.execute(
            select(
                CustomEvalScoreAggregate.version_id,
                CustomEvalScoreAggregate.criterion_key,
                func.sum(
                    CustomEvalScoreAggregate.avg_score * CustomEvalScoreAggregate.sample_count
                ).label("weighted_score"),
                func.sum(CustomEvalScoreAggregate.sample_count).label("sample_count"),
            )
            .where(
                CustomEvalScoreAggregate.organization_id == organization_id,
                CustomEvalScoreAggregate.version_id.in_(version_ids),
                CustomEvalScoreAggregate.criterion_key.in_(criterion_keys),
                CustomEvalScoreAggregate.data_source == data_source,
                CustomEvalScoreAggregate.bucket_granularity == granularity,
                CustomEvalScoreAggregate.bucket_start >= start,
                CustomEvalScoreAggregate.bucket_start < end,
            )
            .group_by(
                CustomEvalScoreAggregate.version_id,
                CustomEvalScoreAggregate.criterion_key,
            )
        )
        metrics: dict[tuple[str, str], tuple[float | None, int]] = {}
        for version_id, criterion_key, weighted_score, sample_count in result.all():
            count = int(sample_count or 0)
            avg_score = round(float(weighted_score) / count, 2) if count else None
            metrics[(str(version_id), criterion_key)] = (avg_score, count)
        return metrics

    async def _refresh_aggregates_for_keys(
        self,
        *,
        organization_id: str,
        granularity: str,
        bucket_keys: Iterable[tuple[str, str, str, str, str, str, datetime]],
    ) -> None:
        bucket_keys = list(bucket_keys)
        if not bucket_keys:
            return

        set_ids = {key[0] for key in bucket_keys}
        version_ids = {key[1] for key in bucket_keys}
        criterion_keys = {key[2] for key in bucket_keys}
        data_sources = {key[4] for key in bucket_keys}
        bucket_starts = [key[6] for key in bucket_keys]
        min_start = min(bucket_starts)
        max_start = max(bucket_starts)
        max_end = max_start + (timedelta(hours=1) if granularity == "hour" else timedelta(days=1))
        affected_lookup = {(key[0], key[1], key[2], key[4], key[6]) for key in bucket_keys}

        result = await self.session.execute(
            select(CustomEvalTraceScore).where(
                CustomEvalTraceScore.organization_id == organization_id,
                CustomEvalTraceScore.set_id.in_(set_ids),
                CustomEvalTraceScore.version_id.in_(version_ids),
                CustomEvalTraceScore.criterion_key.in_(criterion_keys),
                CustomEvalTraceScore.data_source.in_(data_sources),
                CustomEvalTraceScore.trace_created_at >= min_start,
                CustomEvalTraceScore.trace_created_at < max_end,
            )
        )
        trace_scores = list(result.scalars().all())

        grouped: dict[tuple[str, str, str, datetime], list[CustomEvalTraceScore]] = {}
        for row in trace_scores:
            bucket_start = self.truncate_bucket(row.trace_created_at, granularity)
            lookup_key = (
                str(row.set_id),
                str(row.version_id),
                row.criterion_key,
                row.data_source,
                bucket_start,
            )
            if lookup_key not in affected_lookup:
                continue
            grouped.setdefault(lookup_key, []).append(row)

        existing_result = await self.session.execute(
            select(CustomEvalScoreAggregate).where(
                CustomEvalScoreAggregate.organization_id == organization_id,
                CustomEvalScoreAggregate.set_id.in_(set_ids),
                CustomEvalScoreAggregate.version_id.in_(version_ids),
                CustomEvalScoreAggregate.criterion_key.in_(criterion_keys),
                CustomEvalScoreAggregate.data_source.in_(data_sources),
                CustomEvalScoreAggregate.bucket_granularity == granularity,
                CustomEvalScoreAggregate.bucket_start >= min_start,
                CustomEvalScoreAggregate.bucket_start < max_end,
            )
        )
        existing_map = {
            (
                str(row.set_id),
                str(row.version_id),
                row.criterion_key,
                row.data_source,
                row.bucket_start,
            ): row
            for row in existing_result.scalars().all()
        }

        for set_id, version_id, criterion_key, criterion_name, data_source, _, bucket_start in bucket_keys:
            aggregate_key = (set_id, version_id, criterion_key, data_source, bucket_start)
            rows = grouped.get(aggregate_key, [])
            aggregate = existing_map.get(aggregate_key)
            if not rows:
                if aggregate is not None:
                    await self.session.delete(aggregate)
                continue

            score_values = [float(row.score_value) for row in rows]
            pass_candidates = [row for row in rows if row.pass_threshold is not None]
            pass_rate = None
            if pass_candidates:
                passed = sum(1 for row in pass_candidates if float(row.score_value) >= float(row.pass_threshold))
                pass_rate = round(passed / len(pass_candidates), 4)

            if aggregate is None:
                aggregate = CustomEvalScoreAggregate(
                    organization_id=organization_id,
                    criterion_key=criterion_key,
                    criterion_name=criterion_name,
                    set_id=set_id,
                    version_id=version_id,
                    data_source=data_source,
                    bucket_start=bucket_start,
                    bucket_granularity=granularity,
                    avg_score=0.0,
                    sample_count=0,
                )
                self.session.add(aggregate)

            aggregate.criterion_name = criterion_name
            aggregate.data_source = data_source
            aggregate.avg_score = round(sum(score_values) / len(score_values), 2)
            aggregate.sample_count = len(score_values)
            aggregate.min_score = min(score_values)
            aggregate.max_score = max(score_values)
            aggregate.pass_rate = pass_rate
            aggregate.last_scored_at = max(row.trace_created_at for row in rows)

        await self.session.flush()

    @staticmethod
    def _normalize_score_event(organization_id: str, event: dict) -> dict | None:
        score_value = event.get("score_value")
        trace_id = str(event.get("trace_id") or "").strip()
        criterion_key = str(event.get("criterion_key") or "").strip()
        version_id = str(event.get("version_id") or "").strip()
        set_id = str(event.get("set_id") or "").strip()
        if score_value is None or not trace_id or not criterion_key or not version_id or not set_id:
            return None
        created_at = event.get("trace_created_at")
        if not isinstance(created_at, datetime):
            raise ValueError("trace_created_at must be a datetime")
        return {
            "organization_id": organization_id,
            "trace_id": trace_id,
            "score_name": str(event.get("score_name") or "").strip() or criterion_key,
            "criterion_key": criterion_key,
            "criterion_name": str(event.get("criterion_name") or criterion_key),
            "set_id": set_id,
            "version_id": version_id,
            "data_source": str(event.get("data_source") or "live"),
            "score_value": float(score_value),
            "pass_threshold": event.get("pass_threshold"),
            "reasoning": event.get("reasoning"),
            "trace_created_at": PerformanceService.ensure_aware(created_at),
            "source_run_id": event.get("source_run_id"),
        }

    @staticmethod
    def _context_key(context: CriterionContext) -> tuple[str, str]:
        return str(context.version.id), context.criterion.key

    @staticmethod
    def _build_change_summary(
        *,
        criterion: CustomEvalCriterion,
        previous_criterion: CustomEvalCriterion | None,
        version: CustomEvalSetVersion,
    ) -> str:
        if previous_criterion is None:
            return "Created rubric"

        changes: list[str] = []
        if criterion.name != previous_criterion.name:
            changes.append("Updated name")
        previous_description = PerformanceService._extract_description(previous_criterion)
        current_description = PerformanceService._extract_description(criterion)
        if current_description != previous_description:
            changes.append("Updated description")
        if criterion.rubric != previous_criterion.rubric:
            changes.append("Updated evaluation prompt")

        if changes:
            return ", ".join(changes)
        if version.status == "published":
            return "Published version"
        return "Saved draft revision"

    @staticmethod
    def _extract_description(criterion: CustomEvalCriterion) -> str:
        metadata = criterion.extra_metadata or {}
        if isinstance(metadata, dict):
            return str(metadata.get("user_description") or "")
        return ""

    @staticmethod
    def _build_overview_item(
        *,
        context: CriterionContext,
        window_metrics: tuple[float | None, int] | None,
        seven_day_metrics: tuple[float | None, int] | None,
    ) -> RubricOverviewItem:
        score_window, sample_count = window_metrics or (None, 0)
        score_7d, sample_count_7d = seven_day_metrics or (None, 0)
        return RubricOverviewItem(
            criterion_key=context.criterion.key,
            name=context.criterion.name,
            description=context.description,
            status=context.status,
            score_window=score_window,
            score_7d=score_7d,
            sample_count=sample_count,
            sample_count_7d=sample_count_7d,
            last_modified_at=context.last_modified_at,
            set_id=str(context.custom_set.id),
            active_version_id=str(context.custom_set.active_version_id) if context.custom_set.active_version_id else None,
            version_id=str(context.version.id),
        )

    @staticmethod
    def _resolve_data_source(
        *,
        source: PerformanceSource,
        data_source: PerformanceDataSource | None,
    ) -> PerformanceDataSource:
        if data_source is not None:
            return data_source
        if source == "custom":
            return "live"
        return "eval"

    async def _get_baseline_overview(
        self,
        *,
        organization_id: str,
        window: PerformanceWindow,
        data_source: PerformanceDataSource,
    ) -> PerformanceOverviewResponse:
        if data_source == "live":
            return await self._get_baseline_live_overview(
                organization_id=organization_id,
                window=window,
            )

        seven_day_end = datetime.now(timezone.utc)
        seven_day_start = seven_day_end - timedelta(days=7)
        query_start = min(window.start, seven_day_start)

        evaluator_map = await self._load_baseline_evaluator_map(organization_id=organization_id)
        records = await self._load_baseline_run_scores(
            organization_id=organization_id,
            start=query_start,
            end=window.end,
        )
        trend_points = self._build_baseline_trend_points(
            records=records,
            evaluator_map=evaluator_map,
            start=window.start,
            end=window.end,
            granularity=window.granularity,
        )
        window_metrics = self._build_baseline_window_metrics(
            records=records,
            evaluator_map=evaluator_map,
            start=window.start,
            end=window.end,
        )
        seven_day_metrics = self._build_baseline_window_metrics(
            records=records,
            evaluator_map=evaluator_map,
            start=seven_day_start,
            end=seven_day_end,
        )

        rubrics: list[RubricOverviewItem] = []
        trend_series: list[RubricTrendSeries] = []
        for criterion_key, evaluator_name in evaluator_map.items():
            if criterion_key not in trend_points and criterion_key not in window_metrics and criterion_key not in seven_day_metrics:
                continue

            score_window, sample_count, last_modified_at = window_metrics.get(criterion_key, (None, 0, None))
            score_7d, sample_count_7d, seven_day_modified_at = seven_day_metrics.get(criterion_key, (None, 0, None))
            trend_series.append(
                RubricTrendSeries(
                    key=criterion_key,
                    name=evaluator_name,
                    status="active",
                    points=trend_points.get(criterion_key, []),
                )
            )
            rubrics.append(
                RubricOverviewItem(
                    criterion_key=criterion_key,
                    name=evaluator_name,
                    description="Read-only Langfuse baseline evaluator",
                    status="active",
                    score_window=score_window,
                    score_7d=score_7d,
                    sample_count=sample_count,
                    sample_count_7d=sample_count_7d,
                    last_modified_at=last_modified_at or seven_day_modified_at,
                    set_id="baseline",
                    active_version_id=None,
                    version_id=criterion_key,
                )
            )

        return PerformanceOverviewResponse(
            organization_id=organization_id,
            eval_set_name="Baseline Evaluators",
            range=window,
            trend_series=trend_series,
            rubrics=rubrics,
        )

    async def _get_baseline_history(
        self,
        *,
        organization_id: str,
        criterion_key: str,
        window: PerformanceWindow,
        data_source: PerformanceDataSource,
    ) -> RubricHistoryResponse:
        if data_source == "live":
            return await self._get_baseline_live_history(
                organization_id=organization_id,
                criterion_key=criterion_key,
                window=window,
            )

        evaluator_map = await self._load_baseline_evaluator_map(organization_id=organization_id)
        if criterion_key not in evaluator_map:
            raise ValueError("Rubric not found")

        previous_start = window.start - (window.end - window.start)
        records = await self._load_baseline_run_scores(
            organization_id=organization_id,
            start=previous_start,
            end=window.end,
        )
        points = self._build_baseline_trend_points(
            records=records,
            evaluator_map=evaluator_map,
            start=window.start,
            end=window.end,
            granularity=window.granularity,
        )
        current_avg, _, _ = self._build_baseline_window_metrics(
            records=records,
            evaluator_map=evaluator_map,
            start=window.start,
            end=window.end,
        ).get(criterion_key, (None, 0, None))
        previous_avg, _, _ = self._build_baseline_window_metrics(
            records=records,
            evaluator_map=evaluator_map,
            start=previous_start,
            end=window.start,
        ).get(criterion_key, (None, 0, None))

        delta = None
        if current_avg is not None and previous_avg is not None:
            delta = round(current_avg - previous_avg, 2)

        return RubricHistoryResponse(
            organization_id=organization_id,
            criterion_key=criterion_key,
            range=window,
            points=points.get(criterion_key, []),
            summary={
                "current_avg": current_avg,
                "previous_avg": previous_avg,
                "delta": delta,
            },
        )

    async def _load_baseline_evaluator_map(self, *, organization_id: str) -> dict[str, str]:
        result = await self.session.execute(
            select(EvalRun.metrics).where(
                EvalRun.organization_id == organization_id,
                EvalRun.status == "completed",
                EvalRun.metrics.is_not(None),
            )
        )
        evaluator_names: set[str] = set()
        for metrics in result.scalars().all():
            evaluator_names.update(self._extract_baseline_score_map(metrics).keys())
        return self._build_baseline_key_map(sorted(evaluator_names))

    async def _load_baseline_run_scores(
        self,
        *,
        organization_id: str,
        start: datetime,
        end: datetime,
    ) -> list[dict[str, Any]]:
        result = await self.session.execute(
            select(EvalRun.created_at, EvalRun.metrics).where(
                EvalRun.organization_id == organization_id,
                EvalRun.status == "completed",
                EvalRun.metrics.is_not(None),
                EvalRun.created_at >= start,
                EvalRun.created_at < end,
            )
        )
        records: list[dict[str, Any]] = []
        for created_at, metrics in result.all():
            if created_at is None:
                continue
            score_map = self._extract_baseline_score_map(metrics)
            if not score_map:
                continue
            records.append(
                {
                    "created_at": self.ensure_aware(created_at),
                    "scores": score_map,
                }
            )
        return records

    async def _load_baseline_live_evaluator_names(self, *, organization_id: str) -> list[str]:
        result = await self.session.execute(
            select(BaselineScoreAggregate.evaluator_name)
            .where(
                BaselineScoreAggregate.organization_id == organization_id,
                BaselineScoreAggregate.data_source == "live",
            )
            .group_by(BaselineScoreAggregate.evaluator_name)
            .order_by(BaselineScoreAggregate.evaluator_name.asc())
        )
        return [name for name in result.scalars().all() if name]

    async def _query_baseline_live_trend_points(
        self,
        *,
        organization_id: str,
        evaluator_names: list[str],
        start: datetime,
        end: datetime,
        granularity: str,
    ) -> dict[str, list[ScorePoint]]:
        if not evaluator_names:
            return {}

        result = await self.session.execute(
            select(
                BaselineScoreAggregate.evaluator_name,
                BaselineScoreAggregate.bucket_start,
                func.sum(
                    BaselineScoreAggregate.avg_score * BaselineScoreAggregate.sample_count
                ).label("weighted_score"),
                func.sum(BaselineScoreAggregate.sample_count).label("sample_count"),
            )
            .where(
                BaselineScoreAggregate.organization_id == organization_id,
                BaselineScoreAggregate.data_source == "live",
                BaselineScoreAggregate.evaluator_name.in_(evaluator_names),
                BaselineScoreAggregate.bucket_granularity == granularity,
                BaselineScoreAggregate.bucket_start >= start,
                BaselineScoreAggregate.bucket_start < end,
            )
            .group_by(
                BaselineScoreAggregate.evaluator_name,
                BaselineScoreAggregate.bucket_start,
            )
            .order_by(BaselineScoreAggregate.bucket_start.asc())
        )
        grouped: dict[str, list[ScorePoint]] = {}
        for evaluator_name, bucket_start, weighted_score, sample_count in result.all():
            count = int(sample_count or 0)
            avg_score = round(float(weighted_score) / count, 2) if count else 0.0
            grouped.setdefault(evaluator_name, []).append(
                ScorePoint(
                    ts=bucket_start,
                    avg_score=avg_score,
                    sample_count=count,
                )
            )
        return grouped

    async def _query_baseline_live_window_metrics(
        self,
        *,
        organization_id: str,
        evaluator_names: list[str],
        start: datetime,
        end: datetime,
        granularity: str,
    ) -> dict[str, tuple[float | None, int, datetime | None]]:
        if not evaluator_names:
            return {}

        result = await self.session.execute(
            select(
                BaselineScoreAggregate.evaluator_name,
                func.sum(
                    BaselineScoreAggregate.avg_score * BaselineScoreAggregate.sample_count
                ).label("weighted_score"),
                func.sum(BaselineScoreAggregate.sample_count).label("sample_count"),
                func.max(BaselineScoreAggregate.last_scored_at).label("last_scored_at"),
            )
            .where(
                BaselineScoreAggregate.organization_id == organization_id,
                BaselineScoreAggregate.data_source == "live",
                BaselineScoreAggregate.evaluator_name.in_(evaluator_names),
                BaselineScoreAggregate.bucket_granularity == granularity,
                BaselineScoreAggregate.bucket_start >= start,
                BaselineScoreAggregate.bucket_start < end,
            )
            .group_by(BaselineScoreAggregate.evaluator_name)
        )
        metrics: dict[str, tuple[float | None, int, datetime | None]] = {}
        for evaluator_name, weighted_score, sample_count, last_scored_at in result.all():
            count = int(sample_count or 0)
            avg_score = round(float(weighted_score) / count, 2) if count else None
            metrics[evaluator_name] = (avg_score, count, last_scored_at)
        return metrics

    async def _get_baseline_live_overview(
        self,
        *,
        organization_id: str,
        window: PerformanceWindow,
    ) -> PerformanceOverviewResponse:
        evaluator_names = await self._load_baseline_live_evaluator_names(organization_id=organization_id)
        evaluator_map = self._build_baseline_key_map(evaluator_names)
        ordered_names = list(evaluator_map.values())

        seven_day_end = datetime.now(timezone.utc)
        seven_day_start = seven_day_end - timedelta(days=7)
        trend_points = await self._query_baseline_live_trend_points(
            organization_id=organization_id,
            evaluator_names=ordered_names,
            start=window.start,
            end=window.end,
            granularity=window.granularity,
        )
        window_metrics = await self._query_baseline_live_window_metrics(
            organization_id=organization_id,
            evaluator_names=ordered_names,
            start=window.start,
            end=window.end,
            granularity=window.granularity,
        )
        seven_day_metrics = await self._query_baseline_live_window_metrics(
            organization_id=organization_id,
            evaluator_names=ordered_names,
            start=seven_day_start,
            end=seven_day_end,
            granularity="day",
        )

        trend_series: list[RubricTrendSeries] = []
        rubrics: list[RubricOverviewItem] = []
        for criterion_key, evaluator_name in evaluator_map.items():
            if evaluator_name not in trend_points and evaluator_name not in window_metrics and evaluator_name not in seven_day_metrics:
                continue

            score_window, sample_count, last_modified_at = window_metrics.get(evaluator_name, (None, 0, None))
            score_7d, sample_count_7d, seven_day_modified_at = seven_day_metrics.get(evaluator_name, (None, 0, None))
            trend_series.append(
                RubricTrendSeries(
                    key=criterion_key,
                    name=evaluator_name,
                    status="active",
                    points=trend_points.get(evaluator_name, []),
                )
            )
            rubrics.append(
                RubricOverviewItem(
                    criterion_key=criterion_key,
                    name=evaluator_name,
                    description="Read-only Langfuse baseline evaluator",
                    status="active",
                    score_window=score_window,
                    score_7d=score_7d,
                    sample_count=sample_count,
                    sample_count_7d=sample_count_7d,
                    last_modified_at=last_modified_at or seven_day_modified_at,
                    set_id="baseline_live",
                    active_version_id=None,
                    version_id=criterion_key,
                )
            )

        return PerformanceOverviewResponse(
            organization_id=organization_id,
            eval_set_name="Baseline Evaluators",
            range=window,
            trend_series=trend_series,
            rubrics=rubrics,
        )

    async def _get_baseline_live_history(
        self,
        *,
        organization_id: str,
        criterion_key: str,
        window: PerformanceWindow,
    ) -> RubricHistoryResponse:
        evaluator_names = await self._load_baseline_live_evaluator_names(organization_id=organization_id)
        evaluator_map = self._build_baseline_key_map(evaluator_names)
        evaluator_name = evaluator_map.get(criterion_key)
        if evaluator_name is None:
            raise ValueError("Rubric not found")

        points = await self._query_baseline_live_trend_points(
            organization_id=organization_id,
            evaluator_names=[evaluator_name],
            start=window.start,
            end=window.end,
            granularity=window.granularity,
        )
        current_avg, _, _ = (
            await self._query_baseline_live_window_metrics(
                organization_id=organization_id,
                evaluator_names=[evaluator_name],
                start=window.start,
                end=window.end,
                granularity=window.granularity,
            )
        ).get(evaluator_name, (None, 0, None))

        previous_start = window.start - (window.end - window.start)
        previous_avg, _, _ = (
            await self._query_baseline_live_window_metrics(
                organization_id=organization_id,
                evaluator_names=[evaluator_name],
                start=previous_start,
                end=window.start,
                granularity=window.granularity,
            )
        ).get(evaluator_name, (None, 0, None))

        delta = None
        if current_avg is not None and previous_avg is not None:
            delta = round(current_avg - previous_avg, 2)

        return RubricHistoryResponse(
            organization_id=organization_id,
            criterion_key=criterion_key,
            range=window,
            points=points.get(evaluator_name, []),
            summary={
                "current_avg": current_avg,
                "previous_avg": previous_avg,
                "delta": delta,
            },
        )

    def _build_baseline_trend_points(
        self,
        *,
        records: list[dict[str, Any]],
        evaluator_map: dict[str, str],
        start: datetime,
        end: datetime,
        granularity: str,
    ) -> dict[str, list[ScorePoint]]:
        name_to_key = {name: key for key, name in evaluator_map.items()}
        grouped: dict[str, dict[datetime, list[float]]] = defaultdict(lambda: defaultdict(list))
        for record in records:
            created_at = record["created_at"]
            if created_at < start or created_at >= end:
                continue
            bucket_start = self.truncate_bucket(created_at, granularity)
            for evaluator_name, score in record["scores"].items():
                criterion_key = name_to_key.get(evaluator_name)
                if criterion_key is None:
                    continue
                grouped[criterion_key][bucket_start].append(float(score))

        trend_points: dict[str, list[ScorePoint]] = {}
        for criterion_key, bucket_map in grouped.items():
            trend_points[criterion_key] = [
                ScorePoint(
                    ts=bucket_start,
                    avg_score=round(sum(values) / len(values), 2),
                    sample_count=len(values),
                )
                for bucket_start, values in sorted(bucket_map.items())
            ]
        return trend_points

    def _build_baseline_window_metrics(
        self,
        *,
        records: list[dict[str, Any]],
        evaluator_map: dict[str, str],
        start: datetime,
        end: datetime,
    ) -> dict[str, tuple[float | None, int, datetime | None]]:
        name_to_key = {name: key for key, name in evaluator_map.items()}
        grouped: dict[str, list[float]] = defaultdict(list)
        last_seen: dict[str, datetime] = {}
        for record in records:
            created_at = record["created_at"]
            if created_at < start or created_at >= end:
                continue
            for evaluator_name, score in record["scores"].items():
                criterion_key = name_to_key.get(evaluator_name)
                if criterion_key is None:
                    continue
                grouped[criterion_key].append(float(score))
                previous_seen = last_seen.get(criterion_key)
                if previous_seen is None or created_at > previous_seen:
                    last_seen[criterion_key] = created_at

        metrics: dict[str, tuple[float | None, int, datetime | None]] = {}
        for criterion_key, values in grouped.items():
            metrics[criterion_key] = (
                round(sum(values) / len(values), 2) if values else None,
                len(values),
                last_seen.get(criterion_key),
            )
        return metrics

    @staticmethod
    def _extract_baseline_score_map(metrics: Any) -> dict[str, float]:
        if not isinstance(metrics, dict):
            return {}

        score_averages = metrics.get("score_averages")
        if isinstance(score_averages, dict):
            extracted: dict[str, float] = {}
            for name, value in score_averages.items():
                try:
                    if value is not None:
                        extracted[str(name)] = float(value)
                except (TypeError, ValueError):
                    continue
            if extracted:
                return extracted

        evaluators = metrics.get("evaluators")
        if not isinstance(evaluators, dict):
            return {}

        extracted = {}
        for name, evaluator_metrics in evaluators.items():
            if not isinstance(evaluator_metrics, dict):
                continue
            value = evaluator_metrics.get("avg_score")
            try:
                if value is not None:
                    extracted[str(name)] = float(value)
            except (TypeError, ValueError):
                continue
        return extracted

    async def _refresh_baseline_aggregates_for_keys(
        self,
        *,
        organization_id: str,
        granularity: str,
        bucket_keys: Iterable[tuple[str, str, str, datetime]],
    ) -> None:
        bucket_keys = list(bucket_keys)
        if not bucket_keys:
            return

        evaluator_names = {key[0] for key in bucket_keys}
        data_sources = {key[1] for key in bucket_keys}
        bucket_starts = [key[3] for key in bucket_keys]
        min_start = min(bucket_starts)
        max_start = max(bucket_starts)
        max_end = max_start + (timedelta(hours=1) if granularity == "hour" else timedelta(days=1))
        affected_lookup = {(key[0], key[1], key[3]) for key in bucket_keys}

        result = await self.session.execute(
            select(BaselineTraceScore).where(
                BaselineTraceScore.organization_id == organization_id,
                BaselineTraceScore.evaluator_name.in_(evaluator_names),
                BaselineTraceScore.data_source.in_(data_sources),
                BaselineTraceScore.trace_created_at >= min_start,
                BaselineTraceScore.trace_created_at < max_end,
            )
        )
        trace_scores = list(result.scalars().all())

        grouped: dict[tuple[str, str, datetime], list[BaselineTraceScore]] = {}
        for row in trace_scores:
            bucket_start = self.truncate_bucket(row.trace_created_at, granularity)
            lookup_key = (row.evaluator_name, row.data_source, bucket_start)
            if lookup_key not in affected_lookup:
                continue
            grouped.setdefault(lookup_key, []).append(row)

        existing_result = await self.session.execute(
            select(BaselineScoreAggregate).where(
                BaselineScoreAggregate.organization_id == organization_id,
                BaselineScoreAggregate.evaluator_name.in_(evaluator_names),
                BaselineScoreAggregate.data_source.in_(data_sources),
                BaselineScoreAggregate.bucket_granularity == granularity,
                BaselineScoreAggregate.bucket_start >= min_start,
                BaselineScoreAggregate.bucket_start < max_end,
            )
        )
        existing_map = {
            (row.evaluator_name, row.data_source, row.bucket_start): row
            for row in existing_result.scalars().all()
        }

        for evaluator_name, data_source, _, bucket_start in bucket_keys:
            aggregate_key = (evaluator_name, data_source, bucket_start)
            rows = grouped.get(aggregate_key, [])
            aggregate = existing_map.get(aggregate_key)
            if not rows:
                if aggregate is not None:
                    await self.session.delete(aggregate)
                continue

            score_values = [float(row.score_value) for row in rows]
            if aggregate is None:
                aggregate = BaselineScoreAggregate(
                    organization_id=organization_id,
                    evaluator_name=evaluator_name,
                    data_source=data_source,
                    bucket_start=bucket_start,
                    bucket_granularity=granularity,
                    avg_score=0.0,
                    sample_count=0,
                )
                self.session.add(aggregate)

            aggregate.evaluator_name = evaluator_name
            aggregate.data_source = data_source
            aggregate.avg_score = round(sum(score_values) / len(score_values), 2)
            aggregate.sample_count = len(score_values)
            aggregate.min_score = min(score_values)
            aggregate.max_score = max(score_values)
            aggregate.last_scored_at = max(
                row.score_created_at or row.trace_created_at for row in rows
            )

        await self.session.flush()

    @staticmethod
    def _normalize_baseline_score_event(organization_id: str, event: dict) -> dict | None:
        score_value = event.get("score_value")
        trace_id = str(event.get("trace_id") or "").strip()
        evaluator_name = str(event.get("evaluator_name") or "").strip()
        if score_value is None or not trace_id or not evaluator_name:
            return None

        trace_created_at = event.get("trace_created_at")
        if not isinstance(trace_created_at, datetime):
            raise ValueError("trace_created_at must be a datetime")

        score_created_at = event.get("score_created_at")
        if score_created_at is not None and not isinstance(score_created_at, datetime):
            raise ValueError("score_created_at must be a datetime")

        return {
            "organization_id": organization_id,
            "trace_id": trace_id,
            "evaluator_name": evaluator_name,
            "data_source": str(event.get("data_source") or "live"),
            "score_value": float(score_value),
            "reasoning": event.get("reasoning"),
            "trace_created_at": PerformanceService.ensure_aware(trace_created_at),
            "score_created_at": PerformanceService.ensure_aware(score_created_at) if score_created_at else None,
        }

    @classmethod
    def _build_baseline_key_map(cls, evaluator_names: list[str]) -> dict[str, str]:
        key_map: dict[str, str] = {}
        counts: dict[str, int] = defaultdict(int)
        for evaluator_name in evaluator_names:
            base_key = cls._normalize_baseline_key(evaluator_name)
            counts[base_key] += 1
            criterion_key = base_key if counts[base_key] == 1 else f"{base_key}_{counts[base_key]}"
            key_map[criterion_key] = evaluator_name
        return key_map

    @staticmethod
    def _normalize_baseline_key(evaluator_name: str) -> str:
        normalized = re.sub(r"[^a-z0-9]+", "_", evaluator_name.strip().lower()).strip("_")
        return normalized or "baseline_evaluator"
