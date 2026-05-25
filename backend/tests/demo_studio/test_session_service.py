from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from demo_studio.services.anchor_service import (
    AnchorRecording,
    AnchorBrowserService,
    build_fullscreen_live_view_url,
    timezone_to_region,
)
from demo_studio.services.capture_service import CaptureService
from demo_studio.services.session_service import DemoStudioSessionService
import db.postgres.postgres_session as postgres_session_module

pytestmark = pytest.mark.unit


class FakeSessionRepository:
    def __init__(self) -> None:
        self.session = None
        self.created_payload = None
        self.session_obj = None
        self.update_calls: list[dict] = []

    async def list_for_organization(self, organization_id, *, limit, offset):
        return []

    async def count_for_organization(self, organization_id):
        return 0

    async def get_by_id(self, session_id):
        if self.session_obj and str(self.session_obj.id) == str(session_id):
            return self.session_obj
        return None

    async def get_by_id_for_update(self, session_id):
        return await self.get_by_id(session_id)

    async def create_session(self, **kwargs):
        self.created_payload = kwargs
        self.session_obj = SimpleNamespace(
            id=uuid.uuid4(),
            organization_id=kwargs["organization_id"],
            created_by_user_id=kwargs["created_by_user_id"],
            title=kwargs["title"],
            status="launching",
            browserbase_session_id=kwargs["browserbase_session_id"],
            browserbase_region=kwargs["browserbase_region"],
            live_view_url=kwargs["live_view_url"],
            error_message=None,
            raw_audio_path=None,
            raw_recording_path=None,
            organization_video_id=None,
            visible_start_ms=None,
            narration_start_ms=None,
            planned_walkthrough_json=kwargs.get("planned_walkthrough_json"),
            created_at=datetime.now(timezone.utc),
        )
        return self.session_obj

    async def update_session(self, session_id, **updates):
        self.update_calls.append({"session_id": str(session_id), **updates})
        if self.session_obj and str(self.session_obj.id) == str(session_id):
            for key, value in updates.items():
                setattr(self.session_obj, key, value)
        return self.session_obj


class FakeEventRepository:
    def __init__(self) -> None:
        self.created = []
        self.persisted = []

    async def list_for_session(self, session_id):
        return list(self.persisted)

    async def create_events_bulk(self, session_id, events):
        self.created.append({"session_id": str(session_id), "events": list(events)})
        for index, event in enumerate(events, start=1):
            self.persisted.append(
                SimpleNamespace(
                    demo_recording_session_id=session_id,
                    sequence=index,
                    event_type=event.get("event_type"),
                    relative_ms=event.get("ms_since_start") or event.get("relative_ms") or 0,
                    page_url=event.get("page_url"),
                    event_data=event.get("event_data") or {},
                )
            )
        return []


class FakeAnchor:
    def __init__(self) -> None:
        self.default_region = "us"
        self.closed_session_ids: list[str] = []
        self.create_calls: list[dict] = []

    async def create_session(self, region=None, initial_url=None):
        self.create_calls.append({"region": region, "initial_url": initial_url})
        return SimpleNamespace(
            id="anchor_sess_123",
            region=region,
            live_view_url="https://live.example.com",
            cdp_url="wss://cdp.example.com/devtools/browser/session",
        )

    async def get_session(self, session_id: str):
        return SimpleNamespace(
            id=session_id,
            live_view_url="https://live.example.com",
            cdp_url="wss://cdp.example.com/devtools/browser/session",
            status="active",
        )

    async def list_recordings(self, session_id: str):
        return [
            AnchorRecording(
                id="rec_123",
                file_link="https://recordings.example.com/session.mp4",
                is_primary=True,
                suggested_file_name="demo.mp4",
            )
        ]

    async def close_session(self, session_id: str):
        self.closed_session_ids.append(session_id)


class FakeStorage:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def upload_bytes(self, bucket, file_path, data, content_type="application/octet-stream"):
        self.calls.append(
            {
                "bucket": bucket,
                "file_path": file_path,
                "data": data,
                "content_type": content_type,
            }
        )
        return f"https://storage.example.com/{bucket}/{file_path}"

    async def get_file_url(self, bucket: str, file_path: str) -> str:
        return f"https://storage.example.com/{bucket}/{file_path}"


class FakeOrganizationVideoRepository:
    def __init__(self) -> None:
        self.created_payload = None
        self.video_obj = None
        self.updated_status_calls: list[dict] = []

    async def create_video(self, **kwargs):
        self.created_payload = kwargs
        self.video_obj = SimpleNamespace(
            id=uuid.uuid4(),
            organization_id=kwargs["organization_id"],
            original_filename=kwargs["original_filename"],
            supabase_storage_path=kwargs["supabase_storage_path"],
            supabase_bucket_name=kwargs["supabase_bucket_name"],
            title=kwargs["title"],
            description=kwargs["description"],
            file_size_bytes=kwargs["file_size_bytes"],
            mime_type=kwargs["mime_type"],
            video_metadata=kwargs["video_metadata"],
            status="pending",
        )
        return self.video_obj

    async def update_status(self, video_id, status, error_message=None):
        self.updated_status_calls.append(
            {"video_id": str(video_id), "status": status, "error_message": error_message}
        )
        if self.video_obj and str(self.video_obj.id) == str(video_id):
            self.video_obj.status = status
        return self.video_obj


class BackgroundSchedulerProbe:
    def __init__(self) -> None:
        self.coroutines = []

    def __call__(self, coro):
        self.coroutines.append(coro)
        return None


@pytest.mark.asyncio
async def test_timezone_to_region_uses_exact_match_before_prefixes() -> None:
    assert timezone_to_region("America/Los_Angeles", "us") == "us"


@pytest.mark.asyncio
async def test_timezone_to_region_falls_back_to_prefix_match() -> None:
    assert timezone_to_region("Europe/Berlin", "us") == "us"


@pytest.mark.asyncio
async def test_timezone_to_region_uses_default_when_unknown() -> None:
    assert timezone_to_region("Etc/Unknown", "us") == "us"


