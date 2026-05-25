from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

pytest.importorskip("pipecat", reason="pipecat is an optional voice dependency")

from fastapi import FastAPI
from fastapi.testclient import TestClient

import voice_pipeline.api as phone_api
from voice_pipeline.core.models import PhoneCallSession, PhoneCallStartResponse, PhoneCallStatus

pytestmark = pytest.mark.unit


class _FakeRedis:
    def __init__(self, *, connected: bool, current: str | None = None) -> None:
        self.is_connected = connected
        self._current = current
        self.incr_value = 0
        self.decr_calls = 0

    async def get(self, key: str) -> str | None:
        return self._current

    async def incr(self, key: str) -> int:
        self.incr_value += 1
        return self.incr_value

    async def decr(self, key: str) -> int:
        self.decr_calls += 1
        return max(0, self.incr_value - self.decr_calls)


@dataclass
class _FakeManager:
    start_response: PhoneCallStartResponse | None = None
    start_payloads: list[Any] = field(default_factory=list)
    injected_context: list[tuple[uuid.UUID, Any]] = field(default_factory=list)
    skipped_calls: list[uuid.UUID] = field(default_factory=list)
    ended_calls: list[uuid.UUID] = field(default_factory=list)

    async def start_call(self, payload):
        self.start_payloads.append(payload)
        assert self.start_response is not None
        return self.start_response

    async def inject_company_context(self, call_id: uuid.UUID, context: Any) -> bool:
        self.injected_context.append((call_id, context))
        return True

    async def skip_research(self, call_id: uuid.UUID) -> bool:
        self.skipped_calls.append(call_id)
        return True

    async def end_call(self, call_id: uuid.UUID) -> None:
        self.ended_calls.append(call_id)


@dataclass
class _FakeSessionRepo:
    sessions: dict[uuid.UUID, PhoneCallSession] = field(default_factory=dict)
    updated: list[PhoneCallSession] = field(default_factory=list)

    async def get_by_call_id(self, call_id: uuid.UUID) -> PhoneCallSession | None:
        return self.sessions.get(call_id)

    async def update_session(self, session: PhoneCallSession) -> PhoneCallSession:
        self.sessions[session.call_id] = session
        self.updated.append(session)
        return session


class _RouteWebSocket:
    def __init__(self, query_params: dict[str, str]) -> None:
        self.query_params = query_params
        self.accepted_count = 0
        self.closed: list[dict[str, Any]] = []

    async def accept(self) -> None:
        self.accepted_count += 1

    async def close(self, code: int | None = None, reason: str | None = None) -> None:
        self.closed.append({"code": code, "reason": reason})


def _build_phone_app(fake_manager: _FakeManager) -> FastAPI:
    app = FastAPI()
    app.include_router(phone_api.router, prefix="/api/phone")
    app.dependency_overrides[phone_api.get_agent_manager] = lambda: fake_manager
    return app


@pytest.mark.asyncio
async def test_browser_media_stream_rejects_missing_call_id(monkeypatch) -> None:
    ws = _RouteWebSocket(query_params={})
    repo = _FakeSessionRepo()

    monkeypatch.setattr(phone_api, "_SESSION_REPOSITORY", repo)
    monkeypatch.setattr(phone_api, "get_agent_manager", lambda: _FakeManager())

    await phone_api.browser_media_stream(ws)

    assert ws.accepted_count == 1
    assert ws.closed == [{"code": 4400, "reason": "call_id is required"}]


@pytest.mark.asyncio
async def test_browser_media_stream_rejects_invalid_call_id(monkeypatch) -> None:
    ws = _RouteWebSocket(query_params={"call_id": "not-a-uuid"})
    repo = _FakeSessionRepo()

    monkeypatch.setattr(phone_api, "_SESSION_REPOSITORY", repo)
    monkeypatch.setattr(phone_api, "get_agent_manager", lambda: _FakeManager())

    await phone_api.browser_media_stream(ws)

    assert ws.accepted_count == 1
    assert ws.closed == [{"code": 4400, "reason": "invalid call_id"}]


