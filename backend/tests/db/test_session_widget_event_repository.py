from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from db.repositories.session_widget_event_repository import (
    VALID_WIDGET_EVENT_TYPES,
    SessionWidgetEventRepository,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_session(sequence: int = 1) -> AsyncMock:
    """Fake async SQLAlchemy session that returns *sequence* for scalar queries."""
    fake_result = MagicMock()
    fake_result.scalar.return_value = sequence
    session = AsyncMock()
    session.execute.return_value = fake_result
    return session


def _make_repo(sequence: int = 1) -> tuple[SessionWidgetEventRepository, AsyncMock]:
    session = _make_session(sequence=sequence)
    return SessionWidgetEventRepository(session), session


# ---------------------------------------------------------------------------
# VALID_WIDGET_EVENT_TYPES
# ---------------------------------------------------------------------------


def test_valid_widget_event_types_contains_expected_events() -> None:
    expected = {
        "mic_muted",
        "mic_unmuted",
        "speaker_muted",
        "speaker_unmuted",
        "message_sent_chat",
        "message_sent_voice",
        "message_sent_suggestion",
        "chat_opened",
        "chat_closed",
        "content_video_received",
        "content_playlist_received",
        "content_video_mount",
        "content_video_loadstart",
        "content_video_loadeddata",
        "content_video_canplay",
        "content_video_first_frame",
        "content_video_error",
        "hobbes_cta_clicked",
        "hobbes_lead_submitted",
        "hobbes_session_started",
        "hobbes_session_engaged",
        "hobbes_meeting_clicked",
        "hobbes_meeting_confirmed",
    }
    assert VALID_WIDGET_EVENT_TYPES == expected


def test_valid_widget_event_types_is_frozenset() -> None:
    assert isinstance(VALID_WIDGET_EVENT_TYPES, frozenset)


# ---------------------------------------------------------------------------
# add_event – validation errors
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_add_event_raises_on_empty_event_type() -> None:
    repo, _ = _make_repo()
    with pytest.raises(ValueError, match="event_type cannot be empty"):
        await repo.add_event(
            session_id=None,
            call_id=str(uuid.uuid4()),
            event_data={"event_type": ""},
        )


@pytest.mark.asyncio
async def test_add_event_raises_on_none_event_type() -> None:
    repo, _ = _make_repo()
    with pytest.raises(ValueError, match="event_type cannot be empty"):
        await repo.add_event(
            session_id=None,
            call_id=str(uuid.uuid4()),
            event_data={"event_type": None},
        )


@pytest.mark.asyncio
async def test_add_event_raises_on_whitespace_only_event_type() -> None:
    repo, _ = _make_repo()
    with pytest.raises(ValueError, match="event_type cannot be empty"):
        await repo.add_event(
            session_id=None,
            call_id=str(uuid.uuid4()),
            event_data={"event_type": "   "},
        )


@pytest.mark.asyncio
async def test_add_event_raises_on_unknown_event_type() -> None:
    repo, _ = _make_repo()
    with pytest.raises(ValueError, match="Unknown event_type"):
        await repo.add_event(
            session_id=None,
            call_id=str(uuid.uuid4()),
            event_data={"event_type": "button_clicked"},
        )


# ---------------------------------------------------------------------------
# add_event – happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_add_event_creates_widget_event_with_correct_fields() -> None:
    call_id = str(uuid.uuid4())
    repo, session = _make_repo(sequence=3)

    event = await repo.add_event(
        session_id=None,
        call_id=call_id,
        event_data={"event_type": "mic_muted", "metadata_json": {"source": "user"}},
    )

    assert event.event_type == "mic_muted"
    assert event.call_id == call_id
    assert event.session_recording_id is None
    assert event.sequence == 3
    assert event.metadata_json == {"source": "user"}
    session.add.assert_called_once_with(event)
    session.commit.assert_awaited()


@pytest.mark.asyncio
async def test_add_event_strips_whitespace_before_validating() -> None:
    """A whitespace-padded but otherwise valid event type should succeed."""
    repo, _ = _make_repo()

    event = await repo.add_event(
        session_id=None,
        call_id=str(uuid.uuid4()),
        event_data={"event_type": "  mic_unmuted  "},
    )

    assert event.event_type == "mic_unmuted"


@pytest.mark.asyncio
async def test_add_event_without_session_id_skips_backfill() -> None:
    repo, _ = _make_repo()
    repo.attach_session_to_call_records = AsyncMock()

    await repo.add_event(
        session_id=None,
        call_id=str(uuid.uuid4()),
        event_data={"event_type": "chat_opened"},
    )

    repo.attach_session_to_call_records.assert_not_called()


@pytest.mark.asyncio
async def test_add_event_with_session_id_triggers_backfill() -> None:
    call_id = str(uuid.uuid4())
    session_id = str(uuid.uuid4())
    repo, _ = _make_repo()
    repo.attach_session_to_call_records = AsyncMock()

    await repo.add_event(
        session_id=session_id,
        call_id=call_id,
        event_data={"event_type": "chat_closed"},
    )

    repo.attach_session_to_call_records.assert_awaited_once_with(
        session_id=session_id, call_id=call_id
    )


@pytest.mark.asyncio
async def test_add_event_assigns_session_recording_id_when_provided() -> None:
    session_id = str(uuid.uuid4())
    repo, _ = _make_repo()
    repo.attach_session_to_call_records = AsyncMock()

    event = await repo.add_event(
        session_id=session_id,
        call_id=str(uuid.uuid4()),
        event_data={"event_type": "speaker_muted"},
    )

    assert event.session_recording_id == session_id


# ---------------------------------------------------------------------------
# attach_session_to_call_records
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_attach_session_executes_lock_then_update() -> None:
    repo, session = _make_repo()

    await repo.attach_session_to_call_records(
        session_id=str(uuid.uuid4()),
        call_id=str(uuid.uuid4()),
    )

    # _acquire_call_lock (1 execute) + bulk update (1 execute)
    assert session.execute.await_count == 2
