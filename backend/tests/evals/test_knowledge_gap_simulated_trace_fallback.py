from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from evals.knowledge_gap_service import KnowledgeGapService


class _FakeScalarResult:
    def scalar_one_or_none(self):
        return None


class _FakeRowsResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _FakeSession:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    async def execute(self, _stmt):
        self.calls += 1
        if self.calls == 1:
            # _fetch_traces first checks the previous simulated watermark.
            return _FakeScalarResult()
        return _FakeRowsResult(self.rows)


@pytest.mark.asyncio
async def test_simulated_trace_fetch_falls_back_to_eval_run_items(monkeypatch):
    batch_id = uuid4()
    org_id = uuid4()
    trace_id = "trace-123"
    created_at = datetime(2026, 5, 16, 2, 0, tzinfo=timezone.utc)
    item = SimpleNamespace(
        id=uuid4(),
        langfuse_trace_id=trace_id,
        trace_id=None,
        input_vars={"goal": "Evaluate API details"},
        output="User: What are the API rate limits?\nAgent: I cannot verify that.",
        created_at=created_at,
    )
    run = SimpleNamespace(
        id=uuid4(),
        organization_id=org_id,
        batch_id=batch_id,
        created_at=created_at,
    )

    class _EmptyTraceFetcher:
        async def fetch_traces(self, **_kwargs):
            return []

    monkeypatch.setattr(
        "prompt_optimizer.services.trace_fetcher.TraceFetcher",
        lambda: _EmptyTraceFetcher(),
    )

    service = KnowledgeGapService(_FakeSession([(item, run)]))
    dry_run = SimpleNamespace(trace_window_start=None, trace_window_end=None)
    traces = await service._fetch_traces(
        organization_id=str(org_id),
        schedule=SimpleNamespace(id=None),
        max_traces=10,
        now=created_at,
        run=dry_run,
        source_type="simulated",
        source_batch_id=str(batch_id),
        trace_window_override=(created_at, created_at),
    )

    assert len(traces) == 1
    assert traces[0]["id"] == trace_id
    assert traces[0]["output"] == item.output
    assert traces[0]["metadata"]["batch_id"] == str(batch_id)
    assert traces[0]["metadata"]["eval_run_item_id"] == str(item.id)