@pytest.mark.asyncio
async def test_browser_media_stream_rejects_non_browser_channel(monkeypatch) -> None:
    call_id = uuid.uuid4()
    session = PhoneCallSession(
        call_id=call_id,
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "legacy-phone"},
    )
    repo = _FakeSessionRepo(sessions={call_id: session})
    ws = _RouteWebSocket(query_params={"call_id": str(call_id)})

    monkeypatch.setattr(phone_api, "_SESSION_REPOSITORY", repo)
    monkeypatch.setattr(phone_api, "get_agent_manager", lambda: _FakeManager())

    await phone_api.browser_media_stream(ws)

    assert ws.accepted_count == 1
    assert ws.closed == [{"code": 4403, "reason": "session is not a browser channel"}]


@pytest.mark.asyncio
async def test_browser_media_stream_rejects_at_capacity(monkeypatch) -> None:
    call_id = uuid.uuid4()
    session = PhoneCallSession(
        call_id=call_id,
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    repo = _FakeSessionRepo(sessions={call_id: session})
    ws = _RouteWebSocket(query_params={"call_id": str(call_id)})

    async def _full() -> bool:
        return False

    monkeypatch.setattr(phone_api, "_SESSION_REPOSITORY", repo)
    monkeypatch.setattr(phone_api, "get_agent_manager", lambda: _FakeManager())
    monkeypatch.setattr(phone_api, "_check_and_increment_connections", _full)

    await phone_api.browser_media_stream(ws)

    assert ws.accepted_count == 1
    assert ws.closed == [{"code": 4503, "reason": "server at capacity"}]


@pytest.mark.asyncio
async def test_browser_media_stream_runs_agent_when_valid(monkeypatch) -> None:
    call_id = uuid.uuid4()
    session = PhoneCallSession(
        call_id=call_id,
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    repo = _FakeSessionRepo(sessions={call_id: session})
    ws = _RouteWebSocket(query_params={"call_id": str(call_id)})
    manager = _FakeManager()
    decrement_calls: list[int] = []

    async def _available() -> bool:
        return True

    async def _decrement() -> None:
        decrement_calls.append(1)

    class _FakeAgent:
        instances: list["_FakeAgent"] = []

        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs
            self.run_called = False
            self.__class__.instances.append(self)

        async def run(self) -> None:
            self.run_called = True

    monkeypatch.setattr(phone_api, "_SESSION_REPOSITORY", repo)
    monkeypatch.setattr(phone_api, "get_agent_manager", lambda: manager)
    monkeypatch.setattr(phone_api, "_check_and_increment_connections", _available)
    monkeypatch.setattr(phone_api, "_decrement_connections", _decrement)
    monkeypatch.setattr(phone_api, "PipecatVoiceAgent", _FakeAgent)

    await phone_api.browser_media_stream(ws)

    assert ws.accepted_count == 1
    assert ws.closed == []
    assert decrement_calls == [1]
    assert len(_FakeAgent.instances) == 1
    instance = _FakeAgent.instances[0]
    assert instance.run_called is True
    assert instance.kwargs["session"].call_id == call_id


def test_start_browser_call_builds_ws_url_and_enriches_geo(monkeypatch) -> None:
    call_id = str(uuid.uuid4())
    manager = _FakeManager(
        start_response=PhoneCallStartResponse(
            call_id=call_id,
            browser_stream_websocket_url=None,
            expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5),
            metadata={},
        )
    )
    app = _build_phone_app(manager)
    client = TestClient(app)
    fake_redis = _FakeRedis(connected=False)

    async def _fake_geo(_ip: str):
        return ("US", "CA", "San Francisco")

    monkeypatch.setattr("services.redis_service.get_redis", lambda: fake_redis)
    monkeypatch.setattr(
        "common.geo_utils.GeoLocationService.extract_client_ip",
        lambda _request: "1.2.3.4",
    )
    monkeypatch.setattr(
        "common.geo_utils.GeoLocationService.get_location_from_ip",
        _fake_geo,
    )
    monkeypatch.setattr(phone_api, "_local_connections", 0)

    response = client.post(
        "/api/phone/browser/calls/start",
        json={
            "organization_id": str(uuid.uuid4()),
            "widget_user_id": "widget-user-1",
            "name": "Taylor Buyer",
            "phone": "+1 415 555 0100",
            "business": "Acme",
            "metadata": {"source": "widget"},
        },
    )

    assert response.status_code == 201
    body = response.json()
    parsed = urlparse(body["browser_stream_websocket_url"])
    query = parse_qs(parsed.query)
    assert parsed.scheme == "ws"
    assert parsed.path == "/api/phone/browser-stream"
    assert query["call_id"] == [call_id]
    assert "organization_id" in query

    assert manager.start_payloads, "manager.start_call should be invoked"
    payload = manager.start_payloads[0]
    assert payload.metadata["geo_country"] == "US"
    assert payload.metadata["geo_region"] == "CA"
    assert payload.metadata["geo_city"] == "San Francisco"
    assert payload.name == "Taylor Buyer"
    assert payload.phone == "+1 415 555 0100"
    assert payload.business == "Acme"


def test_start_browser_call_returns_503_when_local_capacity_reached(monkeypatch) -> None:
    manager = _FakeManager(
        start_response=PhoneCallStartResponse(
            call_id=str(uuid.uuid4()),
            browser_stream_websocket_url=None,
            expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5),
            metadata={},
        )
    )
    app = _build_phone_app(manager)
    client = TestClient(app)
    fake_redis = _FakeRedis(connected=False)

    monkeypatch.setattr("services.redis_service.get_redis", lambda: fake_redis)
    monkeypatch.setattr(phone_api, "_local_connections", phone_api._MAX_CONCURRENT_CALLS)

    response = client.post("/api/phone/browser/calls/start", json={})

    assert response.status_code == 503
    assert "Server at capacity" in response.json()["detail"]


