from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

import video_segmentation.services.local_segmentation_service as local_segmentation_service
import voice_pipeline.services.search.local_video_search_service as local_video_search_service
from video_segmentation.services.local_segmentation_service import LocalSegmentationService
from voice_pipeline.services.search.local_video_search_service import LocalVideoSearchService


@pytest.mark.asyncio
async def test_local_video_search_prefers_segment_clip_url(monkeypatch: pytest.MonkeyPatch) -> None:
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    segment_id = uuid.uuid4()

    video = SimpleNamespace(
        id=video_id,
        organization_id=org_id,
        original_filename="demo.mp4",
        title="Demo",
        supabase_storage_path="product_videos/org/demo.mp4",
        supabase_bucket_name="hobbes-storage",
        video_metadata={},
    )
    segment = SimpleNamespace(
        id=segment_id,
        organization_video=video,
        clip_storage_path="video_clips/org/video/segment.mp4",
        thumbnail_storage_path="thumbnails/org/video/segment.jpg",
        thumbnail_url="https://expired.example.com/thumb.jpg",
        start_time_seconds=1.0,
        end_time_seconds=4.0,
        visual_description="Shows dashboard",
        speech_transcript="hello",
        scene_text="dashboard",
        label="Overview",
        description="clip",
        tags=["overview"],
        ai_context="context",
        content_type="demo",
        overview_position=1,
        custom_metadata={},
    )

    class _FakeSegmentRepo:
        def __init__(self, _session) -> None:
            pass

        async def get_segment_with_video(self, requested_segment_id):
            return segment if requested_segment_id == segment_id else None

    class _FakeSessionCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(
        local_video_search_service,
        "get_postgres_session",
        lambda: _FakeSessionCtx(),
    )
    monkeypatch.setattr(local_video_search_service, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(
        local_video_search_service,
        "storage_service",
        SimpleNamespace(
            build_public_url=lambda storage_path, bucket_name=None: (
                f"https://cdn.example.com/{bucket_name}/{storage_path}"
            )
        ),
    )

    async def _fake_thumbnail_url(_logger, storage_path):
        assert storage_path == "thumbnails/org/video/segment.jpg"
        return "https://signed.example.com/fresh-thumb.jpg"

    monkeypatch.setattr(
        local_video_search_service,
        "get_signed_thumbnail_url",
        _fake_thumbnail_url,
    )

    service = LocalVideoSearchService()
    result = await service.get_segment_by_id(segment_id, org_id)

    assert result is not None
    assert result["thumbnail_url"] == "https://signed.example.com/fresh-thumb.jpg"
    assert result["clip_storage_path"] == "video_clips/org/video/segment.mp4"
    assert result["media_url"] == "https://cdn.example.com/hobbes-storage/video_clips/org/video/segment.mp4"


def test_build_segment_reference_map_uses_prompt_refs() -> None:
    segments = [
        {"segment_ref": "seg-ABC123", "segment_id": "9f3313b8-fbc9-4ef2-b87a-4bf31f7d768e"},
        {"segment_ref": "seg-empty-id", "segment_id": ""},
        {"segment_ref": "", "segment_id": "85bff9cc-5131-4b17-b78c-02d8d3f9d672"},
    ]

    result = LocalVideoSearchService.build_segment_reference_map(segments)

    assert result == {"seg-abc123": "9f3313b8-fbc9-4ef2-b87a-4bf31f7d768e"}


@pytest.mark.asyncio
async def test_resolve_segment_references_uses_cached_map_without_catalog_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = LocalVideoSearchService()

    async def _fail_catalog_load(_organization_id):
        raise AssertionError("cached refs should not reload the segment catalog")

    monkeypatch.setattr(service, "get_segment_catalog_for_organization", _fail_catalog_load)

    result = await service.resolve_segment_references(
        ["seg-ABC123"],
        uuid.uuid4(),
        reference_map={"seg-abc123": "9f3313b8-fbc9-4ef2-b87a-4bf31f7d768e"},
    )

    assert result == {"seg-ABC123": "9f3313b8-fbc9-4ef2-b87a-4bf31f7d768e"}


@pytest.mark.asyncio
async def test_get_segments_by_ids_batch_signs_thumbnail_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    segment_ids = [uuid.uuid4(), uuid.uuid4()]

    video = SimpleNamespace(
        id=video_id,
        organization_id=org_id,
        original_filename="demo.mp4",
        title="Demo",
        supabase_storage_path="product_videos/org/demo.mp4",
        supabase_bucket_name="hobbes-storage",
        video_metadata={},
    )

    def _segment(segment_id: uuid.UUID, index: int):
        return SimpleNamespace(
            id=segment_id,
            organization_video=video,
            clip_storage_path=f"video_clips/org/video/{segment_id}.mp4",
            thumbnail_storage_path=f"thumbnails/org/video/{index}.jpg",
            thumbnail_url=f"https://expired.example.com/{index}.jpg",
            start_time_seconds=float(index),
            end_time_seconds=float(index + 2),
            visual_description=f"Shows view {index}",
            speech_transcript="hello",
            scene_text="dashboard",
            label=f"Segment {index}",
            description="clip",
            tags=["overview"],
            ai_context="context",
            content_type="demo",
            overview_position=index,
            custom_metadata={},
        )

    segments = {
        str(segment_ids[0]): _segment(segment_ids[0], 1),
        str(segment_ids[1]): _segment(segment_ids[1], 2),
    }

    class _FakeSegmentRepo:
        def __init__(self, _session) -> None:
            pass

        async def get_by_segment_ids(self, requested_segment_ids):
            assert requested_segment_ids == [str(segment_id) for segment_id in segment_ids]
            return segments

    class _FakeSessionCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    thumbnail_batch_calls: list[list[str]] = []

    async def _fake_signed_thumbnail_urls(_logger, storage_paths):
        thumbnail_batch_calls.append(list(storage_paths))
        return {
            storage_path: f"https://signed.example.com/{storage_path}"
            for storage_path in storage_paths
        }

    monkeypatch.setattr(local_video_search_service, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(local_video_search_service, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(
        local_video_search_service,
        "get_signed_thumbnail_urls",
        _fake_signed_thumbnail_urls,
    )
    monkeypatch.setattr(
        local_video_search_service,
        "storage_service",
        SimpleNamespace(
            build_public_url=lambda storage_path, bucket_name=None: (
                f"https://cdn.example.com/{bucket_name}/{storage_path}"
            )
        ),
    )

    service = LocalVideoSearchService()
    result = await service.get_segments_by_ids(
        [str(segment_id) for segment_id in segment_ids],
        org_id,
    )

    assert thumbnail_batch_calls == [["thumbnails/org/video/1.jpg", "thumbnails/org/video/2.jpg"]]
    assert result[str(segment_ids[0])]["thumbnail_url"] == (
        "https://signed.example.com/thumbnails/org/video/1.jpg"
    )
    assert result[str(segment_ids[1])]["thumbnail_url"] == (
        "https://signed.example.com/thumbnails/org/video/2.jpg"
    )


@pytest.mark.asyncio
async def test_local_video_search_results_sign_thumbnail_storage_path(monkeypatch: pytest.MonkeyPatch) -> None:
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    segment_id = uuid.uuid4()

    video = SimpleNamespace(
        id=video_id,
        organization_id=org_id,
        original_filename="demo.mp4",
        title="Demo",
        supabase_storage_path="product_videos/org/demo.mp4",
        supabase_bucket_name="hobbes-storage",
        video_metadata={},
    )
    segment = SimpleNamespace(
        id=segment_id,
        organization_video_id=video_id,
        clip_storage_path=None,
        thumbnail_storage_path="thumbnails/org/video/search-segment.jpg",
        thumbnail_url="https://expired.example.com/search-thumb.jpg",
        start_time_seconds=10.0,
        end_time_seconds=14.0,
        visual_description="Shows reporting",
        speech_transcript="reporting",
        scene_text="analytics",
        label="Reporting",
        description="Search result",
        tags=["reporting"],
        ai_context="context",
        content_type="demo",
        custom_metadata={},
    )

    class _FakeSegmentRepo:
        def __init__(self, _session) -> None:
            pass

        async def search_segments(self, organization_id, query, limit):
            assert organization_id == org_id
            assert query == "reporting"
            assert limit == 3
            return [segment]

    class _FakeVideoRepo:
        def __init__(self, _session) -> None:
            pass

        async def get_by_id(self, requested_video_id):
            assert requested_video_id == video_id
            return video

    class _FakeSessionCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(local_video_search_service, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(local_video_search_service, "VideoSegmentRepository", _FakeSegmentRepo)
    monkeypatch.setattr(local_video_search_service, "OrganizationVideoRepository", _FakeVideoRepo)
    monkeypatch.setattr(
        local_video_search_service,
        "storage_service",
        SimpleNamespace(
            build_public_url=lambda storage_path, bucket_name=None: (
                f"https://cdn.example.com/{bucket_name}/{storage_path}"
            )
        ),
    )

    async def _fake_thumbnail_url(_logger, storage_path):
        assert storage_path == "thumbnails/org/video/search-segment.jpg"
        return "https://signed.example.com/search-thumb.jpg"

    monkeypatch.setattr(local_video_search_service, "get_signed_thumbnail_url", _fake_thumbnail_url)

    service = LocalVideoSearchService()
    results = await service.search_organization_videos(org_id, "reporting", limit=3)

    assert len(results) == 1
    assert results[0]["segment_id"] == str(segment_id)
    assert results[0]["thumbnail_url"] == "https://signed.example.com/search-thumb.jpg"


@pytest.mark.asyncio
async def test_local_segmentation_service_generates_and_persists_clip_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid.uuid4()
    video_id = uuid.uuid4()
    segment_id = uuid.uuid4()
    updates: list[tuple[uuid.UUID, str]] = []

    video = SimpleNamespace(
        id=video_id,
        organization_id=org_id,
        supabase_storage_path="product_videos/org/demo.mp4",
        supabase_bucket_name="hobbes-storage",
    )
    segment = SimpleNamespace(
        id=segment_id,
        start_time_seconds=3.0,
        end_time_seconds=8.0,
        clip_storage_path=None,
    )

    class _FakeClipService:
        async def generate_and_upload_clip(self, **kwargs):
            assert kwargs["video_url"] == "https://cdn.example.com/hobbes-storage/product_videos/org/demo.mp4"
            assert kwargs["segment_id"] == segment_id
            return ("video_clips/org/video/segment.mp4", "https://cdn.example.com/hobbes-storage/video_clips/org/video/segment.mp4")

    class _FakeUpdateRepo:
        def __init__(self, _session) -> None:
            pass

        async def update_segment(self, segment_id, **kwargs):
            updates.append((segment_id, kwargs["clip_storage_path"]))
            segment.clip_storage_path = kwargs["clip_storage_path"]
            return segment

    class _FakeUpdateSession:
        async def commit(self):
            return None

    class _FakeSessionCtx:
        async def __aenter__(self):
            return _FakeUpdateSession()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(
        local_segmentation_service,
        "storage_service",
        SimpleNamespace(
            build_public_url=lambda storage_path, bucket_name=None: (
                f"https://cdn.example.com/{bucket_name}/{storage_path}"
            ),
            bucket_name="hobbes-storage",
        ),
    )
    monkeypatch.setattr(local_segmentation_service, "get_postgres_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(local_segmentation_service, "VideoSegmentRepository", _FakeUpdateRepo)

    service = LocalSegmentationService(session=None, clip_service=_FakeClipService())
    await service._generate_clips_for_segments(video=video, segments=[segment])

    assert updates == [(segment_id, "video_clips/org/video/segment.mp4")]
    assert segment.clip_storage_path == "video_clips/org/video/segment.mp4"
