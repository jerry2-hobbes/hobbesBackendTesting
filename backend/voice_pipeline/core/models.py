"""
Shared Pydantic models used across the phone service.
"""
from __future__ import annotations

import datetime as dt
import enum
import uuid
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, validator

# ``Any`` is imported above; reuse it here for the slide-truncation helper
# type hint.


# Maximum number of slides per deck that will be included in prompts and loaded
# into a session. Decks with more slides are truncated to the first N by
# slide_number ASC at prompt-build / session-load time. Kept as a code constant
# so it can be raised without a migration.
MAX_SLIDES_PER_DECK: int = 20


def truncate_deck_slides(slides: Any, cap: int = MAX_SLIDES_PER_DECK) -> list:
    """Return a deck's slides sorted by slide_number ASC, capped at ``cap``.

    Accepts any iterable of slide objects (ORM rows or Pydantic models) that
    expose a ``slide_number`` attribute. Returns a plain list so callers can
    safely iterate and extend without surprising the SQLAlchemy session.
    """
    if slides is None:
        return []
    ordered = sorted(
        (slide for slide in slides if slide is not None),
        key=lambda slide: getattr(slide, "slide_number", 0) or 0,
    )
    if cap is None or cap < 0:
        return ordered
    return ordered[:cap]


class ActivePlaylist(BaseModel):
    """Tracks an active multi-segment playlist on a session.

    Used as a guard to prevent the LLM from re-calling fetch_video_segment
    while a playlist is in progress.
    """

    segment_ids: List[str] = Field(description="Ordered segment IDs in the playlist")
    total: int = Field(description="Total number of segments")
    narrated_count: int = Field(
        default=1,
        description="How many segments have been narrated so far (1-indexed, starts at 1 for the first)",
    )
    started_at: dt.datetime = Field(
        default_factory=lambda: dt.datetime.now(dt.timezone.utc),
        description="When the playlist was activated",
    )


class VisitorCompanyContext(BaseModel):
    """Context about a visitor's company for demo personalization.

    Extracted from web research (Exa-powered search + summarization).
    Used to tailor the demo experience to be relevant to their business.

    Fields are enriched with detailed context to support adaptive discovery:
    - what_they_do: Detailed description including problems solved, key capabilities
    - who_they_sell_to: Specific company size, industry focus, buyer persona
    - primary_users: Specific roles and how they use the product day-to-day
    """
    company_name: str = Field(
        description="The official company name"
    )
    what_they_do: str = Field(
        description="Detailed description of their core business/product including problems solved and key capabilities"
    )
    who_they_sell_to: str = Field(
        description="Their target customers including company size, industry focus, and buyer persona"
    )
    industry: str = Field(
        description="Primary industry classification"
    )
    primary_users: Optional[str] = Field(
        default=None,
        description="Specific roles and how they use the product day-to-day (e.g., 'Project managers schedule jobs. Field workers log progress via mobile app.')"
    )
    product_type: Optional[str] = Field(
        default=None,
        description="Business model type: SaaS application, API/platform, marketplace, agency/services, e-commerce, content/media, hardware"
    )
    domain: str = Field(
        default="",
        description="The domain that was researched"
    )
    research_successful: bool = Field(
        default=True,
        description="Whether the research completed successfully"
    )


