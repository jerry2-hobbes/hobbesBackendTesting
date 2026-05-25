from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from evals import batch_scoring_service
from evals.batch_scoring_service import BatchScoringService, ConcurrencyConflictError
from evals.custom_eval_service import CustomEvalService
from prompt_optimizer.pipeline import PromptOptimizationPipeline
from prompt_optimizer.schemas.models import EvaluatorScore


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _FakeAsyncSession:
    def __init__(self, run):
        self._run = run
        self.added = []
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, _stmt):
        return _ScalarResult(self._run)

    def add(self, item):
        self.added.append(item)

    async def flush(self):
        return None

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


class _AsyncContextManager:
    def __init__(self, value):
        self._value = value

    async def __aenter__(self):
        return self._value

    async def __aexit__(self, exc_type, exc, tb):
        return False


def test_parse_score_reason_response_handles_ratio_format():
    score, reason = CustomEvalService._parse_score_reason_response(
        "Score: 85/100\nReason: Strong discovery coverage."
    )
    assert score == 85.0
    assert reason == "Strong discovery coverage."


def test_parse_score_reason_response_handles_leading_decimal():
    score, reason = CustomEvalService._parse_score_reason_response(
        "Score: .85\nReason: Slightly below target."
    )
    assert score == 0.85
    assert reason == "Slightly below target."


@pytest.mark.asyncio
async def test_batch_scoring_reuses_triggered_pending_run(monkeypatch):
    existing_run = SimpleNamespace(
        id="run-1",
        organization_id="org-1",
        schedule_id=None,
        trigger_type="on_demand",
        status="pending",
        active_versions_used={},
        select_criteria_keys=None,
        trace_window_start=None,
        trace_window_end=None,
        traces_fetched=7,
        traces_already_scored=3,
        traces_scored=2,
        traces_failed=1,
        scores_posted=9,
        error_message="old error",
        extra_metadata={"old": "data"},
        started_at=None,
        completed_at=None,
        created_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )
    schedule = SimpleNamespace(
        id="sched-1",
        last_run_status=None,
        active_eval_set_versions={},
        updated_by_user_id=None,
        last_run_at=None,
        first_run_at=None,
    )
    session = _FakeAsyncSession(run=existing_run)
    service = BatchScoringService(session)

    async def _fake_upsert(*_args, **_kwargs):
        return schedule

    async def _fake_guard(**_kwargs):
        return None

    async def _fake_active_versions(_self, organization_id: str):
        assert organization_id == "org-1"
        return []

    monkeypatch.setattr(service, "_upsert_schedule", _fake_upsert)
    monkeypatch.setattr(service, "_concurrency_guard", _fake_guard)
    monkeypatch.setattr(
        batch_scoring_service.CustomEvalService,
        "list_active_versions_for_org",
        _fake_active_versions,
    )

    run = await service.run_batch_scoring(
        organization_id="org-1",
        run_id="run-1",
        trigger_type="on_demand",
        select_criteria_keys=["crit-a"],
        user_id="user-1",
    )

    assert run is existing_run
    assert session.added == []
    assert existing_run.schedule_id == "sched-1"
    assert existing_run.status == "completed"
    assert existing_run.select_criteria_keys == ["crit-a"]
    assert existing_run.traces_fetched == 0
    assert existing_run.traces_already_scored == 0
    assert existing_run.traces_scored == 0
    assert existing_run.traces_failed == 0
    assert existing_run.scores_posted == 0
    assert existing_run.error_message is None
    assert existing_run.extra_metadata is None
    assert existing_run.started_at is not None
    assert existing_run.completed_at is not None
    assert schedule.last_run_status == "completed"
    assert schedule.last_run_at is not None
    assert schedule.first_run_at == schedule.last_run_at
    assert session.commits == 1


