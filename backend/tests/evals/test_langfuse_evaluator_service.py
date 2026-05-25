from types import SimpleNamespace

from evaluators import langfuse_evaluator_service as lf_service
from evaluators.langfuse_evaluator_service import _merge_polled_items


def test_list_datasets_includes_item_count_when_langfuse_list_exposes_it(monkeypatch):
    fake_client = SimpleNamespace(
        api=SimpleNamespace(
            datasets=SimpleNamespace(
                list=lambda: SimpleNamespace(
                    data=[
                        SimpleNamespace(
                            id="dataset-1",
                            name="sales-personas-v1",
                            description="Sales personas",
                            metadata={"organization_id": "org-1"},
                            created_at="2026-05-21T00:00:00Z",
                            item_count=5,
                        ),
                        SimpleNamespace(
                            id="dataset-2",
                            name="empty-personas",
                            description="Empty personas",
                            metadata={"organization_id": "org-1"},
                            created_at="2026-05-21T00:00:00Z",
                            item_count=0,
                        ),
                    ]
                ),
            )
        )
    )
    monkeypatch.setattr(lf_service, "_get_langfuse_client", lambda: fake_client)

    datasets = lf_service.list_datasets()

    assert datasets[0]["item_count"] == 5
    assert datasets[1]["item_count"] == 0


def test_list_datasets_leaves_item_count_none_when_langfuse_list_omits_it(monkeypatch):
    fake_client = SimpleNamespace(
        api=SimpleNamespace(
            datasets=SimpleNamespace(
                list=lambda: SimpleNamespace(
                    data=[
                        SimpleNamespace(
                            id="dataset-1",
                            name="sales-personas-v1",
                            description="Sales personas",
                            metadata={"organization_id": "org-1"},
                            created_at="2026-05-21T00:00:00Z",
                        )
                    ]
                ),
            )
        )
    )
    monkeypatch.setattr(lf_service, "_get_langfuse_client", lambda: fake_client)

    datasets = lf_service.list_datasets()

    assert datasets[0]["item_count"] is None


def test_merge_polled_items_preserves_previous_scores_when_current_poll_regresses():
    previous_items = [
        {
            "trace_id": "trace-1",
            "scores": [
                {"name": "quality", "value": 0.8},
                {"name": "qualification", "value": 0.7},
            ],
        },
        {
            "trace_id": "trace-2",
            "scores": [{"name": "quality", "value": 0.9}],
        },
    ]

    current_items = [
        {
            "trace_id": "trace-1",
            "scores": [{"name": "quality", "value": 0.8}],
        },
        {
            "trace_id": "trace-2",
            "scores": [],
        },
    ]

    merged = _merge_polled_items(previous_items, current_items)
    merged_by_trace = {item["trace_id"]: item for item in merged}

    assert len(merged_by_trace["trace-1"]["scores"]) == 2
    assert len(merged_by_trace["trace-2"]["scores"]) == 1


def test_merge_polled_items_keeps_new_scores_and_missing_previous_items():
    previous_items = [
        {
            "trace_id": "trace-1",
            "scores": [{"name": "quality", "value": 0.8}],
        },
        {
            "trace_id": "trace-2",
            "scores": [{"name": "quality", "value": 0.9}],
        },
    ]

    current_items = [
        {
            "trace_id": "trace-1",
            "scores": [
                {"name": "quality", "value": 0.8},
                {"name": "qualification", "value": 0.7},
            ],
        }
    ]

    merged = _merge_polled_items(previous_items, current_items)
    merged_by_trace = {item["trace_id"]: item for item in merged}

    assert len(merged_by_trace["trace-1"]["scores"]) == 2
    assert "trace-2" in merged_by_trace
    assert len(merged_by_trace["trace-2"]["scores"]) == 1


