from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks, HTTPException

from evals import batch_router
from evals.schemas import BatchCreateRequest, BatchRunRequest


ORG_ID = "aaca0efd-d49a-4179-887e-89d2d7853096"


class _ScalarResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class _Session:
    def __init__(self, batch):
        self.batch = batch

    async def execute(self, _stmt):
        return _ScalarResult(self.batch)


def _batch(prompt_version=12):
    return SimpleNamespace(
        id="batch-1",
        organization_id=ORG_ID,
        status="pending",
        workflow_config={"prompt_version": prompt_version} if prompt_version else {},
        dataset_names=["Enterprise Buyers"],
        prompt_name="demo_agent",
        aggregate_metrics=None,
        created_by_user_id=None,
    )


def test_batch_create_request_accepts_prompt_version():
    request = BatchCreateRequest(
        name="Simulation",
        organization_id=ORG_ID,
        prompt_name="demo_agent",
        prompt_version=12,
        dataset_names=["Enterprise Buyers"],
    )

    assert request.prompt_version == 12


def test_batch_response_uses_requested_prompt_version_before_runs_exist():
    assert batch_router._coalesce_batch_prompt_version(_batch(prompt_version=12), []) == "12"


@pytest.mark.asyncio
async def test_run_batch_loads_requested_prompt_version(monkeypatch):
    calls = {}

    def fake_load_prompt(organization_id, label="production", version=None):
        calls["load"] = {"organization_id": organization_id, "label": label, "version": version}
        return "Prompt", SimpleNamespace(version=version), "demo_agent"

    async def fake_run_core(**kwargs):
        calls["core"] = {
            "prompt_version_label": kwargs["prompt_version_label"],
            "prompt_name": kwargs["prompt_name"],
        }
        kwargs["batch"].status = "completed"
        return [], 0

    monkeypatch.setenv("EVALS_ALLOW_UNAUTH", "true")
    monkeypatch.setattr(batch_router, "_load_org_prompt", fake_load_prompt)
    monkeypatch.setattr("evals.batch_eval_service.run_batch_experiments_core", fake_run_core)

    response = await batch_router.run_batch_experiments(
        "batch-1",
        BatchRunRequest(organization_id=ORG_ID),
        background_tasks=BackgroundTasks(),
        current_user=None,
        session=_Session(_batch(prompt_version=12)),
    )

    assert calls["load"] == {"organization_id": ORG_ID, "label": "production", "version": 12}
    assert calls["core"] == {"prompt_version_label": "12", "prompt_name": "demo_agent"}
    assert response["status"] == "completed"


@pytest.mark.asyncio
async def test_run_batch_fails_when_requested_prompt_version_cannot_load(monkeypatch):
    monkeypatch.setenv("EVALS_ALLOW_UNAUTH", "true")
    monkeypatch.setattr(
        batch_router,
        "_load_org_prompt",
        lambda organization_id, label="production", version=None: (None, None, "demo_agent"),
    )

    with pytest.raises(HTTPException) as exc:
        await batch_router.run_batch_experiments(
            "batch-1",
            BatchRunRequest(organization_id=ORG_ID, prompt_version=99),
            background_tasks=BackgroundTasks(),
            current_user=None,
            session=_Session(_batch(prompt_version=None)),
        )

    assert exc.value.status_code == 404
    assert "Prompt version 99" in exc.value.detail
