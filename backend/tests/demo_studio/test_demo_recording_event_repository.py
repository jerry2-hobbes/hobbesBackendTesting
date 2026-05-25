from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from db.repositories.demo_recording_event_repository import DemoRecordingEventRepository

pytestmark = pytest.mark.unit


def _make_session(max_sequence: int = 0) -> AsyncMock:
    fake_result = MagicMock()
    fake_result.scalar.return_value = max_sequence
    session = AsyncMock()
    session.execute.return_value = fake_result
    session.add = MagicMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()
    return session


@pytest.mark.asyncio
async def test_create_events_bulk_assigns_contiguous_sequences() -> None:
    session = _make_session(max_sequence=3)
    repo = DemoRecordingEventRepository(session)

    events = await repo.create_events_bulk(
        "session-123",
        [
            {
                "event_type": "click",
                "event_data": {"selector": {"id": "first"}},
                "page_url": "https://example.com/1",
                "ms_since_start": 10,
            },
            {
                "event_type": "input",
                "event_data": {"selector": {"id": "second"}, "value": "abc"},
                "page_url": "https://example.com/2",
                "ms_since_start": 25,
            },
        ],
    )

    assert [event.sequence for event in events] == [4, 5]
    assert [event.relative_ms for event in events] == [10, 25]
    assert session.add.call_count == 2
    session.commit.assert_awaited_once()
    assert session.refresh.await_count == 2


@pytest.mark.asyncio
async def test_create_events_bulk_returns_empty_list_for_no_events() -> None:
    session = _make_session(max_sequence=0)
    repo = DemoRecordingEventRepository(session)

    events = await repo.create_events_bulk("session-123", [])

    assert events == []
    session.add.assert_not_called()
    session.commit.assert_not_awaited()
