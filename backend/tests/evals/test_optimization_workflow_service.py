from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from evals.optimization_workflow_service import _apply_reviewed_prompt_and_validate, run_workflow


def _patch_persist_session(monkeypatch, batch):
    """Patch the fresh-session machinery used after the A/B test.

    ``_apply_reviewed_prompt_and_validate`` persists its final batch state on
    a fresh DB session to avoid holding a connection across the long A/B
    test. Tests don't need to exercise real DB behaviour, so we return the
    same in-memory ``batch`` object from ``load_batch``.
    """
    persist_session = SimpleNamespace(
        commit=AsyncMock(),
        close=AsyncMock(),
    )
    monkeypatch.setattr(
        "evals.workflow_steps.base.get_db_session",
        AsyncMock(return_value=persist_session),
    )
    monkeypatch.setattr(
        "evals.workflow_steps.base.load_batch",
        AsyncMock(return_value=batch),
    )
    return persist_session


@pytest.mark.asyncio
async def test_generate_changes_flow_uses_full_ab_test(monkeypatch):
    session = SimpleNamespace(commit=AsyncMock(), close=AsyncMock())
    batch = SimpleNamespace(
        id="batch-1",
        optimization_run_id="run-1",
        dataset_names=["dataset-a"],
        status="applying_changes",
        aggregate_metrics={},
        workflow_config={
            "_entrypoint": "generate_changes",
            "mode": "batch_simulation",
            "enable_ab_test": True,
            "_approved_prompt_text": "Updated prompt text",
            "_review_artifacts": {
                "updated_prompt": "Updated prompt text",
                "original_prompt": "Original prompt text",
                "original_prompt_version": "42",
                "diff_summary": "diff summary",
            },
        },
    )

    uploader = SimpleNamespace(
        upload_prompt=AsyncMock(return_value=(True, "99")),
    )
    tracking = SimpleNamespace(
        update_run_prompt=AsyncMock(),
        update_run_status=AsyncMock(),
    )
    ab_service = SimpleNamespace(
        run_ab_test=AsyncMock(return_value=SimpleNamespace(result="passed")),
        run_ab_test_staging_only=AsyncMock(),
    )

    monkeypatch.setattr(
        "prompt_optimizer.services.prompt_uploader.PromptUploader",
        lambda: uploader,
    )
    monkeypatch.setattr(
        "prompt_optimizer.services.tracking_service.TrackingService",
        lambda: tracking,
    )
    monkeypatch.setattr(
        "prompt_optimizer.services.ab_test_service.ABTestService",
        lambda: ab_service,
    )
    monkeypatch.setattr(
        "services.prompt_version_metadata_service.PromptVersionMetadataService",
        lambda: SimpleNamespace(upsert_metadata=AsyncMock()),
    )
    monkeypatch.setattr(
        "evals.batch_eval_service.load_org_prompt",
        lambda organization_id: ("Original prompt text", SimpleNamespace(version="42"), "demo-prompt"),
    )
    _patch_persist_session(monkeypatch, batch)

    await _apply_reviewed_prompt_and_validate(
        session=session,
        batch=batch,
        organization_id="org-1",
        user_id="user-1",
    )

    assert ab_service.run_ab_test.await_count == 1
    assert ab_service.run_ab_test_staging_only.await_count == 0
    assert batch.status == "workflow_complete"
    assert batch.aggregate_metrics["applied_prompt_version"] == "99"
    assert "_approved_prompt_text" not in batch.workflow_config
    assert "_post_review_action" not in batch.workflow_config
    assert session.close.await_count == 1


