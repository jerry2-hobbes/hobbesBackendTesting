from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from evals.custom_eval_service import CustomEvalService


class _FakeScalarSequence:
    def __init__(self, values):
        self._values = values

    def all(self):
        return self._values


class _FakeExecuteResult:
    def __init__(self, values):
        self._values = values

    def scalars(self):
        return _FakeScalarSequence(self._values)


class _FakeSession:
    def __init__(self, run_items):
        self._run_items = run_items
        self.flush_count = 0

    async def execute(self, _stmt):
        return _FakeExecuteResult(self._run_items)

    async def flush(self):
        self.flush_count += 1


@pytest.mark.asyncio
async def test_score_run_with_custom_evaluators_continues_when_analytics_persist_fails(
    monkeypatch,
):
    criterion = SimpleNamespace(
        key="discovery",
        name="Discovery",
        pass_threshold=70.0,
    )
    custom_set = SimpleNamespace(id="set-1", name="Demo Set")
    version = SimpleNamespace(id="version-1", model_name="gemini-2.5-flash", temperature=0.0)
    run = SimpleNamespace(
        id="run-1",
        custom_eval_set_version_id="version-1",
        completed_at=None,
        started_at=None,
        created_at=datetime(2026, 3, 12, tzinfo=timezone.utc),
    )
    run_item = SimpleNamespace(
        id="item-1",
        run_id="run-1",
        output="hello",
        input_vars={},
        scores={},
        updated_at=None,
        trace_id="trace-1",
        langfuse_trace_id=None,
        completed_at=None,
        started_at=None,
    )
    session = _FakeSession([run_item])
    service = CustomEvalService(session)

    async def fake_get_version_for_org(*, version_id: str, organization_id: str):
        assert version_id == "version-1"
        assert organization_id == "org-1"
        return custom_set, version, [criterion]

    async def fake_gather(_coroutines, *, batch_size: int):
        assert batch_size >= 1
        for coroutine in _coroutines:
            coroutine.close()
        return [
            (
                "item-1",
                "custom::discovery",
                88.0,
                "Strong discovery",
                criterion,
            )
        ]

    posted_scores = []

    class _FakeLangfuseClient:
        def score(self, **kwargs):
            posted_scores.append(kwargs)

        def flush(self):
            return None

    class _FailingPerformanceService:
        def __init__(self, _session):
            pass

        async def persist_score_events(self, *, organization_id: str, score_events: list[dict]):
            assert organization_id == "org-1"
            assert score_events
            raise RuntimeError("db write failed")

    monkeypatch.setattr(service, "get_version_for_org", fake_get_version_for_org)
    monkeypatch.setattr(service, "_gather_in_batches", fake_gather)

    import evals.performance_service as performance_service
    import evaluators.langfuse_evaluator_service as langfuse_evaluator_service

    monkeypatch.setattr(
        performance_service,
        "PerformanceService",
        _FailingPerformanceService,
    )
    monkeypatch.setattr(
        langfuse_evaluator_service,
        "_get_langfuse_client",
        lambda: _FakeLangfuseClient(),
    )

    result = await service.score_run_with_custom_evaluators(
        run=run,
        organization_id="org-1",
    )

    assert result == {"custom::discovery": [88.0]}
    assert session.flush_count == 1
    assert run_item.scores["custom::discovery"]["score"] == 88.0
    assert posted_scores
    assert posted_scores[0]["trace_id"] == "trace-1"
    assert posted_scores[0]["name"] == "custom::discovery"
