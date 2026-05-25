from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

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


def _build_video(video_id: uuid.UUID, org_id: uuid.UUID):
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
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
        supabase_bucket_name="hobbes-storage",
        duration_seconds=10.0,
        file_size_bytes=100,
        mime_type="video/mp4",
        video_metadata={},
        created_at=now,
        updated_at=now,
    )


def _build_segment(segment_id: uuid.UUID, video_id: uuid.UUID, metadata: dict | None):
    return SimpleNamespace(
        id=segment_id,
        organization_video_id=video_id,
        organization_video=None,
        custom_metadata=metadata or {},
        segment_type="auto",
        start_time_seconds=1.0,
        end_time_seconds=4.0,
        clip_storage_path=None,
        thumbnail_storage_path="thumbs/segment.jpg",
        label="Homepage and Upload Interface",
        description="Shows the upload flow and homepage navigation.",
        ai_context=None,
        visual_description=None,
        speech_transcript="The narrator explains the upload flow.",
        scene_text=None,
        tags=["upload", "homepage"],
        content_type="demo",
        overview_position=None,
    )


def test_apply_prompt_review_ignore_does_not_trigger_prompt_sync(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    segment_id = uuid.uuid4()

    video = _build_video(video_id, org_id)
    segment = SimpleNamespace(
        id=segment_id,
        organization_video_id=video_id,
        custom_metadata={
            "prompt_review": {
                "status": "review_pending",
                "recommended_action": "new_candidate",
            }
        },
    )
    sync_calls = []

    class _FakeVideoRepo:
        def __init__(self, _session):
            pass

        async def get_by_id(self, requested_video_id):
            return video if requested_video_id == video_id else None

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_by_id(self, requested_segment_id):
            return segment if requested_segment_id == segment_id else None

        async def update_segment(self, requested_segment_id, commit=True, **kwargs):
            assert requested_segment_id == segment_id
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

    monkeypatch.setattr(segmentation_router, "OrganizationVideoRepository", _FakeVideoRepo)
    monkeypatch.setattr(segmentation_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(segmentation_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(
        segmentation_router,
        "_trigger_prompt_snapshot_sync",
        lambda organization_id: sync_calls.append(organization_id),
    )

    app = FastAPI()
    app.include_router(segmentation_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.post(
        f"/api/videos/{video_id}/prompt-review",
        json={
            "organization_id": str(org_id),
            "decisions": [
                {
                    "segment_id": str(segment_id),
                    "decision": "ignore",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert response.json()["updated"] == 1
    assert segment.custom_metadata["prompt_review"]["status"] == "ignored"
    assert sync_calls == []


def test_apply_prompt_review_approve_triggers_prompt_sync(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    segment_id = uuid.uuid4()

    video = _build_video(video_id, org_id)
    segment = SimpleNamespace(
        id=segment_id,
        organization_video_id=video_id,
        custom_metadata={
            "prompt_review": {
                "status": "review_pending",
                "recommended_action": "new_candidate",
            }
        },
    )
    sync_calls = []

    class _FakeVideoRepo:
        def __init__(self, _session):
            pass

        async def get_by_id(self, requested_video_id):
            return video if requested_video_id == video_id else None

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_by_id(self, requested_segment_id):
            return segment if requested_segment_id == segment_id else None

        async def update_segment(self, requested_segment_id, commit=True, **kwargs):
            assert requested_segment_id == segment_id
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

    monkeypatch.setattr(segmentation_router, "OrganizationVideoRepository", _FakeVideoRepo)
    monkeypatch.setattr(segmentation_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(segmentation_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(
        segmentation_router,
        "_trigger_prompt_snapshot_sync",
        lambda organization_id: sync_calls.append(organization_id),
    )

    app = FastAPI()
    app.include_router(segmentation_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.post(
        f"/api/videos/{video_id}/prompt-review",
        json={
            "organization_id": str(org_id),
            "decisions": [
                {
                    "segment_id": str(segment_id),
                    "decision": "approve",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert response.json()["updated"] == 1
    assert segment.custom_metadata["prompt_review"]["status"] == "prompt_approved"
    assert sync_calls == [org_id]


def test_catalog_status_classification_matches_prompt_visibility():
    assert segmentation_router._get_catalog_status({}) == "active"
    assert segmentation_router._get_catalog_status(None) == "active"
    assert segmentation_router._get_catalog_status(
        {"prompt_review": {"status": "prompt_approved"}}
    ) == "active"
    assert segmentation_router._get_catalog_status(
        {"prompt_review": {"status": "library_only"}}
    ) == "library_only"
    assert segmentation_router._get_catalog_status(
        {"prompt_review": {"status": "review_pending"}}
    ) == "pending"
    assert segmentation_router._get_catalog_status(
        {"prompt_review": {"status": "ignored"}}
    ) == "ignored"


def test_list_organization_segments_returns_catalog_classification(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    video = _build_video(video_id, org_id)

    active_legacy = _build_segment(uuid.uuid4(), video_id, {})
    active_legacy.start_time_seconds = 8.0
    active_legacy.end_time_seconds = 10.0
    active_approved = _build_segment(
        uuid.uuid4(),
        video_id,
        {
            "playlist_group": "Core flow",
            "prompt_review": {"status": "prompt_approved"},
        },
    )
    library_only = _build_segment(
        uuid.uuid4(),
        video_id,
        {"prompt_review": {"status": "library_only"}},
    )
    pending = _build_segment(
        uuid.uuid4(),
        video_id,
        {
            "prompt_review": {
                "status": "review_pending",
                "recommended_action": "possible_replacement",
                "reason": "Similar to an existing upload segment.",
                "confidence": 0.84,
                "matched_segment_id": str(active_approved.id),
            }
        },
    )
    ignored = _build_segment(
        uuid.uuid4(),
        video_id,
        {"prompt_review": {"status": "ignored"}},
    )
    segments = [pending, ignored, active_legacy, library_only, active_approved]
    for segment in segments:
        segment.organization_video = video

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_all_for_organization(self, requested_org_id):
            assert requested_org_id == org_id
            return segments

    class _FakeSessionCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def _fake_thumbnail(storage_path):
        return f"https://cdn.example.com/{storage_path}"

    async def _fake_thumbnails(storage_paths):
        return {
            storage_path: f"https://cdn.example.com/{storage_path}"
            for storage_path in storage_paths
            if storage_path
        }

    monkeypatch.setattr(segmentation_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(segmentation_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(segmentation_router, "_get_video_url", lambda _video: "https://cdn.example.com/demo.mp4")
    monkeypatch.setattr(segmentation_router, "_get_signed_thumbnail_url", _fake_thumbnail)
    monkeypatch.setattr(segmentation_router, "_get_signed_thumbnail_urls", _fake_thumbnails)

    app = FastAPI()
    app.include_router(segmentation_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.get(f"/api/videos/organization/{org_id}/segments")

    assert response.status_code == 200
    payload = response.json()
    assert payload["total_segments"] == 5
    assert payload["active_count"] == 2
    assert payload["library_count"] == 1
    assert payload["pending_count"] == 1
    assert payload["ignored_count"] == 1
    assert payload["available_groups"] == ["core-flow"]
    rows_by_id = {row["segment_id"]: row for row in payload["segments"]}
    assert rows_by_id[str(active_legacy.id)]["catalog_status"] == "active"
    assert rows_by_id[str(active_legacy.id)]["is_active"] is True
    assert rows_by_id[str(library_only.id)]["catalog_status"] == "library_only"
    assert rows_by_id[str(library_only.id)]["is_active"] is False
    assert rows_by_id[str(active_approved.id)]["thumbnail_url"] == (
        "https://cdn.example.com/thumbs/segment.jpg"
    )
    assert rows_by_id[str(active_approved.id)]["playlist_group"] == "core-flow"
    pending_row = rows_by_id[str(pending.id)]
    assert pending_row["catalog_status"] == "pending"
    assert pending_row["recommended_action"] == "possible_replacement"
    assert pending_row["reason"] == "Similar to an existing upload segment."
    assert pending_row["confidence"] == 0.84
    assert pending_row["matched_segment"]["segment_id"] == str(active_approved.id)
    assert pending_row["matched_segment"]["status"] == "active"
    assert pending_row["matched_segment"]["thumbnail_url"] == "https://cdn.example.com/thumbs/segment.jpg"


def test_list_organization_segments_requires_org_access():
    org_id = uuid.uuid4()
    other_org_id = uuid.uuid4()

    app = FastAPI()
    app.include_router(segmentation_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(other_org_id)
    client = TestClient(app)

    response = client.get(f"/api/videos/organization/{org_id}/segments")

    assert response.status_code == 403


def test_bulk_segment_catalog_library_only_removes_active_and_syncs(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    segment_id = uuid.uuid4()
    video = _build_video(video_id, org_id)
    segment = _build_segment(
        segment_id,
        video_id,
        {"prompt_review": {"status": "prompt_approved", "recommended_action": "new_candidate"}},
    )
    segment.organization_video = video
    sync_calls = []

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_by_segment_ids(self, segment_ids):
            assert segment_ids == [str(segment_id)]
            return {str(segment_id): segment}

        async def update_segment(self, requested_segment_id, commit=True, **kwargs):
            assert requested_segment_id == segment_id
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

    monkeypatch.setattr(segmentation_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(segmentation_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(
        segmentation_router,
        "_trigger_prompt_snapshot_sync",
        lambda organization_id: sync_calls.append(organization_id),
    )

    app = FastAPI()
    app.include_router(segmentation_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.patch(
        f"/api/videos/organization/{org_id}/segments/catalog",
        json={
            "organization_id": str(org_id),
            "segment_ids": [str(segment_id)],
            "action": "library_only",
        },
    )

    assert response.status_code == 200
    assert response.json()["updated"] == 1
    assert response.json()["catalog_changed"] is True
    assert segment.custom_metadata["prompt_review"]["status"] == "library_only"
    assert sync_calls == [org_id]


def test_bulk_segment_catalog_activate_legacy_segment_creates_review_without_sync(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    segment_id = uuid.uuid4()
    video = _build_video(video_id, org_id)
    segment = _build_segment(segment_id, video_id, {})
    segment.organization_video = video
    sync_calls = []

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_by_segment_ids(self, segment_ids):
            return {str(segment_id): segment}

        async def update_segment(self, requested_segment_id, commit=True, **kwargs):
            assert requested_segment_id == segment_id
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

    monkeypatch.setattr(segmentation_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(segmentation_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(
        segmentation_router,
        "_trigger_prompt_snapshot_sync",
        lambda organization_id: sync_calls.append(organization_id),
    )

    app = FastAPI()
    app.include_router(segmentation_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.patch(
        f"/api/videos/organization/{org_id}/segments/catalog",
        json={
            "organization_id": str(org_id),
            "segment_ids": [str(segment_id)],
            "action": "activate",
        },
    )

    assert response.status_code == 200
    assert response.json()["updated"] == 1
    assert response.json()["catalog_changed"] is False
    assert segment.custom_metadata["prompt_review"]["status"] == "prompt_approved"
    assert sync_calls == []


def test_bulk_segment_catalog_activate_library_only_segment_syncs_once(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    segment_id = uuid.uuid4()
    video = _build_video(video_id, org_id)
    segment = _build_segment(
        segment_id,
        video_id,
        {"prompt_review": {"status": "library_only", "recommended_action": "new_candidate"}},
    )
    segment.organization_video = video
    sync_calls = []

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_by_segment_ids(self, segment_ids):
            return {str(segment_id): segment}

        async def update_segment(self, requested_segment_id, commit=True, **kwargs):
            assert requested_segment_id == segment_id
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

    monkeypatch.setattr(segmentation_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(segmentation_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(
        segmentation_router,
        "_trigger_prompt_snapshot_sync",
        lambda organization_id: sync_calls.append(organization_id),
    )

    app = FastAPI()
    app.include_router(segmentation_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.patch(
        f"/api/videos/organization/{org_id}/segments/catalog",
        json={
            "organization_id": str(org_id),
            "segment_ids": [str(segment_id)],
            "action": "activate",
        },
    )

    assert response.status_code == 200
    assert response.json()["updated"] == 1
    assert response.json()["catalog_changed"] is True
    assert segment.custom_metadata["prompt_review"]["status"] == "prompt_approved"
    assert sync_calls == [org_id]


def test_batch_segment_catalog_mixed_updates_sync_once(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    video = _build_video(video_id, org_id)
    active_segment = _build_segment(
        uuid.uuid4(),
        video_id,
        {"prompt_review": {"status": "prompt_approved", "recommended_action": "new_candidate"}},
    )
    library_segment = _build_segment(
        uuid.uuid4(),
        video_id,
        {"prompt_review": {"status": "library_only", "recommended_action": "new_candidate"}},
    )
    active_segment.organization_video = video
    library_segment.organization_video = video
    sync_calls = []

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_by_segment_ids(self, segment_ids):
            return {
                str(active_segment.id): active_segment,
                str(library_segment.id): library_segment,
            }

        async def update_segment(self, requested_segment_id, commit=True, **kwargs):
            if requested_segment_id == active_segment.id:
                segment = active_segment
            elif requested_segment_id == library_segment.id:
                segment = library_segment
            else:
                raise AssertionError("Unexpected segment")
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

    monkeypatch.setattr(segmentation_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(segmentation_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(
        segmentation_router,
        "_trigger_prompt_snapshot_sync",
        lambda organization_id: sync_calls.append(organization_id),
    )

    app = FastAPI()
    app.include_router(segmentation_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.patch(
        f"/api/videos/organization/{org_id}/segments/catalog/batch",
        json={
            "organization_id": str(org_id),
            "updates": [
                {"segment_id": str(active_segment.id), "action": "library_only"},
                {"segment_id": str(library_segment.id), "action": "activate"},
            ],
        },
    )

    assert response.status_code == 200
    assert response.json()["updated"] == 2
    assert response.json()["catalog_changed"] is True
    assert active_segment.custom_metadata["prompt_review"]["status"] == "library_only"
    assert library_segment.custom_metadata["prompt_review"]["status"] == "prompt_approved"
    assert sync_calls == [org_id]


def test_batch_segment_catalog_replace_match_demotes_matched_and_syncs_once(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    video = _build_video(video_id, org_id)
    matched_segment = _build_segment(
        uuid.uuid4(),
        video_id,
        {"prompt_review": {"status": "prompt_approved", "recommended_action": "new_candidate"}},
    )
    staged_segment = _build_segment(
        uuid.uuid4(),
        video_id,
        {
            "prompt_review": {
                "status": "review_pending",
                "recommended_action": "possible_replacement",
                "matched_segment_id": str(matched_segment.id),
            }
        },
    )
    matched_segment.organization_video = video
    staged_segment.organization_video = video
    sync_calls = []

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_by_segment_ids(self, segment_ids):
            return {
                str(staged_segment.id): staged_segment,
                str(matched_segment.id): matched_segment,
            }

        async def get_by_id(self, segment_id):
            if segment_id == matched_segment.id:
                return matched_segment
            return None

        async def get_segment_with_video(self, segment_id):
            if segment_id == matched_segment.id:
                return matched_segment
            return None

        async def update_segment(self, requested_segment_id, commit=True, **kwargs):
            if requested_segment_id == staged_segment.id:
                segment = staged_segment
            elif requested_segment_id == matched_segment.id:
                segment = matched_segment
            else:
                raise AssertionError("Unexpected segment")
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

    monkeypatch.setattr(segmentation_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(segmentation_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(
        segmentation_router,
        "_trigger_prompt_snapshot_sync",
        lambda organization_id: sync_calls.append(organization_id),
    )

    app = FastAPI()
    app.include_router(segmentation_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.patch(
        f"/api/videos/organization/{org_id}/segments/catalog/batch",
        json={
            "organization_id": str(org_id),
            "updates": [
                {
                    "segment_id": str(staged_segment.id),
                    "action": "replace_matched",
                    "target_playlist_group": "Primary demo",
                },
            ],
        },
    )

    assert response.status_code == 200
    assert response.json()["updated"] == 1
    assert response.json()["catalog_changed"] is True
    assert staged_segment.custom_metadata["prompt_review"]["status"] == "prompt_approved"
    assert staged_segment.custom_metadata["prompt_review"]["review_decision"] == "replace_matched"
    assert staged_segment.custom_metadata["playlist_group"] == "primary-demo"
    assert matched_segment.custom_metadata["prompt_review"]["status"] == "library_only"
    assert matched_segment.custom_metadata["prompt_review"]["replaced_by_segment_id"] == str(staged_segment.id)
    assert sync_calls == [org_id]


def test_batch_segment_catalog_replace_match_loads_fallback_matched_with_video(monkeypatch):
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    video = _build_video(video_id, org_id)
    matched_segment = _build_segment(
        uuid.uuid4(),
        video_id,
        {"prompt_review": {"status": "prompt_approved", "recommended_action": "new_candidate"}},
    )
    staged_segment = _build_segment(
        uuid.uuid4(),
        video_id,
        {
            "prompt_review": {
                "status": "review_pending",
                "recommended_action": "possible_replacement",
                "matched_segment_id": str(matched_segment.id),
            }
        },
    )
    matched_segment.organization_video = video
    staged_segment.organization_video = video
    sync_calls = []
    fallback_calls = []

    class _FakeSegmentRepo:
        def __init__(self, _session):
            pass

        async def get_by_segment_ids(self, segment_ids):
            assert str(staged_segment.id) in segment_ids
            return {str(staged_segment.id): staged_segment}

        async def get_by_id(self, _segment_id):
            raise AssertionError("replace_matched fallback should eager-load the video relationship")

        async def get_segment_with_video(self, segment_id):
            fallback_calls.append(segment_id)
            if segment_id == matched_segment.id:
                return matched_segment
            return None

        async def update_segment(self, requested_segment_id, commit=True, **kwargs):
            if requested_segment_id == staged_segment.id:
                segment = staged_segment
            elif requested_segment_id == matched_segment.id:
                segment = matched_segment
            else:
                raise AssertionError("Unexpected segment")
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

    monkeypatch.setattr(segmentation_router, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(segmentation_router, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(
        segmentation_router,
        "_trigger_prompt_snapshot_sync",
        lambda organization_id: sync_calls.append(organization_id),
    )

    app = FastAPI()
    app.include_router(segmentation_router.router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(org_id)
    client = TestClient(app)

    response = client.patch(
        f"/api/videos/organization/{org_id}/segments/catalog/batch",
        json={
            "organization_id": str(org_id),
            "updates": [
                {
                    "segment_id": str(staged_segment.id),
                    "action": "replace_matched",
                },
            ],
        },
    )

    assert response.status_code == 200
    assert response.json()["updated"] == 1
    assert fallback_calls == [matched_segment.id]
    assert matched_segment.custom_metadata["prompt_review"]["status"] == "library_only"
    assert matched_segment.custom_metadata["prompt_review"]["replaced_by_segment_id"] == str(staged_segment.id)
    assert sync_calls == [org_id]
