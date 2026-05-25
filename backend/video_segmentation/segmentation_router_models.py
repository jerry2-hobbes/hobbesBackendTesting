"""Pydantic models for segmentation router requests and responses."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class SegmentInput(BaseModel):
    """Input for a single segment."""

    start_time: float = Field(..., ge=0, description="Start time in seconds")
    end_time: float = Field(..., gt=0, description="End time in seconds (must be > start_time)")
    label: Optional[str] = Field(None, description="Optional user-friendly label for the segment")

    def validate_times(self) -> None:
        """Validate that end_time > start_time."""
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be greater than start_time")


class CreateSegmentationRequest(BaseModel):
    """Request to create a custom segmentation."""

    organization_id: str = Field(..., description="Organization ID (for authorization)")
    segments: List[SegmentInput] = Field(..., min_length=1, description="List of segments")
    auto_generate_metadata: bool = Field(
        False,
        description="Whether to auto-generate metadata for segments using Gemini 3.1 Pro Preview",
    )
    metadata_instructions: Optional[str] = Field(
        None,
        max_length=2000,
        description="Optional user-provided instructions to guide generated metadata",
    )

    def validate_segments(self) -> None:
        """Validate all segments."""
        for segment in self.segments:
            segment.validate_times()


class AddSegmentMetadataRequest(BaseModel):
    """Request to add/update metadata for a segment."""

    organization_id: str = Field(..., description="Organization ID (for authorization)")
    label: Optional[str] = Field(None, description="User-friendly name for the segment")
    description: Optional[str] = Field(None, description="Detailed description")
    tags: Optional[List[str]] = Field(None, description="List of tags")
    custom_metadata: Optional[Dict[str, Any]] = Field(None, description="Flexible custom metadata")
    ai_context: Optional[str] = Field(None, description="Instructions/context for AI when referencing this segment")
    content_type: Optional[str] = Field(
        None,
        description="Content category: demo, tutorial, overview, troubleshooting, etc.",
    )
    overview_position: Optional[int] = Field(
        None,
        description="Position in overview tour (1, 2, 3... or null if not in tour)",
    )


class SegmentResponse(BaseModel):
    """Response for a single segment."""

    id: str
    start_time: float
    end_time: float
    duration: float
    segment_order: int
    thumbnail_url: Optional[str]
    label: Optional[str]
    description: Optional[str]
    tags: List[str] = []
    ai_context: Optional[str]
    content_type: Optional[str]
    overview_position: Optional[int]
    visual_description: Optional[str]
    speech_transcript: Optional[str]


class SegmentMetadataResponse(BaseModel):
    """Response for segment metadata."""

    id: str
    segment_id: str
    segment_type: Optional[str]
    label: Optional[str]
    description: Optional[str]
    tags: List[str] = []
    custom_metadata: Dict[str, Any] = {}
    ai_context: Optional[str]
    content_type: Optional[str]
    overview_position: Optional[int]
    created_at: str
    updated_at: str


class SegmentationResponse(BaseModel):
    """Response for segmentation details."""

    segmentation_id: str
    video_id: str
    name: Optional[str]
    segmentation_type: str
    status: str
    total_segments: int
    segments: List[Dict[str, Any]]


class SegmentationListResponse(BaseModel):
    """Response for listing segmentations."""

    video_id: str
    segmentations: List[Dict[str, Any]]
    total_segments: int
    segmentations_count: int
    segments: List[Dict[str, Any]] = []


class CreateSegmentationResponse(BaseModel):
    """Response for creating a segmentation."""

    id: str = Field(..., description="Segmentation ID")
    organization_video_id: str = Field(..., description="Video ID")
    name: Optional[str] = Field(None, description="Segmentation name")
    status: str = Field(..., description="Segmentation status")
    segmentation_type: str = Field(..., description="Type: manual or auto")
    total_segments: int = Field(..., description="Number of segments created")
    segments: List[Dict[str, Any]] = Field(..., description="Created segments")


class DeleteSegmentationResponse(BaseModel):
    """Response for deleting a segmentation."""

    segmentation_id: str
    deleted: bool
    metadata_records_deleted: int


class DeleteSegmentResponse(BaseModel):
    """Response for deleting a single segment."""

    segment_id: str
    deleted: bool
    message: str


class BulkDeleteSegmentsResponse(BaseModel):
    """Response for bulk-deleting all segments from a segmentation."""

    video_id: str
    segmentation_id: str
    deleted_count: int
    message: str


class GenerateMetadataRequest(BaseModel):
    """Request to generate metadata for existing segmentation."""

    organization_id: str = Field(..., description="Organization ID (for authorization)")
    preview: bool = Field(
        False,
        description="If true, generate metadata but don't save to database (preview mode)",
    )
    metadata_instructions: Optional[str] = Field(
        None,
        max_length=2000,
        description="Optional user-provided instructions to guide generated metadata",
    )


class GenerateMetadataResponse(BaseModel):
    """Response for generating metadata."""

    segmentation_id: str
    total_segments: int
    metadata_generated: int = 0
    errors: List[str] = []
    segments: Optional[List[Dict[str, Any]]] = None


class DeleteMetadataResponse(BaseModel):
    """Response for deleting segment metadata."""

    segment_id: str
    deleted: bool


class GenerateClipsRequest(BaseModel):
    """Request to generate per-segment clip assets for an existing video."""

    organization_id: str = Field(..., description="Organization ID (for authorization)")
    overwrite: bool = Field(
        False,
        description="If true, regenerate clips even when clip_storage_path already exists",
    )


class GenerateClipsResponse(BaseModel):
    """Response for clip-generation kickoff."""

    video_id: str
    total_segments: int
    clips_queued: int
    already_generated: int
    started: bool
    message: str


class BulkSegmentMetadataInput(BaseModel):
    """Input for a single segment in bulk update."""

    segment_id: str = Field(..., description="Segment UUID")
    label: Optional[str] = Field(None, description="User-friendly name")
    description: Optional[str] = Field(None, description="Detailed description")
    tags: Optional[List[str]] = Field(None, description="List of tags")
    custom_metadata: Optional[Dict[str, Any]] = Field(None, description="Flexible metadata")
    ai_context: Optional[str] = Field(None, description="Instructions/context for AI")
    content_type: Optional[str] = Field(None, description="Content category")
    overview_position: Optional[int] = Field(
        None,
        description="Position in overview tour (1, 2, 3... or null)",
    )


class BulkUpdateMetadataRequest(BaseModel):
    """Request to bulk update metadata for multiple segments."""

    organization_id: str = Field(..., description="Organization ID (for authorization)")
    segments: List[BulkSegmentMetadataInput] = Field(
        ...,
        min_length=1,
        description="List of segments to update",
    )


class BulkUpdateMetadataResponse(BaseModel):
    """Response for bulk metadata update."""

    updated: int
    failed: int
    results: List[Dict[str, Any]]


class AllSegmentsResponse(BaseModel):
    """Response for all segments across all segmentations."""

    video_id: str
    total_segments: int
    segmentations_count: int
    segments: List[Dict[str, Any]]


class OrganizationSegmentCatalogItem(BaseModel):
    """Org-level segment row for the Assets catalog."""

    segment_id: str
    segment_ref: Optional[str] = None
    video_id: str
    video_title: Optional[str] = None
    video_filename: Optional[str] = None
    video_status: Optional[str] = None
    catalog_status: Literal["active", "library_only", "pending", "ignored"]
    is_active: bool
    segment_type: Optional[str] = None
    start_time: float
    end_time: float
    duration: float
    has_clip_asset: bool = False
    playback_start_time: float
    playback_end_time: float
    playback_type: Literal["video", "dom_recording", "unknown"]
    media_url: Optional[str] = None
    video_url: Optional[str] = None
    dom_recording_url: Optional[str] = None
    dom_audio_url: Optional[str] = None
    thumbnail_url: Optional[str] = None
    label: Optional[str] = None
    description: Optional[str] = None
    summary: Optional[str] = None
    tags: List[str] = []
    ai_context: Optional[str] = None
    visual_description: Optional[str] = None
    speech_transcript: Optional[str] = None
    scene_text: Optional[str] = None
    content_type: Optional[str] = None
    overview_position: Optional[int] = None
    playlist_group: Optional[str] = None
    playlist_policy: Optional[str] = None
    review_status: Optional[str] = None
    review_decision: Optional[str] = None
    recommended_action: Optional[str] = None
    reason: Optional[str] = None
    confidence: Optional[float] = None
    matched_segment: Optional["PromptReviewMatchResponse"] = None
    custom_metadata: Dict[str, Any] = {}


class OrganizationSegmentsResponse(BaseModel):
    """Response for every segment in an organization's Assets catalog."""

    organization_id: str
    total_segments: int
    active_count: int
    library_count: int
    pending_count: int
    ignored_count: int
    available_groups: List[str] = []
    segments: List[OrganizationSegmentCatalogItem]


