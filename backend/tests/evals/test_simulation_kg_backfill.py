from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from scripts import backfill_simulation_knowledge_gap_runs as backfill


def _batch(**overrides):
    defaults = {
        "id": uuid4(),
        "name": "workflow-test",
        "status": "workflow_complete",
        "workflow_config": {"run_knowledge_gap_analysis": True},
        "created_at": datetime(2026, 5, 16, tzinfo=timezone.utc),
        "updated_at": datetime(2026, 5, 16, tzinfo=timezone.utc),
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


@pytest.mark.asyncio
async def test_backfill_candidate_requires_kg_request(monkeypatch):
    async def fake_counts(session, batch_id):
        return 3, 3

    async def fake_existing(session, batch_id):
        return 0

    monkeypatch.setattr(backfill, "_count_eval_items", fake_counts)
    monkeypatch.setattr(backfill, "_count_existing_simulated_kg_runs", fake_existing)

    candidate = await backfill._build_candidate(
        object(),
        _batch(workflow_config={"run_knowledge_gap_analysis": False}),
        include_nonterminal=False,
    )

    assert candidate.eligible is False
    assert "did not request" in candidate.reason


@pytest.mark.asyncio
async def test_backfill_candidate_requires_trace_ids(monkeypatch):
    async def fake_counts(session, batch_id):
        return 3, 0

    async def fake_existing(session, batch_id):
        return 0

    monkeypatch.setattr(backfill, "_count_eval_items", fake_counts)
    monkeypatch.setattr(backfill, "_count_existing_simulated_kg_runs", fake_existing)

    candidate = await backfill._build_candidate(
        object(),
        _batch(),
        include_nonterminal=False,
    )

    assert candidate.eligible is False
    assert "no eval items with trace IDs" in candidate.reason


@pytest.mark.asyncio
async def test_backfill_candidate_skips_existing_simulated_run(monkeypatch):
    async def fake_counts(session, batch_id):
        return 3, 3

    async def fake_existing(session, batch_id):
        return 1

    monkeypatch.setattr(backfill, "_count_eval_items", fake_counts)
    monkeypatch.setattr(backfill, "_count_existing_simulated_kg_runs", fake_existing)

    candidate = await backfill._build_candidate(
        object(),
        _batch(),
        include_nonterminal=False,
    )

    assert candidate.eligible is False
    assert "already exists" in candidate.reason


@pytest.mark.asyncio
async def test_backfill_candidate_accepts_completed_trace_backed_batch(monkeypatch):
    async def fake_counts(session, batch_id):
        return 3, 3

    async def fake_existing(session, batch_id):
        return 0

    monkeypatch.setattr(backfill, "_count_eval_items", fake_counts)
    monkeypatch.setattr(backfill, "_count_existing_simulated_kg_runs", fake_existing)

    candidate = await backfill._build_candidate(
        object(),
        _batch(),
        include_nonterminal=False,
    )

    assert candidate.eligible is True
    assert candidate.reason == "eligible"