@pytest.mark.asyncio
async def test_preflight_custom_eval_scoring_uses_configured_threshold(monkeypatch):
    captured_kwargs: dict = {}

    class _FakeBatchScoringService:
        def __init__(self, _session):
            pass

        async def run_batch_scoring(self, **kwargs):
            captured_kwargs.update(kwargs)

    class _FakeTraceFetcher:
        async def get_scores_for_trace(self, trace_id: str):
            assert trace_id == "trace-1"
            return [
                EvaluatorScore(
                    evaluator_name="custom::demo::criterion",
                    score=0.55,
                    raw_score=55.0,
                ),
                EvaluatorScore(
                    evaluator_name="baseline::metric",
                    score=0.88,
                    raw_score=88.0,
                ),
            ]

    monkeypatch.setattr(
        "db.postgres.postgres_session.get_postgres_session",
        lambda: _AsyncContextManager(object()),
    )
    monkeypatch.setattr(
        "evals.batch_scoring_service.BatchScoringService",
        _FakeBatchScoringService,
    )

    pipeline = PromptOptimizationPipeline.__new__(PromptOptimizationPipeline)
    pipeline.trace_fetcher = _FakeTraceFetcher()

    callback = await pipeline._preflight_custom_eval_scoring(
        organization_id="org-1",
        score_threshold=0.5,
    )

    traces = [{"id": "trace-1"}]
    scores_by_trace: dict[str, list[EvaluatorScore]] = {
        "trace-1": [
            EvaluatorScore(
                evaluator_name="legacy::score",
                score=0.2,
                raw_score=20.0,
            )
        ],
    }

    await callback(traces, scores_by_trace)

    assert captured_kwargs["organization_id"] == "org-1"
    assert captured_kwargs["trigger_type"] == "optimizer_preflight"
    assert captured_kwargs["trace_ids"] == ["trace-1"]
    # Scores were re-fetched and updated in scores_by_trace
    assert any(
        s.evaluator_name.startswith("custom::")
        for s in scores_by_trace["trace-1"]
    )


@pytest.mark.asyncio
async def test_batch_scoring_conflict_marks_triggered_run_failed(monkeypatch):
    existing_run = SimpleNamespace(
        id="run-2",
        organization_id="org-1",
        schedule_id=None,
        trigger_type="on_demand",
        status="pending",
        active_versions_used={},
        select_criteria_keys=None,
        trace_window_start=None,
        trace_window_end=None,
        traces_fetched=0,
        traces_already_scored=0,
        traces_scored=0,
        traces_failed=0,
        scores_posted=0,
        error_message=None,
        extra_metadata=None,
        started_at=None,
        completed_at=None,
        created_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )
    schedule = SimpleNamespace(
        id="sched-2",
        last_run_status="running",
        active_eval_set_versions={},
        updated_by_user_id=None,
        last_run_at=None,
        first_run_at=None,
    )
    session = _FakeAsyncSession(run=existing_run)
    service = BatchScoringService(session)

    async def _fake_upsert(*_args, **_kwargs):
        return schedule

    async def _fake_guard(**_kwargs):
        raise ConcurrencyConflictError("already in progress")

    monkeypatch.setattr(service, "_upsert_schedule", _fake_upsert)
    monkeypatch.setattr(service, "_concurrency_guard", _fake_guard)

    run = await service.run_batch_scoring(
        organization_id="org-1",
        run_id="run-2",
        trigger_type="on_demand",
    )

    assert run is existing_run
    assert existing_run.status == "failed"
    assert "already in progress" in (existing_run.error_message or "")
    assert existing_run.completed_at is not None
    # Conflict should not overwrite the schedule as a true pipeline failure.
    assert schedule.last_run_status == "running"
    assert session.rollbacks >= 1
    assert session.commits == 1


@pytest.mark.asyncio
async def test_batch_scoring_conflict_without_existing_run_raises(monkeypatch):
    schedule = SimpleNamespace(
        id="sched-3",
        last_run_status=None,
        active_eval_set_versions={},
        updated_by_user_id=None,
        last_run_at=None,
        first_run_at=None,
    )
    session = _FakeAsyncSession(run=None)
    service = BatchScoringService(session)

    async def _fake_upsert(*_args, **_kwargs):
        return schedule

    async def _fake_guard(**_kwargs):
        raise ConcurrencyConflictError("already in progress")

    monkeypatch.setattr(service, "_upsert_schedule", _fake_upsert)
    monkeypatch.setattr(service, "_concurrency_guard", _fake_guard)

    with pytest.raises(ConcurrencyConflictError):
        await service.run_batch_scoring(
            organization_id="org-1",
            trigger_type="on_demand",
        )