class BulkSegmentCatalogUpdateRequest(BaseModel):
    """Bulk activate/deactivate request for org segment catalog rows."""

    organization_id: str = Field(..., description="Organization ID (for authorization)")
    segment_ids: List[str] = Field(..., min_length=1, description="Segment UUIDs")
    action: Literal["activate", "library_only"] = Field(
        ...,
        description="activate adds rows to the prompt catalog; library_only removes them from active use",
    )


class SegmentCatalogUpdateInput(BaseModel):
    """A single staged segment catalog change."""

    segment_id: str = Field(..., description="Segment UUID")
    action: Literal["activate", "library_only", "ignore", "replace_matched", "update_group"] = Field(
        ...,
        description="activate adds the segment to the agent; library_only removes it; ignore discards it; update_group changes only grouping",
    )
    target_playlist_group: Optional[str] = Field(
        None,
        description="Optional playlist group override to persist with the decision",
    )


class BatchSegmentCatalogUpdateRequest(BaseModel):
    """Apply mixed segment catalog changes in one prompt snapshot sync."""

    organization_id: str = Field(..., description="Organization ID (for authorization)")
    updates: List[SegmentCatalogUpdateInput] = Field(
        ...,
        min_length=1,
        description="Segment catalog changes to apply together",
    )


class BulkSegmentCatalogUpdateResponse(BaseModel):
    """Bulk activate/deactivate result for segment catalog rows."""

    updated: int
    failed: int
    catalog_changed: bool
    results: List[Dict[str, Any]]


