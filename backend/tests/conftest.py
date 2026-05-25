from __future__ import annotations

import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

# Ensure `backend/` is importable when pytest is launched from outside this dir.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from voice_pipeline.core.models import PhoneCallSession, PhoneCallStatus


def pytest_configure(config: pytest.Config) -> None:
    # Ensure marker registration even when pytest ini discovery varies by runner.
    config.addinivalue_line("markers", "unit: marks tests as unit tests")
    config.addinivalue_line("markers", "integration: marks tests as integration tests")


@dataclass
class FakeWebSocket:
    sent_json: list[dict[str, Any]] = field(default_factory=list)
    sent_text: list[str] = field(default_factory=list)
    closed: list[dict[str, Any]] = field(default_factory=list)

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent_json.append(payload)

    async def send_text(self, payload: str) -> None:
        self.sent_text.append(payload)

    async def close(self, code: int | None = None, reason: str | None = None) -> None:
        self.closed.append({"code": code, "reason": reason})


@pytest.fixture
def fake_websocket() -> FakeWebSocket:
    return FakeWebSocket()


@pytest.fixture
def sample_call_session() -> PhoneCallSession:
    return PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        name="Taylor Test",
        email="tester@example.com",
        phone="+1 (415) 555-0100",
        business="Test Company",
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"organization_id": str(uuid.uuid4()), "channel": "browser", "name": "Taylor Test"},
    )