def test_inject_context_and_skip_research_update_session_and_call_manager(monkeypatch) -> None:
    call_id = uuid.uuid4()
    session = PhoneCallSession(
        call_id=call_id,
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    repo = _FakeSessionRepo(sessions={call_id: session})
    manager = _FakeManager()
    app = _build_phone_app(manager)
    client = TestClient(app)

    monkeypatch.setattr(phone_api, "_SESSION_REPOSITORY", repo)

    context_response = client.post(
        f"/api/phone/calls/{call_id}/inject-context",
        json={
            "company_name": "Acme",
            "what_they_do": "Workflow software",
            "who_they_sell_to": "B2B teams",
            "industry": "SaaS",
            "domain": "acme.com",
            "research_successful": True,
        },
    )
    assert context_response.status_code == 200
    assert context_response.json() == {"success": True}
    assert session.visitor_company_context is not None
    assert manager.injected_context and manager.injected_context[0][0] == call_id

    skip_response = client.post(f"/api/phone/calls/{call_id}/skip-research")
    assert skip_response.status_code == 200
    assert skip_response.json() == {"success": True}
    assert session.metadata["research_skipped"] is True
    assert manager.skipped_calls == [call_id]


@pytest.mark.asyncio
async def test_check_and_increment_connections_uses_redis_limit(monkeypatch) -> None:
    max_global = phone_api._MAX_CONCURRENT_CALLS * phone_api._UVICORN_WORKERS
    fake_redis = _FakeRedis(connected=True)
    fake_redis.incr_value = max_global
    monkeypatch.setattr("services.redis_service.get_redis", lambda: fake_redis)

    ok = await phone_api._check_and_increment_connections()

    assert ok is False
    assert fake_redis.decr_calls == 1


@pytest.mark.asyncio
async def test_check_and_increment_connections_local_fallback(monkeypatch) -> None:
    fake_redis = _FakeRedis(connected=False)
    monkeypatch.setattr("services.redis_service.get_redis", lambda: fake_redis)
    monkeypatch.setattr(phone_api, "_local_connections", phone_api._MAX_CONCURRENT_CALLS - 1)

    first = await phone_api._check_and_increment_connections()
    second = await phone_api._check_and_increment_connections()

    assert first is True
    assert second is False


@pytest.mark.asyncio
async def test_decrement_connections_uses_local_floor(monkeypatch) -> None:
    fake_redis = _FakeRedis(connected=False)
    monkeypatch.setattr("services.redis_service.get_redis", lambda: fake_redis)
    monkeypatch.setattr(phone_api, "_local_connections", 1)

    await phone_api._decrement_connections()
    await phone_api._decrement_connections()

    assert phone_api._local_connections == 0


def test_get_agent_manager_returns_cached_singleton(monkeypatch) -> None:
    created = {"orchestrators": 0, "managers": 0}

    class _FakeOrchestrator:
        def __init__(self, **kwargs) -> None:
            created["orchestrators"] += 1
            self.kwargs = kwargs

    class _FakeManagerType:
        def __init__(self, orchestrator) -> None:
            created["managers"] += 1
            self.orchestrator = orchestrator

    monkeypatch.setattr(phone_api, "_AGENT_MANAGER", None)
    monkeypatch.setattr(phone_api, "StreamingOrchestrator", _FakeOrchestrator)
    monkeypatch.setattr(phone_api, "PhoneAgentManager", _FakeManagerType)

    first = phone_api.get_agent_manager()
    second = phone_api.get_agent_manager()

    assert first is second
    assert created["orchestrators"] == 1
    assert created["managers"] == 1


def test_start_browser_call_returns_503_when_redis_capacity_reached(monkeypatch) -> None:
    manager = _FakeManager(
        start_response=PhoneCallStartResponse(
            call_id=str(uuid.uuid4()),
            browser_stream_websocket_url=None,
            expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5),
            metadata={},
        )
    )
    app = _build_phone_app(manager)
    client = TestClient(app)
    max_global = phone_api._MAX_CONCURRENT_CALLS * phone_api._UVICORN_WORKERS
    fake_redis = _FakeRedis(connected=True, current=str(max_global))

    monkeypatch.setattr("services.redis_service.get_redis", lambda: fake_redis)

    response = client.post("/api/phone/browser/calls/start", json={})

    assert response.status_code == 503
    assert "Server at capacity" in response.json()["detail"]


