from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
import sys

import pytest

from voice_pipeline.videos_router_jobs import background_auto_segment
from voice_pipeline.services.prompt_review_service import PROMPT_REVIEW_KEY

pytestmark = pytest.mark.unit


class _FakeVideoRepo:
    def __init__(self, _session, video):
        self._video = video

    async def get_by_id(self, requested_video_id):
        return self._video if requested_video_id == self._video.id else None


class _FakeSegmentationRepo:
    def __init__(self, _session):
        self.segmentation = None

    async def create_segmentation(self, **kwargs):
        self.segmentation = SimpleNamespace(id=uuid.uuid4(), **kwargs)
        return self.segmentation


class _FakeVideoSegmentRepo:
    created_batches = []
    segments_by_id = {}

    def __init__(self, _session):
        pass

    async def create_segments_batch(self, batch):
        _FakeVideoSegmentRepo.created_batches.append(batch)
        created = []
        for item in batch:
            segment = SimpleNamespace(id=uuid.uuid4(), **item)
            _FakeVideoSegmentRepo.segments_by_id[str(segment.id)] = segment
            created.append(segment)
        return created

    async def get_by_segment_ids(self, segment_ids):
        return {
            segment_id: _FakeVideoSegmentRepo.segments_by_id[segment_id]
            for segment_id in segment_ids
            if segment_id in _FakeVideoSegmentRepo.segments_by_id
        }

    async def get_all_for_organization(self, _organization_id):
        return list(_FakeVideoSegmentRepo.segments_by_id.values())

    async def update_segment(self, segment_id, commit=True, **kwargs):
        segment = _FakeVideoSegmentRepo.segments_by_id[str(segment_id)]
        for key, value in kwargs.items():
            setattr(segment, key, value)
        return segment


class _FakeSession:
    async def commit(self):
        return None


class _FakeSessionCtx:
    async def __aenter__(self):
        return _FakeSession()

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeSuggestionService:
    last_call = None

    async def suggest_segments(self, **kwargs):
        _FakeSuggestionService.last_call = kwargs
        return {
            "video_duration": 12.0,
            "segments": [
                {
                    "start_time": 0.0,
                    "end_time": 12.0,
                    "label": "Demo",
                    "description": "Demo clip",
                    "key_topics": ["demo"],
                    "speech_transcript": "",
                    "action_summary": None,
                    "boundary_evidence": [],
                }
            ],
        }


class _FakeLocalSegmentationService:
    def __init__(self, session=None, thumbnail_service=None, clip_service=None):
        self.session = session
        self.thumbnail_service = thumbnail_service
        self.clip_service = clip_service

    async def _generate_thumbnails_for_segments(self, video, segments):
        return None

    async def _generate_clips_for_segments(self, video, segments):
        return None

    async def _generate_metadata_for_segments(self, video, segments, metadata_instructions=None):
        return None

    async def _generate_dom_segments(self, video, segments):
        return None


@pytest.fixture(autouse=True)
def _reset_fake_segment_repo_state() -> None:
    _FakeVideoSegmentRepo.created_batches = []
    _FakeVideoSegmentRepo.segments_by_id = {}


@pytest.mark.asyncio
async def test_background_auto_segment_passes_narration_audio_and_offset(monkeypatch) -> None:
    now = datetime.now(timezone.utc)
    video = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        title="Demo",
        original_filename="demo.mp4",
        source_dom_recording_path=None,
        source_dom_recording_url=None,
        video_metadata={
            "recording_source": "demo_studio",
            "narration_audio_url": "https://storage.example.com/audio.webm",
            "recording_timing": {
                "visible_start_ms": 2100,
                "narration_start_ms": 6400,
                "narration_offset_from_visible_ms": 4300,
            },
        },
        created_at=now,
        updated_at=now,
    )

    async def _update_video_status(*args, **kwargs):
        return None

    async def _update_segmentation_status(*args, **kwargs):
        return None

    async def _fake_sync_sales_agent_prompt_snapshot_for_org_id(
        _org_id,
        runtime_sections_only=False,
    ):
        return True

    fake_sales_agent_module = SimpleNamespace(
        sync_sales_agent_prompt_snapshot_for_org_id=_fake_sync_sales_agent_prompt_snapshot_for_org_id
    )
    monkeypatch.setitem(
        sys.modules,
        "voice_pipeline.services.sales_agent_service",
        fake_sales_agent_module,
    )

    await background_auto_segment(
        video_id=video.id,
        organization_id=video.organization_id,
        min_segment_duration=6,
        max_segment_duration=15,
        target_segment_duration=13,
        generate_thumbnails=False,
        custom_instructions=None,
        metadata_instructions=None,
        logger=SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None, error=lambda *a, **k: None),
        get_postgres_session_factory=lambda: _FakeSessionCtx(),
        organization_video_repository_cls=lambda session: _FakeVideoRepo(session, video),
        video_segmentation_repository_cls=_FakeSegmentationRepo,
        video_segment_repository_cls=_FakeVideoSegmentRepo,
        gemini_segment_suggestion_service_cls=_FakeSuggestionService,
        local_segmentation_service_cls=_FakeLocalSegmentationService,
        thumbnail_service_cls=lambda *a, **k: None,
        segment_clip_service_factory=lambda: None,
        storage_service_factory=lambda: None,
        update_video_status_func=_update_video_status,
        update_segmentation_status_func=_update_segmentation_status,
        get_video_url_for_processing_func=lambda _video: "https://storage.example.com/video.mp4",
        is_connection_closed_error_func=lambda exc: False,
        describe_exception_func=lambda exc: str(exc),
    )

    assert _FakeSuggestionService.last_call is not None
    assert _FakeSuggestionService.last_call["narration_audio_url"] == "https://storage.example.com/audio.webm"
    assert _FakeSuggestionService.last_call["narration_start_offset_seconds"] == 4.3
    assert _FakeSuggestionService.last_call["prefer_external_narration"] is True