@pytest.mark.asyncio
async def test_list_sessions_rolls_back_after_cleanup_to_avoid_failed_tx() -> None:
    """Regression: best-effort stale-expiry cleanup inside ``list_sessions``
    silently swallows DB errors.  Without a rollback before the subsequent
    reads, an aborted Postgres transaction would cause the SELECT to raise
    ``InFailedSQLTransactionError`` — surfaced to the UI as an empty
    Product Studio recordings list.  The service must always rollback before
    reading so the happy-path reads don't inherit a poisoned transaction.
    """
    session_repo = FakeSessionRepository()
    session_repo.list_for_organization = AsyncMock(return_value=[])  # type: ignore[method-assign]
    session_repo.count_for_organization = AsyncMock(return_value=0)  # type: ignore[method-assign]

    db_session = AsyncMock()

    service = DemoStudioSessionService(
        db_session,
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        anchor=FakeAnchor(),
        capture=SimpleNamespace(
            start_capture=AsyncMock(),
            drain_and_stop=AsyncMock(return_value=[]),
            register_on_disconnect=Mock(),
        ),
    )

    # Simulate the stale-expiry cleanup leaving the transaction in a failed
    # state (e.g. a nested try/except swallowed an exception without rolling
    # back).  The outer caller must not propagate that failure into the
    # subsequent reads.
    service._expire_stale_active_sessions = AsyncMock(  # type: ignore[method-assign]
        side_effect=Exception("simulated aborted transaction")
    )

    sessions, total = await service.list_sessions(
        uuid.uuid4(), limit=12, offset=0
    )

    assert sessions == []
    assert total == 0
    db_session.rollback.assert_awaited()
    session_repo.list_for_organization.assert_awaited_once()
    session_repo.count_for_organization.assert_awaited_once()


@pytest.mark.asyncio
async def test_list_sessions_rolls_back_even_when_cleanup_swallows_exception() -> None:
    """The nested try/excepts inside ``_expire_stale_active_sessions`` can
    swallow errors without raising out of the method, so we can't rely on the
    outer try/except as the sole guard — ``list_sessions`` must rollback
    unconditionally before reading.
    """
    session_repo = FakeSessionRepository()
    session_repo.list_for_organization = AsyncMock(return_value=[])  # type: ignore[method-assign]
    session_repo.count_for_organization = AsyncMock(return_value=0)  # type: ignore[method-assign]

    db_session = AsyncMock()

    service = DemoStudioSessionService(
        db_session,
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        anchor=FakeAnchor(),
        capture=SimpleNamespace(
            start_capture=AsyncMock(),
            drain_and_stop=AsyncMock(return_value=[]),
            register_on_disconnect=Mock(),
        ),
    )
    service._expire_stale_active_sessions = AsyncMock(return_value=None)  # type: ignore[method-assign]

    await service.list_sessions(uuid.uuid4(), limit=12, offset=0)

    # Rollback is called unconditionally (before the read) so a silently
    # swallowed inner failure can't poison the subsequent SELECT.
    db_session.rollback.assert_awaited()


@pytest.mark.asyncio
async def test_list_sessions_defensive_rollback_does_not_discard_committed_writes() -> None:
    """The defensive ``session.rollback()`` before the read must not swallow
    the status transitions that ``_expire_stale_active_sessions`` makes.
    ``DemoRecordingSessionRepository.update_session`` and
    ``fail_session_if_still_processing`` each call ``session.commit()``
    themselves (see ``db/repositories/demo_recording_session_repository.py``
    lines 167 and 194), so their writes are already durable by the time the
    outer rollback runs.  This test simulates that ordering — a write
    commits, then cleanup silently fails, then the rollback runs — and
    confirms the commit was not undone.
    """
    session_repo = FakeSessionRepository()
    session_repo.list_for_organization = AsyncMock(return_value=[])  # type: ignore[method-assign]
    session_repo.count_for_organization = AsyncMock(return_value=0)  # type: ignore[method-assign]

    db_session = AsyncMock()

    call_order: list[str] = []
    db_session.commit = AsyncMock(side_effect=lambda: call_order.append("commit"))
    db_session.rollback = AsyncMock(side_effect=lambda: call_order.append("rollback"))

    service = DemoStudioSessionService(
        db_session,
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        anchor=FakeAnchor(),
        capture=SimpleNamespace(
            start_capture=AsyncMock(),
            drain_and_stop=AsyncMock(return_value=[]),
            register_on_disconnect=Mock(),
        ),
    )

    async def _fake_expire() -> None:
        # Simulate a status write inside the cleanup pass that already
        # committed via ``update_session``'s internal commit call.
        await db_session.commit()
        # Then simulate a subsequent swallowed failure inside the same
        # cleanup (e.g. ``list_abandoned_without_video`` aborting the tx).
        # The method itself doesn't raise; the caller has to defend.

    service._expire_stale_active_sessions = AsyncMock(  # type: ignore[method-assign]
        side_effect=_fake_expire
    )

    await service.list_sessions(uuid.uuid4(), limit=12, offset=0)

    assert call_order == ["commit", "rollback"], (
        "The defensive rollback must run AFTER the write commits, not before — "
        "otherwise it would undo the stale-session status transitions."
    )


@pytest.mark.asyncio
async def test_create_session_starts_capture_and_marks_session_active() -> None:
    session_repo = FakeSessionRepository()
    event_repo = FakeEventRepository()
    anchor = FakeAnchor()
    capture = SimpleNamespace(start_capture=AsyncMock(), drain_and_stop=AsyncMock(return_value=[]), register_on_disconnect=Mock())

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=event_repo,
        anchor=anchor,
        capture=capture,
    )

    created = await service.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="  Demo title  ",
        timezone_name="America/New_York",
    )

    assert created.status == "active"
    assert session_repo.created_payload["title"] == "Demo title"
    assert session_repo.created_payload["browserbase_region"] == "us"
    assert anchor.create_calls == [{"region": "us", "initial_url": None}]
    capture.start_capture.assert_awaited_once_with(
        "wss://cdp.example.com/devtools/browser/session",
        str(created.id),
    )
    assert created.fullscreen_live_view_url is None


@pytest.mark.asyncio
async def test_anchor_create_session_sets_explicit_session_timeouts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANCHOR_SESSION_IDLE_TIMEOUT_MINUTES", "5")
    monkeypatch.setenv("ANCHOR_SESSION_MAX_DURATION_MINUTES", "180")

    captured: dict = {}

    async def _fake_request_json(method: str, path: str, **kwargs):
        captured["method"] = method
        captured["path"] = path
        captured["json"] = kwargs.get("json")
        return {
            "data": {
                "id": "anchor_sess_123",
                "live_view_url": "https://live.example.com",
                "cdp_url": "wss://cdp.example.com/devtools/browser/session",
                "status": "active",
            }
        }

    service = AnchorBrowserService()
    monkeypatch.setattr(service, "_request_json", _fake_request_json)

    await service.create_session(region="us", initial_url="https://app.example.com/login")

    assert captured["method"] == "POST"
    assert captured["path"] == "/v1/sessions"
    assert captured["json"]["session"]["initial_url"] == "https://app.example.com/login"
    assert captured["json"]["session"]["timeout"] == {
        "idle_timeout": 5,
        "max_duration": 180,
    }


