from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

from demo_studio.schemas import DemoRecordingEventResponse, DemoRecordingSessionResponse


def test_demo_recording_session_response_accepts_uuid_orm_fields() -> None:
    now = datetime.now(timezone.utc)
    payload = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        title="Demo",
        status="active",
        browserbase_session_id="bb_sess_123",
        browserbase_region="us-west-2",
        live_view_url="https://live.example.com",
        fullscreen_live_view_url="https://anchorforge.io/devtools-frontend/inspector-fullscreen.html?wss=example",
        planned_walkthrough_json=None,
        raw_recording_path=None,
        raw_audio_path=None,
        raw_dom_recording_path=None,
        visible_start_ms=None,
        narration_start_ms=None,
        completed_at=None,
        error_message=None,
        organization_video_id=None,
        created_at=now,
        updated_at=now,
    )

    response = DemoRecordingSessionResponse.model_validate(payload)

    assert response.id == payload.id
    assert response.organization_id == payload.organization_id
    assert response.created_by_user_id == payload.created_by_user_id
    assert response.fullscreen_live_view_url == payload.fullscreen_live_view_url


def test_demo_recording_event_response_accepts_uuid_orm_fields() -> None:
    payload = SimpleNamespace(
        id=uuid.uuid4(),
        demo_recording_session_id=uuid.uuid4(),
        sequence=1,
        event_type="click",
        relative_ms=150,
        page_url="https://example.com",
        event_data={"selector": {"id": "save"}},
        created_at=datetime.now(timezone.utc),
    )

    response = DemoRecordingEventResponse.model_validate(payload)

    assert response.id == payload.id
    assert response.demo_recording_session_id == payload.demo_recording_session_id
