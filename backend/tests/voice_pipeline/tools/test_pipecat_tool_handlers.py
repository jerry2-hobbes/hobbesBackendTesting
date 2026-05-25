from __future__ import annotations

import datetime as dt
import uuid
from types import SimpleNamespace

import pytest

pytest.importorskip("pipecat", reason="pipecat is an optional voice dependency")

from pipecat.services.llm_service import FunctionCallParams

pytestmark = pytest.mark.unit

from voice_pipeline.core.models import ActivePlaylist, PhoneCallSession, PhoneCallStatus
from voice_pipeline.tools.pipecat_tool_handlers import (
    _build_widget_message,
    create_fetch_video_segment_handler,
    create_replay_video_handler,
    create_show_presentation_slide_handler,
    create_schedule_meeting_handler,
    create_show_documentation_handler,
)


@pytest.fixture(autouse=True)
def _mock_tool_call_persistence(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _noop_persist_tool_call(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(
        "voice_pipeline.tools.pipecat_tool_handlers._persist_tool_call",
        _noop_persist_tool_call,
    )


async def _invoke_tool(
    handler,
    function_name: str,
    tool_call_id: str,
    arguments: dict,
    result_callback,
) -> None:
    await handler(
        FunctionCallParams(
            function_name=function_name,
            tool_call_id=tool_call_id,
            arguments=arguments,
            llm=None,
            context=None,
            result_callback=result_callback,
        )
    )


@pytest.mark.asyncio
async def test_replay_video_returns_error_when_no_history(sample_call_session, fake_websocket) -> None:
    handler = create_replay_video_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(handler, "replay_video", "tool-1", {"query": "pricing"}, _callback)

    assert callback_results
    assert callback_results[0]["ok"] is False
    assert "No videos have been shown yet" in callback_results[0]["error"]
    assert fake_websocket.sent_json == []


@pytest.mark.asyncio
async def test_schedule_meeting_prefills_email_from_session(sample_call_session, fake_websocket) -> None:
    sample_call_session.calendar_link = "https://cal.example.com/book"
    handler = create_schedule_meeting_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(handler, "schedule_meeting", "tool-2", {}, _callback)

    assert fake_websocket.sent_json
    payload = fake_websocket.sent_json[0]
    assert payload["type"] == "calendar_booking"
    assert payload["prefill"]["email"] == sample_call_session.email
    assert payload["prefill"]["name"] == sample_call_session.name
    assert callback_results[0]["ok"] is True
    assert callback_results[0]["calendar_booking_opened"] is True
    assert callback_results[0]["widget_visible"] is True
    assert callback_results[0]["prefill_email"] == sample_call_session.email
    assert "message" not in callback_results[0]


@pytest.mark.asyncio
async def test_schedule_meeting_allows_missing_email_when_calendar_is_available(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        name="Taylor Buyer",
        email=None,
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"organization_id": str(uuid.uuid4())},
    )
    session.calendar_link = "https://cal.example.com/book"
    handler = create_schedule_meeting_handler(session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(handler, "schedule_meeting", "tool-email-missing", {}, _callback)

    assert callback_results[0]["ok"] is True
    assert fake_websocket.sent_json[0]["prefill"] == {"name": "Taylor Buyer"}


@pytest.mark.asyncio
async def test_fetch_video_segment_returns_error_without_org_id(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=None,
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={},
    )
    handler = create_fetch_video_segment_handler(session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(
        handler,
        "fetch_video_segment",
        "tool-3",
        {"segment_id": "seg-123"},
        _callback,
    )

    assert callback_results[0]["ok"] is False
    assert "organization_id missing" in callback_results[0]["error"]
    assert fake_websocket.sent_json == []


@pytest.mark.asyncio
async def test_fetch_video_segment_single_segment_sends_video_and_tracks_history(
    sample_call_session,
    fake_websocket,
    monkeypatch,
) -> None:
    segment_data = {
        "video_id": str(uuid.uuid4()),
        "segment_id": "seg-001",
        "filename": "demo.mp4",
        "title": "Demo",
        "start_time": 2.0,
        "end_time": 7.0,
        "start_time_formatted": "00:02",
        "end_time_formatted": "00:07",
        "speech_transcript": "Welcome",
        "visual_description": "Shows dashboard",
        "scene_text": "Dashboard",
        "media_url": "https://example.com/video.mp4",
        "thumbnail_url": "https://example.com/thumb.png",
        "label": "Dashboard Overview",
        "description": "Quick dashboard tour",
        "tags": ["dashboard"],
        "ai_context": "The user sees the main dashboard widgets.",
        "content_type": "demo",
        "overview_position": 1,
        "custom_metadata": {},
    }

    class _FakeVideoSearchService:
        async def get_segment_by_id(self, segment_id, organization_id):
            assert segment_id == "seg-001"
            return segment_data

    monkeypatch.setattr(
        "voice_pipeline.tools.pipecat_tool_handlers.LocalVideoSearchService",
        _FakeVideoSearchService,
    )

    handler = create_fetch_video_segment_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(
        handler,
        "fetch_video_segment",
        "tool-fetch-single",
        {"segment_id": "seg-001"},
        _callback,
    )

    assert len(fake_websocket.sent_json) == 1
    widget_payload = fake_websocket.sent_json[0]
    assert widget_payload["type"] == "video_segment"
    assert widget_payload["video_url"] == "https://example.com/video.mp4"
    assert callback_results[0]["ok"] is True
    assert callback_results[0]["widget_visible"] is True
    assert callback_results[0]["speakable"] is True
    assert "Speak now" in callback_results[0]["assistant_instruction"]
    assert "message" not in callback_results[0]
    assert len(sample_call_session.video_history) == 1
    assert sample_call_session.video_history[0]["segment_id"] == "seg-001"


@pytest.mark.asyncio
async def test_fetch_video_segment_single_segment_ref_resolves_and_sends_video(
    sample_call_session,
    fake_websocket,
    monkeypatch,
) -> None:
    segment_data = {
        "video_id": str(uuid.uuid4()),
        "segment_id": "9f3313b8-fbc9-4ef2-b87a-4bf31f7d768e",
        "filename": "demo.mp4",
        "title": "Demo",
        "start_time": 2.0,
        "end_time": 7.0,
        "start_time_formatted": "00:02",
        "end_time_formatted": "00:07",
        "speech_transcript": "Welcome",
        "visual_description": "Shows dashboard",
        "scene_text": "Dashboard",
        "media_url": "https://example.com/video.mp4",
        "thumbnail_url": "https://example.com/thumb.png",
        "label": "Dashboard Overview",
        "description": "Quick dashboard tour",
        "tags": ["dashboard"],
        "ai_context": "The user sees the main dashboard widgets.",
        "content_type": "demo",
        "overview_position": 1,
        "custom_metadata": {},
    }

    class _FakeVideoSearchService:
        async def resolve_segment_references(self, segment_references, organization_id):
            assert segment_references == ["seg-9f3313b8"]
            return {"seg-9f3313b8": segment_data["segment_id"]}

        async def get_segment_by_id(self, segment_id, organization_id):
            assert segment_id == segment_data["segment_id"]
            return segment_data

    monkeypatch.setattr(
        "voice_pipeline.tools.pipecat_tool_handlers.LocalVideoSearchService",
        _FakeVideoSearchService,
    )

    handler = create_fetch_video_segment_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(
        handler,
        "fetch_video_segment",
        "tool-fetch-single-ref",
        {"segment_ref": "seg-9f3313b8"},
        _callback,
    )

    assert len(fake_websocket.sent_json) == 1
    assert fake_websocket.sent_json[0]["type"] == "video_segment"
    assert callback_results[0]["ok"] is True
    assert sample_call_session.video_history[0]["segment_id"] == segment_data["segment_id"]


@pytest.mark.asyncio
async def test_fetch_video_segment_blocks_when_playlist_finished_waiting_for_user(
    sample_call_session,
    fake_websocket,
) -> None:
    sample_call_session.active_playlist = ActivePlaylist(
        segment_ids=["seg-a", "seg-b"],
        total=2,
        narrated_count=2,
        started_at=dt.datetime.now(dt.timezone.utc),
    )
    handler = create_fetch_video_segment_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []
    callback_properties = []

    async def _callback(payload: dict, *, properties=None) -> None:
        callback_results.append(payload)
        callback_properties.append(properties)

    await _invoke_tool(
        handler,
        "fetch_video_segment",
        "tool-fetch-blocked",
        {"segment_id": "seg-c"},
        _callback,
    )

    assert callback_results[0]["ok"] is False
    assert callback_results[0]["error"] == "playlist_finished_guard"
    assert callback_results[0]["error_code"] == "playlist_finished_guard"
    assert callback_results[0]["guard_active"] is True
    assert callback_results[0]["speakable"] is False
    assert callback_properties[0].run_llm is False
    assert fake_websocket.sent_json == []


@pytest.mark.asyncio
async def test_show_documentation_requires_page_path(sample_call_session, fake_websocket) -> None:
    handler = create_show_documentation_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(handler, "show_documentation", "tool-4", {"section": "auth"}, _callback)

    assert callback_results[0]["ok"] is False
    assert "page_path parameter is required" in callback_results[0]["error"]
    assert fake_websocket.sent_json == []


@pytest.mark.asyncio
async def test_show_documentation_success_sends_widget_payload(
    sample_call_session,
    fake_websocket,
    monkeypatch,
) -> None:
    class _FakePage:
        title = "Authentication"
        description = "How auth works"
        category = "API"
        path = "auth/overview"
        url = "https://docs.example.com/auth/overview"
        content = "Use API keys and bearer tokens."
        word_count = 6

    class _FakeDocRepo:
        def __init__(self, _db) -> None:
            pass

        async def find_by_path(self, org_uuid, page_path):
            assert page_path == "auth/overview"
            assert str(org_uuid) == sample_call_session.metadata["organization_id"]
            return _FakePage()

    class _FakeSessionCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    def _fake_get_postgres_session():
        return _FakeSessionCtx()

    monkeypatch.setattr(
        "db.postgres.postgres_session.get_postgres_session",
        _fake_get_postgres_session,
    )
    monkeypatch.setattr(
        "db.repositories.documentation_page_repository.DocumentationPageRepository",
        _FakeDocRepo,
    )

    handler = create_show_documentation_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(
        handler,
        "show_documentation",
        "tool-doc-success",
        {"page_path": "auth/overview", "section": "tokens"},
        _callback,
    )

    assert len(fake_websocket.sent_json) == 1
    widget_payload = fake_websocket.sent_json[0]
    assert widget_payload["type"] == "api_documentation"
    assert widget_payload["title"] == "Authentication"
    assert "proxy" in widget_payload["proxy_url"]
    assert callback_results[0]["ok"] is True
    assert callback_results[0]["widget_visible"] is True
    assert callback_results[0]["page_title"] == "Authentication"
    assert callback_results[0]["speakable"] is True
    assert "Speak now" in callback_results[0]["assistant_instruction"]
    assert "message" not in callback_results[0]


@pytest.mark.asyncio
async def test_replay_video_uses_query_match_and_returns_success(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"organization_id": str(uuid.uuid4()), "channel": "browser"},
    )
    session.video_history = [
        {
            "user_query": "first",
            "segment": {
                "media_url": "https://example.com/one.mp4",
                "start_time": 0,
                "end_time": 3,
                "custom_label": "Overview",
                "custom_description": "Overview clip",
                "custom_tags": ["intro"],
                "visual_description": "intro",
                "scene_text": "intro",
                "content_type": "demo",
                "ai_context": "First context",
            },
        },
        {
            "user_query": "second",
            "segment": {
                "media_url": "https://example.com/two.mp4",
                "start_time": 4,
                "end_time": 8,
                "custom_label": "Dark Mode Tour",
                "custom_description": "Dark mode walkthrough",
                "custom_tags": ["dark mode", "settings"],
                "visual_description": "dark ui",
                "scene_text": "settings",
                "content_type": "demo",
                "ai_context": "Second context",
            },
        },
    ]
    handler = create_replay_video_handler(session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(handler, "replay_video", "tool-replay", {"query": "dark mode"}, _callback)

    assert len(fake_websocket.sent_json) == 1
    assert fake_websocket.sent_json[0]["type"] == "video_segment"
    assert fake_websocket.sent_json[0]["video_url"] == "https://example.com/two.mp4"
    assert callback_results[0]["ok"] is True
    assert callback_results[0]["replay"] is True
    assert callback_results[0]["widget_visible"] is True
    assert callback_results[0]["speakable"] is True
    assert "Speak now" in callback_results[0]["assistant_instruction"]
    assert "message" not in callback_results[0]
    assert callback_results[0]["top_segment"]["label"] == "Dark Mode Tour"


def test_build_widget_message_uses_dom_segment_when_dom_recording_is_present() -> None:
    segment = {
        "start_time": 10.0,
        "end_time": 14.0,
        "speech_transcript": "step one",
        "visual_description": "button click",
        "scene_text": "Checkout",
        "custom_label": "Checkout flow",
        "custom_description": "How checkout works",
        "custom_tags": ["checkout"],
        "content_type": "demo",
        "thumbnail_url": "https://example.com/thumb.png",
        "ai_context": "Shows checkout confirmation.",
    }
    segment_data = {
        "custom_metadata": {
            "dom_recording": {
                "storage_url": "https://example.com/dom.rrweb",
                "audio_url": "https://example.com/audio.mp3",
                "start_offset": 3.2,
            }
        }
    }

    payload = _build_widget_message(segment, segment_data)

    assert payload["type"] == "dom_segment"
    assert payload["dom_recording_url"] == "https://example.com/dom.rrweb"
    assert payload["audio_url"] == "https://example.com/audio.mp3"
    assert payload["start_time"] == 3.2


def test_build_widget_message_uses_clip_playback_window_for_video_segments() -> None:
    segment = {
        "media_url": "https://cdn.example.com/clip.mp4",
        "start_time": 120.0,
        "end_time": 135.0,
        "playback_start_time": 0.0,
        "playback_end_time": 15.0,
        "speech_transcript": "step one",
        "visual_description": "button click",
        "scene_text": "Checkout",
        "custom_label": "Checkout flow",
        "custom_description": "How checkout works",
        "custom_tags": ["checkout"],
        "content_type": "demo",
        "thumbnail_url": "https://example.com/thumb.png",
        "ai_context": "Shows checkout confirmation.",
    }

    payload = _build_widget_message(segment, {"custom_metadata": {}})

    assert payload["type"] == "video_segment"
    assert payload["video_url"] == "https://cdn.example.com/clip.mp4"
    assert payload["start_time"] == 0.0
    assert payload["end_time"] == 15.0


@pytest.mark.asyncio
async def test_replay_video_prefers_dom_recording_when_available(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"organization_id": str(uuid.uuid4())},
    )
    session.video_history = [
        {
            "user_query": "dom replay",
            "segment": {
                "start_time": 1.0,
                "end_time": 3.0,
                "speech_transcript": "hello",
                "visual_description": "dom steps",
                "scene_text": "step text",
                "custom_label": "DOM Demo",
                "custom_tags": ["demo"],
                "content_type": "demo",
                "custom_metadata": {
                    "dom_recording": {
                        "storage_url": "https://example.com/dom.rrweb",
                        "audio_url": "https://example.com/dom.mp3",
                        "start_offset": 0.4,
                    }
                },
            },
        }
    ]
    handler = create_replay_video_handler(session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(handler, "replay_video", "tool-dom", {"query": "dom"}, _callback)

    assert callback_results[0]["ok"] is True
    assert callback_results[0]["replay"] is True
    assert fake_websocket.sent_json[0]["type"] == "dom_segment"
    assert fake_websocket.sent_json[0]["dom_recording_url"] == "https://example.com/dom.rrweb"


@pytest.mark.asyncio
async def test_replay_video_returns_error_when_widget_send_fails() -> None:
    class _FailingWebSocket:
        async def send_json(self, _payload: dict) -> None:
            raise RuntimeError("socket closed")

    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"organization_id": str(uuid.uuid4())},
    )
    session.video_history = [
        {"user_query": "pricing", "segment": {"media_url": "https://example.com/video.mp4"}}
    ]
    handler = create_replay_video_handler(session, _FailingWebSocket())
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(handler, "replay_video", "tool-error", {}, _callback)

    assert callback_results[0]["ok"] is False
    assert "Failed to replay video" in callback_results[0]["error"]


@pytest.mark.asyncio
async def test_show_presentation_slide_requires_slide_number(sample_call_session, fake_websocket) -> None:
    handler = create_show_presentation_slide_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(handler, "show_presentation_slide", "slide-1", {}, _callback)

    assert callback_results[0]["ok"] is False
    assert "slide_number parameter is required" in callback_results[0]["error"]


@pytest.mark.asyncio
async def test_show_presentation_slide_requires_loaded_deck(sample_call_session, fake_websocket) -> None:
    sample_call_session.presentation_deck = None
    sample_call_session.presentation_slides = []
    handler = create_show_presentation_slide_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(handler, "show_presentation_slide", "slide-2", {"slide_number": 1}, _callback)

    assert callback_results[0]["ok"] is False
    assert "No presentation deck is currently loaded" in callback_results[0]["error"]


@pytest.mark.asyncio
async def test_show_presentation_slide_returns_not_found(sample_call_session, fake_websocket) -> None:
    sample_call_session.presentation_deck = SimpleNamespace(title="Deck")
    sample_call_session.presentation_slides = [
        SimpleNamespace(
            slide_number=1,
            image_url="https://example.com/1.png",
            title="Intro",
            content_summary="Intro summary",
            key_points=["one"],
            visual_description="Slide one",
        )
    ]
    handler = create_show_presentation_slide_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(handler, "show_presentation_slide", "slide-3", {"slide_number": 2}, _callback)

    assert callback_results[0]["ok"] is False
    assert "Slide 2 not found" in callback_results[0]["error"]


@pytest.mark.asyncio
async def test_show_presentation_slide_success(sample_call_session, fake_websocket) -> None:
    sample_call_session.presentation_deck = SimpleNamespace(title="Deck")
    sample_call_session.presentation_slides = [
        SimpleNamespace(
            slide_number=1,
            image_url="https://example.com/1.png",
            title="Intro",
            content_summary="Intro summary",
            key_points=["one", "two"],
            visual_description="Slide one",
        ),
        SimpleNamespace(
            slide_number=2,
            image_url="https://example.com/2.png",
            title="Pricing",
            content_summary="Pricing summary",
            key_points=["paid plans"],
            visual_description="Slide two",
        ),
    ]
    handler = create_show_presentation_slide_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(
        handler,
        "show_presentation_slide",
        "slide-4",
        {"slide_number": 2, "context": "Discuss pricing"},
        _callback,
    )

    assert callback_results[0]["ok"] is True
    assert callback_results[0]["slide_number"] == 2
    assert callback_results[0]["widget_visible"] is True
    assert callback_results[0]["speakable"] is True
    assert "Speak now" in callback_results[0]["assistant_instruction"]
    assert callback_results[0]["key_points"] == ["paid plans"]
    assert "message" not in callback_results[0]
    assert fake_websocket.sent_json[0]["type"] == "presentation_slide"
    assert fake_websocket.sent_json[0]["title"] == "Pricing"


@pytest.mark.asyncio
async def test_schedule_meeting_returns_error_when_calendar_not_configured(
    sample_call_session,
    fake_websocket,
    monkeypatch,
) -> None:
    sample_call_session.calendar_link = None
    sample_call_session.email = None
    sample_call_session.metadata["email"] = "fallback@example.com"
    monkeypatch.setattr(
        "voice_pipeline.tools.pipecat_tool_handlers.phone_config",
        SimpleNamespace(cal_com_link=None),
    )

    handler = create_schedule_meeting_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(handler, "schedule_meeting", "tool-cal-missing", {}, _callback)

    assert callback_results[0]["ok"] is False
    assert "Cal.com not configured" in callback_results[0]["error"]
    assert fake_websocket.sent_json == []


@pytest.mark.asyncio
async def test_schedule_meeting_returns_error_when_widget_send_fails(sample_call_session, monkeypatch) -> None:
    class _FailingWebSocket:
        async def send_json(self, _payload: dict) -> None:
            raise RuntimeError("widget offline")

    sample_call_session.calendar_link = "https://cal.example.com/book"
    sample_call_session.email = "buyer@example.com"
    handler = create_schedule_meeting_handler(sample_call_session, _FailingWebSocket())
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(handler, "schedule_meeting", "tool-cal-send-fail", {}, _callback)

    assert callback_results[0]["ok"] is False
    assert "Failed to display calendar" in callback_results[0]["error"]


@pytest.mark.asyncio
async def test_fetch_video_segment_requires_any_segment_id(sample_call_session, fake_websocket) -> None:
    handler = create_fetch_video_segment_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(handler, "fetch_video_segment", "tool-fetch-missing", {}, _callback)

    assert callback_results[0]["ok"] is False
    assert "segment_ref, segment_refs, segment_id, or segment_ids is required" in callback_results[0]["error"]


@pytest.mark.asyncio
async def test_fetch_video_segment_rejects_invalid_org_id(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id="bad-uuid",
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"organization_id": "bad-uuid"},
    )
    handler = create_fetch_video_segment_handler(session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(
        handler,
        "fetch_video_segment",
        "tool-fetch-invalid-org",
        {"segment_id": "seg-1"},
        _callback,
    )

    assert callback_results[0]["ok"] is False
    assert "Invalid organization ID format" in callback_results[0]["error"]


@pytest.mark.asyncio
async def test_fetch_video_segment_returns_not_found_error(sample_call_session, fake_websocket, monkeypatch) -> None:
    class _FakeVideoSearchService:
        async def get_segment_by_id(self, segment_id, organization_id):
            return None

    monkeypatch.setattr(
        "voice_pipeline.tools.pipecat_tool_handlers.LocalVideoSearchService",
        _FakeVideoSearchService,
    )

    handler = create_fetch_video_segment_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(
        handler,
        "fetch_video_segment",
        "tool-fetch-missing-segment",
        {"segment_id": "seg-missing"},
        _callback,
    )

    assert callback_results[0]["ok"] is False
    assert "not found in catalog" in callback_results[0]["error"]


@pytest.mark.asyncio
async def test_fetch_video_segment_multi_playlist_success(sample_call_session, fake_websocket, monkeypatch) -> None:
    def _segment_for(segment_id: str, idx: int) -> dict:
        return {
            "video_id": str(uuid.uuid4()),
            "segment_id": segment_id,
            "filename": "demo.mp4",
            "title": f"Demo {idx}",
            "start_time": float(idx),
            "end_time": float(idx + 2),
            "media_url": f"https://example.com/{segment_id}.mp4",
            "label": f"Label {idx}",
            "description": f"Description {idx}",
            "tags": [f"tag-{idx}"],
            "content_type": "demo",
            "custom_metadata": {},
        }

    class _FakeVideoSearchService:
        async def get_segment_by_id(self, segment_id, organization_id):
            return _segment_for(segment_id, 1 if segment_id.endswith("1") else 2)

    monkeypatch.setattr(
        "voice_pipeline.tools.pipecat_tool_handlers.LocalVideoSearchService",
        _FakeVideoSearchService,
    )

    handler = create_fetch_video_segment_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []
    callback_properties = []

    async def _callback(payload: dict, *, properties=None) -> None:
        callback_results.append(payload)
        callback_properties.append(properties)

    await _invoke_tool(
        handler,
        "fetch_video_segment",
        "tool-fetch-multi",
        {"segment_ids": ["seg-1", "seg-2"]},
        _callback,
    )

    assert callback_results[0]["ok"] is True
    assert callback_results[0]["playlist"] is True
    assert callback_results[0]["speakable"] is False
    assert callback_results[0]["total_segments"] == 2
    assert "message" not in callback_results[0]
    assert callback_properties[0].run_llm is False
    assert fake_websocket.sent_json[0]["type"] == "segment_playlist"
    assert len(fake_websocket.sent_json[0]["segments"]) == 2
    assert sample_call_session.active_playlist is not None
    assert sample_call_session.active_playlist.narrated_count == 0


@pytest.mark.asyncio
async def test_fetch_video_segment_multi_playlist_segment_refs_success(
    sample_call_session,
    fake_websocket,
    monkeypatch,
) -> None:
    resolved_ids = [
        "9f3313b8-fbc9-4ef2-b87a-4bf31f7d768e",
        "85bff9cc-cfbb-4e2b-af60-bdca7be7061a",
    ]

    def _segment_for(segment_id: str, idx: int) -> dict:
        return {
            "video_id": str(uuid.uuid4()),
            "segment_id": segment_id,
            "filename": "demo.mp4",
            "title": f"Demo {idx}",
            "start_time": float(idx),
            "end_time": float(idx + 2),
            "media_url": f"https://example.com/{segment_id}.mp4",
            "label": f"Label {idx}",
            "description": f"Description {idx}",
            "tags": [f"tag-{idx}"],
            "content_type": "demo",
            "custom_metadata": {},
        }

    class _FakeVideoSearchService:
        async def resolve_segment_references(self, segment_references, organization_id):
            assert segment_references == ["seg-9f3313b8", "seg-85bff9cc"]
            return {
                "seg-9f3313b8": resolved_ids[0],
                "seg-85bff9cc": resolved_ids[1],
            }

        async def get_segment_by_id(self, segment_id, organization_id):
            if segment_id == resolved_ids[0]:
                return _segment_for(segment_id, 1)
            return _segment_for(segment_id, 2)

    monkeypatch.setattr(
        "voice_pipeline.tools.pipecat_tool_handlers.LocalVideoSearchService",
        _FakeVideoSearchService,
    )

    handler = create_fetch_video_segment_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []
    callback_properties = []

    async def _callback(payload: dict, *, properties=None) -> None:
        callback_results.append(payload)
        callback_properties.append(properties)

    await _invoke_tool(
        handler,
        "fetch_video_segment",
        "tool-fetch-multi-refs",
        {"segment_refs": ["seg-9f3313b8", "seg-85bff9cc"]},
        _callback,
    )

    assert callback_results[0]["ok"] is True
    assert callback_results[0]["playlist"] is True
    assert callback_properties[0].run_llm is False
    assert fake_websocket.sent_json[0]["type"] == "segment_playlist"
    assert sample_call_session.active_playlist is not None
    assert sample_call_session.active_playlist.segment_ids == resolved_ids


@pytest.mark.asyncio
async def test_fetch_video_segment_uses_session_ref_cache_and_batch_fetch(
    sample_call_session,
    fake_websocket,
    monkeypatch,
) -> None:
    resolved_ids = [
        "9f3313b8-fbc9-4ef2-b87a-4bf31f7d768e",
        "85bff9cc-cfbb-4e2b-af60-bdca7be7061a",
    ]
    sample_call_session.segment_ref_map = {
        "seg-9f3313b8": resolved_ids[0],
        "seg-85bff9cc": resolved_ids[1],
    }
    batch_calls: list[list[str]] = []
    fallback_calls: list[str] = []

    def _segment_for(segment_id: str, idx: int) -> dict:
        return {
            "video_id": str(uuid.uuid4()),
            "segment_id": segment_id,
            "filename": "demo.mp4",
            "title": f"Demo {idx}",
            "start_time": float(idx),
            "end_time": float(idx + 2),
            "media_url": f"https://example.com/{segment_id}.mp4",
            "label": f"Label {idx}",
            "description": f"Description {idx}",
            "tags": [f"tag-{idx}"],
            "content_type": "demo",
            "custom_metadata": {},
        }

    class _FakeVideoSearchService:
        async def resolve_segment_references(self, segment_references, organization_id, reference_map=None):
            assert segment_references == ["seg-9f3313b8", "seg-85bff9cc"]
            assert reference_map == sample_call_session.segment_ref_map
            return {
                "seg-9f3313b8": resolved_ids[0],
                "seg-85bff9cc": resolved_ids[1],
            }

        async def get_segments_by_ids(self, segment_ids, organization_id):
            batch_calls.append(list(segment_ids))
            return {
                resolved_ids[0]: _segment_for(resolved_ids[0], 1),
                resolved_ids[1]: _segment_for(resolved_ids[1], 2),
            }

        async def get_segment_by_id(self, segment_id, organization_id):
            fallback_calls.append(segment_id)
            return None

    monkeypatch.setattr(
        "voice_pipeline.tools.pipecat_tool_handlers.LocalVideoSearchService",
        _FakeVideoSearchService,
    )

    handler = create_fetch_video_segment_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []
    callback_properties = []

    async def _callback(payload: dict, *, properties=None) -> None:
        callback_results.append(payload)
        callback_properties.append(properties)

    await _invoke_tool(
        handler,
        "fetch_video_segment",
        "tool-fetch-cached-batch",
        {"segment_refs": ["seg-9f3313b8", "seg-85bff9cc"]},
        _callback,
    )

    assert batch_calls == [resolved_ids]
    assert fallback_calls == []
    assert callback_results[0]["ok"] is True
    assert callback_properties[0].run_llm is False
    assert fake_websocket.sent_json[0]["type"] == "segment_playlist"
    assert [segment["video_url"] for segment in fake_websocket.sent_json[0]["segments"]] == [
        f"https://example.com/{resolved_ids[0]}.mp4",
        f"https://example.com/{resolved_ids[1]}.mp4",
    ]
    assert sample_call_session.active_playlist is not None
    assert sample_call_session.active_playlist.segment_ids == resolved_ids


@pytest.mark.asyncio
async def test_fetch_video_segment_multi_playlist_rejects_mixed_playlist_groups(
    sample_call_session,
    fake_websocket,
    monkeypatch,
) -> None:
    def _segment_for(segment_id: str) -> dict:
        return {
            "video_id": str(uuid.uuid4()),
            "segment_id": segment_id,
            "filename": f"{segment_id}.mp4",
            "title": f"Demo {segment_id}",
            "start_time": 1.0,
            "end_time": 3.0,
            "media_url": f"https://example.com/{segment_id}.mp4",
            "label": f"Label {segment_id}",
            "description": f"Description {segment_id}",
            "tags": [],
            "content_type": "demo",
            "custom_metadata": {},
            "playlist_group": "field-team" if segment_id.endswith("field") else "operations",
        }

    class _FakeVideoSearchService:
        async def get_segment_by_id(self, segment_id, organization_id):
            return _segment_for(segment_id)

    monkeypatch.setattr(
        "voice_pipeline.tools.pipecat_tool_handlers.LocalVideoSearchService",
        _FakeVideoSearchService,
    )

    handler = create_fetch_video_segment_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(
        handler,
        "fetch_video_segment",
        "tool-fetch-mixed-groups",
        {"segment_ids": ["seg-field", "seg-ops"]},
        _callback,
    )

    assert callback_results[0]["ok"] is False
    assert "multiple playlist groups" in callback_results[0]["error"]
    assert fake_websocket.sent_json == []
    assert sample_call_session.active_playlist is None


@pytest.mark.asyncio
async def test_fetch_video_segment_multi_playlist_rejects_standalone_video_mixing(
    sample_call_session,
    fake_websocket,
    monkeypatch,
) -> None:
    def _segment_for(segment_id: str) -> dict:
        return {
            "video_id": "video-a" if segment_id.endswith("1") else "video-b",
            "segment_id": segment_id,
            "filename": f"{segment_id}.mp4",
            "title": f"Demo {segment_id}",
            "start_time": 1.0,
            "end_time": 3.0,
            "media_url": f"https://example.com/{segment_id}.mp4",
            "label": f"Label {segment_id}",
            "description": f"Description {segment_id}",
            "tags": [],
            "content_type": "demo",
            "custom_metadata": {"playlist_policy": "standalone" if segment_id.endswith("1") else "mixable"},
            "playlist_policy": "standalone" if segment_id.endswith("1") else "mixable",
        }

    class _FakeVideoSearchService:
        async def get_segment_by_id(self, segment_id, organization_id):
            return _segment_for(segment_id)

    monkeypatch.setattr(
        "voice_pipeline.tools.pipecat_tool_handlers.LocalVideoSearchService",
        _FakeVideoSearchService,
    )

    handler = create_fetch_video_segment_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(
        handler,
        "fetch_video_segment",
        "tool-fetch-standalone-mix",
        {"segment_ids": ["seg-1", "seg-2"]},
        _callback,
    )

    assert callback_results[0]["ok"] is False
    assert "standalone" in callback_results[0]["error"]
    assert fake_websocket.sent_json == []
    assert sample_call_session.active_playlist is None


@pytest.mark.asyncio
async def test_fetch_video_segment_multi_playlist_returns_error_when_widget_send_fails(
    sample_call_session,
    fake_websocket,
    monkeypatch,
) -> None:
    def _segment_for(segment_id: str, idx: int) -> dict:
        return {
            "video_id": str(uuid.uuid4()),
            "segment_id": segment_id,
            "filename": "demo.mp4",
            "title": f"Demo {idx}",
            "start_time": float(idx),
            "end_time": float(idx + 2),
            "media_url": f"https://example.com/{segment_id}.mp4",
            "label": f"Label {idx}",
            "description": f"Description {idx}",
            "tags": [f"tag-{idx}"],
            "content_type": "demo",
            "custom_metadata": {},
        }

    class _FakeVideoSearchService:
        async def get_segment_by_id(self, segment_id, organization_id):
            return _segment_for(segment_id, 1 if segment_id.endswith("1") else 2)

    async def _raise_send_json(_payload):
        raise RuntimeError("widget offline")

    monkeypatch.setattr(
        "voice_pipeline.tools.pipecat_tool_handlers.LocalVideoSearchService",
        _FakeVideoSearchService,
    )
    monkeypatch.setattr(fake_websocket, "send_json", _raise_send_json)

    handler = create_fetch_video_segment_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(
        handler,
        "fetch_video_segment",
        "tool-fetch-multi-fail",
        {"segment_ids": ["seg-1", "seg-2"]},
        _callback,
    )

    assert callback_results[0]["ok"] is False
    assert "Failed to display content in the widget" in callback_results[0]["error"]
    assert sample_call_session.active_playlist is None
    assert "awaiting_initial_playlist_narration" not in sample_call_session.metadata


@pytest.mark.asyncio
async def test_fetch_video_segment_blocks_subset_of_active_playlist(
    sample_call_session,
    fake_websocket,
) -> None:
    sample_call_session.active_playlist = ActivePlaylist(
        segment_ids=["seg-1", "seg-2", "seg-3"],
        total=3,
        narrated_count=1,
        started_at=dt.datetime.now(dt.timezone.utc),
    )
    handler = create_fetch_video_segment_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []
    callback_properties = []

    async def _callback(payload: dict, *, properties=None) -> None:
        callback_results.append(payload)
        callback_properties.append(properties)

    await _invoke_tool(
        handler,
        "fetch_video_segment",
        "tool-fetch-subset",
        {"segment_ids": ["seg-1", "seg-3"]},
        _callback,
    )

    assert callback_results[0]["ok"] is False
    assert callback_results[0]["error"] == "playlist_already_playing"
    assert callback_results[0]["error_code"] == "playlist_already_playing"
    assert callback_results[0]["guard_active"] is True
    assert callback_results[0]["speakable"] is False
    assert callback_properties[0].run_llm is False
    assert fake_websocket.sent_json == []


@pytest.mark.asyncio
async def test_fetch_video_segment_blocks_single_segment_while_playlist_active(
    sample_call_session,
    fake_websocket,
) -> None:
    sample_call_session.active_playlist = ActivePlaylist(
        segment_ids=["seg-1", "seg-2", "seg-3"],
        total=3,
        narrated_count=1,
        started_at=dt.datetime.now(dt.timezone.utc),
    )
    handler = create_fetch_video_segment_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []
    callback_properties = []

    async def _callback(payload: dict, *, properties=None) -> None:
        callback_results.append(payload)
        callback_properties.append(properties)

    await _invoke_tool(
        handler,
        "fetch_video_segment",
        "tool-fetch-single-blocked",
        {"segment_id": "seg-2"},
        _callback,
    )

    assert callback_results[0]["ok"] is False
    assert callback_results[0]["error"] == "playlist_already_playing"
    assert callback_results[0]["error_code"] == "playlist_already_playing"
    assert callback_results[0]["guard_active"] is True
    assert callback_results[0]["speakable"] is False
    assert callback_properties[0].run_llm is False
    assert fake_websocket.sent_json == []


@pytest.mark.asyncio
async def test_show_documentation_requires_org_id_in_session(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=None,
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={},
    )
    handler = create_show_documentation_handler(session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(
        handler,
        "show_documentation",
        "tool-doc-missing-org",
        {"page_path": "auth/overview"},
        _callback,
    )

    assert callback_results[0]["ok"] is False
    assert "Organization ID not found" in callback_results[0]["error"]


@pytest.mark.asyncio
async def test_show_documentation_rejects_invalid_org_id(sample_call_session, fake_websocket) -> None:
    sample_call_session.metadata["organization_id"] = "bad-org-id"
    handler = create_show_documentation_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(
        handler,
        "show_documentation",
        "tool-doc-invalid-org",
        {"page_path": "auth/overview"},
        _callback,
    )

    assert callback_results[0]["ok"] is False
    assert "Invalid organization ID format" in callback_results[0]["error"]


@pytest.mark.asyncio
async def test_show_documentation_returns_available_paths_when_page_missing(
    sample_call_session,
    fake_websocket,
    monkeypatch,
) -> None:
    class _FakeDocRepo:
        def __init__(self, _db) -> None:
            pass

        async def find_by_path(self, org_uuid, page_path):
            return None

        async def get_by_organization_id(self, org_uuid):
            return [
                SimpleNamespace(path="auth/overview"),
                SimpleNamespace(path="api/errors"),
                SimpleNamespace(path="sdk/python"),
            ]

    class _FakeSessionCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(
        "db.postgres.postgres_session.get_postgres_session",
        lambda: _FakeSessionCtx(),
    )
    monkeypatch.setattr(
        "db.repositories.documentation_page_repository.DocumentationPageRepository",
        _FakeDocRepo,
    )

    handler = create_show_documentation_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(
        handler,
        "show_documentation",
        "tool-doc-not-found",
        {"page_path": "does/not/exist"},
        _callback,
    )

    assert callback_results[0]["ok"] is False
    assert "Documentation page 'does/not/exist' not found" in callback_results[0]["error"]


@pytest.mark.asyncio
async def test_show_documentation_returns_error_on_unexpected_failure(
    sample_call_session,
    fake_websocket,
    monkeypatch,
) -> None:
    def _raise_session():
        raise RuntimeError("db init failed")

    monkeypatch.setattr(
        "db.postgres.postgres_session.get_postgres_session",
        _raise_session,
    )

    handler = create_show_documentation_handler(sample_call_session, fake_websocket)
    callback_results: list[dict] = []

    async def _callback(payload: dict) -> None:
        callback_results.append(payload)

    await _invoke_tool(
        handler,
        "show_documentation",
        "tool-doc-exception",
        {"page_path": "auth/overview"},
        _callback,
    )

    assert callback_results[0]["ok"] is False
    assert "Failed to show documentation" in callback_results[0]["error"]
