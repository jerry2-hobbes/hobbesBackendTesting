from __future__ import annotations

import sys
import uuid
from datetime import datetime, timezone
from types import ModuleType, SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import evals.router as evals_router_module
from evals.router import _get_eval_user, _upsert_local_eval_dataset_item, get_session, router

pytestmark = pytest.mark.unit

_ORG_ID = uuid.uuid4()
_USER_ID = uuid.uuid4()


def _fake_user(org_id: uuid.UUID = _ORG_ID) -> SimpleNamespace:
    return SimpleNamespace(
        id=_USER_ID,
        email="u@example.com",
        display_name="Test",
        photo_url=None,
        timezone="UTC",
        current_organization_id=org_id,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        organizations=[{"organization_id": str(org_id)}],
    )


class _FakeResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value

    def all(self):
        return self._value


class _FakeAnalysisContext:
    async def __aenter__(self):
        return _FakeSession(existing_item=[])

    async def __aexit__(self, *_args):
        return False


class _FakeSession:
    def __init__(self, existing_item=None):
        self._existing_item = existing_item
        self.added = []
        self.commit_count = 0
        self.rollback_count = 0
        self.flush_count = 0

    async def execute(self, *_args, **_kwargs):
        return _FakeResult(self._existing_item)

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.commit_count += 1

    async def rollback(self):
        self.rollback_count += 1

    async def flush(self):
        self.flush_count += 1


def _build_app(*, user=None, session=None) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[_get_eval_user] = lambda: user or _fake_user()
    app.dependency_overrides[get_session] = lambda: session or _FakeSession()
    return app


def _install_fake_langfuse_module(monkeypatch, *, dataset, client=None, datasets=None) -> None:
    module = ModuleType("evaluators.langfuse_evaluator_service")
    client = client or SimpleNamespace(get_dataset=lambda _name: dataset)
    module.get_dataset = lambda _name: dataset

    def _list_datasets():
        return datasets or []

    module.list_datasets = _list_datasets
    module._get_langfuse_client = lambda: client

    def _call_langfuse_with_retry(_operation_name, call_fn, *args, **kwargs):
        return call_fn(*args, **kwargs)

    module._call_langfuse_with_retry = _call_langfuse_with_retry
    monkeypatch.setitem(sys.modules, "evaluators.langfuse_evaluator_service", module)


