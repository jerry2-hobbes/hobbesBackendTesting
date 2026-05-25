from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytestmark = pytest.mark.unit

from voice_pipeline.core.models import PhoneCallSession, PhoneCallStartRequest, PhoneCallStatus
from voice_pipeline.services.streaming_orchestrator import StreamingOrchestrator


@dataclass
class _FakeCallSessionRepository:
    created: list[PhoneCallSession] = field(default_factory=list)
    updated: list[PhoneCallSession] = field(default_factory=list)
    by_call_id: dict[uuid.UUID, PhoneCallSession] = field(default_factory=dict)

    async def create_session(self, session: PhoneCallSession) -> PhoneCallSession:
        self.created.append(session)
        self.by_call_id[session.call_id] = session
        return session

    async def update_session(self, session: PhoneCallSession) -> PhoneCallSession:
        self.updated.append(session)
        self.by_call_id[session.call_id] = session
        return session

    async def get_by_call_id(self, call_id: uuid.UUID) -> PhoneCallSession | None:
        return self.by_call_id.get(call_id)


@pytest.mark.asyncio
async def test_start_call_creates_in_progress_session_with_browser_metadata(monkeypatch) -> None:
    repo = _FakeCallSessionRepository()
    orchestrator = StreamingOrchestrator(call_session_repository=repo)
    broadcasts: list[tuple[str, str, dict]] = []

    async def _broadcast(call_id: str, status: str, metadata: dict) -> None:
        broadcasts.append((call_id, status, metadata))

    monkeypatch.setattr(
        "voice_pipeline.services.streaming_orchestrator.notifier.broadcast_status",
        _broadcast,
    )
    monkeypatch.setattr(orchestrator, "_load_presentation_metadata", AsyncMock())
    monkeypatch.setattr(orchestrator, "_load_sales_agent_calendar_link", AsyncMock())

    request = PhoneCallStartRequest(
        organization_id=str(uuid.uuid4()),
        widget_user_id="widget-user-1",
        name="Taylor Buyer",
        email="buyer@example.com",
        phone="+1 415 555 0100",
        business="Acme",
        metadata={
            "source": "widget",
            "research_pending": True,
            "research_domain": "example.com",
            "phone_transport": "realtime-pipecat",
        },
        research_pending=True,
        research_domain="example.com",
    )

    response = await orchestrator.start_call(request)

    assert repo.created, "session should be created"
    created = repo.created[0]
    assert created.status == PhoneCallStatus.IN_PROGRESS
    assert created.metadata["channel"] == "browser"
    assert created.metadata["call_session_status"] == "in_progress"
    assert created.metadata["organization_id"] == request.organization_id
    assert created.metadata["research_pending"] is True
    assert created.metadata["research_domain"] == "example.com"
    assert created.metadata["phone_transport"] == "websocket"
    assert created.metadata["name"] == "Taylor Buyer"
    assert created.metadata["phone"] == "+1 415 555 0100"
    assert created.metadata["business"] == "Acme"
    assert created.name == "Taylor Buyer"
    assert created.email == "buyer@example.com"
    assert created.phone == "+1 415 555 0100"
    assert created.business == "Acme"

    assert response.call_id == str(created.call_id)
    assert response.metadata["call_id"] == str(created.call_id)
    assert response.metadata["phone_transport"] == "websocket"
    assert broadcasts and broadcasts[0][1] == "in_progress"


@pytest.mark.asyncio
async def test_start_call_forces_production_to_websocket_when_sales_agent_uses_realtime(monkeypatch) -> None:
    repo = _FakeCallSessionRepository()
    orchestrator = StreamingOrchestrator(call_session_repository=repo)

    async def _broadcast(call_id: str, status: str, metadata: dict) -> None:
        return None

    async def _get_sales_agent_for_org(_organization_id: str):
        return SimpleNamespace(
            calendar_link="https://cal.com/acme/demo",
            phone_transport="realtime-pipecat",
        )

    monkeypatch.setattr(
        "voice_pipeline.services.streaming_orchestrator.notifier.broadcast_status",
        _broadcast,
    )
    monkeypatch.setattr(orchestrator, "_load_presentation_metadata", AsyncMock())
    monkeypatch.setattr(
        "voice_pipeline.services.streaming_orchestrator.get_sales_agent_for_org",
        _get_sales_agent_for_org,
    )

    request = PhoneCallStartRequest(
        organization_id=str(uuid.uuid4()),
        widget_user_id="widget-user-1",
        metadata={
            "phone_transport": "realtime-pipecat",
            "prompt_label": "production",
        },
    )

    response = await orchestrator.start_call(request)

    assert repo.updated, "session should be updated after sales agent config loads"
    updated = repo.updated[-1]
    assert updated.metadata["phone_transport"] == "websocket"
    assert updated.calendar_link == "https://cal.com/acme/demo"
    assert response.metadata["phone_transport"] == "websocket"


@pytest.mark.asyncio
async def test_start_call_allows_realtime_for_staging_prompt(monkeypatch) -> None:
    repo = _FakeCallSessionRepository()
    orchestrator = StreamingOrchestrator(call_session_repository=repo)

    async def _broadcast(call_id: str, status: str, metadata: dict) -> None:
        return None

    async def _get_sales_agent_for_org(_organization_id: str):
        return SimpleNamespace(
            calendar_link="https://cal.com/acme/demo",
            phone_transport="realtime-pipecat",
        )

    monkeypatch.setattr(
        "voice_pipeline.services.streaming_orchestrator.notifier.broadcast_status",
        _broadcast,
    )
    monkeypatch.setattr(orchestrator, "_load_presentation_metadata", AsyncMock())
    monkeypatch.setattr(
        "voice_pipeline.services.streaming_orchestrator.get_sales_agent_for_org",
        _get_sales_agent_for_org,
    )

    request = PhoneCallStartRequest(
        organization_id=str(uuid.uuid4()),
        widget_user_id="widget-user-1",
        metadata={"prompt_label": "staging"},
    )

    response = await orchestrator.start_call(request)

    assert repo.updated, "session should be updated after sales agent config loads"
    updated = repo.updated[-1]
    assert updated.metadata["phone_transport"] == "realtime-pipecat"
    assert updated.calendar_link == "https://cal.com/acme/demo"
    assert response.metadata["phone_transport"] == "realtime-pipecat"


@pytest.mark.asyncio
async def test_end_call_marks_session_completed_and_broadcasts(monkeypatch) -> None:
    repo = _FakeCallSessionRepository()
    existing = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    repo.by_call_id[existing.call_id] = existing
    orchestrator = StreamingOrchestrator(call_session_repository=repo)
    broadcasts: list[tuple[str, str, dict]] = []

    async def _broadcast(call_id: str, status: str, metadata: dict) -> None:
        broadcasts.append((call_id, status, metadata))

    monkeypatch.setattr(
        "voice_pipeline.services.streaming_orchestrator.notifier.broadcast_status",
        _broadcast,
    )

    await orchestrator.end_call(existing.call_id)

    assert repo.updated, "session should be updated"
    assert repo.updated[-1].status == PhoneCallStatus.COMPLETED
    assert broadcasts and broadcasts[-1][1] == "completed"