@pytest.mark.asyncio
async def test_batch_scoring_trace_id_run_does_not_advance_watermark(monkeypatch):
    watermark = datetime.now(timezone.utc) - timedelta(hours=2)
    first_run = datetime.now(timezone.utc) - timedelta(days=1)
    schedule = SimpleNamespace(
        id="sched-watermark",
        last_run_status=None,
        active_eval_set_versions={},
        updated_by_user_id=None,
        last_run_at=watermark,
        first_run_at=first_run,
    )
    session = _FakeAsyncSession(run=None)
    service = BatchScoringService(session)

    async def _fake_upsert(*_args, **_kwargs):
        return schedule

    async def _fake_guard(**_kwargs):
        return None

    async def _fake_active_versions(_self, organization_id: str):
        assert organization_id == "org-1"
        return []

    monkeypatch.setattr(service, "_upsert_schedule", _fake_upsert)
    monkeypatch.setattr(service, "_concurrency_guard", _fake_guard)
    monkeypatch.setattr(
        batch_scoring_service.CustomEvalService,
        "list_active_versions_for_org",
        _fake_active_versions,
    )

    run = await service.run_batch_scoring(
        organization_id="org-1",
        trigger_type="on_demand",
        trace_ids=["trace-1"],
    )

    assert run.status == "completed"
    assert schedule.last_run_status == "completed"
    assert schedule.last_run_at == watermark
    assert schedule.first_run_at == first_run