class PhoneCallStartRequest(BaseModel):
    """Payload for starting a browser-based voice call session."""

    organization_id: Optional[str] = Field(
        default=None,
        description="Identifier for the organization that owns the widget.",
    )
    widget_user_id: Optional[str] = Field(
        default=None,
        description="Identifier for the user within the widget context.",
    )
    widget_session_id: Optional[str] = Field(
        default=None,
        description="Identifier for the widget/browser session.",
    )
    customer_id: Optional[str] = Field(
        default=None,
        description="Optional Hobbes customer identifier.",
    )
    name: Optional[str] = Field(
        default=None,
        description="Visitor name captured by the widget.",
    )
    email: Optional[str] = Field(
        default=None,
        description="Email address of the customer/prospect on the call.",
    )
    phone: Optional[str] = Field(
        default=None,
        description="Visitor phone number captured by the widget.",
    )
    business: Optional[str] = Field(
        default=None,
        description="Visitor company or business captured by the widget.",
    )
    send_recap_email: bool = Field(
        default=False,
        description="Whether the user opted in to receive a recap email after the call.",
    )
    context_pack_id: Optional[str] = Field(
        default=None,
        description="Optional context pack UUID to load additional prompt context and pre-filled user info.",
    )
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @validator("organization_id", always=True)
    def ensure_organization_id(
        cls,
        value: Optional[str],
        values: Dict[str, Any],
    ) -> Optional[str]:
        """
        Prefer explicit organization_id but fall back to widget_user_id for legacy clients.
        """
        if value:
            return value
        widget_user_id = values.get("widget_user_id")
        if widget_user_id:
            return widget_user_id
        return value


class PhoneCallStartResponse(BaseModel):
    """Return value for browser call start requests."""

    call_id: str = Field(description="UUID for the new browser call session.")
    browser_stream_websocket_url: Optional[str] = Field(
        default=None,
        description="Browser-native websocket endpoint for the voice session.",
    )
    expires_at: dt.datetime = Field(
        description="ISO timestamp when the session token expires.",
    )
    research_pending: bool = Field(
        default=False,
        description="Whether company research is running in the background. Widget shows progress UI with skip option.",
    )
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @validator("expires_at", pre=True)
    def ensure_datetime(cls, value: Any) -> dt.datetime:  # noqa: D401
        """Allow both datetime and ISO strings when instantiating from services."""
        if isinstance(value, dt.datetime):
            return value
        if isinstance(value, str):
            return dt.datetime.fromisoformat(value)
        raise ValueError("expires_at must be a datetime or ISO8601 string")