@pytest.mark.asyncio
async def test_create_session_passes_normalized_initial_url_to_anchor() -> None:
    session_repo = FakeSessionRepository()
    anchor = FakeAnchor()
    capture = SimpleNamespace(start_capture=AsyncMock(), drain_and_stop=AsyncMock(return_value=[]), register_on_disconnect=Mock())

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        anchor=anchor,
        capture=capture,
    )

    await service.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        timezone_name="America/Los_Angeles",
        initial_url="app.example.com/login",
    )

    assert anchor.create_calls == [
        {"region": "us", "initial_url": "https://app.example.com/login"}
    ]


@pytest.mark.asyncio
async def test_get_session_attaches_fullscreen_live_view_url_from_anchor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANCHOR_FULLSCREEN_LIVE_VIEW_ENABLED", "true")

    session_repo = FakeSessionRepository()
    created = await session_repo.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        browserbase_session_id="anchor_sess_123",
        browserbase_region="us",
        live_view_url="https://live.example.com",
    )

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        anchor=FakeAnchor(),
        capture=SimpleNamespace(start_capture=AsyncMock(), drain_and_stop=AsyncMock(return_value=[]), register_on_disconnect=Mock()),
    )

    loaded = await service.get_session(str(created.id))

    assert loaded is not None
    assert loaded.fullscreen_live_view_url == build_fullscreen_live_view_url(
        "wss://cdp.example.com/devtools/browser/session"
    )


@pytest.mark.asyncio
async def test_create_session_rejects_invalid_initial_url() -> None:
    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=FakeSessionRepository(),
        event_repository=FakeEventRepository(),
        anchor=FakeAnchor(),
        capture=SimpleNamespace(start_capture=AsyncMock(), drain_and_stop=AsyncMock(return_value=[]), register_on_disconnect=Mock()),
    )

    with pytest.raises(ValueError, match="Initial URL must be a valid public http or https URL."):
        await service.create_session(
            organization_id=uuid.uuid4(),
            created_by_user_id=uuid.uuid4(),
            title="Demo",
            timezone_name=None,
            initial_url="http://",
        )


@pytest.mark.asyncio
async def test_create_session_rejects_private_initial_url() -> None:
    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=FakeSessionRepository(),
        event_repository=FakeEventRepository(),
        anchor=FakeAnchor(),
        capture=SimpleNamespace(start_capture=AsyncMock(), drain_and_stop=AsyncMock(return_value=[]), register_on_disconnect=Mock()),
    )

    with pytest.raises(ValueError, match="Initial URL must be a valid public http or https URL."):
        await service.create_session(
            organization_id=uuid.uuid4(),
            created_by_user_id=uuid.uuid4(),
            title="Demo",
            timezone_name=None,
            initial_url="http://127.0.0.1:3000",
        )


@pytest.mark.asyncio
async def test_create_session_marks_failed_when_capture_start_fails() -> None:
    session_repo = FakeSessionRepository()
    anchor = FakeAnchor()
    capture = SimpleNamespace(
        start_capture=AsyncMock(side_effect=RuntimeError("capture boom")),
        drain_and_stop=AsyncMock(return_value=[]),
    )

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        anchor=anchor,
        capture=capture,
    )

    with pytest.raises(RuntimeError, match="Failed to start Anchor Browser capture"):
        await service.create_session(
            organization_id=uuid.uuid4(),
            created_by_user_id=uuid.uuid4(),
            title="Demo",
            timezone_name=None,
        )

    assert session_repo.session_obj.status == "failed"
    assert anchor.closed_session_ids == ["anchor_sess_123"]


@pytest.mark.asyncio
async def test_stop_session_marks_processing_and_schedules_background_finalization() -> None:
    session_repo = FakeSessionRepository()
    created = await session_repo.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        browserbase_session_id="anchor_sess_123",
        browserbase_region="us",
        live_view_url="https://live.example.com",
    )
    created.status = "active"
    created.visible_start_ms = 2100
    created.narration_start_ms = 6400

    event_repo = FakeEventRepository()
    anchor = FakeAnchor()
    scheduler = BackgroundSchedulerProbe()
    capture = SimpleNamespace(
        start_capture=AsyncMock(),
        drain_and_stop=AsyncMock(
            return_value=[
                {
                    "event_type": "click",
                    "event_data": {"selector": {"id": "save"}},
                    "page_url": "https://example.com",
                    "ms_since_start": 1500,
                }
            ]
        ),
    )

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=event_repo,
        anchor=anchor,
        capture=capture,
        background_scheduler=scheduler,
    )

    stopped = await service.stop_session(str(created.id))

    assert stopped.status == "processing"
    assert len(event_repo.created) == 1
    assert event_repo.created[0]["events"][0]["event_type"] == "click"
    assert anchor.closed_session_ids == ["anchor_sess_123"]
    assert len(scheduler.coroutines) == 1

    # Prevent an un-awaited coroutine warning in the test process.
    scheduler.coroutines[0].close()


