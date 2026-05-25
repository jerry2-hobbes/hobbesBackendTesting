from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from evals.performance_service import PerformanceService
from evals.performance_schemas import PerformanceWindow


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _FakeAsyncSession:
    def __init__(self, timezone_name: str = "UTC"):
        self.timezone_name = timezone_name

    async def execute(self, _stmt):
        return _ScalarResult(self.timezone_name)


@pytest.mark.asyncio
async def test_resolve_window_defaults_hour_for_today():
    service = PerformanceService(_FakeAsyncSession("America/Los_Angeles"))

    window = await service.resolve_window(
        organization_id="org-1",
        range_name="today",
        granularity=None,
    )

    assert window.granularity == "hour"
    assert window.range == "today"
    assert window.end > window.start


def test_build_change_summary_detects_prompt_update():
    previous = SimpleNamespace(
        name="Discovery Quality",
        rubric="Old rubric",
        extra_metadata={"user_description": "Old description"},
    )
    current = SimpleNamespace(
        name="Discovery Quality",
        rubric="New rubric",
        extra_metadata={"user_description": "Old description"},
    )
    version = SimpleNamespace(status="draft")

    summary = PerformanceService._build_change_summary(
        criterion=current,
        previous_criterion=previous,
        version=version,
    )

    assert summary == "Updated evaluation prompt"


def test_truncate_bucket_rounds_to_hour_and_day():
    dt = datetime(2026, 3, 10, 12, 34, 56, tzinfo=timezone.utc)

    assert PerformanceService.truncate_bucket(dt, "hour").isoformat() == "2026-03-10T12:00:00+00:00"
    assert PerformanceService.truncate_bucket(dt, "day").isoformat() == "2026-03-10T00:00:00+00:00"


def test_build_baseline_key_map_handles_collisions():
    key_map = PerformanceService._build_baseline_key_map(
        [
            "Discovery Quality Dataset",
            "Discovery Quality Dataset!",
            "Voice Delivery Quality Dataset",
        ]
    )

    assert key_map == {
        "discovery_quality_dataset": "Discovery Quality Dataset",
        "discovery_quality_dataset_2": "Discovery Quality Dataset!",
        "voice_delivery_quality_dataset": "Voice Delivery Quality Dataset",
    }


def test_extract_baseline_score_map_prefers_score_averages():
    metrics = {
        "score_averages": {
            "Discovery Quality Dataset": 91.5,
            "Invalid": None,
        },
        "evaluators": {
            "Discovery Quality Dataset": {"avg_score": 88.0},
        },
    }

    assert PerformanceService._extract_baseline_score_map(metrics) == {
        "Discovery Quality Dataset": 91.5,
    }


def test_resolve_data_source_defaults_by_source():
    assert PerformanceService._resolve_data_source(source="custom", data_source=None) == "live"
    assert PerformanceService._resolve_data_source(source="baseline", data_source=None) == "eval"
    assert PerformanceService._resolve_data_source(source="baseline", data_source="live") == "live"


@pytest.mark.asyncio
async def test_get_overview_supports_baseline_source(monkeypatch):
    service = PerformanceService(_FakeAsyncSession("UTC"))
    window = PerformanceWindow(
        start=datetime(2026, 3, 1, tzinfo=timezone.utc),
        end=datetime(2026, 3, 8, tzinfo=timezone.utc),
        granularity="day",
        range="7d",
    )
    records = [
        {
            "created_at": datetime(2026, 3, 2, 4, tzinfo=timezone.utc),
            "scores": {
                "Discovery Quality Dataset": 80.0,
                "Voice Delivery Quality Dataset": 90.0,
            },
        },
        {
            "created_at": datetime(2026, 3, 2, 18, tzinfo=timezone.utc),
            "scores": {
                "Discovery Quality Dataset": 100.0,
            },
        },
    ]

    async def fake_resolve_window(**_kwargs):
        return window

    async def fake_load_baseline_evaluator_map(**_kwargs):
        return {
            "discovery_quality_dataset": "Discovery Quality Dataset",
            "voice_delivery_quality_dataset": "Voice Delivery Quality Dataset",
        }

    async def fake_load_baseline_run_scores(**_kwargs):
        return records

    monkeypatch.setattr(service, "resolve_window", fake_resolve_window)
    monkeypatch.setattr(service, "_load_baseline_evaluator_map", fake_load_baseline_evaluator_map)
    monkeypatch.setattr(service, "_load_baseline_run_scores", fake_load_baseline_run_scores)

    response = await service.get_overview(
        organization_id="org-1",
        range_name="7d",
        granularity="day",
        source="baseline",
    )

    assert response.eval_set_name == "Baseline Evaluators"
    assert [series.key for series in response.trend_series] == [
        "discovery_quality_dataset",
        "voice_delivery_quality_dataset",
    ]
    assert response.trend_series[0].points[0].avg_score == 90.0
    assert response.trend_series[0].points[0].sample_count == 2
    assert response.rubrics[0].set_id == "baseline"
    assert response.rubrics[0].version_id == "discovery_quality_dataset"
    assert response.rubrics[0].score_window == 90.0


@pytest.mark.asyncio
async def test_get_rubric_history_supports_baseline_source(monkeypatch):
    service = PerformanceService(_FakeAsyncSession("UTC"))
    window = PerformanceWindow(
        start=datetime(2026, 3, 4, tzinfo=timezone.utc),
        end=datetime(2026, 3, 8, tzinfo=timezone.utc),
        granularity="day",
        range="custom",
    )
    records = [
        {
            "created_at": datetime(2026, 3, 1, 10, tzinfo=timezone.utc),
            "scores": {"Discovery Quality Dataset": 60.0},
        },
        {
            "created_at": datetime(2026, 3, 5, 10, tzinfo=timezone.utc),
            "scores": {"Discovery Quality Dataset": 80.0},
        },
        {
            "created_at": datetime(2026, 3, 6, 10, tzinfo=timezone.utc),
            "scores": {"Discovery Quality Dataset": 100.0},
        },
    ]

    async def fake_resolve_window(**_kwargs):
        return window

    async def fake_load_baseline_evaluator_map(**_kwargs):
        return {
            "discovery_quality_dataset": "Discovery Quality Dataset",
        }

    async def fake_load_baseline_run_scores(**_kwargs):
        return records

    monkeypatch.setattr(service, "resolve_window", fake_resolve_window)
    monkeypatch.setattr(service, "_load_baseline_evaluator_map", fake_load_baseline_evaluator_map)
    monkeypatch.setattr(service, "_load_baseline_run_scores", fake_load_baseline_run_scores)

    response = await service.get_rubric_history(
        organization_id="org-1",
        criterion_key="discovery_quality_dataset",
        range_name="custom",
        granularity="day",
        source="baseline",
        start=window.start,
        end=window.end,
    )

    assert len(response.points) == 2
    assert response.summary == {
        "current_avg": 90.0,
        "previous_avg": 60.0,
        "delta": 30.0,
    }


@pytest.mark.asyncio
async def test_baseline_detail_and_changes_are_not_supported():
    service = PerformanceService(_FakeAsyncSession("UTC"))

    with pytest.raises(ValueError, match="Baseline evaluators do not support rubric detail"):
        await service.get_rubric_detail(
            organization_id="org-1",
            criterion_key="discovery_quality_dataset",
            source="baseline",
        )

    with pytest.raises(ValueError, match="Baseline evaluators do not support change history"):
        await service.get_rubric_changes(
            organization_id="org-1",
            criterion_key="discovery_quality_dataset",
            source="baseline",
        )