class PhoneCallStatus(str, enum.Enum):
    """Lifecycle states for phone call sessions."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELED = "canceled"


class PhoneCallSession(BaseModel):
    """Representation of a browser call session tracked by the backend."""

    call_id: uuid.UUID
    session_recording_id: Optional[uuid.UUID] = None  # Links to SessionRecording in PostgreSQL
    widget_user_id: Optional[str] = None
    widget_session_id: Optional[str] = None
    organization_id: Optional[str] = None
    customer_id: Optional[str] = None
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    business: Optional[str] = None
    send_recap_email: bool = False
    status: PhoneCallStatus = PhoneCallStatus.PENDING
    created_at: dt.datetime = Field(
        default_factory=lambda: dt.datetime.now(dt.timezone.utc)
    )
    updated_at: dt.datetime = Field(
        default_factory=lambda: dt.datetime.now(dt.timezone.utc)
    )
    metadata: Dict[str, Any] = Field(default_factory=dict)

    # Video replay feature - tracks videos shown during this call
    video_history: list[Dict[str, Any]] = Field(
        default_factory=list,
        description="History of videos shown to user for replay functionality"
    )
    segment_ref_map: Dict[str, str] = Field(
        default_factory=dict,
        description="Prompt-facing segment refs mapped to canonical segment IDs for this session",
    )

    # Presentation deck - loaded at session start for agent access
    presentation_deck: Optional["PresentationDeck"] = Field(
        default=None,
        description="Sales/product presentation deck for this organization"
    )
    presentation_slides: list["PresentationSlide"] = Field(
        default_factory=list,
        description="Slides from the presentation deck"
    )

    # Active playlist guard - prevents LLM from re-calling fetch_video_segment during playback
    active_playlist: Optional[ActivePlaylist] = Field(
        default=None,
        description="Active multi-segment playlist guard (None when no playlist is playing)"
    )

    # Calendar booking - custom link from sales agent config
    calendar_link: Optional[str] = Field(
        default=None,
        description="Custom calendar booking URL from sales agent config"
    )

    # Visitor company context - research about the visitor's company for personalization
    visitor_company_context: Optional[VisitorCompanyContext] = Field(
        default=None,
        description="Context about visitor's company for demo personalization"
    )

    def mark_completed(self) -> None:
        self.status = PhoneCallStatus.COMPLETED
        self.metadata["call_session_status"] = self.status.value
        self.updated_at = dt.datetime.now(dt.timezone.utc)

    def mark_canceled(self) -> None:
        self.status = PhoneCallStatus.CANCELED
        self.metadata["call_session_status"] = self.status.value
        self.updated_at = dt.datetime.now(dt.timezone.utc)


# CloudGlue Video Segmentation Models


class ShotConfig(BaseModel):
    """Configuration for shot-based video segmentation."""

    detector: str = Field(
        default="adaptive",
        description="Detector type: 'adaptive' or 'content'",
    )
    min_duration_seconds: int = Field(
        default=7,
        ge=1,
        le=3600,
        description="Minimum segment duration in seconds",
    )
    max_duration_seconds: int = Field(
        default=20,
        ge=1,
        le=3600,
        description="Maximum segment duration in seconds",
    )

    @validator("detector")
    def validate_detector(cls, value: str) -> str:
        if value not in {"adaptive", "content"}:
            raise ValueError("detector must be 'adaptive' or 'content'")
        return value


class NarrativeConfig(BaseModel):
    """Configuration for narrative-based video segmentation."""

    prompt: Optional[str] = Field(
        default=None,
        description="Custom guidance for narrative analysis",
    )
    strategy: str = Field(
        default="balanced",
        description="Segmentation strategy: 'balanced', 'direct', or 'long'",
    )
    number_of_chapters: Optional[int] = Field(
        default=None,
        gt=0,
        description="Target number of chapters",
    )

    @validator("strategy")
    def validate_strategy(cls, value: str) -> str:
        if value not in {"balanced", "direct", "long"}:
            raise ValueError("strategy must be 'balanced', 'direct', or 'long'")
        return value


class VideoSegmentationRequest(BaseModel):
    """Request to create a video segmentation job with CloudGlue."""

    url: str = Field(
        description="Video URL (CloudGlue Files, HTTP URLs, YouTube URLs for narrative only)",
    )
    criteria: str = Field(
        description="Segmentation criteria: 'shot' or 'narrative'",
    )
    shot_config: Optional[ShotConfig] = Field(
        default=None,
        description="Configuration for shot-based segmentation (required if criteria is 'shot')",
    )
    narrative_config: Optional[NarrativeConfig] = Field(
        default=None,
        description="Configuration for narrative-based segmentation (required if criteria is 'narrative')",
    )

    @validator("criteria")
    def validate_criteria(cls, value: str) -> str:
        if value not in {"shot", "narrative"}:
            raise ValueError("criteria must be 'shot' or 'narrative'")
        return value

    @validator("shot_config", always=True)
    def validate_shot_config(
        cls,
        value: Optional[ShotConfig],
        values: Dict[str, Any],
    ) -> Optional[ShotConfig]:
        criteria = values.get("criteria")
        if criteria == "shot" and value is None:
            # Provide default shot config
            return ShotConfig()
        return value

    @validator("narrative_config", always=True)
    def validate_narrative_config(
        cls,
        value: Optional[NarrativeConfig],
        values: Dict[str, Any],
    ) -> Optional[NarrativeConfig]:
        criteria = values.get("criteria")
        if criteria == "narrative" and value is None:
            # Provide default narrative config
            return NarrativeConfig()
        return value


class VideoSegment(BaseModel):
    """A single video segment returned by CloudGlue."""

    start_time: float = Field(description="Segment start time in seconds")
    end_time: float = Field(description="Segment end time in seconds")
    description: Optional[str] = Field(
        default=None,
        description="Content summary for narrative segments",
    )
    thumbnail_url: Optional[str] = Field(
        default=None,
        description="Thumbnail image URI",
    )


class SegmentationJobStatus(str, enum.Enum):
    """Status of a CloudGlue segmentation job."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class VideoSegmentationResponse(BaseModel):
    """Response from CloudGlue segmentation job creation or retrieval."""

    job_id: uuid.UUID = Field(description="Unique job identifier")
    file_id: uuid.UUID = Field(description="Associated file identifier")
    object: str = Field(description="Always 'segments'")
    status: SegmentationJobStatus = Field(description="Current job status")
    criteria: str = Field(description="Segmentation type used")
    created_at: int = Field(description="Unix timestamp of job creation")
    shot_config: Optional[ShotConfig] = Field(
        default=None,
        description="Shot configuration if applicable",
    )
    narrative_config: Optional[NarrativeConfig] = Field(
        default=None,
        description="Narrative configuration if applicable",
    )
    total_segments: Optional[int] = Field(
        default=None,
        description="Number of segments (only when completed)",
    )
    segments: Optional[list[VideoSegment]] = Field(
        default=None,
        description="List of segments (only when completed)",
    )