def test_start_browser_call_handles_geo_lookup_failure(monkeypatch) -> None:
    manager = _FakeManager(
        start_response=PhoneCallStartResponse(
            call_id=str(uuid.uuid4()),
            browser_stream_websocket_url=None,
            expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5),
            metadata={},
        )
    )
    app = _build_phone_app(manager)
    client = TestClient(app)
    fake_redis = _FakeRedis(connected=False)

    async def _raise_geo(_ip: str):
        raise RuntimeError("geo service unavailable")

    monkeypatch.setattr("services.redis_service.get_redis", lambda: fake_redis)
    monkeypatch.setattr(
        "common.geo_utils.GeoLocationService.extract_client_ip",
        lambda _request: "1.2.3.4",
    )
    monkeypatch.setattr(
        "common.geo_utils.GeoLocationService.get_location_from_ip",
        _raise_geo,
    )
    monkeypatch.setattr(phone_api, "_local_connections", 0)

    response = client.post(
        "/api/phone/browser/calls/start",
        json={"organization_id": str(uuid.uuid4())},
    )

    assert response.status_code == 201


def test_inject_context_and_skip_research_return_404_when_call_missing(monkeypatch) -> None:
    repo = _FakeSessionRepo(sessions={})
    manager = _FakeManager()
    app = _build_phone_app(manager)
    client = TestClient(app)
    call_id = uuid.uuid4()

    monkeypatch.setattr(phone_api, "_SESSION_REPOSITORY", repo)

    context_response = client.post(
        f"/api/phone/calls/{call_id}/inject-context",
        json={
            "company_name": "Acme",
            "what_they_do": "Workflow software",
            "who_they_sell_to": "B2B teams",
            "industry": "SaaS",
            "domain": "acme.com",
            "research_successful": True,
        },
    )
    skip_response = client.post(f"/api/phone/calls/{call_id}/skip-research")

    assert context_response.status_code == 404
    assert skip_response.status_code == 404