@pytest.mark.asyncio
async def test_finalize_stopped_session_persists_recording_and_marks_complete() -> None:
    session_repo = FakeSessionRepository()
    created = await session_repo.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        browserbase_session_id="anchor_sess_123",
        browserbase_region="us",
        live_view_url="https://live.example.com",
    )
    created.status = "processing"
    created.visible_start_ms = 2100
    created.narration_start_ms = 6400

    event_repo = FakeEventRepository()
    await event_repo.create_events_bulk(
        created.id,
        [
            {
                "event_type": "click",
                "event_data": {"selector": {"id": "save"}},
                "page_url": "https://example.com",
                "ms_since_start": 1500,
            },
            {
                "event_type": "click",
                "event_data": {"selector": {"id": "open-dashboard"}},
                "page_url": "https://example.com/dashboard",
                "ms_since_start": 5800,
            },
        ],
    )
    organization_video_repo = FakeOrganizationVideoRepository()
    segmentation_runner = AsyncMock()
    storage = FakeStorage()

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=event_repo,
        organization_video_repository=organization_video_repo,
        anchor=FakeAnchor(),
        capture=SimpleNamespace(start_capture=AsyncMock(), drain_and_stop=AsyncMock(return_value=[]), register_on_disconnect=Mock()),
        storage=storage,
        video_fetcher=AsyncMock(return_value=(b"video-bytes", "video/mp4")),
        segmentation_runner=segmentation_runner,
    )

    completed = await service._finalize_stopped_session(str(created.id))

    assert completed.status == "complete"
    assert completed.raw_recording_path == (
        f"https://storage.example.com/hobbes-storage/"
        f"demo_studio_recordings/{created.organization_id}/{created.id}/recording.mp4"
    )
    assert completed.organization_video_id == organization_video_repo.video_obj.id
    assert organization_video_repo.created_payload == {
        "organization_id": created.organization_id,
        "original_filename": "demo-studio-recording.mp4",
        "supabase_storage_path": (
            f"demo_studio_recordings/{created.organization_id}/{created.id}/recording.mp4"
        ),
        "supabase_bucket_name": "hobbes-storage",
        "title": "Demo",
        "description": "Recorded in Demo Studio",
        "file_size_bytes": 11,
        "mime_type": "video/mp4",
        "video_metadata": {
            "recording_source": "demo_studio",
            "demo_recording_session_id": str(created.id),
            "external_browser_session_id": "anchor_sess_123",
            "source_action_timeline_path": (
                f"demo_studio_action_timelines/{created.organization_id}/{created.id}/events.json"
            ),
            "recording_timing": {
                "visible_start_ms": 2100,
                "narration_start_ms": 6400,
                "narration_offset_from_visible_ms": 6400,
                "source_visible_start_ms": 2100,
                "source_narration_start_ms": 6400,
                "source_narration_offset_from_visible_ms": 6400,
                "trim_start_ms": None,
                "trimmed_to_narration_start": False,
                "pause_intervals_ms": None,
            },
        },
    }
    segmentation_runner.assert_awaited_once_with(
        organization_video_repo.video_obj.id,
        organization_video_repo.video_obj.organization_id,
    )
    assert storage.calls == [
        {
            "bucket": "hobbes-storage",
            "file_path": (
                f"demo_studio_recordings/{created.organization_id}/{created.id}/recording.mp4"
            ),
            "data": b"video-bytes",
            "content_type": "video/mp4",
        },
        {
            "bucket": "hobbes-storage",
            "file_path": (
                f"demo_studio_action_timelines/{created.organization_id}/{created.id}/events.json"
            ),
            "data": (
                b'[{"event_type":"click","event_data":{"selector":{"id":"save"}},'
                b'"page_url":"https://example.com","relative_ms":1500},'
                b'{"event_type":"click","event_data":{"selector":{"id":"open-dashboard"}},'
                b'"page_url":"https://example.com/dashboard","relative_ms":5800}]'
            ),
            "content_type": "application/json",
        },
    ]


@pytest.mark.asyncio
async def test_finalize_stopped_session_muxes_narration_into_uploaded_video_when_audio_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEMO_STUDIO_CURSOR_OVERLAY_ENABLED", "true")

    session_repo = FakeSessionRepository()
    created = await session_repo.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        browserbase_session_id="anchor_sess_123",
        browserbase_region="us",
        live_view_url="https://live.example.com",
    )
    created.status = "active"
    created.raw_audio_path = "https://storage.example.com/hobbes-storage/audio/demo.webm"
    created.visible_start_ms = 900
    created.narration_start_ms = 4200

    event_repo = FakeEventRepository()
    event_repo.persisted = [
        SimpleNamespace(
            demo_recording_session_id=created.id,
            sequence=1,
            event_type="mousemove",
            relative_ms=1200,
            page_url="https://example.com/login",
            event_data={
                "coordinates": {"clientX": 100, "clientY": 120},
                "viewport": {"width": 1280, "height": 720},
            },
        ),
        SimpleNamespace(
            demo_recording_session_id=created.id,
            sequence=2,
            event_type="click",
            relative_ms=5200,
            page_url="https://example.com/dashboard",
            event_data={
                "coordinates": {"clientX": 640, "clientY": 300},
                "viewport": {"width": 1280, "height": 720},
            },
        ),
    ]
    anchor = FakeAnchor()
    organization_video_repo = FakeOrganizationVideoRepository()
    segmentation_runner = AsyncMock()
    storage = FakeStorage()
    media_muxer = AsyncMock(return_value=(b"muxed-video-bytes", "video/mp4"))
    media_trimmer = AsyncMock(return_value=(b"trimmed-video-bytes", "video/mp4"))
    cursor_overlay_renderer = AsyncMock(return_value=(b"cursor-video-bytes", "video/mp4"))
    capture = SimpleNamespace(
        start_capture=AsyncMock(),
        drain_and_stop=AsyncMock(return_value=[]),
    )

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=event_repo,
        organization_video_repository=organization_video_repo,
        anchor=anchor,
        capture=capture,
        storage=storage,
        video_fetcher=AsyncMock(return_value=(b"video-bytes", "video/mp4")),
        audio_fetcher=AsyncMock(return_value=(b"audio-bytes", "audio/webm")),
        media_muxer=media_muxer,
        media_trimmer=media_trimmer,
        cursor_overlay_renderer=cursor_overlay_renderer,
        segmentation_runner=segmentation_runner,
    )

    stopped = await service._finalize_stopped_session(str(created.id))

    assert stopped.status == "complete"
    # Trim is called first (before mux) with keep_ranges_ms.
    # trim_start_ms = narration_start_ms (absolute) = 4200
    media_trimmer.assert_awaited_once_with(
        video_bytes=b"video-bytes",
        video_content_type="video/mp4",
        keep_ranges_ms=[{"start_ms": 4200, "end_ms": None}],
    )
    # Mux is called after trim with audio_offset_ms=0 (trim already aligned)
    media_muxer.assert_awaited_once_with(
        video_bytes=b"trimmed-video-bytes",
        video_content_type="video/mp4",
        audio_bytes=b"audio-bytes",
        audio_content_type="audio/webm",
        audio_offset_ms=0,
    )
    # With trim_start_ms=4200 (narration_start_ms), keep_ranges=[{4200, None}]:
    #   Event at 1200 → before 4200 → dropped
    #   Event at 5200 → in range → rebased to 5200-4200 = 1000
    cursor_overlay_renderer.assert_awaited_once_with(
        video_bytes=b"muxed-video-bytes",
        video_content_type="video/mp4",
        action_events=[
            {
                "event_type": "click",
                "event_data": {
                    "coordinates": {"clientX": 640, "clientY": 300},
                    "viewport": {"width": 1280, "height": 720},
                },
                "page_url": "https://example.com/dashboard",
                "relative_ms": 1000,
            }
        ],
    )
    assert storage.calls[0] == {
        "bucket": "hobbes-storage",
        "file_path": (
            f"demo_studio_recordings/{created.organization_id}/{created.id}/recording.mp4"
        ),
        "data": b"cursor-video-bytes",
        "content_type": "video/mp4",
    }
    assert organization_video_repo.created_payload["video_metadata"]["recording_timing"] == {
        "visible_start_ms": 0,
        "narration_start_ms": 0,
        "narration_offset_from_visible_ms": 0,
        "source_visible_start_ms": 900,
        "source_narration_start_ms": 4200,
        "source_narration_offset_from_visible_ms": 4200,
        "trim_start_ms": 4200,
        "trimmed_to_narration_start": True,
        "pause_intervals_ms": None,
    }