# CloudGlue Collection Models


class CollectionType(str, enum.Enum):
    """Types of CloudGlue collections."""

    MEDIA_DESCRIPTIONS = "media-descriptions"
    ENTITIES = "entities"
    RICH_TRANSCRIPTS = "rich-transcripts"
    FACE_ANALYSIS = "face-analysis"


class DescribeConfig(BaseModel):
    """Configuration for media-descriptions collection type."""

    enable_summary: bool = Field(default=True)
    enable_speech: bool = Field(default=True)
    enable_scene_text: bool = Field(default=True)
    enable_visual_scene_description: bool = Field(default=True)
    enable_audio_description: bool = Field(default=True)


class ExtractConfig(BaseModel):
    """Configuration for entities collection type."""

    prompt: Optional[str] = Field(default=None, description="Custom extraction prompt")
    schema_: Optional[Dict[str, Any]] = Field(default=None, alias="schema", description="JSON schema for extraction")
    enable_video_level_entities: bool = Field(default=True)
    enable_segment_level_entities: bool = Field(default=True)

    class Config:
        populate_by_name = True


class TranscribeConfig(BaseModel):
    """Configuration for rich-transcripts collection type."""

    enable_summary: bool = Field(default=True)
    enable_speech: bool = Field(default=True)
    enable_scene_text: bool = Field(default=True)
    enable_visual_scene_description: bool = Field(default=True)
    enable_audio_description: bool = Field(default=True)


class FaceDetectionConfig(BaseModel):
    """Configuration for face-analysis collection type."""

    frame_extraction_config: Optional[Dict[str, Any]] = Field(default=None)
    thumbnails_config: Optional[Dict[str, Any]] = Field(default=None)


class CreateCollectionRequest(BaseModel):
    """Request to create a new collection."""

    organization_id: Optional[str] = Field(default=None, description="Organization ID to associate with collection")
    collection_type: CollectionType = Field(description="Type of collection to create")
    name: str = Field(description="Unique collection name within organization")
    description: Optional[str] = Field(default=None, description="Collection purpose description")
    describe_config: Optional[DescribeConfig] = Field(
        default=None,
        description="Configuration for media-descriptions type",
    )
    extract_config: Optional[ExtractConfig] = Field(
        default=None,
        description="Configuration for entities type",
    )
    transcribe_config: Optional[TranscribeConfig] = Field(
        default=None,
        description="Configuration for rich-transcripts type",
    )
    face_detection_config: Optional[FaceDetectionConfig] = Field(
        default=None,
        description="Configuration for face-analysis type",
    )
    default_segmentation_config: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Default segmentation strategy",
    )
    default_thumbnails_config: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Default thumbnail settings",
    )


