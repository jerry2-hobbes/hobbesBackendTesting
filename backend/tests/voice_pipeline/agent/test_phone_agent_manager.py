from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import pytest

pytestmark = pytest.mark.unit

from voice_pipeline.agent.manager import AGENTS_REGISTRY_KEY, PhoneAgentManager
from voice_pipeline.core.models import VisitorCompanyContext


@dataclass
class _FakeOrchestrator:
    start_result: Any = None

    async def start_call(self, request):  # pragma: no cover - behavior not under test here
        return self.start_result

    async def end_call(self, call_id):  # pragma: no cover - behavior not under test here
        return None


class _FakeRedis:
    def __init__(self, *, connected: bool, worker_id: str = "worker-a") -> None:
        self.is_connected = connected
        self.worker_id = worker_id
        self.hset_calls: list[tuple[str, str, str]] = []
        self.hdel_calls: list[tuple[str, str]] = []
        self.rpc_calls: list[tuple[str, str, dict]] = []
        self.hash_map: dict[tuple[str, str], str] = {}

    async def hset(self, key: str, field: str, value: str) -> bool:
        self.hset_calls.append((key, field, value))
        self.hash_map[(key, field)] = value
        return True

    async def hdel(self, key: str, field: str) -> bool:
        self.hdel_calls.append((key, field))
        self.hash_map.pop((key, field), None)
        return True

    async def hget(self, key: str, field: str) -> str | None:
        return self.hash_map.get((key, field))

    async def send_rpc(self, owner_id: str, method: str, payload: dict) -> dict:
        self.rpc_calls.append((owner_id, method, payload))
        return {"success": True}


class _MemoryCapableAgent:
    async def inject_memory_for_query(self, query: str) -> bool:
        return query == "pricing"


@pytest.mark.asyncio
async def test_handle_rpc_unknown_method_returns_error() -> None:
    manager = PhoneAgentManager(_FakeOrchestrator())

    result = await manager._handle_rpc("unknown_method", {})

    assert "error" in result
    assert "Unknown method" in result["error"]


@pytest.mark.asyncio
async def test_inject_memory_prefers_local_agent(monkeypatch) -> None:
    fake_redis = _FakeRedis(connected=False)
    monkeypatch.setattr("services.redis_service.get_redis", lambda: fake_redis)

    manager = PhoneAgentManager(_FakeOrchestrator())
    call_id = uuid.uuid4()
    manager._local_agents[call_id] = _MemoryCapableAgent()

    result = await manager.inject_memory_for_query(call_id, "pricing")

    assert result is True
    assert fake_redis.rpc_calls == []


@pytest.mark.asyncio
async def test_inject_memory_forwards_to_remote_worker(monkeypatch) -> None:
    fake_redis = _FakeRedis(connected=True, worker_id="worker-a")
    call_id = uuid.uuid4()
    fake_redis.hash_map[(AGENTS_REGISTRY_KEY, str(call_id))] = "worker-b"
    monkeypatch.setattr("services.redis_service.get_redis", lambda: fake_redis)

    manager = PhoneAgentManager(_FakeOrchestrator())

    result = await manager.inject_memory_for_query(call_id, "show pricing")

    assert result is True
    assert len(fake_redis.rpc_calls) == 1
    owner_id, method, payload = fake_redis.rpc_calls[0]
    assert owner_id == "worker-b"
    assert method == "inject_memory"
    assert payload["call_id"] == str(call_id)
    assert payload["query"] == "show pricing"


@pytest.mark.asyncio
async def test_register_and_unregister_media_agent_syncs_registry(monkeypatch) -> None:
    fake_redis = _FakeRedis(connected=True, worker_id="worker-z")
    monkeypatch.setattr("services.redis_service.get_redis", lambda: fake_redis)

    manager = PhoneAgentManager(_FakeOrchestrator())
    call_id = uuid.uuid4()
    agent = object()

    await manager.register_media_agent(call_id, agent)
    assert manager._local_agents[call_id] is agent
    assert fake_redis.hset_calls == [(AGENTS_REGISTRY_KEY, str(call_id), "worker-z")]

    await manager.unregister_media_agent(call_id, agent)
    assert call_id not in manager._local_agents
    assert fake_redis.hdel_calls == [(AGENTS_REGISTRY_KEY, str(call_id))]


@pytest.mark.asyncio
async def test_unregister_media_agent_keeps_current_agent_if_reference_differs(monkeypatch) -> None:
    fake_redis = _FakeRedis(connected=True, worker_id="worker-z")
    monkeypatch.setattr("services.redis_service.get_redis", lambda: fake_redis)

    manager = PhoneAgentManager(_FakeOrchestrator())
    call_id = uuid.uuid4()
    real_agent = object()
    different_agent = object()
    manager._local_agents[call_id] = real_agent

    await manager.unregister_media_agent(call_id, different_agent)

    assert manager._local_agents[call_id] is real_agent
    assert fake_redis.hdel_calls == [(AGENTS_REGISTRY_KEY, str(call_id))]


@pytest.mark.asyncio
async def test_inject_company_context_forwards_to_remote_worker(monkeypatch) -> None:
    fake_redis = _FakeRedis(connected=True, worker_id="worker-a")
    call_id = uuid.uuid4()
    fake_redis.hash_map[(AGENTS_REGISTRY_KEY, str(call_id))] = "worker-b"
    monkeypatch.setattr("services.redis_service.get_redis", lambda: fake_redis)

    manager = PhoneAgentManager(_FakeOrchestrator())
    context = VisitorCompanyContext(
        company_name="Acme",
        what_they_do="Workflow platform",
        who_they_sell_to="Revenue teams",
        industry="SaaS",
        domain="acme.com",
        research_successful=True,
    )

    result = await manager.inject_company_context(call_id, context)

    assert result is True
    assert len(fake_redis.rpc_calls) == 1
    owner_id, method, payload = fake_redis.rpc_calls[0]
    assert owner_id == "worker-b"
    assert method == "inject_company_context"
    assert payload["call_id"] == str(call_id)
    assert payload["context"]["company_name"] == "Acme"


@pytest.mark.asyncio
async def test_skip_research_forwards_to_remote_worker(monkeypatch) -> None:
    fake_redis = _FakeRedis(connected=True, worker_id="worker-a")
    call_id = uuid.uuid4()
    fake_redis.hash_map[(AGENTS_REGISTRY_KEY, str(call_id))] = "worker-b"
    monkeypatch.setattr("services.redis_service.get_redis", lambda: fake_redis)

    manager = PhoneAgentManager(_FakeOrchestrator())

    result = await manager.skip_research(call_id)

    assert result is True
    assert len(fake_redis.rpc_calls) == 1
    owner_id, method, payload = fake_redis.rpc_calls[0]
    assert owner_id == "worker-b"
    assert method == "skip_research"
    assert payload["call_id"] == str(call_id)