def test_poll_for_scores_waits_for_full_score_totals_to_stabilize(monkeypatch):
    polls = [
        [
            {"trace_id": "trace-1", "scores": [{"name": "a"}, {"name": "b"}]},
            {"trace_id": "trace-2", "scores": [{"name": "a"}, {"name": "b"}]},
            {"trace_id": "trace-3", "scores": []},
        ],
        [
            {"trace_id": "trace-1", "scores": [{"name": "a"}, {"name": "b"}]},
            {"trace_id": "trace-2", "scores": [{"name": "a"}, {"name": "b"}]},
            {"trace_id": "trace-3", "scores": [{"name": "a"}, {"name": "b"}]},
        ],
        [
            {"trace_id": "trace-1", "scores": [{"name": "a"}, {"name": "b"}]},
            {"trace_id": "trace-2", "scores": [{"name": "a"}, {"name": "b"}]},
            {"trace_id": "trace-3", "scores": [{"name": "a"}, {"name": "b"}]},
        ],
        [
            {"trace_id": "trace-1", "scores": [{"name": "a"}, {"name": "b"}]},
            {"trace_id": "trace-2", "scores": [{"name": "a"}, {"name": "b"}]},
            {"trace_id": "trace-3", "scores": [{"name": "a"}, {"name": "b"}]},
        ],
    ]
    poll_index = {"value": 0}

    def _fake_get_dataset_run_items(_dataset_name, _run_name):
        idx = min(poll_index["value"], len(polls) - 1)
        poll_index["value"] += 1
        return polls[idx]

    clock = {"now": 0.0}

    def _fake_time():
        return clock["now"]

    def _fake_sleep(seconds):
        clock["now"] += seconds

    monkeypatch.setattr(lf_service, "get_dataset_run_items", _fake_get_dataset_run_items)
    monkeypatch.setattr("time.time", _fake_time)
    monkeypatch.setattr("time.sleep", _fake_sleep)

    items, all_scored = lf_service.poll_for_scores(
        dataset_name="demo",
        run_name="run-1",
        expected_items=3,
        max_wait_seconds=30,
        poll_interval=1,
        initial_delay=0,
        min_evaluators_per_item=1,
    )

    assert all_scored is True
    assert poll_index["value"] == 4
    assert len(items) == 3
    assert all(len(item["scores"]) == 2 for item in items)


def test_get_all_scores_for_trace_uses_scores_get_many_when_score_v2_missing(monkeypatch):
    score = SimpleNamespace(
        id="score-1",
        name="quality",
        value=0.8,
        comment=None,
        source="sdk",
        created_at="2026-03-25T00:00:00Z",
        observation_id="obs-1",
    )
    fake_client = SimpleNamespace(
        api=SimpleNamespace(
            scores=SimpleNamespace(
                get_many=lambda **kwargs: SimpleNamespace(data=[score]),
            )
        )
    )
    monkeypatch.setattr(lf_service, "_get_langfuse_client", lambda: fake_client)

    scores = lf_service.get_all_scores_for_trace("trace-1")

    assert scores == [
        {
            "id": "score-1",
            "name": "quality",
            "value": 0.8,
            "comment": None,
            "source": "sdk",
            "created_at": "2026-03-25T00:00:00Z",
            "level": "observation",
            "observation_id": "obs-1",
        }
    ]


def test_get_all_scores_for_trace_uses_scores_get_many(monkeypatch):
    calls: list[str] = []
    score = SimpleNamespace(
        id="score-2",
        name="quality",
        value=0.9,
        comment=None,
        source="sdk",
        created_at="2026-03-25T00:00:00Z",
        observation_id=None,
    )

    def _scores_get_many(**kwargs):
        calls.append("scores")
        return SimpleNamespace(data=[score])

    fake_client = SimpleNamespace(
        api=SimpleNamespace(
            scores=SimpleNamespace(get_many=_scores_get_many),
        )
    )
    monkeypatch.setattr(lf_service, "_get_langfuse_client", lambda: fake_client)

    scores = lf_service.get_all_scores_for_trace("trace-2")

    assert [entry["id"] for entry in scores] == ["score-2"]
    assert calls == ["scores"]