@pytest.mark.asyncio
async def test_apply_reviewed_prompt_continues_when_metadata_write_fails(monkeypatch):
    nested_calls = []

    @asynccontextmanager
    async def _begin_nested():
        nested_calls.append("entered")
        yield

    session = SimpleNamespace(
        commit=AsyncMock(),
        close=AsyncMock(),
        begin_nested=_begin_nested,
    )
    batch = SimpleNamespace(
        id="batch-1",
        optimization_run_id="run-1",
        dataset_names=["dataset-a"],
        status="applying_changes",
        aggregate_metrics={},
        workflow_config={
            "_entrypoint": "generate_changes",
            "mode": "batch_simulation",
            "enable_ab_test": True,
            "_approved_prompt_text": "Updated prompt text",
            "_review_artifacts": {
                "updated_prompt": "Updated prompt text",
                "original_prompt": "Original prompt text",
                "original_prompt_version": "42",
                "diff_summary": "diff summary",
            },
        },
    )

    uploader = SimpleNamespace(
        upload_prompt=AsyncMock(return_value=(True, "99")),
    )
    tracking = SimpleNamespace(
        update_run_prompt=AsyncMock(),
        update_run_status=AsyncMock(),
    )
    ab_service = SimpleNamespace(
        run_ab_test=AsyncMock(return_value=SimpleNamespace(result="passed")),
        run_ab_test_staging_only=AsyncMock(),
    )

    monkeypatch.setattr(
        "prompt_optimizer.services.prompt_uploader.PromptUploader",
        lambda: uploader,
    )
    monkeypatch.setattr(
        "prompt_optimizer.services.tracking_service.TrackingService",
        lambda: tracking,
    )
    monkeypatch.setattr(
        "prompt_optimizer.services.ab_test_service.ABTestService",
        lambda: ab_service,
    )
    monkeypatch.setattr(
        "services.prompt_version_metadata_service.PromptVersionMetadataService",
        lambda: SimpleNamespace(
            upsert_metadata=AsyncMock(side_effect=RuntimeError("metadata unavailable"))
        ),
    )
    monkeypatch.setattr(
        "evals.batch_eval_service.load_org_prompt",
        lambda organization_id: ("Original prompt text", SimpleNamespace(version="42"), "demo-prompt"),
    )
    _patch_persist_session(monkeypatch, batch)

    await _apply_reviewed_prompt_and_validate(
        session=session,
        batch=batch,
        organization_id="org-1",
        user_id="user-1",
    )

    assert ab_service.run_ab_test.await_count == 1
    assert tracking.update_run_prompt.await_count == 1
    assert batch.status == "workflow_complete"
    assert batch.aggregate_metrics["applied_prompt_version"] == "99"
    assert nested_calls == ["entered"]


@pytest.mark.asyncio
async def test_generate_changes_run_scores_resumes_preview_scoring_instead_of_regenerating(
    monkeypatch,
):
    batch = SimpleNamespace(
        id="batch-1",
        organization_id="org-1",
        name="workflow-preview",
        prompt_name="demo-prompt",
        optimization_run_id="run-1",
        dataset_names=["dataset-a"],
        status="running_preview_experiments",
        aggregate_metrics={},
        workflow_config={
            "_entrypoint": "generate_changes",
            "_post_review_action": "run_scores",
            "_approved_prompt_text": "Updated prompt text",
            "_review_artifacts": {
                "updated_prompt": "Updated prompt text",
            },
            "dataset_names": ["dataset-a"],
            "auto_discover_datasets": True,
            "run_custom_evaluators": True,
            "max_turns": 18,
            "max_concurrency": 8,
            "max_wait_seconds": 180,
        },
    )

    session = SimpleNamespace(
        execute=AsyncMock(
            return_value=SimpleNamespace(scalar_one_or_none=lambda: batch)
        ),
        commit=AsyncMock(),
    )

    async def _noop_concurrency_guard(*args, **kwargs):
        return None

    experiments_mock = AsyncMock(return_value=(["run-1"], 1))
    scores_mock = AsyncMock(
        return_value={
            "aggregate_metrics": {
                "score_averages": {"quality": 0.8},
                "scored_items": 1,
                "total_items": 1,
            }
        }
    )

    monkeypatch.setattr(
        "evals.optimization_workflow_service._concurrency_guard",
        _noop_concurrency_guard,
    )
    monkeypatch.setattr(
        "evals.optimization_workflow_service._retry_pipeline",
        AsyncMock(side_effect=AssertionError("generate_changes branch should not rerun")),
    )
    monkeypatch.setattr(
        "evals.batch_eval_service.run_batch_experiments_core",
        experiments_mock,
    )
    monkeypatch.setattr(
        "evals.batch_eval_service.poll_batch_scores_core",
        scores_mock,
    )
    monkeypatch.setattr(
        "evaluators.langfuse_evaluator_service.get_dataset",
        lambda dataset_name: SimpleNamespace(metadata={"organization_id": "org-1"}),
    )

    result = await run_workflow(
        session=session,
        organization_id="org-1",
        config=dict(batch.workflow_config),
        user_id="user-1",
        batch_id="batch-1",
    )

    assert experiments_mock.await_count == 1
    assert scores_mock.await_count == 1
    assert result["status"] == "scores_ready"
    assert batch.status == "scores_ready"
    assert batch.aggregate_metrics["post_change_scores"]["scored_items"] == 1
    assert "_post_review_action" not in batch.workflow_config