@pytest.mark.asyncio
async def test_fetch_traces_by_ids_retries_on_timeout(monkeypatch):
    attempts = {"count": 0}

    class _TraceApi:
        def get(self, trace_id: str, request_options=None):
            attempts["count"] += 1
            if attempts["count"] < 3:
                raise TimeoutError("read operation timed out")
            return SimpleNamespace(
                id=trace_id,
                name="demo",
                input={"foo": "bar"},
                output="hello",
                metadata={"organization_id": "org-1"},
                tags=[],
            )

    class _FakeClient:
        api = SimpleNamespace(trace=_TraceApi())

    session = _FakeAsyncSession(run=None)
    service = BatchScoringService(session)

    monkeypatch.setattr(
        "evaluators.langfuse_evaluator_service._get_langfuse_client",
        lambda: _FakeClient(),
    )
    monkeypatch.setenv("BATCH_SCORING_TRACE_GET_MAX_RETRIES", "3")
    monkeypatch.setenv("BATCH_SCORING_TRACE_GET_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("BATCH_SCORING_RETRY_BASE_DELAY_SECONDS", "0")

    traces, failed_trace_ids = await service._fetch_traces_by_ids(["trace-1"])

    assert attempts["count"] == 3
    assert len(traces) == 1
    assert traces[0]["id"] == "trace-1"
    assert traces[0]["output"] == "hello"
    assert failed_trace_ids == []


@pytest.mark.asyncio
async def test_fetch_traces_by_ids_collects_failed_ids(monkeypatch):
    class _TraceApi:
        def get(self, trace_id: str, request_options=None):
            if trace_id == "trace-fail":
                raise TimeoutError("read operation timed out")
            return SimpleNamespace(
                id=trace_id,
                name="demo",
                input={"foo": "bar"},
                output="hello",
                metadata={"organization_id": "org-1"},
                tags=[],
            )

    class _FakeClient:
        api = SimpleNamespace(trace=_TraceApi())

    session = _FakeAsyncSession(run=None)
    service = BatchScoringService(session)

    monkeypatch.setattr(
        "evaluators.langfuse_evaluator_service._get_langfuse_client",
        lambda: _FakeClient(),
    )
    monkeypatch.setenv("BATCH_SCORING_TRACE_GET_MAX_RETRIES", "1")
    monkeypatch.setenv("BATCH_SCORING_RETRY_BASE_DELAY_SECONDS", "0")

    traces, failed_trace_ids = await service._fetch_traces_by_ids(
        ["trace-ok", "trace-fail"]
    )

    assert [t["id"] for t in traces] == ["trace-ok"]
    assert failed_trace_ids == ["trace-fail"]


@pytest.mark.asyncio
async def test_fetch_traces_adds_fetch_failure_metadata_for_trace_ids(monkeypatch):
    session = _FakeAsyncSession(run=None)
    service = BatchScoringService(session)
    schedule = SimpleNamespace(last_run_at=None)
    run = SimpleNamespace(
        trace_window_start=None,
        trace_window_end=None,
        extra_metadata={"phase": "fetching_traces"},
    )

    async def _fake_fetch_by_ids(_trace_ids):
        return [{"id": "trace-ok"}], ["trace-fail-1", "trace-fail-2"]

    monkeypatch.setattr(service, "_fetch_traces_by_ids", _fake_fetch_by_ids)

    traces = await service._fetch_traces(
        organization_id="org-1",
        trigger_type="on_demand",
        schedule=schedule,
        trace_ids=["trace-ok", "trace-fail-1", "trace-fail-2"],
        max_traces=3,
        now=datetime.now(timezone.utc),
        run=run,
    )

    assert [t["id"] for t in traces] == ["trace-ok"]
    assert run.extra_metadata["trace_ids"] == [
        "trace-ok",
        "trace-fail-1",
        "trace-fail-2",
    ]
    assert run.extra_metadata["trace_ids_requested_count"] == 3
    assert run.extra_metadata["trace_fetch_failed_ids"] == [
        "trace-fail-1",
        "trace-fail-2",
    ]
    assert run.extra_metadata["trace_fetch_failed_count"] == 2
    assert run.extra_metadata["trace_fetch_succeeded_count"] == 1


@pytest.mark.asyncio
async def test_fetch_traces_times_out_with_small_global_timeout(monkeypatch):
    class _SlowTraceFetcher:
        async def fetch_traces(self, **_kwargs):
            await asyncio.sleep(1.2)
            return [{"id": "trace-1"}]

    session = _FakeAsyncSession(run=None)
    service = BatchScoringService(session)
    schedule = SimpleNamespace(last_run_at=None)
    run = SimpleNamespace(
        trace_window_start=None,
        trace_window_end=None,
        extra_metadata=None,
    )

    monkeypatch.setattr(
        "prompt_optimizer.services.trace_fetcher.TraceFetcher",
        _SlowTraceFetcher,
    )
    monkeypatch.setenv("BATCH_SCORING_TRACE_FETCH_TIMEOUT_SECONDS", "1")
    monkeypatch.setenv("BATCH_SCORING_TRACE_FETCH_MAX_RETRIES", "1")
    monkeypatch.setenv("BATCH_SCORING_RETRY_BASE_DELAY_SECONDS", "0")

    with pytest.raises(TimeoutError):
        await service._fetch_traces(
            organization_id="org-1",
            trigger_type="on_demand",
            schedule=schedule,
            trace_ids=None,
            max_traces=1,
            now=datetime.now(timezone.utc),
            run=run,
        )


@pytest.mark.asyncio
async def test_batch_scoring_reapplies_run_fields_after_phase_state_loss(monkeypatch):
    schedule = SimpleNamespace(
        id="sched-phase",
        last_run_status=None,
        active_eval_set_versions={},
        updated_by_user_id=None,
        last_run_at=None,
        first_run_at=None,
    )
    session = _FakeAsyncSession(run=None)
    service = BatchScoringService(session)
    fake_set = SimpleNamespace(id="set-1", name="Demo Set")
    fake_version = SimpleNamespace(id="ver-1")
    trace_window: dict[str, datetime] = {}

    async def _fake_upsert(*_args, **_kwargs):
        return schedule

    async def _fake_guard(**_kwargs):
        return None

    async def _fake_active_versions(_self, organization_id: str):
        assert organization_id == "org-1"
        return [(fake_set, fake_version)]

    async def _fake_fetch_traces(**kwargs):
        run = kwargs["run"]
        now = kwargs["now"]
        trace_window["start"] = now - timedelta(hours=1)
        trace_window["end"] = now
        run.trace_window_start = trace_window["start"]
        run.trace_window_end = trace_window["end"]
        return [{"id": "trace-1", "input": {}, "output": "hello"}]

    async def _fake_set_run_phase(**kwargs):
        # Simulate state loss after a failed phase commit+rollback.
        if kwargs.get("phase") == "scoring_traces":
            run = kwargs["run"]
            run.trace_window_start = None
            run.trace_window_end = None
            run.traces_fetched = 0

    async def _fake_expected(_active_pairs, _eval_service, _select_criteria_keys=None):
        return set()

    async def _fake_filter(traces, _expected):
        return traces, 0

    async def _fake_score_and_post(**_kwargs):
        return 1, 0, 0, []

    monkeypatch.setattr(service, "_upsert_schedule", _fake_upsert)
    monkeypatch.setattr(service, "_concurrency_guard", _fake_guard)
    monkeypatch.setattr(service, "_fetch_traces", _fake_fetch_traces)
    monkeypatch.setattr(service, "_set_run_phase", _fake_set_run_phase)
    monkeypatch.setattr(service, "_get_expected_score_names_full", _fake_expected)
    monkeypatch.setattr(service, "_filter_unscored_traces", _fake_filter)
    monkeypatch.setattr(service, "_score_and_post", _fake_score_and_post)
    monkeypatch.setattr(
        batch_scoring_service.CustomEvalService,
        "list_active_versions_for_org",
        _fake_active_versions,
    )

    run = await service.run_batch_scoring(
        organization_id="org-1",
        trigger_type="on_demand",
    )

    assert run.status == "completed"
    assert run.traces_fetched == 1
    assert run.trace_window_start == trace_window["start"]
    assert run.trace_window_end == trace_window["end"]