class AutoSegmentRequest(BaseModel):
    """Request to auto-segment a video using Gemini."""

    organization_id: str = Field(..., description="Organization ID (for authorization)")
    min_segment_duration: int = Field(
        5,
        ge=5,
        le=60,
        description="Minimum segment length in seconds (default: 5)",
    )
    max_segment_duration: int = Field(
        60,
        ge=15,
        le=300,
        description="Maximum segment length in seconds (default: 60)",
    )
    auto_generate_metadata: bool = Field(
        True,
        description="Whether to generate rich metadata (label, description, tags, ai_context) using Gemini",
    )
    metadata_instructions: Optional[str] = Field(
        None,
        max_length=2000,
        description="Optional user-provided instructions to guide generated metadata",
    )
    generate_thumbnails: bool = Field(
        True,
        description="Whether to generate thumbnails for each segment",
    )
    generate_clips: bool = Field(
        True,
        description="Whether to generate trimmed MP4 clips for each segment",
    )


class PromptReviewMatchResponse(BaseModel):
    """A matched existing prompt-backed segment for review context."""

    segment_id: str
    label: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    duration: Optional[float] = None
    thumbnail_url: Optional[str] = None
    video_id: Optional[str] = None
    video_title: Optional[str] = None


class PromptReviewCandidateResponse(BaseModel):
    """A segment awaiting prompt review."""

    segment_id: str
    segmentation_id: Optional[str] = None
    segment_type: Optional[str] = None
    start_time: float
    end_time: float
    duration: float
    label: Optional[str] = None
    description: Optional[str] = None
    tags: List[str] = []
    thumbnail_url: Optional[str] = None
    speech_transcript: Optional[str] = None
    recommended_action: Optional[str] = None
    reason: Optional[str] = None
    confidence: Optional[float] = None
    review_status: Optional[str] = None
    review_decision: Optional[str] = None
    matched_segment: Optional[PromptReviewMatchResponse] = None
    custom_metadata: Dict[str, Any] = {}
    playlist_group: Optional[str] = Field(None, description="Resolved playlist group for this segment")