def test_end_phone_call_returns_ended_status(monkeypatch) -> None:
    manager = _FakeManager()
    app = _build_phone_app(manager)
    client = TestClient(app)
    call_id = uuid.uuid4()

    response = client.post(f"/api/phone/calls/{call_id}/end")

    assert response.status_code == 202
    assert response.json() == {"status": "ended"}
    assert manager.ended_calls == [call_id]


@pytest.mark.asyncio
async def test_browser_media_stream_rejects_missing_session(monkeypatch) -> None:
    call_id = uuid.uuid4()
    repo = _FakeSessionRepo(sessions={})
    ws = _RouteWebSocket(query_params={"call_id": str(call_id)})

    monkeypatch.setattr(phone_api, "_SESSION_REPOSITORY", repo)
    monkeypatch.setattr(phone_api, "get_agent_manager", lambda: _FakeManager())

    await phone_api.browser_media_stream(ws)

    assert ws.accepted_count == 1
    assert ws.closed == [{"code": 4404, "reason": "session not found"}]


@pytest.mark.asyncio
async def test_browser_media_stream_handles_websocket_disconnect(monkeypatch) -> None:
    call_id = uuid.uuid4()
    session = PhoneCallSession(
        call_id=call_id,
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    repo = _FakeSessionRepo(sessions={call_id: session})
    ws = _RouteWebSocket(query_params={"call_id": str(call_id)})
    decrement_calls: list[int] = []

    class _DisconnectingAgent:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs

        async def run(self) -> None:
            raise phone_api.WebSocketDisconnect(code=1000)

    async def _available() -> bool:
        return True

    async def _decrement() -> None:
        decrement_calls.append(1)

    monkeypatch.setattr(phone_api, "_SESSION_REPOSITORY", repo)
    monkeypatch.setattr(phone_api, "get_agent_manager", lambda: _FakeManager())
    monkeypatch.setattr(phone_api, "_check_and_increment_connections", _available)
    monkeypatch.setattr(phone_api, "_decrement_connections", _decrement)
    monkeypatch.setattr(phone_api, "PipecatVoiceAgent", _DisconnectingAgent)

    await phone_api.browser_media_stream(ws)

    assert decrement_calls == [1]
    assert ws.closed == []


@pytest.mark.asyncio
async def test_browser_media_stream_closes_on_unexpected_agent_error(monkeypatch) -> None:
    call_id = uuid.uuid4()
    session = PhoneCallSession(
        call_id=call_id,
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    repo = _FakeSessionRepo(sessions={call_id: session})
    ws = _RouteWebSocket(query_params={"call_id": str(call_id)})
    decrement_calls: list[int] = []

    class _FailingAgent:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs

        async def run(self) -> None:
            raise RuntimeError("boom")

    async def _available() -> bool:
        return True

    async def _decrement() -> None:
        decrement_calls.append(1)

    monkeypatch.setattr(phone_api, "_SESSION_REPOSITORY", repo)
    monkeypatch.setattr(phone_api, "get_agent_manager", lambda: _FakeManager())
    monkeypatch.setattr(phone_api, "_check_and_increment_connections", _available)
    monkeypatch.setattr(phone_api, "_decrement_connections", _decrement)
    monkeypatch.setattr(phone_api, "PipecatVoiceAgent", _FailingAgent)

    await phone_api.browser_media_stream(ws)

    assert decrement_calls == [1]
    assert ws.closed == [{"code": None, "reason": None}]
