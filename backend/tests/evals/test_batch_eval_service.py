from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from evals import batch_eval_service


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        ("", 4),
        ("abc", 4),
        ("0", 1),
        ("1", 1),
        ("3", 3),
        ("99", 8),
    ],
)
def test_get_dataset_experiment_concurrency_clamps(monkeypatch, raw_value: str, expected: int):
    if raw_value:
        monkeypatch.setenv("EVAL_BATCH_DATASET_CONCURRENCY", raw_value)
    else:
        monkeypatch.delenv("EVAL_BATCH_DATASET_CONCURRENCY", raising=False)

    assert batch_eval_service._get_dataset_experiment_concurrency() == expected


@pytest.mark.asyncio
async def test_resolve_custom_eval_version_validates_explicit_version():
    service = SimpleNamespace(
        get_version_for_org=AsyncMock(
            return_value=(SimpleNamespace(), SimpleNamespace(id="version-explicit"), [])
        ),
        list_active_versions_for_org=AsyncMock(),
    )

    resolved = await batch_eval_service._resolve_custom_eval_version_id(
        custom_eval_service=service,
        organization_id="org-1",
        explicit_version_id="version-explicit",
        run_custom_evaluators=True,
    )

    assert resolved == "version-explicit"
    service.get_version_for_org.assert_awaited_once_with(
        version_id="version-explicit",
        organization_id="org-1",
    )
    service.list_active_versions_for_org.assert_not_called()


@pytest.mark.asyncio
async def test_resolve_custom_eval_version_uses_active_version_by_default():
    service = SimpleNamespace(
        get_version_for_org=AsyncMock(),
        list_active_versions_for_org=AsyncMock(
            return_value=[(SimpleNamespace(id="set-1"), SimpleNamespace(id="version-active"))]
        ),
    )

    resolved = await batch_eval_service._resolve_custom_eval_version_id(
        custom_eval_service=service,
        organization_id="org-1",
        explicit_version_id=None,
        run_custom_evaluators=True,
    )

    assert resolved == "version-active"
    service.get_version_for_org.assert_not_called()
    service.list_active_versions_for_org.assert_awaited_once_with(
        organization_id="org-1",
    )


@pytest.mark.asyncio
async def test_resolve_custom_eval_version_skips_when_custom_scoring_disabled():
    service = SimpleNamespace(
        get_version_for_org=AsyncMock(),
        list_active_versions_for_org=AsyncMock(),
    )

    resolved = await batch_eval_service._resolve_custom_eval_version_id(
        custom_eval_service=service,
        organization_id="org-1",
        explicit_version_id=None,
        run_custom_evaluators=False,
    )

    assert resolved is None
    service.get_version_for_org.assert_not_called()
    service.list_active_versions_for_org.assert_not_called()


def test_collect_score_metrics_counts_custom_scored_items_only():
    run_items = [
        SimpleNamespace(
            scores={
                "custom::discovery": {"score": 80},
                "custom::objection": {"score": 60},
            }
        ),
        SimpleNamespace(scores={"custom::discovery": {"score": None}}),
        SimpleNamespace(scores=None),
        SimpleNamespace(scores={"custom::discovery": {"score": 100}}),
    ]

    averages, scored_items = batch_eval_service._collect_score_metrics(run_items)

    assert scored_items == 2
    assert averages == {
        "custom::discovery": [80.0, 100.0],
        "custom::objection": [60.0],
    }
