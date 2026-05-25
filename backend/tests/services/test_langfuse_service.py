from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from services import langfuse_service


@pytest.mark.asyncio
async def test_trace_end_persists_baseline_scores_without_enqueuing_configs(
    monkeypatch,
):
    monkeypatch.setenv("EVAL_AUTO_SCORE_ON_TRACE_END", "true")
    monkeypatch.setenv("CUSTOM_EVAL_AUTO_SCORE_ON_TRACE_END", "false")

    persist_calls = []

    async def fake_to_thread(func, /, *args, **kwargs):
        return func(*args, **kwargs)

    async def fake_persist(**kwargs):
        persist_calls.append(kwargs)

    monkeypatch.setattr(langfuse_service.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(
        langfuse_service,
        "_resolve_trace_created_at",
        lambda _trace_id: datetime(2026, 3, 12, tzinfo=timezone.utc),
    )
    monkeypatch.setattr(
        langfuse_service,
        "_persist_live_baseline_scores",
        fake_persist,
    )
    monkeypatch.setattr(
        langfuse_service,
        "_schedule_live_baseline_reconciliations",
        lambda **_kwargs: None,
    )

    await langfuse_service._run_trace_end_background_scoring(
        trace_id="trace-1",
        organization_id="org-1",
        transcript_text="hello",
        input_vars={},
    )

    assert len(persist_calls) == 1
    assert persist_calls[0]["trace_id"] == "trace-1"
    assert persist_calls[0]["organization_id"] == "org-1"
    assert persist_calls[0]["expected_scores"] == 0


@pytest.mark.asyncio
async def test_persist_live_baseline_scores_fetches_scores_via_to_thread(monkeypatch):
    monkeypatch.setenv("LIVE_BASELINE_SCORE_POLL_TIMEOUT_SECONDS", "10")
    monkeypatch.setenv("LIVE_BASELINE_SCORE_POLL_INTERVAL_SECONDS", "1")
    monkeypatch.setenv("LIVE_BASELINE_SCORE_SETTLE_SECONDS", "2")

    to_thread_calls = []

    async def fake_to_thread(func, /, *args, **kwargs):
        to_thread_calls.append(func)
        return func(*args, **kwargs)

    async def fake_sleep(_seconds):
        return None

    class _FakeSession:
        async def commit(self):
            return None

    class _FakeSessionContext:
        async def __aenter__(self):
            return _FakeSession()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    persist_calls = []

    class _FakePerformanceService:
        def __init__(self, session):
            self.session = session

        async def persist_baseline_score_events(self, *, organization_id: str, score_events: list[dict]):
            persist_calls.append((organization_id, score_events))

    monkeypatch.setattr(langfuse_service.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(langfuse_service.asyncio, "sleep", fake_sleep)

    import db.postgres.postgres_session as postgres_session
    import evals.performance_service as performance_service
    import evaluators.langfuse_evaluator_service as evaluator_service

    monkeypatch.setattr(
        postgres_session,
        "get_postgres_session",
        lambda: _FakeSessionContext(),
    )
    monkeypatch.setattr(
        performance_service,
        "PerformanceService",
        _FakePerformanceService,
    )

    def fake_get_trace_scores(_trace_id: str):
        return [
            {
                "name": "Discovery Quality",
                "value": 0.8,
                "comment": "good",
                "source": "EVAL",
                "created_at": "2026-03-12T00:00:00Z",
            },
            {
                "name": "Voice Delivery",
                "value": 0.9,
                "comment": "great",
                "source": "EVAL",
                "created_at": "2026-03-12T00:00:01Z",
            },
        ]

    monkeypatch.setattr(
        evaluator_service,
        "get_trace_scores",
        fake_get_trace_scores,
    )

    await langfuse_service._persist_live_baseline_scores(
        trace_id="trace-1",
        organization_id="org-1",
        expected_scores=2,
        trace_created_at=datetime(2026, 3, 12, tzinfo=timezone.utc),
    )

    assert fake_get_trace_scores in to_thread_calls
    assert len(persist_calls) == 1
    assert persist_calls[0][0] == "org-1"
    assert len(persist_calls[0][1]) == 2


@pytest.mark.asyncio
async def test_persist_live_baseline_scores_stops_after_idle_timeout(monkeypatch):
    monkeypatch.setenv("LIVE_BASELINE_SCORE_POLL_TIMEOUT_SECONDS", "20")
    monkeypatch.setenv("LIVE_BASELINE_SCORE_POLL_INTERVAL_SECONDS", "1")
    monkeypatch.setenv("LIVE_BASELINE_SCORE_SETTLE_SECONDS", "2")
    monkeypatch.setenv("LIVE_BASELINE_SCORE_IDLE_TIMEOUT_SECONDS", "3")

    to_thread_calls = []
    sleep_calls = []

    async def fake_to_thread(func, /, *args, **kwargs):
        to_thread_calls.append(func)
        return func(*args, **kwargs)

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)
        return None

    class _FakeSession:
        async def commit(self):
            return None

    class _FakeSessionContext:
        async def __aenter__(self):
            return _FakeSession()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _FakeClock:
        def __init__(self):
            self.current = 0.0

        def time(self):
            value = self.current
            self.current += 1.0
            return value

    persist_calls = []

    class _FakePerformanceService:
        def __init__(self, session):
            self.session = session

        async def persist_baseline_score_events(self, *, organization_id: str, score_events: list[dict]):
            persist_calls.append((organization_id, score_events))

    monkeypatch.setattr(langfuse_service.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(langfuse_service.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(langfuse_service.time, "time", _FakeClock().time)

    import db.postgres.postgres_session as postgres_session
    import evals.performance_service as performance_service
    import evaluators.langfuse_evaluator_service as evaluator_service

    monkeypatch.setattr(
        postgres_session,
        "get_postgres_session",
        lambda: _FakeSessionContext(),
    )
    monkeypatch.setattr(
        performance_service,
        "PerformanceService",
        _FakePerformanceService,
    )
    monkeypatch.setattr(
        evaluator_service,
        "get_trace_scores",
        lambda _trace_id: [],
    )

    await langfuse_service._persist_live_baseline_scores(
        trace_id="trace-1",
        organization_id="org-1",
        expected_scores=0,
        trace_created_at=datetime(2026, 3, 12, tzinfo=timezone.utc),
    )

    assert len(to_thread_calls) >= 1
    assert persist_calls == []
    assert sleep_calls


def test_get_live_baseline_reconciliation_delays_parses_env(monkeypatch):
    monkeypatch.setenv(
        "LIVE_BASELINE_RECONCILIATION_DELAYS_SECONDS",
        "600, 120, invalid, 120, 0, -5",
    )

    assert langfuse_service._get_live_baseline_reconciliation_delays() == [120, 600]


@pytest.mark.asyncio
async def test_upsert_org_sales_agent_prompt_snapshot_clears_prompt_cache(monkeypatch):
    create_calls = []
    cleared = {"count": 0}

    class _FakeLangfuse:
        def create_prompt(self, **kwargs):
            create_calls.append(kwargs)

        def clear_prompt_cache(self):
            cleared["count"] += 1

    async def fake_to_thread(func, /, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(langfuse_service, "_get_langfuse", lambda: _FakeLangfuse())
    monkeypatch.setattr(langfuse_service.asyncio, "to_thread", fake_to_thread)

    synced = await langfuse_service.upsert_org_sales_agent_prompt_snapshot(
        organization_id="org-123",
        prompt_text="PROMPT",
        company_name="Acme",
        label="production",
    )

    assert synced is True
    assert len(create_calls) == 1
    assert cleared["count"] == 1


@pytest.mark.asyncio
async def test_upsert_org_snapshot_disables_inline_summary_generation(monkeypatch):
    metadata_calls = []

    class _FakeLangfuse:
        def create_prompt(self, **kwargs):
            return SimpleNamespace(version="12")

        def clear_prompt_cache(self):
            return None

    async def fake_to_thread(func, /, *args, **kwargs):
        return func(*args, **kwargs)

    class _FakeMetadataService:
        async def upsert_metadata(self, **kwargs):
            metadata_calls.append(kwargs)
            return None

    monkeypatch.setattr(langfuse_service, "_get_langfuse", lambda: _FakeLangfuse())
    monkeypatch.setattr(langfuse_service.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(
        "services.prompt_version_metadata_service.PromptVersionMetadataService",
        lambda: _FakeMetadataService(),
    )

    synced = await langfuse_service.upsert_org_sales_agent_prompt_snapshot(
        organization_id="org-123",
        prompt_text="PROMPT",
        company_name="Acme",
        label="production",
    )

    assert synced is True
    assert len(metadata_calls) == 1
    assert metadata_calls[0]["generate_missing_summaries"] is False


@pytest.mark.asyncio
async def test_reconcile_live_baseline_scores_after_delay_runs_persist(monkeypatch):
    sleep_calls = []
    persist_calls = []

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)
        return None

    async def fake_persist(**kwargs):
        persist_calls.append(kwargs)

    monkeypatch.setattr(langfuse_service.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(
        langfuse_service,
        "_persist_live_baseline_scores",
        fake_persist,
    )

    await langfuse_service._reconcile_live_baseline_scores_after_delay(
        trace_id="trace-1",
        organization_id="org-1",
        trace_created_at=datetime(2026, 3, 12, tzinfo=timezone.utc),
        delay_seconds=120,
    )

    assert sleep_calls == [120]
    assert len(persist_calls) == 1
    assert persist_calls[0]["trace_id"] == "trace-1"
    assert persist_calls[0]["expected_scores"] == 0


@pytest.mark.asyncio
async def test_trace_end_persists_custom_scores_when_langfuse_has_no_create_score(
    monkeypatch,
):
    monkeypatch.setenv("EVAL_AUTO_SCORE_ON_TRACE_END", "false")
    monkeypatch.setenv("CUSTOM_EVAL_AUTO_SCORE_ON_TRACE_END", "true")

    async def fake_to_thread(func, /, *args, **kwargs):
        return func(*args, **kwargs)

    class _FakeSession:
        pass

    class _FakeSessionContext:
        async def __aenter__(self):
            return _FakeSession()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _FakeCustomEvalService:
        def __init__(self, _session):
            pass

        async def evaluate_trace_with_active_evaluators(
            self,
            *,
            organization_id: str,
            output_text: str,
            input_vars: dict,
        ):
            assert organization_id == "org-1"
            assert output_text == "hello"
            assert input_vars == {}
            return [
                {
                    "score_name": "custom::discovery",
                    "score_value": 88.0,
                    "reasoning": "solid",
                    "criterion_key": "discovery",
                    "criterion_name": "Discovery",
                    "custom_eval_set_id": "set-1",
                    "custom_eval_set_version_id": "version-1",
                    "pass_threshold": 70.0,
                }
            ]

    persist_calls = []

    async def fake_persist_custom_scores(**kwargs):
        persist_calls.append(kwargs)

    monkeypatch.setattr(langfuse_service.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(
        langfuse_service,
        "_resolve_trace_created_at",
        lambda _trace_id: datetime(2026, 3, 12, tzinfo=timezone.utc),
    )
    monkeypatch.setattr(
        langfuse_service,
        "_persist_live_custom_scores",
        fake_persist_custom_scores,
    )
    monkeypatch.setattr(
        langfuse_service,
        "_get_langfuse",
        lambda: object(),
    )
    monkeypatch.setattr(
        langfuse_service,
        "_schedule_live_baseline_reconciliations",
        lambda **_kwargs: None,
    )

    import db.postgres.postgres_session as postgres_session
    import evals.custom_eval_service as custom_eval_service

    monkeypatch.setattr(
        postgres_session,
        "get_postgres_session",
        lambda: _FakeSessionContext(),
    )
    monkeypatch.setattr(
        custom_eval_service,
        "CustomEvalService",
        _FakeCustomEvalService,
    )

    await langfuse_service._run_trace_end_background_scoring(
        trace_id="trace-1",
        organization_id="org-1",
        transcript_text="hello",
        input_vars={},
    )

    assert len(persist_calls) == 1
    assert persist_calls[0]["trace_id"] == "trace-1"
    assert persist_calls[0]["organization_id"] == "org-1"
    assert persist_calls[0]["trace_scores"][0]["score_name"] == "custom::discovery"


def test_schedule_live_baseline_reconciliations_schedules_configured_delays(monkeypatch):
    scheduled = []

    class _FakeTask:
        def add_done_callback(self, _callback):
            return None

    class _FakeLoop:
        def create_task(self, coroutine):
            scheduled.append(coroutine)
            coroutine.close()
            return _FakeTask()

    monkeypatch.setattr(
        langfuse_service,
        "_get_live_baseline_reconciliation_delays",
        lambda: [120, 600],
    )
    monkeypatch.setattr(
        langfuse_service.asyncio,
        "get_running_loop",
        lambda: _FakeLoop(),
    )

    langfuse_service._schedule_live_baseline_reconciliations(
        trace_id="trace-1",
        organization_id="org-1",
        should_persist_baseline_scores=True,
        trace_created_at=datetime(2026, 3, 12, tzinfo=timezone.utc),
    )

    assert len(scheduled) == 2


def test_schedule_trace_background_scoring_skips_short_traces(monkeypatch):
    scheduled = []

    class _FakeTask:
        def add_done_callback(self, _callback):
            return None

    class _FakeLoop:
        def create_task(self, coroutine):
            scheduled.append(coroutine)
            coroutine.close()
            return _FakeTask()

    monkeypatch.setattr(
        langfuse_service.asyncio,
        "get_running_loop",
        lambda: _FakeLoop(),
    )

    langfuse_service._schedule_trace_background_scoring(
        trace_id="trace-1",
        organization_id="org-1",
        transcript_text="hello",
        input_vars={
            "turn_count": 2,
            "duration_seconds": 300,
            "tags": [],
            "metadata": {},
        },
    )

    assert scheduled == []


def test_schedule_trace_background_scoring_skips_bronze_unknown_traces(monkeypatch):
    scheduled = []

    class _FakeTask:
        def add_done_callback(self, _callback):
            return None

    class _FakeLoop:
        def create_task(self, coroutine):
            scheduled.append(coroutine)
            coroutine.close()
            return _FakeTask()

    monkeypatch.setattr(
        langfuse_service.asyncio,
        "get_running_loop",
        lambda: _FakeLoop(),
    )

    langfuse_service._schedule_trace_background_scoring(
        trace_id="trace-1",
        organization_id="org-1",
        transcript_text="hello",
        input_vars={
            "turn_count": 6,
            "duration_seconds": 120,
            "tags": ["trace_quality:bronze", "qualification:unknown"],
            "metadata": {},
        },
    )

    assert scheduled == []


def test_schedule_trace_background_scoring_schedules_eligible_traces(monkeypatch):
    scheduled = []

    class _FakeTask:
        def add_done_callback(self, _callback):
            return None

    class _FakeLoop:
        def create_task(self, coroutine):
            scheduled.append(coroutine)
            coroutine.close()
            return _FakeTask()

    monkeypatch.setattr(
        langfuse_service.asyncio,
        "get_running_loop",
        lambda: _FakeLoop(),
    )

    langfuse_service._schedule_trace_background_scoring(
        trace_id="trace-1",
        organization_id="org-1",
        transcript_text="hello",
        input_vars={
            "turn_count": 6,
            "duration_seconds": 120,
            "tags": ["trace_quality:silver", "qualification:qualified"],
            "metadata": {},
        },
    )

    assert len(scheduled) == 1


def test_set_conversation_trace_tags_falls_back_to_update_current_trace():
    calls: list[list[str]] = []
    trace = SimpleNamespace(
        root_span=SimpleNamespace(),
        _langfuse=SimpleNamespace(
            update_current_trace=lambda **kwargs: calls.append(kwargs["tags"])
        ),
        session_id="session-1",
    )

    assert langfuse_service._set_conversation_trace_tags(trace, ["qualification:qualified"]) is True
    assert calls == [["qualification:qualified"]]


def test_set_conversation_trace_tags_falls_back_to_ingestion_helper(monkeypatch):
    calls: list[tuple[str, list[str]]] = []
    trace = SimpleNamespace(
        root_span=SimpleNamespace(),
        _langfuse=SimpleNamespace(
            _create_trace_tags_via_ingestion=lambda **kwargs: calls.append(
                (kwargs["trace_id"], kwargs["tags"])
            )
        ),
        session_id="session-1",
    )

    monkeypatch.setattr(
        langfuse_service,
        "_resolve_trace_id_for_conversation",
        lambda _trace: "trace-123",
    )

    assert langfuse_service._set_conversation_trace_tags(
        trace,
        ["qualification:qualified", "trace_quality:golden"],
    ) is True
    assert calls == [("trace-123", ["qualification:qualified", "trace_quality:golden"])]