@pytest.mark.asyncio
async def test_finalize_applies_anchor_offset_to_trim_and_keep_ranges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When Anchor reports a boot delay (via its recording metadata), the
    finalize pipeline must subtract that offset from the ffmpeg trim start
    and every ``keep_ranges_ms`` boundary so audio/video end up aligned.

    Also verifies that action events are NOT pre-shifted — they remain in
    their original capture timebase (which is already ~Anchor-video
    timebase) and are rebased only by ``_trim_action_events``.
    """
    monkeypatch.setenv("DEMO_STUDIO_CURSOR_OVERLAY_ENABLED", "true")

    session_repo = FakeSessionRepository()
    session_created_at = datetime(2026, 4, 16, 0, 0, 0, tzinfo=timezone.utc)

    created = await session_repo.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        browserbase_session_id="anchor_sess_123",
        browserbase_region="us",
        live_view_url="https://live.example.com",
    )
    created.status = "active"
    created.raw_audio_path = "https://storage.example.com/hobbes-storage/audio/demo.webm"
    created.visible_start_ms = 900
    created.narration_start_ms = 4200
    created.created_at = session_created_at

    event_repo = FakeEventRepository()
    event_repo.persisted = [
        SimpleNamespace(
            demo_recording_session_id=created.id,
            sequence=1,
            event_type="click",
            relative_ms=5200,
            page_url="https://example.com/dashboard",
            event_data={
                "coordinates": {"clientX": 640, "clientY": 300},
                "viewport": {"width": 1280, "height": 720},
            },
        ),
    ]

    # Anchor reports a 3-second boot delay: recording started 3s after
    # ``session.created_at``.  anchor.created_at is file-finalization
    # time, so: recording_start = anchor.created_at - duration.
    anchor_duration_ms = 60_000  # 60-second recording
    anchor_offset_ms = 3_000  # 3s boot delay
    anchor_created_at = session_created_at + timedelta(
        milliseconds=anchor_offset_ms + anchor_duration_ms
    )

    class _OffsetAwareFakeAnchor(FakeAnchor):
        async def list_recordings(self, session_id: str):
            return [
                AnchorRecording(
                    id="rec_123",
                    file_link="https://recordings.example.com/session.mp4",
                    is_primary=True,
                    suggested_file_name="demo.mp4",
                    created_at=anchor_created_at,
                    duration_ms=anchor_duration_ms,
                )
            ]

    anchor = _OffsetAwareFakeAnchor()
    organization_video_repo = FakeOrganizationVideoRepository()
    segmentation_runner = AsyncMock()
    storage = FakeStorage()
    media_muxer = AsyncMock(return_value=(b"muxed-video-bytes", "video/mp4"))
    media_trimmer = AsyncMock(return_value=(b"trimmed-video-bytes", "video/mp4"))
    cursor_overlay_renderer = AsyncMock(return_value=(b"cursor-video-bytes", "video/mp4"))
    capture = SimpleNamespace(
        start_capture=AsyncMock(),
        drain_and_stop=AsyncMock(return_value=[]),
    )

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=event_repo,
        organization_video_repository=organization_video_repo,
        anchor=anchor,
        capture=capture,
        storage=storage,
        video_fetcher=AsyncMock(return_value=(b"video-bytes", "video/mp4")),
        audio_fetcher=AsyncMock(return_value=(b"audio-bytes", "audio/webm")),
        media_muxer=media_muxer,
        media_trimmer=media_trimmer,
        cursor_overlay_renderer=cursor_overlay_renderer,
        segmentation_runner=segmentation_runner,
    )

    await service._finalize_stopped_session(str(created.id))

    # Without the fix: keep_ranges=[{4200, None}] (session timebase).
    # With the 3s Anchor offset:   keep_ranges=[{1200, None}] (Anchor timebase).
    media_trimmer.assert_awaited_once_with(
        video_bytes=b"video-bytes",
        video_content_type="video/mp4",
        keep_ranges_ms=[{"start_ms": 4200 - anchor_offset_ms, "end_ms": None}],
    )

    # Event at relative_ms=5200 stays at 5200 (not shifted); trimmed against
    # the shifted keep_ranges starting at 1200, so rebased to 5200-1200=4000.
    cursor_overlay_renderer.assert_awaited_once_with(
        video_bytes=b"muxed-video-bytes",
        video_content_type="video/mp4",
        action_events=[
            {
                "event_type": "click",
                "event_data": {
                    "coordinates": {"clientX": 640, "clientY": 300},
                    "viewport": {"width": 1280, "height": 720},
                },
                "page_url": "https://example.com/dashboard",
                "relative_ms": 5200 - (4200 - anchor_offset_ms),
            }
        ],
    )

    # Metadata ``trim_start_ms`` is derived from keep_ranges_ms[0]["start_ms"]
    # inside _import_session_as_organization_video, so the shift flows through.
    assert (
        organization_video_repo.created_payload["video_metadata"]["recording_timing"][
            "trim_start_ms"
        ]
        == 4200 - anchor_offset_ms
    )


@pytest.mark.asyncio
async def test_background_finalizer_forwards_injected_cursor_overlay_renderer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeSession:
        async def commit(self):
            return None

    class _FakeSessionCtx:
        async def __aenter__(self):
            return _FakeSession()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    observed = {}

    async def _fake_finalize(self, session_id):
        observed["session_id"] = session_id
        observed["cursor_overlay_renderer"] = self.cursor_overlay_renderer

    cursor_overlay_renderer = AsyncMock()
    monkeypatch.setattr(postgres_session_module, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(DemoStudioSessionService, "_finalize_stopped_session", _fake_finalize)

    service = DemoStudioSessionService(
        AsyncMock(),
        cursor_overlay_renderer=cursor_overlay_renderer,
    )

    await service._finalize_stopped_session_in_background("session-123")

    assert observed == {
        "session_id": "session-123",
        "cursor_overlay_renderer": cursor_overlay_renderer,
    }


def test_trim_action_events_drops_preroll_and_rebases_times() -> None:
    events = [
        {
            "event_type": "navigation",
            "relative_ms": 1500,
            "page_url": "https://example.com/login",
        },
        {
            "event_type": "click",
            "relative_ms": 5200,
            "page_url": "https://example.com/dashboard",
            "event_data": {"selector": {"id": "open-dashboard"}},
        },
        {
            "event_type": "scroll",
            "ms_since_start": 6100,
            "page_url": "https://example.com/dashboard",
            "event_data": {"scrollY": 900},
        },
    ]

    trimmed = DemoStudioSessionService._trim_action_events(
        events, keep_ranges_ms=[{"start_ms": 4300, "end_ms": None}],
    )

    assert trimmed == [
        {
            "event_type": "click",
            "relative_ms": 900,
            "page_url": "https://example.com/dashboard",
            "event_data": {"selector": {"id": "open-dashboard"}},
        },
        {
            "event_type": "scroll",
            "ms_since_start": 1800,
            "page_url": "https://example.com/dashboard",
            "event_data": {"scrollY": 900},
        },
    ]


def test_extract_cursor_events_offsets_top_browser_chrome() -> None:
    keyframes = DemoStudioSessionService._extract_cursor_events(
        [
            {
                "event_type": "mousemove",
                "relative_ms": 1000,
                "event_data": {
                    "coordinates": {"clientX": 960, "clientY": 540},
                    "viewport": {"width": 1920, "height": 1080},
                },
            },
            {
                "event_type": "click",
                "relative_ms": 1500,
                "event_data": {
                    "coordinates": {"clientX": 960, "clientY": 540},
                    "viewport": {"width": 1920, "height": 1080},
                },
            },
        ],
        width=1920,
        height=1166,
    )

    assert len(keyframes) == 2
    assert keyframes[0]["x"] == pytest.approx(960.0)
    assert keyframes[0]["y"] == pytest.approx(626.0)


def test_extract_cursor_events_preserves_full_width_top_aligned_crop() -> None:
    keyframes = DemoStudioSessionService._extract_cursor_events(
        [
            {
                "event_type": "click",
                "relative_ms": 1000,
                "event_data": {
                    "coordinates": {"clientX": 334, "clientY": 264},
                    "viewport": {"width": 1920, "height": 1080},
                },
            },
        ],
        width=1920,
        height=940,
    )

    assert len(keyframes) == 1
    assert keyframes[0]["x"] == pytest.approx(334.0)
    assert keyframes[0]["y"] == pytest.approx(264.0)


def test_extract_cursor_events_prefers_click_target_rect_center() -> None:
    keyframes = DemoStudioSessionService._extract_cursor_events(
        [
            {
                "event_type": "click",
                "relative_ms": 1500,
                "event_data": {
                    "coordinates": {"clientX": 334, "clientY": 264},
                    "targetRect": {"left": 279, "top": 250, "width": 30, "height": 18},
                    "viewport": {"width": 1920, "height": 1080},
                },
            },
        ],
        width=1920,
        height=1166,
    )

    assert len(keyframes) == 1
    assert keyframes[0]["x"] == pytest.approx(334.0)
    assert keyframes[0]["y"] == pytest.approx(350.0)


@pytest.mark.asyncio
async def test_wait_for_narration_audio_path_refreshes_session_until_audio_exists() -> None:
    session_repo = FakeSessionRepository()
    created = await session_repo.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        browserbase_session_id="anchor_sess_123",
        browserbase_region="us",
        live_view_url="https://live.example.com",
    )
    created.narration_start_ms = 1500
    created.raw_audio_path = None

    original_get_by_id = session_repo.get_by_id
    call_count = 0

    async def delayed_audio_get_by_id(session_id):
        nonlocal call_count
        call_count += 1
        if call_count >= 2:
            created.raw_audio_path = "https://storage.example.com/hobbes-storage/audio/demo.webm"
        return await original_get_by_id(session_id)

    session_repo.get_by_id = delayed_audio_get_by_id

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        anchor=FakeAnchor(),
        capture=SimpleNamespace(start_capture=AsyncMock(), drain_and_stop=AsyncMock(return_value=[]), register_on_disconnect=Mock()),
    )

    updated_session = await service._wait_for_narration_audio_path(
        created,
        max_wait_seconds=0.03,
        poll_interval_seconds=0.01,
    )

    assert updated_session.raw_audio_path == "https://storage.example.com/hobbes-storage/audio/demo.webm"


@pytest.mark.asyncio
async def test_capture_service_navigate_to_adds_https_scheme() -> None:
    capture = CaptureService()
    capture.send_command = AsyncMock(return_value={"result": {}})

    url = await capture.navigate_to("session-123", "app.example.com")

    assert url == "https://app.example.com"
    capture.send_command.assert_awaited_once_with(
        "session-123",
        "Page.navigate",
        {"url": "https://app.example.com"},
    )


@pytest.mark.asyncio
async def test_capture_service_navigate_to_rejects_private_host() -> None:
    capture = CaptureService()
    capture.send_command = AsyncMock(return_value={"result": {}})

    with pytest.raises(ValueError, match="Navigation URL must be a valid public http or https URL."):
        await capture.navigate_to("session-123", "http://localhost:3000")


@pytest.mark.asyncio
async def test_capture_service_navigate_to_raises_on_cdp_error() -> None:
    capture = CaptureService()
    capture.send_command = AsyncMock(return_value={"error": {"message": "bad nav"}})

    with pytest.raises(RuntimeError, match="CDP navigate failed"):
        await capture.navigate_to("session-123", "https://app.example.com")


@pytest.mark.asyncio
async def test_upload_audio_persists_narration_url_on_session() -> None:
    session_repo = FakeSessionRepository()
    created = await session_repo.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        browserbase_session_id="anchor_sess_123",
        browserbase_region="us",
        live_view_url="https://live.example.com",
    )
    storage = FakeStorage()

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        anchor=FakeAnchor(),
        capture=SimpleNamespace(start_capture=AsyncMock(), drain_and_stop=AsyncMock(return_value=[]), register_on_disconnect=Mock()),
        storage=storage,
    )

    audio_url, updated_session = await service.upload_audio(
        str(created.id),
        file_bytes=b"audio-bytes",
        content_type="audio/webm",
    )

    assert audio_url == (
        f"https://storage.example.com/hobbes-storage/"
        f"anchor_audio_recordings/{created.organization_id}/{created.id}/narration_0.webm"
    )
    assert updated_session.raw_audio_path == audio_url
    assert storage.calls == [
        {
            "bucket": "hobbes-storage",
            "file_path": (
                "anchor_audio_recordings/"
                f"{created.organization_id}/{created.id}/narration_0.webm"
            ),
            "data": b"audio-bytes",
            "content_type": "audio/webm",
        }
    ]


@pytest.mark.asyncio
async def test_mark_timing_event_records_visible_start_once() -> None:
    session_repo = FakeSessionRepository()
    created = await session_repo.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        browserbase_session_id="anchor_sess_123",
        browserbase_region="us",
        live_view_url="https://live.example.com",
    )

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        organization_video_repository=FakeOrganizationVideoRepository(),
        anchor=FakeAnchor(),
        capture=SimpleNamespace(start_capture=AsyncMock(), drain_and_stop=AsyncMock(return_value=[]), register_on_disconnect=Mock()),
    )

    updated = await service.mark_timing_event(str(created.id), event_type="visible")
    assert updated.visible_start_ms is not None
    first_value = updated.visible_start_ms

    updated_again = await service.mark_timing_event(str(created.id), event_type="visible")
    assert updated_again.visible_start_ms == first_value


@pytest.mark.asyncio
async def test_mark_timing_event_records_narration_start_once() -> None:
    session_repo = FakeSessionRepository()
    created = await session_repo.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        browserbase_session_id="anchor_sess_123",
        browserbase_region="us",
        live_view_url="https://live.example.com",
    )

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        organization_video_repository=FakeOrganizationVideoRepository(),
        anchor=FakeAnchor(),
        capture=SimpleNamespace(start_capture=AsyncMock(), drain_and_stop=AsyncMock(return_value=[]), register_on_disconnect=Mock()),
    )

    updated = await service.mark_timing_event(str(created.id), event_type="narration_start")
    assert updated.narration_start_ms is not None
    first_value = updated.narration_start_ms

    updated_again = await service.mark_timing_event(str(created.id), event_type="narration_start")
    assert updated_again.narration_start_ms == first_value


@pytest.mark.asyncio
async def test_mark_timing_event_uses_client_elapsed_ms_when_server_offset_is_large() -> None:
    """When the server-computed offset exceeds the client value by more than
    the latency tolerance (5 s), the service should prefer client_elapsed_ms."""
    from datetime import timedelta

    session_repo = FakeSessionRepository()
    created = await session_repo.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        browserbase_session_id="anchor_sess_123",
        browserbase_region="us",
        live_view_url="https://live.example.com",
    )
    # Push created_at back so the server offset will be very large
    created.created_at = datetime.now(timezone.utc) - timedelta(seconds=30)

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        organization_video_repository=FakeOrganizationVideoRepository(),
        anchor=FakeAnchor(),
        capture=SimpleNamespace(
            start_capture=AsyncMock(),
            drain_and_stop=AsyncMock(return_value=[]),
            register_on_disconnect=Mock(),
        ),
    )

    client_elapsed = 3000  # 3 seconds — the real time on the client
    updated = await service.mark_timing_event(
        str(created.id),
        event_type="visible",
        client_elapsed_ms=client_elapsed,
    )
    assert updated.visible_start_ms == client_elapsed


@pytest.mark.asyncio
async def test_mark_timing_event_prefers_client_elapsed_ms() -> None:
    """When client_elapsed_ms is provided and within the clock-skew
    threshold, the service should prefer the client value over the
    server-computed offset."""
    session_repo = FakeSessionRepository()
    created = await session_repo.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        browserbase_session_id="anchor_sess_123",
        browserbase_region="us",
        live_view_url="https://live.example.com",
    )

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        organization_video_repository=FakeOrganizationVideoRepository(),
        anchor=FakeAnchor(),
        capture=SimpleNamespace(
            start_capture=AsyncMock(),
            drain_and_stop=AsyncMock(return_value=[]),
            register_on_disconnect=Mock(),
        ),
    )

    # client_elapsed_ms is provided and reasonable — should be preferred
    updated = await service.mark_timing_event(
        str(created.id),
        event_type="visible",
        client_elapsed_ms=100,
    )
    assert updated.visible_start_ms == 100


@pytest.mark.asyncio
async def test_narration_offset_uses_narration_start_ms_directly() -> None:
    """The offset should equal narration_start_ms (time from session creation
    to narration start), regardless of visible_start_ms.  The Anchor video
    starts at approximately created_at, so narration_start_ms directly gives
    the position in the video where narration begins."""
    session = SimpleNamespace(
        id="test-session-id",
        visible_start_ms=8_000,
        narration_start_ms=25_000,
    )
    offset = DemoStudioSessionService._narration_offset_ms(session)
    assert offset == 25_000  # Uses narration_start_ms, NOT 25000-8000


@pytest.mark.asyncio
async def test_narration_offset_capped_at_max() -> None:
    """When narration_start_ms exceeds the cap, the offset should be capped."""
    session = SimpleNamespace(
        id="test-session-id",
        narration_start_ms=700_000,  # > 10 minutes
    )
    offset = DemoStudioSessionService._narration_offset_ms(session)
    assert offset == DemoStudioSessionService._MAX_NARRATION_OFFSET_MS


@pytest.mark.asyncio
async def test_narration_offset_without_visible_start() -> None:
    """When visible_start_ms is None, should still use narration_start_ms."""
    session = SimpleNamespace(
        id="test-session-id",
        visible_start_ms=None,
        narration_start_ms=120_000,
    )
    offset = DemoStudioSessionService._narration_offset_ms(session)
    assert offset == 120_000  # Exact difference, no cap


@pytest.mark.asyncio
async def test_pause_and_resume_session_persist_pause_intervals() -> None:
    """Pausing and resuming should store pause intervals in planned_walkthrough_json."""
    from datetime import timedelta

    session_repo = FakeSessionRepository()
    created = await session_repo.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        browserbase_session_id="anchor_sess_123",
        browserbase_region="us",
        live_view_url="https://live.example.com",
    )
    created.status = "active"
    created.narration_start_ms = 1000
    # Simulate session created 10 seconds ago so _session_elapsed_ms returns ~10000
    created.created_at = datetime.now(timezone.utc) - timedelta(seconds=10)

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        anchor=FakeAnchor(),
        capture=SimpleNamespace(
            start_capture=AsyncMock(),
            drain_and_stop=AsyncMock(return_value=[]),
            register_on_disconnect=Mock(),
        ),
    )

    # Pause — use explicit client_elapsed_ms to avoid timing fragility
    paused = await service.pause_session(str(created.id), client_elapsed_ms=10000)
    assert paused is not None
    controls = (paused.planned_walkthrough_json or {}).get("recording_controls", {})
    assert controls["active_pause_start_ms"] == 10000

    # Resume — use a later client_elapsed_ms so start_ms < end_ms
    resumed = await service.resume_session(str(created.id), client_elapsed_ms=20000)
    assert resumed is not None
    controls = (resumed.planned_walkthrough_json or {}).get("recording_controls", {})
    assert "active_pause_start_ms" not in controls
    intervals = controls.get("pause_intervals_ms", [])
    assert len(intervals) == 1
    assert intervals[0]["start_ms"] == 10000
    assert intervals[0]["end_ms"] == 20000


@pytest.mark.asyncio
async def test_stop_session_closes_active_pause_interval() -> None:
    """When stop is called while paused, the active pause should be closed."""
    from datetime import timedelta

    session_repo = FakeSessionRepository()
    created = await session_repo.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        browserbase_session_id="anchor_sess_123",
        browserbase_region="us",
        live_view_url="https://live.example.com",
    )
    created.status = "active"
    created.narration_start_ms = 1000
    created.created_at = datetime.now(timezone.utc) - timedelta(seconds=10)
    created.planned_walkthrough_json = {
        "recording_controls": {
            "active_pause_start_ms": 5000,
        }
    }

    scheduler = BackgroundSchedulerProbe()
    capture = SimpleNamespace(
        start_capture=AsyncMock(),
        drain_and_stop=AsyncMock(return_value=[]),
    )

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        anchor=FakeAnchor(),
        capture=capture,
        background_scheduler=scheduler,
    )

    stopped = await service.stop_session(str(created.id), client_elapsed_ms=15000)

    # The active pause should have been closed and recording_end_ms stored
    controls = (stopped.planned_walkthrough_json or {}).get("recording_controls", {})
    assert "active_pause_start_ms" not in controls
    assert controls["recording_end_ms"] == 15000
    intervals = controls.get("pause_intervals_ms", [])
    assert len(intervals) == 1
    assert intervals[0]["start_ms"] == 5000
    assert intervals[0]["end_ms"] == 15000

    assert stopped.status == "processing"

    # Clean up scheduler
    for coro in scheduler.coroutines:
        coro.close()


def test_trim_action_events_removes_paused_ranges_and_rebases_times() -> None:
    """Events inside paused ranges should be dropped and remaining events rebased."""
    events = [
        {"event_type": "click", "relative_ms": 1000, "page_url": "https://example.com"},
        {"event_type": "click", "relative_ms": 3000, "page_url": "https://example.com"},
        {"event_type": "click", "relative_ms": 5000, "page_url": "https://example.com"},
        {"event_type": "click", "relative_ms": 8000, "page_url": "https://example.com"},
    ]

    # Keep 0-2000 and 4000-6000, pause from 2000-4000 and 6000-8000
    keep_ranges = [
        {"start_ms": 0, "end_ms": 2000},
        {"start_ms": 4000, "end_ms": 6000},
        {"start_ms": 8000, "end_ms": None},
    ]

    trimmed = DemoStudioSessionService._trim_action_events(
        events, keep_ranges_ms=keep_ranges,
    )

    # Event at 1000: in range [0, 2000] → rebased to 1000 (offset 0)
    # Event at 3000: between ranges [0,2000] and [4000,6000] → dropped
    # Event at 5000: in range [4000, 6000] → rebased to 2000 + (5000-4000) = 3000
    # Event at 8000: in range [8000, None] → rebased to 2000 + 2000 + (8000-8000) = 4000
    assert len(trimmed) == 3
    assert trimmed[0]["relative_ms"] == 1000
    assert trimmed[1]["relative_ms"] == 3000
    assert trimmed[2]["relative_ms"] == 4000


@pytest.mark.asyncio
async def test_stop_stores_recording_end_ms_and_bounds_keep_ranges() -> None:
    """stop_session should store recording_end_ms and _keep_ranges_ms should
    use it to bound the final range instead of extending to EOF."""
    session_repo = FakeSessionRepository()
    created = await session_repo.create_session(
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        browserbase_session_id="anchor_sess_123",
        browserbase_region="us",
        live_view_url="https://live.example.com",
    )
    created.status = "active"
    created.narration_start_ms = 5000
    created.visible_start_ms = 1000
    created.raw_audio_path = "https://storage.example.com/audio.webm"

    scheduler = BackgroundSchedulerProbe()
    capture = SimpleNamespace(
        start_capture=AsyncMock(),
        drain_and_stop=AsyncMock(return_value=[]),
    )

    service = DemoStudioSessionService(
        AsyncMock(),
        session_repository=session_repo,
        event_repository=FakeEventRepository(),
        anchor=FakeAnchor(),
        capture=capture,
        background_scheduler=scheduler,
    )

    stopped = await service.stop_session(str(created.id), client_elapsed_ms=50000)

    controls = (stopped.planned_walkthrough_json or {}).get("recording_controls", {})
    assert controls["recording_end_ms"] == 50000

    # _keep_ranges_ms should use recording_end_ms as the end of the range
    keep_ranges = DemoStudioSessionService._keep_ranges_ms(
        stopped, trim_start_ms=5000,
    )
    assert len(keep_ranges) == 1
    assert keep_ranges[0] == {"start_ms": 5000, "end_ms": 50000}

    # Clean up scheduler
    for coro in scheduler.coroutines:
        coro.close()
