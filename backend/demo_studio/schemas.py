"""
Schemas for the demo studio API.
"""

from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from pydantic import BaseModel, Field


class DemoRecordingSessionCreateRequest(BaseModel):
    organization_id: str
    title: Optional[str] = None
    timezone: Optional[str] = None
    initial_url: Optional[str] = None


class DemoRecordingSessionNavigateRequest(BaseModel):
    url: str


class TimedActionRequest(BaseModel):
    """Optional client-side elapsed-ms for pause / resume / stop actions."""
    client_elapsed_ms: Optional[int] = Field(
        None,
        description=(
            "Milliseconds elapsed on the client side since the session was "
            "created.  Preferred over server-computed time to avoid network "
            "latency skew."
        ),
    )


class DemoRecordingSessionTimingRequest(BaseModel):
    event_type: str = Field(..., pattern="^(visible|narration_start)$")
    client_elapsed_ms: Optional[int] = Field(
        None,
        description=(
            "Milliseconds elapsed on the client side since the session's "
            "created_at timestamp. Used as a fallback when the server-"
            "computed offset is unreliable due to network latency."
        ),
    )


class DemoRecordingSessionResponse(BaseModel):
    model_config = {"from_attributes": True}

    id: UUID
    organization_id: UUID
    created_by_user_id: UUID
    title: Optional[str] = None
    status: str
    browserbase_session_id: Optional[str] = None
    browserbase_region: Optional[str] = None
    live_view_url: Optional[str] = None
    fullscreen_live_view_url: Optional[str] = None
    planned_walkthrough_json: Optional[dict[str, Any]] = None
    raw_recording_path: Optional[str] = None
    raw_audio_path: Optional[str] = None
    raw_dom_recording_path: Optional[str] = None
    visible_start_ms: Optional[int] = None
    narration_start_ms: Optional[int] = None
    completed_at: Optional[datetime] = None
    error_message: Optional[str] = None
    organization_video_id: Optional[UUID] = None
    # Knowledge-gap lineage. Non-null when this session was launched from a
    # knowledge gap's "Capture demo" action; used by the Demo Studio list
    # page to render a "From knowledge gap" badge and deep-link back.
    linked_knowledge_gap_summary_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime


class DemoRecordingSessionListResponse(BaseModel):
    sessions: list[DemoRecordingSessionResponse]
    total: int
    limit: int
    offset: int


class DemoRecordingEventResponse(BaseModel):
    model_config = {"from_attributes": True}

    id: UUID
    demo_recording_session_id: UUID
    sequence: int
    event_type: str
    relative_ms: int
    page_url: Optional[str] = None
    event_data: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class DemoRecordingEventListResponse(BaseModel):
    events: list[DemoRecordingEventResponse]


class DemoRecordingNavigationResponse(BaseModel):
    status: str
    url: str
    login_detected: bool


class DemoRecordingAudioUploadResponse(BaseModel):
    audio_url: str
    session: DemoRecordingSessionResponse


class DemoRecordingFileUploadResponse(BaseModel):
    status: str
    filename: str


class DemoRecordingUploadedFilesResponse(BaseModel):
    files: list[str]


class FileChooserStatusResponse(BaseModel):
    pending: bool
    mode: Optional[str] = None


class ResolveFileChooserRequest(BaseModel):
    filenames: list[str] = Field(..., min_length=1)


class ResolveFileChooserResponse(BaseModel):
    status: str
