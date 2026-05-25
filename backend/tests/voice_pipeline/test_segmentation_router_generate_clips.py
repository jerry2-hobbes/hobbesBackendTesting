from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import video_segmentation.segmentation_router as segmentation_router
from auth.dependencies import get_current_user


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


def test_generate_video_clips_schedules_background_backfill(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    video = SimpleNamespace(
        id=video_id,
        organization_id=org_id,
        original_filename="demo.mp4",
        title="Demo",
        created_at=now,
        updated_at=now,
    )
    segments = [
        SimpleNamespace(id=uuid.uuid4(), clip_storage_path=None),
        SimpleNamespace(id=uuid.uuid4(), clip_storage_path="video_clips/demo/segment-2.mp4"),
    ]
    state = {
        "background_calls": [],
    }

    class _FakeVideoRepo:
        def __init__(self, _session):
            pass

        async def get_by_id(self, requested_video_id):
            return video if requested_video_id == video_id else None

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_all_for_video(self, requested_video_id):
            assert requested_video_id == video_id
            return segments

    class _FakeSession:
        async def commit(self):
            return None

    class _FakeSessionCtx:
        async def __aenter__(self):
            return _FakeSession()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def _fake_background(video_id, overwrite=False):
        state["background_calls"].append((video_id, overwrite))

    monkeypatch.setattr(segmentation_router, "OrganizationVideoRepository", _FakeVideoRepo)
    monkeypatch.setattr(segmentation_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(segmentation_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(segmentation_router, "_background_generate_video_clips", _fake_background)

    app = FastAPI()
    app.include_router(segmentation_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.post(
        f"/api/videos/{video_id}/generate-clips",
        json={
            "organization_id": str(org_id),
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["video_id"] == str(video_id)
    assert body["total_segments"] == 2
    assert body["clips_queued"] == 1
    assert body["already_generated"] == 1
    assert body["started"] is True
    assert state["background_calls"] == [(video_id, False)]


def test_auto_segment_video_respects_generate_clips_flag(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    video = SimpleNamespace(
        id=video_id,
        organization_id=org_id,
        status="ready",
        supabase_storage_path="videos/demo.mp4",
        supabase_bucket_name="hobbes-storage",
        created_at=now,
        updated_at=now,
    )
    state = {
        "clip_service": object(),
        "thumbnail_service": object(),
        "create_kwargs": None,
    }

    class _FakeVideoRepo:
        def __init__(self, _session):
            pass

        async def get_by_id(self, requested_video_id):
            return video if requested_video_id == video_id else None

    class _FakeSession:
        async def commit(self):
            return None

    class _FakeSessionCtx:
        async def __aenter__(self):
            return _FakeSession()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _FakeSuggestionService:
        async def suggest_segments(self, **_kwargs):
            return {
                "segments": [
                    {
                        "start_time": 0.0,
                        "end_time": 12.0,
                        "label": "Intro",
                        "description": "Intro segment",
                        "key_topics": ["intro"],
                        "speech_transcript": "Welcome",
                    }
                ],
                "video_duration": 42.0,
                "analysis_summary": "Looks good",
            }

    class _FakeLocalSegmentationService:
        def __init__(self, session, thumbnail_service=None, clip_service=None):
            assert session is not None
            state["thumbnail_service"] = thumbnail_service
            state["clip_service"] = clip_service

        async def create_segmentation(self, **kwargs):
            state["create_kwargs"] = kwargs
            return {
                "id": str(uuid.uuid4()),
                "status": "completed",
                "total_segments": 1,
                "segments": [{"label": "Intro"}],
            }

    async def _noop_fetch_interviewer_context(_session, _org_id):
        return None

    monkeypatch.setattr(segmentation_router, "OrganizationVideoRepository", _FakeVideoRepo)
    monkeypatch.setattr(segmentation_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(segmentation_router, "GeminiSegmentSuggestionService", _FakeSuggestionService)
    monkeypatch.setattr(segmentation_router, "LocalSegmentationService", _FakeLocalSegmentationService)
    monkeypatch.setattr(segmentation_router, "_get_video_url", lambda _video: "https://cdn.example.com/demo.mp4")
    monkeypatch.setattr(segmentation_router, "_trigger_prompt_snapshot_sync", lambda _org_id: None)
    monkeypatch.setattr(segmentation_router, "fetch_interviewer_context", _noop_fetch_interviewer_context)

    app = FastAPI()
    app.include_router(segmentation_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.post(
        f"/api/videos/{video_id}/auto-segment",
        json={
            "organization_id": str(org_id),
            "generate_thumbnails": False,
            "generate_clips": False,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["video_id"] == str(video_id)
    assert body["total_segments"] == 1
    assert state["thumbnail_service"] is None
    assert state["clip_service"] is None
    assert state["create_kwargs"]["generate_thumbnails"] is False
    assert state["create_kwargs"]["generate_clips"] is False


@pytest.mark.asyncio
async def test_background_generate_video_clips_releases_lookup_session_before_clip_generation(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    segment_id = uuid.uuid4()
    state = {
        "session_active": False,
        "session_closed_before_clip_generation": None,
        "video": None,
        "segments": None,
    }

    video = SimpleNamespace(
        id=video_id,
        organization_id=org_id,
        supabase_storage_path="product_videos/org/demo.mp4",
        supabase_bucket_name="hobbes-storage",
    )
    segments = [
        SimpleNamespace(
            id=segment_id,
            start_time_seconds=2.5,
            end_time_seconds=7.5,
            clip_storage_path=None,
        ),
    ]

    class _FakeVideoRepo:
        def __init__(self, _session):
            pass

        async def get_by_id(self, requested_video_id):
            return video if requested_video_id == video_id else None

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_all_for_video(self, requested_video_id):
            assert requested_video_id == video_id
            return segments

    class _FakeSessionCtx:
        async def __aenter__(self):
            state["session_active"] = True
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            state["session_active"] = False
            return False

    class _FakeLocalSegmentationService:
        def __init__(self, session, clip_service=None):
            assert session is None
            assert clip_service is not None

        async def _generate_clips_for_segments(self, video, segments, overwrite=False):
            state["session_closed_before_clip_generation"] = not state["session_active"]
            state["video"] = video
            state["segments"] = segments
            assert overwrite is False

    monkeypatch.setattr(segmentation_router, "OrganizationVideoRepository", _FakeVideoRepo)
    monkeypatch.setattr(segmentation_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(segmentation_router, "LocalSegmentationService", _FakeLocalSegmentationService)
    monkeypatch.setattr(segmentation_router, "SegmentClipService", lambda: object())
    monkeypatch.setattr(segmentation_router, "get_postgres_session", lambda: _FakeSessionCtx())

    await segmentation_router._background_generate_video_clips(video_id=video_id, overwrite=False)

    assert state["session_closed_before_clip_generation"] is True
    assert state["video"].id == video_id
    assert state["video"].organization_id == org_id
    assert state["video"].supabase_storage_path == "product_videos/org/demo.mp4"
    assert state["video"].supabase_bucket_name == "hobbes-storage"
    assert len(state["segments"]) == 1
    assert state["segments"][0].id == segment_id
    assert state["segments"][0].start_time_seconds == 2.5
    assert state["segments"][0].end_time_seconds == 7.5
    assert state["segments"][0].clip_storage_path is None
