"""Pydantic models for the videos router."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class VideoUploadResponse(BaseModel):
    """Response after video upload."""

    video_id: str
    organization_id: str
    filename: str
    storage_path: str
    storage_url: str
    file_size_bytes: int
    status: str
    playlist_policy: Optional[str] = None
    playlist_group: Optional[str] = None
    message: str


class VideoStatusResponse(BaseModel):
    """Response for video status check."""

    video_id: str
    organization_id: str
    filename: str
    title: Optional[str]
    description: Optional[str]
    status: str
    error_message: Optional[str]
    storage_path: Optional[str]
    storage_url: Optional[str]
    source_dom_recording_url: Optional[str]
    source_dom_audio_url: Optional[str]
    duration_seconds: Optional[float]
    file_size_bytes: Optional[int]
    mime_type: Optional[str]
    playlist_policy: Optional[str] = None
    playlist_group: Optional[str] = None
    created_at: str
    updated_at: str


class VideoListResponse(BaseModel):
    """Response for listing videos."""

    videos: list[VideoStatusResponse]
    total: int


class RequestUploadResponse(BaseModel):
    """Response for upload URL request."""

    video_id: str
    upload_url: str
    storage_path: str
    expires_in: int


class ConfirmUploadRequest(BaseModel):
    """Request to confirm upload completion and trigger auto-segmentation."""

    segmentation_mode: str = Field(
        "auto",
        description=(
            "How to handle the video after upload. Options: "
            "'none' - just upload, no segmentation; "
            "'auto' - auto-segment using Gemini with metadata generation (recommended)"
        ),
    )
    source_dom_recording_url: Optional[str] = Field(
        None,
        description=(
            "URL to the source rrweb JSON recording if this video was generated from a DOM recording. "
            "When provided, segments will also include sliced DOM JSON for direct rrweb playback."
        ),
    )
    source_dom_recording_path: Optional[str] = Field(
        None,
        description="Storage path to the source rrweb JSON recording. Preferred over URL for persistence.",
    )
    source_dom_audio_path: Optional[str] = Field(
        None,
        description="Storage path to the raw audio recording for this DOM session.",
    )
    source_action_timeline_path: Optional[str] = Field(
        None,
        description=(
            "Storage path to normalized interaction events for this recording. "
            "Used to improve segment boundary detection."
        ),
    )
    custom_instructions: Optional[str] = Field(
        None,
        max_length=2000,
        description=(
            "Optional instructions to guide AI segmentation. Examples: "
            "'Focus on feature demonstrations', "
            "'Skip the intro (first 30s) and outro', "
            "'Create separate segments for: login, dashboard, settings'"
        ),
    )
    metadata_instructions: Optional[str] = Field(
        None,
        max_length=2000,
        description=(
            "Optional instructions to guide AI metadata generation. Examples: "
            "'Emphasize admin setup flows', "
            "'Use customer-friendly labels instead of internal jargon', "
            "'Prioritize compliance and permissions details in descriptions'"
        ),
    )
    min_segment_duration: int = Field(6, ge=4, le=60, description="Minimum segment length in seconds")
    max_segment_duration: int = Field(15, ge=8, le=300, description="Maximum segment length in seconds")
    target_segment_duration: int = Field(13, ge=8, le=20, description="Target segment length in seconds")
    generate_thumbnails: bool = Field(True, description="Whether to generate thumbnails for segments")
    playlist_policy: Optional[str] = Field(
        None,
        description="Optional override for mixing behavior: 'mixable' or 'standalone'.",
    )
    playlist_group: Optional[str] = Field(
        None,
        description="Optional grouping key. Videos only mix within the same group.",
    )


class RequestUploadRequest(BaseModel):
    """Request for upload URL."""

    organization_id: str
    filename: str
    title: Optional[str] = None
    description: Optional[str] = None
    playlist_policy: str = Field(
        "mixable",
        description="Whether this video can be mixed into playlists with other videos: 'mixable' or 'standalone'.",
    )
    playlist_group: Optional[str] = Field(
        None,
        description="Optional grouping key.",
    )


class UpdateVideoPlaylistControlsRequest(BaseModel):
    """Request to update playlist controls for an existing video."""

    organization_id: str
    playlist_policy: Optional[str] = Field(
        None,
        description="Mixing behavior for this video: 'mixable' or 'standalone'. Omit to leave unchanged.",
    )
    playlist_group: Optional[str] = Field(
        None,
        description="Optional grouping key. Set null or empty string to clear.",
    )


__all__ = [
    "ConfirmUploadRequest",
    "RequestUploadRequest",
    "RequestUploadResponse",
    "UpdateVideoPlaylistControlsRequest",
    "VideoListResponse",
    "VideoStatusResponse",
    "VideoUploadResponse",
]
