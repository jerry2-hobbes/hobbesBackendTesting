from types import SimpleNamespace

import pytest

from evals.workflow_steps import step_poll_scores


@pytest.mark.asyncio
async def test_poll_scores_triggers_simulated_kg_when_requested(monkeypatch):
    batch = SimpleNamespace(id="batch-1", status="pending", workflow_config={})
    calls = []

    async def fake_check_cancelled(session, batch_id):
        return None

    async def fake_load_batch(session, batch_id, organization_id):
        return batch

    async def fake_mark_step_complete(session, loaded_batch, step_name):
        loaded_batch.workflow_config = {"last_completed_step": step_name}

    async def fake_poll_batch_scores_core(**kwargs):
        return {"scored_items": 2, "total_items": 2}

    async def fake_trigger(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(step_poll_scores, "check_cancelled", fake_check_cancelled)
    monkeypatch.setattr(step_poll_scores, "load_batch", fake_load_batch)
    monkeypatch.setattr(step_poll_scores, "mark_step_complete", fake_mark_step_complete)
    monkeypatch.setattr(
        "evals.batch_eval_service.poll_batch_scores_core",
        fake_poll_batch_scores_core,
    )
    monkeypatch.setattr(
        "evals.knowledge_gap_dispatch.maybe_trigger_simulation_kg_analysis",
        fake_trigger,
    )

    session = SimpleNamespace(commit=lambda: None)

    async def fake_commit():
        return None

    session.commit = fake_commit

    result = await step_poll_scores.execute(
        session=session,
        organization_id="org-1",
        batch_id="batch-1",
        config={
            "run_knowledge_gap_analysis": True,
            "max_wait_seconds": 10,
            "run_custom_evaluators": True,
        },
        user_id="user-1",
        step_data={},
    )

    assert result.status == "continue"
    assert result.step_data["score_result"] == {"scored_items": 2, "total_items": 2}
    assert len(calls) == 1
    assert calls[0]["session"] is session
    assert calls[0]["batch"] is batch
    assert calls[0]["user_id"] == "user-1"
    assert calls[0]["bypass_status_check"] is True


@pytest.mark.asyncio
async def test_poll_scores_does_not_trigger_simulated_kg_when_not_requested(monkeypatch):
    batch = SimpleNamespace(id="batch-1", status="pending", workflow_config={})
    calls = []

    async def fake_check_cancelled(session, batch_id):
        return None

    async def fake_load_batch(session, batch_id, organization_id):
        return batch

    async def fake_mark_step_complete(session, loaded_batch, step_name):
        loaded_batch.workflow_config = {"last_completed_step": step_name}

    async def fake_poll_batch_scores_core(**kwargs):
        return {"scored_items": 2, "total_items": 2}

    async def fake_trigger(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(step_poll_scores, "check_cancelled", fake_check_cancelled)
    monkeypatch.setattr(step_poll_scores, "load_batch", fake_load_batch)
    monkeypatch.setattr(step_poll_scores, "mark_step_complete", fake_mark_step_complete)
    monkeypatch.setattr(
        "evals.batch_eval_service.poll_batch_scores_core",
        fake_poll_batch_scores_core,
    )
    monkeypatch.setattr(
        "evals.knowledge_gap_dispatch.maybe_trigger_simulation_kg_analysis",
        fake_trigger,
    )

    session = SimpleNamespace()

    async def fake_commit():
        return None

    session.commit = fake_commit

    await step_poll_scores.execute(
        session=session,
        organization_id="org-1",
        batch_id="batch-1",
        config={"run_knowledge_gap_analysis": False},
        user_id="user-1",
        step_data={},
    )

    assert calls == []
