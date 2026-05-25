from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from evals.optimization_workflow_service import run_workflow
from evals.workflow_steps import step_live_traces, step_optimize, step_post_review


class _CapturedOptimizationConfig(RuntimeError):
    pass


def _capture_optimization_config(monkeypatch):
    captured: dict[str, object] = {}

    def _fake_optimization_config(**kwargs):
        captured.update(kwargs)
        raise _CapturedOptimizationConfig()

    monkeypatch.setattr(
        "prompt_optimizer.schemas.models.OptimizationConfig",
        _fake_optimization_config,
    )
    return captured


async def _noop(*_args, **_kwargs):
    return None


@pytest.mark.asyncio
async def test_run_workflow_generate_changes_forwards_requested_change_style(monkeypatch):
    captured = _capture_optimization_config(monkeypatch)
    batch = SimpleNamespace(
        id="batch-1",
        status="pending",
        workflow_config={},
        optimization_run_id="run-1",
    )
    session = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: batch)),
        commit=AsyncMock(),
    )

    monkeypatch.setattr("evals.optimization_workflow_service._concurrency_guard", _noop)
    monkeypatch.setattr("evals.optimization_workflow_service._check_cancelled", _noop)

    with pytest.raises(_CapturedOptimizationConfig):
        await run_workflow(
            session=session,
            organization_id="org-1",
            config={
                "_entrypoint": "generate_changes",
                "requested_change_style": "modify_existing",
                "planner_reasoning_summary": "This is a targeted wording update in the main company prompt.",
                "must_preserve": ["Keep tool behavior unchanged"],
                "target_section_rationales": [
                    {
                        "policy_prompt_name": "company_prompt_body",
                        "section_header": "## COMPANY PROMPT BODY",
                        "reason": "The user asked to revise buyer-facing wording.",
                        "confidence": 0.91,
                    }
                ],
            },
            user_id="user-1",
            batch_id="batch-1",
        )

    assert captured["requested_change_style"] == "modify_existing"
    assert captured["planner_reasoning_summary"] == (
        "This is a targeted wording update in the main company prompt."
    )
    assert captured["must_preserve"] == ["Keep tool behavior unchanged"]
    assert captured["target_section_rationales"] == [
        {
            "policy_prompt_name": "company_prompt_body",
            "section_header": "## COMPANY PROMPT BODY",
            "reason": "The user asked to revise buyer-facing wording.",
            "confidence": 0.91,
        }
    ]


@pytest.mark.asyncio
async def test_run_workflow_live_traces_forwards_requested_change_style(monkeypatch):
    captured = _capture_optimization_config(monkeypatch)
    batch = SimpleNamespace(
        id="batch-1",
        status="pending",
        workflow_config={},
        optimization_run_id=None,
    )
    session = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: batch)),
        commit=AsyncMock(),
    )

    monkeypatch.setattr("evals.optimization_workflow_service._concurrency_guard", _noop)

    with pytest.raises(_CapturedOptimizationConfig):
        await run_workflow(
            session=session,
            organization_id="org-1",
            config={
                "mode": "live_traces",
                "requested_change_style": "update_fact",
            },
            user_id="user-1",
            batch_id="batch-1",
        )

    assert captured["requested_change_style"] == "update_fact"


@pytest.mark.asyncio
async def test_run_workflow_batch_optimize_forwards_requested_change_style(monkeypatch):
    captured = _capture_optimization_config(monkeypatch)
    batch = SimpleNamespace(
        id="batch-1",
        status="pending",
        workflow_config={"last_completed_step": "polling_scores"},
        optimization_run_id=None,
        dataset_names=["dataset-a"],
        name="workflow-batch",
        prompt_name="demo-prompt",
        aggregate_metrics={},
    )
    session = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: batch)),
        commit=AsyncMock(),
    )

    monkeypatch.setattr("evals.optimization_workflow_service._concurrency_guard", _noop)
    monkeypatch.setattr("evals.batch_eval_service.load_org_prompt", lambda _org_id: ("Prompt", None, "demo-prompt"))

    with pytest.raises(_CapturedOptimizationConfig):
        await run_workflow(
            session=session,
            organization_id="org-1",
            config={
                "mode": "batch_simulation",
                "dataset_names": ["dataset-a"],
                "requested_change_style": "add_subsection",
            },
            user_id="user-1",
            batch_id="batch-1",
        )

    assert captured["requested_change_style"] == "add_subsection"


@pytest.mark.asyncio
async def test_step_optimize_forwards_requested_change_style(monkeypatch):
    captured = _capture_optimization_config(monkeypatch)
    session = SimpleNamespace(commit=AsyncMock(), close=AsyncMock())
    batch = SimpleNamespace(status="pending", workflow_config={}, aggregate_metrics={})

    monkeypatch.setattr("evals.workflow_steps.step_optimize.check_cancelled", _noop)
    monkeypatch.setattr("evals.workflow_steps.step_optimize.load_batch", AsyncMock(return_value=batch))

    with pytest.raises(_CapturedOptimizationConfig):
        await step_optimize.execute(
            session=session,
            organization_id="org-1",
            batch_id="batch-1",
            config={"requested_change_style": "remove_conflict"},
            user_id="user-1",
            step_data={"dataset_names": ["dataset-a"]},
        )

    assert captured["requested_change_style"] == "remove_conflict"


@pytest.mark.asyncio
async def test_step_live_traces_forwards_requested_change_style(monkeypatch):
    captured = _capture_optimization_config(monkeypatch)
    session = SimpleNamespace(commit=AsyncMock(), close=AsyncMock())
    batch = SimpleNamespace(status="pending", workflow_config={}, aggregate_metrics={})

    monkeypatch.setattr("evals.workflow_steps.step_live_traces.check_cancelled", _noop)
    monkeypatch.setattr("evals.workflow_steps.step_live_traces.load_batch", AsyncMock(return_value=batch))

    with pytest.raises(_CapturedOptimizationConfig):
        await step_live_traces.execute(
            session=session,
            organization_id="org-1",
            batch_id="batch-1",
            config={"requested_change_style": "update_fact"},
            user_id="user-1",
            step_data={},
        )

    assert captured["requested_change_style"] == "update_fact"


@pytest.mark.asyncio
async def test_step_post_review_generate_changes_forwards_requested_change_style(monkeypatch):
    captured = _capture_optimization_config(monkeypatch)
    session = SimpleNamespace(commit=AsyncMock(), close=AsyncMock())
    batch = SimpleNamespace(status="pending", optimization_run_id="run-1")

    monkeypatch.setattr("evals.workflow_steps.step_post_review.check_cancelled", _noop)

    with pytest.raises(_CapturedOptimizationConfig):
        await step_post_review._generate_changes(
            session=session,
            batch=batch,
            batch_id="batch-1",
            organization_id="org-1",
            config={"requested_change_style": "modify_existing"},
            user_id="user-1",
            step_data={},
        )

    assert captured["requested_change_style"] == "modify_existing"