class UpdateCollectionRequest(BaseModel):
    """Request to update an existing collection."""

    name: Optional[str] = Field(default=None, description="New collection name")
    description: Optional[str] = Field(default=None, description="New description")


class CollectionResponse(BaseModel):
    """Response from collection creation or retrieval."""

    id: str = Field(description="Unique collection identifier")
    object: str = Field(description="Always 'collection'")
    name: str = Field(description="Collection name")
    description: Optional[str] = Field(default=None)
    collection_type: CollectionType
    created_at: int = Field(description="Unix timestamp")
    file_count: int = Field(default=0, description="Number of files in collection")
    describe_config: Optional[DescribeConfig] = None
    extract_config: Optional[ExtractConfig] = None
    transcribe_config: Optional[TranscribeConfig] = None
    face_detection_config: Optional[FaceDetectionConfig] = None
    default_segmentation_config: Optional[Dict[str, Any]] = None
    default_thumbnails_config: Optional[Dict[str, Any]] = None


class AddVideoToCollectionRequest(BaseModel):
    """Request to add a video to a collection."""

    file_id: Optional[str] = Field(default=None, description="File ID to add (mutually exclusive with url)")
    url: Optional[str] = Field(default=None, description="Video URL to add (mutually exclusive with file_id)")
    segmentation_id: Optional[uuid.UUID] = Field(default=None, description="Segmentation job ID")
    segmentation_config: Optional[Dict[str, Any]] = Field(default=None, description="Custom segmentation settings")
    thumbnails_config: Optional[Dict[str, Any]] = Field(default=None, description="Thumbnail generation settings")

    @validator("url", always=True)
    def validate_file_or_url(cls, value: Optional[str], values: Dict[str, Any]) -> Optional[str]:
        file_id = values.get("file_id")
        if not file_id and not value:
            raise ValueError("Either file_id or url must be provided")
        if file_id and value:
            raise ValueError("Only one of file_id or url should be provided")
        return value