@pytest.mark.asyncio
async def test_background_auto_segment_marks_demo_studio_segments_pending_review(monkeypatch) -> None:
    now = datetime.now(timezone.utc)
    video = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        title="Demo",
        original_filename="demo.mp4",
        source_dom_recording_path=None,
        source_dom_recording_url=None,
        video_metadata={"recording_source": "demo_studio"},
        created_at=now,
        updated_at=now,
    )

    async def _update_video_status(*args, **kwargs):
        return None

    async def _update_segmentation_status(*args, **kwargs):
        return None

    sync_calls = []

    async def _fake_sync_sales_agent_prompt_snapshot_for_org_id(
        _org_id,
        runtime_sections_only=False,
    ):
        sync_calls.append(_org_id)
        return True

    fake_sales_agent_module = SimpleNamespace(
        sync_sales_agent_prompt_snapshot_for_org_id=_fake_sync_sales_agent_prompt_snapshot_for_org_id
    )
    monkeypatch.setitem(
        sys.modules,
        "voice_pipeline.services.sales_agent_service",
        fake_sales_agent_module,
    )

    await background_auto_segment(
        video_id=video.id,
        organization_id=video.organization_id,
        min_segment_duration=6,
        max_segment_duration=15,
        target_segment_duration=13,
        generate_thumbnails=False,
        custom_instructions=None,
        metadata_instructions=None,
        logger=SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None, error=lambda *a, **k: None),
        get_postgres_session_factory=lambda: _FakeSessionCtx(),
        organization_video_repository_cls=lambda session: _FakeVideoRepo(session, video),
        video_segmentation_repository_cls=_FakeSegmentationRepo,
        video_segment_repository_cls=_FakeVideoSegmentRepo,
        gemini_segment_suggestion_service_cls=_FakeSuggestionService,
        local_segmentation_service_cls=_FakeLocalSegmentationService,
        thumbnail_service_cls=lambda *a, **k: None,
        segment_clip_service_factory=lambda: None,
        storage_service_factory=lambda: None,
        update_video_status_func=_update_video_status,
        update_segmentation_status_func=_update_segmentation_status,
        get_video_url_for_processing_func=lambda _video: "https://storage.example.com/video.mp4",
        is_connection_closed_error_func=lambda exc: False,
        describe_exception_func=lambda exc: str(exc),
    )

    assert sync_calls == []
    segment = next(iter(_FakeVideoSegmentRepo.segments_by_id.values()))
    prompt_review = segment.custom_metadata[PROMPT_REVIEW_KEY]
    assert prompt_review["status"] == "review_pending"
    assert prompt_review["recommended_action"] == "new_candidate"


@pytest.mark.asyncio
async def test_background_auto_segment_marks_non_demo_studio_segments_pending_review(monkeypatch) -> None:
    now = datetime.now(timezone.utc)
    video = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        title="Upload",
        original_filename="upload.mp4",
        source_dom_recording_path=None,
        source_dom_recording_url=None,
        video_metadata={"recording_source": "upload"},
        created_at=now,
        updated_at=now,
    )

    async def _update_video_status(*args, **kwargs):
        return None

    async def _update_segmentation_status(*args, **kwargs):
        return None

    sync_calls = []

    async def _fake_sync_sales_agent_prompt_snapshot_for_org_id(
        _org_id,
        runtime_sections_only=False,
    ):
        sync_calls.append(_org_id)
        return True

    fake_sales_agent_module = SimpleNamespace(
        sync_sales_agent_prompt_snapshot_for_org_id=_fake_sync_sales_agent_prompt_snapshot_for_org_id
    )
    monkeypatch.setitem(
        sys.modules,
        "voice_pipeline.services.sales_agent_service",
        fake_sales_agent_module,
    )

    await background_auto_segment(
        video_id=video.id,
        organization_id=video.organization_id,
        min_segment_duration=6,
        max_segment_duration=15,
        target_segment_duration=13,
        generate_thumbnails=False,
        custom_instructions=None,
        metadata_instructions=None,
        logger=SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None, error=lambda *a, **k: None),
        get_postgres_session_factory=lambda: _FakeSessionCtx(),
        organization_video_repository_cls=lambda session: _FakeVideoRepo(session, video),
        video_segmentation_repository_cls=_FakeSegmentationRepo,
        video_segment_repository_cls=_FakeVideoSegmentRepo,
        gemini_segment_suggestion_service_cls=_FakeSuggestionService,
        local_segmentation_service_cls=_FakeLocalSegmentationService,
        thumbnail_service_cls=lambda *a, **k: None,
        segment_clip_service_factory=lambda: None,
        storage_service_factory=lambda: None,
        update_video_status_func=_update_video_status,
        update_segmentation_status_func=_update_segmentation_status,
        get_video_url_for_processing_func=lambda _video: "https://storage.example.com/video.mp4",
        is_connection_closed_error_func=lambda exc: False,
        describe_exception_func=lambda exc: str(exc),
    )

    assert sync_calls == []
    segment = next(iter(_FakeVideoSegmentRepo.segments_by_id.values()))
    prompt_review = segment.custom_metadata[PROMPT_REVIEW_KEY]
    assert prompt_review["status"] == "review_pending"