def test_list_langfuse_datasets_hydrates_missing_item_counts(monkeypatch):
    dataset = SimpleNamespace(
        id="dataset-1",
        name="sales-personas-v1",
        description="Sales personas",
        metadata={"organization_id": str(_ORG_ID)},
        items=[
            SimpleNamespace(id="item-1"),
            SimpleNamespace(id="item-2"),
            SimpleNamespace(id="item-3"),
            SimpleNamespace(id="item-4"),
            SimpleNamespace(id="item-5"),
        ],
    )
    _install_fake_langfuse_module(
        monkeypatch,
        dataset=dataset,
        datasets=[
            {
                "id": "dataset-1",
                "name": "sales-personas-v1",
                "description": "Sales personas",
                "metadata": {"organization_id": str(_ORG_ID)},
                "created_at": "2026-05-21T00:00:00Z",
                "item_count": None,
            }
        ],
    )
    monkeypatch.setattr(
        "db.postgres.postgres_session.get_postgres_session",
        lambda: _FakeAnalysisContext(),
    )

    app = _build_app()
    client = TestClient(app)

    response = client.get(
        "/api/evals/langfuse/datasets",
        params={"organization_id": str(_ORG_ID)},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["datasets"][0]["name"] == "sales-personas-v1"
    assert body["datasets"][0]["item_count"] == 5
    assert body["datasets"][0]["analysis_status"] == "ready"


def test_list_langfuse_datasets_runs_langfuse_calls_off_event_loop(monkeypatch):
    dataset = SimpleNamespace(
        id="dataset-1",
        name="sales-personas-v1",
        description="Sales personas",
        metadata={"organization_id": str(_ORG_ID)},
        items=[SimpleNamespace(id="item-1")],
    )
    _install_fake_langfuse_module(
        monkeypatch,
        dataset=dataset,
        datasets=[
            {
                "id": "dataset-1",
                "name": "sales-personas-v1",
                "description": "Sales personas",
                "metadata": {"organization_id": str(_ORG_ID)},
                "created_at": "2026-05-21T00:00:00Z",
                "item_count": None,
            }
        ],
    )
    monkeypatch.setattr(
        "db.postgres.postgres_session.get_postgres_session",
        lambda: _FakeAnalysisContext(),
    )

    to_thread_calls: list[str] = []

    async def _fake_to_thread(fn, /, *args, **kwargs):
        to_thread_calls.append(getattr(fn, "__name__", repr(fn)))
        return fn(*args, **kwargs)

    monkeypatch.setattr(evals_router_module.asyncio, "to_thread", _fake_to_thread)

    app = _build_app()
    client = TestClient(app)

    response = client.get(
        "/api/evals/langfuse/datasets",
        params={"organization_id": str(_ORG_ID)},
    )

    assert response.status_code == 200
    assert response.json()["datasets"][0]["item_count"] == 1
    assert "_list_datasets" in to_thread_calls
    assert "_call_langfuse_with_retry" in to_thread_calls


def test_list_langfuse_datasets_preserves_zero_item_count(monkeypatch):
    _install_fake_langfuse_module(
        monkeypatch,
        dataset=SimpleNamespace(items=[SimpleNamespace(id="should-not-hydrate")]),
        datasets=[
            {
                "id": "dataset-1",
                "name": "empty-personas",
                "description": "Empty personas",
                "metadata": {"organization_id": str(_ORG_ID)},
                "created_at": "2026-05-21T00:00:00Z",
                "item_count": 0,
            }
        ],
    )
    monkeypatch.setattr(
        "db.postgres.postgres_session.get_postgres_session",
        lambda: _FakeAnalysisContext(),
    )

    app = _build_app()
    client = TestClient(app)

    response = client.get(
        "/api/evals/langfuse/datasets",
        params={"organization_id": str(_ORG_ID)},
    )

    assert response.status_code == 200
    assert response.json()["datasets"][0]["item_count"] == 0


@pytest.mark.asyncio
async def test_upsert_local_eval_dataset_item_preserves_existing_fields_when_none():
    existing = SimpleNamespace(
        input_vars={"persona": "before"},
        expected_output="keep-me",
        extra_metadata={"source": "langfuse"},
        order_index=4,
        updated_by_user_id=None,
    )
    session = _FakeSession(existing_item=existing)

    result = await _upsert_local_eval_dataset_item(
        session=session,
        dataset_id=str(uuid.uuid4()),
        input_vars={"persona": "after"},
        expected_output=None,
        metadata=None,
        langfuse_item_id="item-123",
        actor_user_id=str(_USER_ID),
    )

    assert result is existing
    assert existing.input_vars == {"persona": "after"}
    assert existing.expected_output == "keep-me"
    assert existing.extra_metadata == {"source": "langfuse"}
    assert existing.updated_by_user_id == str(_USER_ID)
    assert session.flush_count == 1


def test_get_langfuse_dataset_item_returns_compatibility_fields(monkeypatch):
    dataset = SimpleNamespace(
        id="dataset-1",
        name="sales-personas-v1",
        description="Sales personas",
        metadata={"organization_id": str(_ORG_ID)},
        items=[
            SimpleNamespace(
                id="item-1",
                input={"persona": "CTO"},
                expected_output="Expected answer",
                metadata={"difficulty": "high"},
                status="ACTIVE",
                created_at="2026-03-12T12:00:00Z",
                updated_at="2026-03-13T09:00:00Z",
            )
        ],
    )
    _install_fake_langfuse_module(monkeypatch, dataset=dataset)

    app = _build_app()
    client = TestClient(app)

    response = client.get(
        "/api/evals/langfuse/datasets/sales-personas-v1/items/item-1",
        params={"organization_id": str(_ORG_ID)},
    )

    assert response.status_code == 200
    assert response.json() == {
        "id": "item-1",
        "input": {"persona": "CTO"},
        "expected_output": "Expected answer",
        "metadata": {"difficulty": "high"},
        "status": "ACTIVE",
        "created_at": "2026-03-12T12:00:00Z",
        "updated_at": "2026-03-13T09:00:00Z",
    }


def test_patch_langfuse_dataset_item_returns_full_response_and_commits(monkeypatch):
    dataset = SimpleNamespace(
        id="dataset-1",
        name="sales-personas-v1",
        description="Sales personas",
        metadata={"organization_id": str(_ORG_ID)},
        items=[SimpleNamespace(id="item-1")],
    )
    updated_item = SimpleNamespace(
        id="item-1",
        input={"persona": "Updated CTO"},
        expected_output="Expected answer",
        metadata={"difficulty": "high"},
        status="ACTIVE",
        created_at="2026-03-12T12:00:00Z",
        updated_at="2026-03-13T10:00:00Z",
    )
    client = SimpleNamespace(create_dataset_item=lambda **_kwargs: updated_item)
    _install_fake_langfuse_module(monkeypatch, dataset=dataset, client=client)

    captured = {}

    async def _fake_upsert_local_eval_dataset(**_kwargs):
        return SimpleNamespace(id=uuid.uuid4())

    async def _fake_upsert_local_eval_dataset_item(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(id=uuid.uuid4())

    monkeypatch.setattr(
        evals_router_module,
        "_upsert_local_eval_dataset",
        _fake_upsert_local_eval_dataset,
    )
    monkeypatch.setattr(
        evals_router_module,
        "_upsert_local_eval_dataset_item",
        _fake_upsert_local_eval_dataset_item,
    )

    session = _FakeSession()
    app = _build_app(session=session)
    test_client = TestClient(app)

    response = test_client.patch(
        "/api/evals/langfuse/datasets/sales-personas-v1/items/item-1",
        params={"organization_id": str(_ORG_ID)},
        json={"input": {"persona": "Updated CTO"}},
    )

    assert response.status_code == 200
    assert response.json() == {
        "id": "item-1",
        "input": {"persona": "Updated CTO"},
        "expected_output": "Expected answer",
        "metadata": {"difficulty": "high"},
        "status": "ACTIVE",
        "created_at": "2026-03-12T12:00:00Z",
        "updated_at": "2026-03-13T10:00:00Z",
    }
    assert captured["expected_output"] is None
    assert captured["metadata"] is None
    assert session.commit_count == 1


def test_delete_langfuse_dataset_item_returns_conflict_when_run_references_exist(monkeypatch):
    client = SimpleNamespace(api=SimpleNamespace(dataset_items=SimpleNamespace(delete=lambda **_kwargs: None)))
    _install_fake_langfuse_module(monkeypatch, dataset=None, client=client)

    local_dataset = SimpleNamespace(id=uuid.uuid4())
    local_item = SimpleNamespace(id=uuid.uuid4(), dataset_id=local_dataset.id)

    async def _fake_get_local_eval_dataset(*_args, **_kwargs):
        return local_dataset

    async def _fake_get_local_eval_dataset_item(*_args, **_kwargs):
        return local_item

    async def _fake_dataset_item_has_run_references(*_args, **_kwargs):
        return True

    async def _unexpected_fetch(*_args, **_kwargs):
        raise AssertionError("remote dataset lookup should not run when local references block deletion")

    monkeypatch.setattr(evals_router_module, "_get_local_eval_dataset", _fake_get_local_eval_dataset)
    monkeypatch.setattr(evals_router_module, "_get_local_eval_dataset_item", _fake_get_local_eval_dataset_item)
    monkeypatch.setattr(
        evals_router_module,
        "_dataset_item_has_run_references",
        _fake_dataset_item_has_run_references,
    )
    monkeypatch.setattr(evals_router_module, "_fetch_langfuse_dataset", _unexpected_fetch)

    session = _FakeSession()
    app = _build_app(session=session)
    test_client = TestClient(app)

    response = test_client.delete(
        "/api/evals/langfuse/datasets/sales-personas-v1/items/item-1",
        params={"organization_id": str(_ORG_ID)},
    )

    assert response.status_code == 409
    assert "referenced by existing evaluation runs" in response.json()["detail"]
    assert session.commit_count == 0


def test_delete_langfuse_dataset_item_allows_local_cleanup_when_remote_item_is_already_gone(monkeypatch):
    client = SimpleNamespace(api=SimpleNamespace(dataset_items=SimpleNamespace(delete=lambda **_kwargs: None)))
    _install_fake_langfuse_module(monkeypatch, dataset=None, client=client)

    local_dataset = SimpleNamespace(id=uuid.uuid4())
    local_item = SimpleNamespace(id=uuid.uuid4(), dataset_id=local_dataset.id)
    remote_delete_calls: list[tuple[str, dict]] = []

    async def _fake_get_local_eval_dataset(*_args, **_kwargs):
        return local_dataset

    async def _fake_get_local_eval_dataset_item(*_args, **_kwargs):
        return local_item

    async def _fake_dataset_item_has_run_references(*_args, **_kwargs):
        return False

    async def _fake_fetch_langfuse_dataset(*_args, **_kwargs):
        return None

    async def _fake_call_langfuse_in_thread(operation_name, _call_fn, *args, **kwargs):
        remote_delete_calls.append((operation_name, kwargs or {"args": args}))
        return None

    monkeypatch.setattr(evals_router_module, "_get_local_eval_dataset", _fake_get_local_eval_dataset)
    monkeypatch.setattr(evals_router_module, "_get_local_eval_dataset_item", _fake_get_local_eval_dataset_item)
    monkeypatch.setattr(
        evals_router_module,
        "_dataset_item_has_run_references",
        _fake_dataset_item_has_run_references,
    )
    monkeypatch.setattr(evals_router_module, "_fetch_langfuse_dataset", _fake_fetch_langfuse_dataset)
    monkeypatch.setattr(evals_router_module, "_call_langfuse_in_thread", _fake_call_langfuse_in_thread)

    session = _FakeSession()
    app = _build_app(session=session)
    test_client = TestClient(app)

    response = test_client.delete(
        "/api/evals/langfuse/datasets/sales-personas-v1/items/item-1",
        params={"organization_id": str(_ORG_ID)},
    )

    assert response.status_code == 200
    assert response.json()["items_deleted"] == 1
    assert remote_delete_calls == []
    assert session.commit_count == 1


def test_delete_langfuse_dataset_skips_remote_mutations_when_dataset_already_hidden(monkeypatch):
    client = SimpleNamespace(
        api=SimpleNamespace(
            dataset_items=SimpleNamespace(delete=lambda **_kwargs: None),
            datasets=SimpleNamespace(get_runs=lambda **_kwargs: None, delete_run=lambda **_kwargs: None),
        ),
        create_dataset=lambda **_kwargs: None,
    )
    _install_fake_langfuse_module(monkeypatch, dataset=None, client=client)

    local_dataset = SimpleNamespace(id=uuid.uuid4())
    cleanup_calls: list[uuid.UUID] = []
    remote_calls: list[str] = []
    hidden_dataset = SimpleNamespace(name="sales-personas-v1", metadata={"_deleted": True}, items=[])

    async def _fake_get_local_eval_dataset(*_args, **_kwargs):
        return local_dataset

    async def _fake_fetch_langfuse_dataset(*_args, **_kwargs):
        return hidden_dataset

    async def _fake_delete_local_dataset_records(_session, dataset):
        cleanup_calls.append(dataset.id)

    async def _fake_call_langfuse_in_thread(operation_name, _call_fn, *args, **kwargs):
        remote_calls.append(operation_name)
        return None

    monkeypatch.setattr(evals_router_module, "_get_local_eval_dataset", _fake_get_local_eval_dataset)
    monkeypatch.setattr(evals_router_module, "_fetch_langfuse_dataset", _fake_fetch_langfuse_dataset)
    monkeypatch.setattr(
        evals_router_module,
        "_delete_local_dataset_records",
        _fake_delete_local_dataset_records,
    )
    monkeypatch.setattr(evals_router_module, "_call_langfuse_in_thread", _fake_call_langfuse_in_thread)

    session = _FakeSession()
    app = _build_app(session=session)
    test_client = TestClient(app)

    response = test_client.delete(
        "/api/evals/langfuse/datasets/sales-personas-v1",
        params={"organization_id": str(_ORG_ID)},
    )

    assert response.status_code == 200
    assert cleanup_calls == [local_dataset.id]
    assert remote_calls == []
    assert session.commit_count == 1


def test_delete_langfuse_dataset_returns_502_without_local_cleanup_on_partial_remote_failure(monkeypatch):
    client = SimpleNamespace(
        api=SimpleNamespace(
            dataset_items=SimpleNamespace(delete=lambda **_kwargs: None),
            datasets=SimpleNamespace(get_runs=lambda **_kwargs: None, delete_run=lambda **_kwargs: None),
        ),
        create_dataset=lambda **_kwargs: None,
    )
    _install_fake_langfuse_module(monkeypatch, dataset=None, client=client)

    local_dataset = SimpleNamespace(id=uuid.uuid4())
    dataset = SimpleNamespace(
        name="sales-personas-v1",
        metadata={"organization_id": str(_ORG_ID)},
        items=[SimpleNamespace(id="item-1"), SimpleNamespace(id="item-2")],
    )
    cleanup_calls: list[uuid.UUID] = []
    remote_calls: list[tuple[str, dict]] = []

    async def _fake_get_local_eval_dataset(*_args, **_kwargs):
        return local_dataset

    async def _fake_fetch_langfuse_dataset(*_args, **_kwargs):
        return dataset

    async def _fake_delete_local_dataset_records(_session, dataset):
        cleanup_calls.append(dataset.id)

    async def _fake_call_langfuse_in_thread(operation_name, _call_fn, *args, **kwargs):
        remote_calls.append((operation_name, kwargs))
        if operation_name == "langfuse.dataset_items.delete" and kwargs.get("id") == "item-2":
            raise RuntimeError("boom")
        if operation_name == "langfuse.datasets.get_runs":
            return SimpleNamespace(data=[SimpleNamespace(name="run-a")])
        return None

    monkeypatch.setattr(evals_router_module, "_get_local_eval_dataset", _fake_get_local_eval_dataset)
    monkeypatch.setattr(evals_router_module, "_fetch_langfuse_dataset", _fake_fetch_langfuse_dataset)
    monkeypatch.setattr(
        evals_router_module,
        "_delete_local_dataset_records",
        _fake_delete_local_dataset_records,
    )
    monkeypatch.setattr(evals_router_module, "_call_langfuse_in_thread", _fake_call_langfuse_in_thread)

    session = _FakeSession()
    app = _build_app(session=session)
    test_client = TestClient(app)

    response = test_client.delete(
        "/api/evals/langfuse/datasets/sales-personas-v1",
        params={"organization_id": str(_ORG_ID)},
    )

    assert response.status_code == 502
    assert "Failed to delete one or more Langfuse dataset items" in response.json()["detail"]
    assert cleanup_calls == []
    assert session.commit_count == 0
    assert ("langfuse.create_dataset", {"name": "sales-personas-v1", "metadata": {"_deleted": True}}) not in remote_calls