class CollectionFileStatus(str, enum.Enum):
    """Status of a file in a collection."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    NOT_APPLICABLE = "not_applicable"


class VideoInfo(BaseModel):
    """Video metadata information."""

    duration_seconds: Optional[float] = None
    has_audio: Optional[bool] = None
    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None


class FileMetadata(BaseModel):
    """File metadata in a collection."""

    id: str
    filename: Optional[str] = None
    uri: Optional[str] = None
    bytes: Optional[int] = None
    created_at: Optional[int] = None
    video_info: Optional[VideoInfo] = None
    metadata: Optional[Dict[str, Any]] = None


class CollectionFileResponse(BaseModel):
    """Response for a file in a collection."""

    collection_id: str
    file_id: str
    object: str = Field(description="Always 'collection_file'")
    added_at: int = Field(description="Unix timestamp")
    status: CollectionFileStatus
    file: FileMetadata
    segmentation: Optional[Dict[str, Any]] = None


class ListCollectionFilesResponse(BaseModel):
    """Response for listing files in a collection."""

    object: str = Field(description="Always 'list'")
    data: list[CollectionFileResponse] = Field(default_factory=list)
    total: int
    limit: int
    offset: int


# CloudGlue Search Models


class SearchScope(str, enum.Enum):
    """Search scope types."""

    FILE = "file"
    SEGMENT = "segment"
    FACE = "face"


class SourceImage(BaseModel):
    """Source image for face search."""

    url: Optional[str] = Field(default=None, description="Image URL")
    base64: Optional[str] = Field(default=None, description="Base64-encoded image")

    @validator("base64", always=True)
    def validate_image_source(cls, value: Optional[str], values: Dict[str, Any]) -> Optional[str]:
        url = values.get("url")
        if not url and not value:
            raise ValueError("Either url or base64 must be provided for source image")
        if url and value:
            raise ValueError("Only one of url or base64 should be provided")
        return value


class SearchFilter(BaseModel):
    """Filter for search queries."""

    metadata: Optional[list[Dict[str, Any]]] = None
    video_info: Optional[list[Dict[str, Any]]] = None
    file: Optional[list[Dict[str, Any]]] = None


class SearchRequest(BaseModel):
    """Request to search content in collections."""

    scope: SearchScope = Field(description="Search type: file, segment, or face")
    collections: list[uuid.UUID] = Field(min_items=1, description="Collection IDs to search")
    query: Optional[str] = Field(default=None, min_length=1, description="Text search query")
    source_image: Optional[SourceImage] = Field(default=None, description="Source image for face search")
    limit: int = Field(default=10, ge=1, le=100, description="Maximum results to return")
    filter: Optional[SearchFilter] = Field(default=None, description="Search filters")

    @validator("query", always=True)
    def validate_search_params(cls, value: Optional[str], values: Dict[str, Any]) -> Optional[str]:
        scope = values.get("scope")
        source_image = values.get("source_image")

        if scope in {SearchScope.FILE, SearchScope.SEGMENT} and not value:
            raise ValueError("query is required for file and segment search")
        if scope == SearchScope.FACE and not source_image:
            raise ValueError("source_image is required for face search")

        return value


class FileSearchResult(BaseModel):
    """File search result."""

    file_id: str
    collection_id: str
    score: float
    filename: Optional[str] = None
    summary: Optional[str] = None
    generated_title: Optional[str] = None
    thumbnail_url: Optional[str] = None


class SegmentSearchResult(BaseModel):
    """Segment search result."""

    file_id: str
    collection_id: str
    segment_id: str
    score: float
    start_time: float
    end_time: float
    title: Optional[str] = None
    filename: Optional[str] = None
    visual_description: Optional[str] = None
    scene_text: Optional[str] = None
    speech: Optional[str] = None
    thumbnail_url: Optional[str] = None


class FaceSearchResult(BaseModel):
    """Face search result."""

    file_id: str
    collection_id: str
    face_id: str
    frame_id: str
    score: float = Field(ge=0, le=100, description="Similarity score 0-100")
    timestamp: float
    face_bounding_box: Optional[Dict[str, Any]] = None
    thumbnail_url: Optional[str] = None


class SearchResponse(BaseModel):
    """Response from search operation."""

    id: uuid.UUID = Field(description="Search response identifier")
    object: str = Field(description="Always 'search'")
    query: Optional[str] = None
    scope: SearchScope
    search_target: Optional[str] = None
    results: list[Dict[str, Any]] = Field(default_factory=list, description="Search results")
    total: int
    limit: int


# Video Ingestion Workflow Models


class CreateCollectionWithSchemaRequest(BaseModel):
    """Request to create a collection with entity extraction schema."""

    name: str = Field(description="Unique collection name")
    collection_type: CollectionType = Field(description="Type of collection")
    schema_: Optional[Dict[str, Any]] = Field(
        default=None,
        alias="schema",
        description="JSON schema for entity extraction",
    )
    prompt: Optional[str] = Field(default=None, description="Custom extraction prompt")
    description: Optional[str] = Field(default=None, description="Collection description")

    class Config:
        populate_by_name = True


class IngestVideoRequest(BaseModel):
    """Request to ingest a video into a collection."""

    collection_id: str = Field(description="Target collection ID")
    video_url: str = Field(description="Video URL to ingest")
    segment_first: bool = Field(
        default=False,
        description="Whether to segment the video before adding to collection",
    )
    segmentation_criteria: Optional[str] = Field(
        default=None,
        description="Segmentation type: 'shot' or 'narrative' (required if segment_first=True)",
    )
    segmentation_config: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Segmentation configuration",
    )

    @validator("segmentation_criteria", always=True)
    def validate_segmentation_params(
        cls,
        value: Optional[str],
        values: Dict[str, Any],
    ) -> Optional[str]:
        segment_first = values.get("segment_first")
        if segment_first and not value:
            raise ValueError("segmentation_criteria is required when segment_first=True")
        if value and value not in {"shot", "narrative"}:
            raise ValueError("segmentation_criteria must be 'shot' or 'narrative'")
        return value


class IngestMultipleVideosRequest(BaseModel):
    """Request to ingest multiple videos into a collection."""

    collection_id: str = Field(description="Target collection ID")
    video_urls: list[str] = Field(min_items=1, description="List of video URLs to ingest")
    segment_first: bool = Field(default=False, description="Whether to segment videos first")
    segmentation_criteria: Optional[str] = Field(default=None, description="Segmentation type")
    segmentation_config: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Segmentation configuration",
    )


class VideoProcessingStatusResponse(BaseModel):
    """Response for video processing status check."""

    collection_id: str
    file_id: str
    status: CollectionFileStatus
    added_at: int
    file: FileMetadata
    segmentation: Optional[Dict[str, Any]] = None


# Presentation Deck Models


class PresentationDeck(BaseModel):
    """Representation of a sales/product presentation deck."""

    deck_id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        description="Unique identifier for the presentation deck",
    )
    organization_id: str = Field(
        description="Organization that owns this deck",
    )
    filename: str = Field(
        description="Original filename of the uploaded presentation",
    )
    title: str = Field(
        description="Title or name of the presentation",
    )
    description: Optional[str] = Field(
        default=None,
        description="Brief description of the presentation content",
    )
    total_slides: int = Field(
        description="Total number of slides in the deck",
    )
    storage_path: str = Field(
        description="Supabase Storage path to the original PPTX file",
    )
    created_at: dt.datetime = Field(
        default_factory=lambda: dt.datetime.now(dt.timezone.utc),
    )
    updated_at: dt.datetime = Field(
        default_factory=lambda: dt.datetime.now(dt.timezone.utc),
    )
    metadata: Dict[str, Any] = Field(default_factory=dict)


class PresentationSlide(BaseModel):
    """Representation of a single slide from a presentation deck."""

    slide_id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        description="Unique identifier for this slide",
    )
    deck_id: uuid.UUID = Field(
        description="Parent deck identifier",
    )
    slide_number: int = Field(
        ge=1,
        description="1-indexed slide number in the presentation",
    )
    image_url: str = Field(
        description="Supabase Storage URL to the slide image (PNG)",
    )
    title: str = Field(
        description="Slide title or heading extracted by AI",
    )
    content_summary: str = Field(
        description="Comprehensive summary of the slide content",
    )
    key_points: list[str] = Field(
        default_factory=list,
        description="Main bullet points or key information on the slide",
    )
    visual_description: str = Field(
        description="Description of visual elements (charts, diagrams, images)",
    )
    topics: list[str] = Field(
        default_factory=list,
        description="Topics/keywords covered on this slide",
    )
    use_case: str = Field(
        description="When the agent should show this slide (e.g., 'pricing questions', 'technical architecture')",
    )
    is_active: bool = Field(
        default=True,
        description="Whether this slide is available to the agent",
    )
    catalog_status: str = Field(
        default="active",
        description="Agent Assets lifecycle status for this slide",
    )
    playlist_group: Optional[str] = Field(
        default=None,
        description="Optional slide group used to organize presentation assets",
    )
    created_at: dt.datetime = Field(
        default_factory=lambda: dt.datetime.now(dt.timezone.utc),
    )
    metadata: Dict[str, Any] = Field(default_factory=dict)


class PresentationUploadRequest(BaseModel):
    """Request to upload and process a presentation."""

    organization_id: str = Field(
        description="Organization uploading the presentation",
    )
    title: Optional[str] = Field(
        default=None,
        description="Presentation title (will be auto-detected if not provided)",
    )
    description: Optional[str] = Field(
        default=None,
        description="Optional description of the presentation",
    )