class PromptReviewListResponse(BaseModel):
    """Pending or reviewed prompt candidates for a video."""

    video_id: str
    total_candidates: int
    pending_candidates: int
    candidates: List[PromptReviewCandidateResponse]
    available_groups: List[str] = Field(
        default_factory=list,
        description="Distinct playlist groups present in the org's catalog (for group selector UI)",
    )


class PromptReviewDecisionInput(BaseModel):
    """User decision for a single segment review."""

    segment_id: str = Field(..., description="Segment UUID")
    decision: str = Field(
        ...,
        pattern="^(approve|replace_matched|library_only|ignore)$",
        description="How this segment should affect the prompt-backed catalog",
    )
    target_playlist_group: Optional[str] = Field(
        None,
        description="Override or confirm the playlist group this segment should belong to",
    )


class RefreshPromptReviewRequest(BaseModel):
    """Request to re-run prompt review recommendations with group overrides."""

    organization_id: str = Field(..., description="Organization ID (for authorization)")
    group_overrides: Dict[str, str] = Field(
        default_factory=dict,
        description="Map of segment_id → playlist_group chosen by the reviewer",
    )


class ApplyPromptReviewRequest(BaseModel):
    """Bulk prompt review application request."""

    organization_id: str = Field(..., description="Organization ID (for authorization)")
    decisions: List[PromptReviewDecisionInput] = Field(..., min_length=1)


class ApplyPromptReviewResponse(BaseModel):
    """Bulk prompt review result."""

    updated: int
    failed: int
    results: List[Dict[str, Any]]


class AutoSegmentResponse(BaseModel):
    """Response for auto-segmentation."""

    segmentation_id: str
    video_id: str
    status: str
    total_segments: int
    video_duration: float
    analysis_summary: str
    segments: List[Dict[str, Any]]


__all__ = [
    "AddSegmentMetadataRequest",
    "AllSegmentsResponse",
    "AutoSegmentRequest",
    "AutoSegmentResponse",
    "BatchSegmentCatalogUpdateRequest",
    "BulkDeleteSegmentsResponse",
    "BulkSegmentCatalogUpdateRequest",
    "BulkSegmentCatalogUpdateResponse",
    "BulkSegmentMetadataInput",
    "BulkUpdateMetadataRequest",
    "BulkUpdateMetadataResponse",
    "CreateSegmentationRequest",
    "CreateSegmentationResponse",
    "DeleteMetadataResponse",
    "DeleteSegmentResponse",
    "DeleteSegmentationResponse",
    "GenerateClipsRequest",
    "GenerateClipsResponse",
    "GenerateMetadataRequest",
    "GenerateMetadataResponse",
    "OrganizationSegmentCatalogItem",
    "OrganizationSegmentsResponse",
    "SegmentCatalogUpdateInput",
    "SegmentInput",
    "SegmentMetadataResponse",
    "SegmentResponse",
    "SegmentationListResponse",
    "SegmentationResponse",
]
