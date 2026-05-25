from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient

import voice_pipeline.videos_router as videos_router
from auth.dependencies import get_current_user
from voice_pipeline.videos_router import _merge_video_playlist_controls


def test_merge_video_playlist_controls_sets_explicit_group_metadata():
    metadata = _merge_video_playlist_controls(
        None,
        playlist_policy="mixable",
        playlist_group="field-team",
    )

    assert metadata["playlist_policy"] == "mixable"
    assert metadata["playlist_group"] == "field-team"
    assert "experience_variant" not in metadata


def test_merge_video_playlist_controls_can_clear_playlist_group():
    metadata = _merge_video_playlist_controls(
        {"playlist_policy": "mixable", "playlist_group": "desktop", "experience_variant": "desktop"},
        playlist_group="",
    )

    assert metadata["playlist_policy"] == "mixable"
    assert "playlist_group" not in metadata
    assert "experience_variant" not in metadata


def _fake_user(org_id: uuid.UUID):
    return SimpleNamespace(
        id=uuid.uuid4(),
        email="u@example.com",
        display_name="Test",
        photo_url=None,
        timezone="UTC",
        current_organization_id=org_id,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        organizations=[{"organization_id": str(org_id)}],
    )


def test_list_organization_segments_signs_thumbnail_storage_path(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    segment_id = uuid.uuid4()

    video = SimpleNamespace(
        id=video_id,
        organization_id=org_id,
        original_filename="demo.mp4",
        title="Demo",
        status="ready",
        supabase_storage_path="videos/demo.mp4",
        video_metadata={},
    )
    segment = SimpleNamespace(
        id=segment_id,
        organization_video=video,
        organization_video_id=video_id,
        custom_metadata={},
        segment_type="manual",
        start_time_seconds=1.0,
        end_time_seconds=4.0,
        duration_seconds=3.0,
        clip_storage_path="clips/demo.mp4",
        thumbnail_storage_path="thumbnails/org/video/segment.jpg",
        thumbnail_url="https://expired.example.com/thumb.jpg",
        label="Overview",
        description="Old thumbnail should not be returned",
        tags=["overview"],
        ai_context=None,
        visual_description=None,
        speech_transcript=None,
        scene_text=None,
        content_type=None,
        overview_position=None,
    )

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_all_for_organization(self, requested_org_id):
            assert requested_org_id == org_id
            return [segment]

    class _FakeSessionCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def _fake_video_url(_path):
        return "https://signed.example.com/video.mp4"

    async def _fake_thumbnail_urls(storage_paths):
        assert storage_paths == ["thumbnails/org/video/segment.jpg"]
        return {"thumbnails/org/video/segment.jpg": "https://signed.example.com/fresh-thumb.jpg"}

    monkeypatch.setattr(videos_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(videos_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(videos_router, "_get_signed_video_url", _fake_video_url)
    monkeypatch.setattr(videos_router, "_get_signed_thumbnail_urls", _fake_thumbnail_urls)

    app = FastAPI()
    app.include_router(videos_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.get(f"/api/videos/organization/{org_id}/segments")

    assert response.status_code == 200
    rows = response.json()["segments"]
    assert rows[0]["thumbnail_url"] == "https://signed.example.com/fresh-thumb.jpg"
    assert rows[0]["has_clip_asset"] is True


def test_patch_playlist_controls_updates_video_and_segments(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    video = SimpleNamespace(
        id=video_id,
        organization_id=org_id,
        original_filename="demo.mp4",
        title="Demo",
        description="Desc",
        status="ready",
        error_message=None,
        supabase_storage_path="videos/demo.mp4",
        source_dom_recording_url=None,
        source_dom_recording_path=None,
        source_dom_audio_path=None,
        duration_seconds=10.0,
        file_size_bytes=100,
        mime_type="video/mp4",
        video_metadata={"playlist_policy": "mixable"},
        created_at=now,
        updated_at=now,
    )
    segment = SimpleNamespace(
        id=uuid.uuid4(),
        organization_video_id=video_id,
        custom_metadata={"dom_recording": {"storage_url": "https://example.com/dom.json"}},
    )
    state = {
        "video": video,
        "segments": [segment],
        "prompt_refreshes": [],
    }

    class _FakeVideoRepo:
        def __init__(self, _session):
            pass

        async def get_by_id(self, requested_video_id):
            return state["video"] if requested_video_id == video_id else None

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_all_for_video(self, requested_video_id):
            assert requested_video_id == video_id
            return state["segments"]

        async def update_segment(self, segment_id, commit=True, **kwargs):
            assert segment_id == segment.id
            if "custom_metadata" in kwargs:
                segment.custom_metadata = kwargs["custom_metadata"]
            return segment

    class _FakeSession:
        async def commit(self):
            return None

    class _FakeSessionCtx:
        async def __aenter__(self):
            return _FakeSession()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def _fake_refresh(org_uuid):
        state["prompt_refreshes"].append(org_uuid)

    async def _fake_signed_url(_path):
        return "https://signed.example.com/video.mp4"

    monkeypatch.setattr(videos_router, "OrganizationVideoRepository", _FakeVideoRepo)
    monkeypatch.setattr(videos_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(videos_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(videos_router, "_refresh_video_prompt_snapshot", _fake_refresh)
    monkeypatch.setattr(videos_router, "_get_signed_video_url", _fake_signed_url)

    app = FastAPI()
    app.include_router(videos_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.patch(
        f"/api/videos/{video_id}/playlist-controls",
        json={
            "organization_id": str(org_id),
            "playlist_policy": "standalone",
            "playlist_group": "mobile",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["playlist_policy"] == "standalone"
    assert body["playlist_group"] == "mobile"
    assert state["video"].video_metadata["playlist_policy"] == "standalone"
    assert state["video"].video_metadata["playlist_group"] == "mobile"
    assert segment.custom_metadata["playlist_policy"] == "standalone"
    assert segment.custom_metadata["playlist_group"] == "mobile"
    assert "experience_variant" not in segment.custom_metadata
    assert "dom_recording" in segment.custom_metadata
    assert state["prompt_refreshes"] == [org_id]


def test_delete_video_removes_linked_demo_recording_sessions(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    video = SimpleNamespace(
        id=video_id,
        organization_id=org_id,
        original_filename="demo.mp4",
        title="Demo",
        description="Desc",
        status="ready",
        error_message=None,
        supabase_storage_path="videos/demo.mp4",
        source_dom_recording_url=None,
        source_dom_recording_path=None,
        source_dom_audio_path=None,
        duration_seconds=10.0,
        file_size_bytes=100,
        mime_type="video/mp4",
        video_metadata={},
        created_at=now,
        updated_at=now,
    )
    state = {
        "video": video,
        "video_deleted": False,
        "deleted_demo_sessions_for_video": None,
    }

    class _FakeVideoRepo:
        def __init__(self, _session):
            pass

        async def get_by_id(self, requested_video_id):
            return state["video"] if requested_video_id == video_id else None

        async def delete_by_id(self, requested_video_id):
            assert requested_video_id == video_id
            state["video_deleted"] = True
            return True

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_all_for_video(self, requested_video_id):
            assert requested_video_id == video_id
            return []

    class _FakeDemoRecordingSessionRepo:
        def __init__(self, _session):
            pass

        async def delete_for_organization_video(self, requested_video_id):
            state["deleted_demo_sessions_for_video"] = requested_video_id
            return 2

    class _FakeOnboardingRepo:
        def __init__(self, _session):
            pass

        async def get_active_interviewers_using_content_video(self, organization_id, requested_video_id):
            assert organization_id == org_id
            assert requested_video_id == video_id
            return []

    class _FakeSession:
        def __init__(self):
            self.begin_nested_calls = 0

        async def commit(self):
            return None

        def begin_nested(self):
            session = self

            @asynccontextmanager
            async def _ctx():
                session.begin_nested_calls += 1
                yield

            return _ctx()

    class _FakeSessionCtx:
        async def __aenter__(self):
            return _FakeSession()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def _fake_delete_file(_path):
        return None

    monkeypatch.setattr(videos_router, "OrganizationVideoRepository", _FakeVideoRepo)
    monkeypatch.setattr(videos_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(videos_router, "DemoRecordingSessionRepository", _FakeDemoRecordingSessionRepo)
    monkeypatch.setattr(videos_router, "OnboardingRepository", _FakeOnboardingRepo)
    monkeypatch.setattr(videos_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(
        videos_router,
        "storage_service",
        SimpleNamespace(delete_file=_fake_delete_file),
    )
    monkeypatch.setattr(videos_router.asyncio, "create_task", lambda coroutine: None)

    fake_sales_agent_module = SimpleNamespace(
        sync_sales_agent_prompt_snapshot_for_org_id=(
            lambda _org_id, runtime_sections_only=False: None
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "voice_pipeline.services.sales_agent_service",
        fake_sales_agent_module,
    )

    app = FastAPI()
    app.include_router(videos_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.delete(f"/api/videos/{video_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["demo_recording_sessions_deleted"] == 2
    assert state["deleted_demo_sessions_for_video"] == video_id
    assert state["video_deleted"] is True


def test_delete_video_succeeds_when_demo_session_cleanup_fails(monkeypatch):
    """If deleting linked demo recording sessions fails, the failure must be
    isolated inside a savepoint so the outer transaction stays healthy and the
    video record itself still gets deleted (regression for
    InFailedSQLTransactionError on DELETE /api/videos)."""

    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    video = SimpleNamespace(
        id=video_id,
        organization_id=org_id,
        original_filename="demo.mp4",
        title="Demo",
        description="Desc",
        status="ready",
        error_message=None,
        supabase_storage_path=None,
        source_dom_recording_url=None,
        source_dom_recording_path=None,
        source_dom_audio_path=None,
        duration_seconds=10.0,
        file_size_bytes=100,
        mime_type="video/mp4",
        video_metadata={},
        created_at=now,
        updated_at=now,
    )
    state = {
        "video": video,
        "video_deleted": False,
        "demo_delete_attempts": 0,
        "begin_nested_calls": 0,
    }

    class _FakeVideoRepo:
        def __init__(self, _session):
            pass

        async def get_by_id(self, requested_video_id):
            return state["video"] if requested_video_id == video_id else None

        async def delete_by_id(self, requested_video_id):
            assert requested_video_id == video_id
            state["video_deleted"] = True
            return True

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_all_for_video(self, requested_video_id):
            return []

    class _FakeDemoRecordingSessionRepo:
        def __init__(self, _session):
            pass

        async def delete_for_organization_video(self, requested_video_id):
            state["demo_delete_attempts"] += 1
            raise RuntimeError("simulated FK / pooler failure")

    class _FakeOnboardingRepo:
        def __init__(self, _session):
            pass

        async def get_active_interviewers_using_content_video(self, organization_id, requested_video_id):
            return []

    class _FakeSession:
        async def commit(self):
            return None

        def begin_nested(self):
            @asynccontextmanager
            async def _ctx():
                state["begin_nested_calls"] += 1
                yield

            return _ctx()

    class _FakeSessionCtx:
        async def __aenter__(self):
            return _FakeSession()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def _fake_delete_file(_path):
        return None

    monkeypatch.setattr(videos_router, "OrganizationVideoRepository", _FakeVideoRepo)
    monkeypatch.setattr(videos_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(videos_router, "DemoRecordingSessionRepository", _FakeDemoRecordingSessionRepo)
    monkeypatch.setattr(videos_router, "OnboardingRepository", _FakeOnboardingRepo)
    monkeypatch.setattr(videos_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(
        videos_router,
        "storage_service",
        SimpleNamespace(delete_file=_fake_delete_file),
    )
    monkeypatch.setattr(videos_router.asyncio, "create_task", lambda coroutine: None)

    fake_sales_agent_module = SimpleNamespace(
        sync_sales_agent_prompt_snapshot_for_org_id=(
            lambda _org_id, runtime_sections_only=False: None
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "voice_pipeline.services.sales_agent_service",
        fake_sales_agent_module,
    )

    app = FastAPI()
    app.include_router(videos_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.delete(f"/api/videos/{video_id}")

    assert response.status_code == 200
    body = response.json()
    # Cleanup failed, so zero demo sessions deleted.
    assert body["demo_recording_sessions_deleted"] == 0
    # But the video record itself must have been deleted.
    assert state["video_deleted"] is True
    # And the demo-session delete must have been attempted inside a savepoint.
    assert state["demo_delete_attempts"] == 1
    assert state["begin_nested_calls"] == 1
