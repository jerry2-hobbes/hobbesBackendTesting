"""
Pydantic schemas for onboarding interviewer API requests and responses.
"""

from typing import Optional, Dict, Any, List, Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator
from datetime import datetime
from enum import Enum


# ========================================
# ENUMS
# ========================================

INTERVIEW_RESPONSE_MAX_CHARS = 20_000
INTERVIEW_RESPONSE_TOO_LONG_MESSAGE = (
    "This is a bit too long for one answer. Please split it into multiple "
    "responses or upload it as a source."
)

class SessionPhase(str, Enum):
    """Session phase states."""
    ASSET_UPLOAD = "asset_upload"
    PROCESSING = "processing"
    PLANNING = "planning"
    INTERVIEWING = "interviewing"
    REVIEWING = "reviewing"
    GENERATING = "generating"
    COMPLETED = "completed"
    FAILED = "failed"


class AssetType(str, Enum):
    """Supported asset types."""
    SALES_DECK = "sales_deck"
    VIDEO = "video"
    URL = "url"


class ProcessingStatus(str, Enum):
    """Asset processing status."""
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class TemplateStatus(str, Enum):
    """Template workflow status."""
    DRAFT = "draft"
    READY_FOR_REVIEW = "ready_for_review"
    APPROVED = "approved"
    APPLIED = "applied"


# ========================================
# INTERVIEW ENTRY SCHEMAS
# ========================================

class InterviewEntryResponse(BaseModel):
    """Single interview entry."""
    id: UUID
    speaker: str  # "interviewer" or "user"
    content: str
    topic_id: Optional[str] = None
    question_type: Optional[str] = None
    extracted_insights: Optional[Dict[str, Any]] = None
    sequence_number: int
    created_at: datetime

    model_config = {"from_attributes": True}


class InterviewEntryListResponse(BaseModel):
    """Response containing list of interview entries."""
    entries: List[InterviewEntryResponse]
    total_count: int


class InterviewMessageRequest(BaseModel):
    """Request to send a message during interview."""
    content: str = Field(..., min_length=1, description="User's response")
    skip_topic: bool = Field(default=False, description="Skip the current topic")

    @field_validator("content")
    @classmethod
    def validate_content_length(cls, value: str) -> str:
        if len(value) > INTERVIEW_RESPONSE_MAX_CHARS:
            raise ValueError(INTERVIEW_RESPONSE_TOO_LONG_MESSAGE)
        return value


class InterviewProgressResponse(BaseModel):
    """Current interview progress."""
    session_id: UUID
    current_topic_index: int
    total_topics: int
    current_topic_name: Optional[str] = None
    field_confidence: Dict[str, float]
    overall_confidence: float = Field(..., ge=0.0, le=1.0)
    is_complete: bool = False


# ========================================
# INTERVIEWER SCHEMAS (Link-based flow)
# ========================================

class FileUploadInfo(BaseModel):
    """Info for a file that was uploaded via signed URL."""
    storage_path: str = Field(..., description="Supabase storage path from upload-url response")
    filename: str = Field(..., description="Original filename")
    file_type: Literal["pdf", "video"] = Field(..., description="File type: pdf or video")


class UploadUrlRequest(BaseModel):
    """Request a signed upload URL for a file."""
    organization_id: UUID = Field(..., description="Organization ID")
    filename: str = Field(..., description="Original filename")
    file_type: Literal["pdf", "video"] = Field(..., description="File type: pdf or video")


class UploadUrlResponse(BaseModel):
    """Response with signed upload URL."""
    storage_path: str
    upload_url: str


class CreateInterviewerRequest(BaseModel):
    """Request to create a new interviewer link."""
    organization_id: UUID = Field(..., description="Organization ID")
    name: Optional[str] = Field(None, description="Optional display name for the interviewer")
    website_url: Optional[str] = Field(None, description="Optional website URL to process")
    knowledge_base_url: Optional[str] = Field(None, description="Optional knowledge base URL")
    file_uploads: Optional[List[FileUploadInfo]] = Field(None, description="Optional file uploads (PDFs, videos)")
    selected_video_ids: Optional[List[UUID]] = Field(None, description="Content Library video IDs to include")
    knowledge_asset_ids: Optional[List[UUID]] = Field(None, description="Org-level knowledge asset IDs to include")


class UpdateInterviewerKnowledgeRequest(BaseModel):
    """Attach new assets/sources to an existing interviewer as a fresh ingestion batch."""
    website_url: Optional[str] = Field(None, description="Optional replacement/additional website URL")
    knowledge_base_url: Optional[str] = Field(None, description="Optional replacement/additional knowledge base URL")
    file_uploads: Optional[List[FileUploadInfo]] = Field(None, description="Optional newly uploaded files")
    selected_video_ids: Optional[List[UUID]] = Field(None, description="Additional Content Library video IDs to include")
    knowledge_asset_ids: Optional[List[UUID]] = Field(None, description="Additional org-level knowledge asset IDs to include")


class ReingestInterviewerRequest(BaseModel):
    """Rerun existing interviewer sources and/or rebuild canonical profile history."""
    mode: Literal["refresh_sources", "rebuild_profile", "full_rebuild"] = Field(
        default="full_rebuild",
        description="Reingest mode to run for this interviewer",
    )


class ResolveOpenQuestionItem(BaseModel):
    """Admin-provided answer for a canonical open question."""
    question: Dict[str, Any]
    answer: str = Field(..., min_length=1, description="Resolved answer for the open question")
    topic_id: Optional[str] = Field(None, description="Optional explicit topic to attach the answer to")
    topic_name: Optional[str] = Field(None, description="Optional explicit topic label")

    @field_validator("answer")
    @classmethod
    def validate_answer_length(cls, value: str) -> str:
        if len(value) > INTERVIEW_RESPONSE_MAX_CHARS:
            raise ValueError(INTERVIEW_RESPONSE_TOO_LONG_MESSAGE)
        return value


class ResolveOpenQuestionsRequest(BaseModel):
    """Resolve one or more canonical open questions directly in-platform."""
    resolutions: List[ResolveOpenQuestionItem] = Field(
        ...,
        min_length=1,
        description="List of answered open questions to merge into canonical knowledge",
    )


class ConsolidateInterviewersRequest(BaseModel):
    """Consolidate legacy interviewer records into a primary training workspace."""
    source_interviewer_ids: List[UUID] = Field(
        ...,
        min_length=1,
        description="Legacy interviewer IDs to merge into the target primary training",
    )


class RemoveInterviewerKnowledgeRequest(BaseModel):
    """Preview or apply the removal of sources from a training workspace."""
    remove_website: bool = Field(
        default=False,
        description="Remove the workspace website source and any backing URL knowledge asset",
    )
    remove_knowledge_base: bool = Field(
        default=False,
        description="Remove the workspace knowledge base source and any backing URL knowledge asset",
    )
    selected_video_ids: List[UUID] = Field(
        default_factory=list,
        description="Content Library video IDs to detach from the workspace",
    )
    knowledge_asset_ids: List[UUID] = Field(
        default_factory=list,
        description="Org knowledge asset IDs to detach from the workspace",
    )


class KnowledgeRemovalRiskSummary(BaseModel):
    topic_id: str
    topic_name: str
    change_type: str
    current_summary: Optional[str] = None
    projected_summary: Optional[str] = None


class SourceRemovalPreviewResponse(BaseModel):
    interviewer_id: UUID
    removed_sources: List[Dict[str, Any]] = Field(default_factory=list)
    remaining_sources: List[Dict[str, Any]] = Field(default_factory=list)
    current_profile: "InterviewerKnowledgeProfileSummary"
    projected_profile: "InterviewerKnowledgeProfileSummary"
    knowledge_at_risk: List[KnowledgeRemovalRiskSummary] = Field(default_factory=list)
    reopened_questions: List[Dict[str, Any]] = Field(default_factory=list)
    prompt_impact: Optional[Dict[str, Any]] = None


class InterviewerKnowledgeBatchSummary(BaseModel):
    """Summary of an ingestion batch attached to an interviewer."""
    id: UUID
    status: str
    trigger_type: str
    knowledge_asset_ids: List[str] = Field(default_factory=list)
    base_profile_version: int = 0
    merged_profile_version: Optional[int] = None
    prompt_impact: Optional[Dict[str, Any]] = None
    created_at: datetime


class InterviewerKnowledgeProfileSummary(BaseModel):
    """Canonical interviewer knowledge profile summary."""
    version: int = 0
    confidence_by_area: Dict[str, float] = Field(default_factory=dict)
    open_questions: List[Dict[str, Any]] = Field(default_factory=list)
    confirmed_topic_summaries: Dict[str, Dict[str, Any]] = Field(default_factory=dict)


class InterviewerResponse(BaseModel):
    """Response for an interviewer link entity."""
    id: UUID
    organization_id: UUID
    token: str
    website_url: Optional[str] = None
    knowledge_base_url: Optional[str] = None
    processing_status: str
    processing_error: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None
    is_primary: bool = False
    is_active: bool = True
    interview_link: Optional[str] = None
    session_count: int = 0
    reused_existing: bool = False
    prompt_status: Optional[str] = None
    last_prompt_profile_version: Optional[int] = None
    prompt_impact_summary: Optional[Dict[str, Any]] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class InterviewerListResponse(BaseModel):
    """Response for listing interviewers."""
    interviewers: List[InterviewerResponse]
    total_count: int


class InterviewerAssetSummary(BaseModel):
    """Summary of an asset processed for an interviewer."""
    id: UUID
    asset_type: str
    filename: Optional[str] = None
    url: Optional[str] = None
    processing_status: str
    processing_error: Optional[str] = None
    created_at: datetime
    processed_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class InterviewerDetailResponse(InterviewerResponse):
    """Extended interviewer response with rubric metadata."""
    total_topics: int = 0
    initial_confidence: Dict[str, float] = Field(default_factory=dict)
    assets: List[InterviewerAssetSummary] = Field(default_factory=list)
    selected_video_ids: List[str] = Field(default_factory=list)
    knowledge_asset_ids: List[str] = Field(default_factory=list)
    config_generation_status: Optional[str] = None
    knowledge_profile: Optional[InterviewerKnowledgeProfileSummary] = None
    ingestion_batches: List[InterviewerKnowledgeBatchSummary] = Field(default_factory=list)


class InterviewerSessionSummary(BaseModel):
    """Summary of a public interview session."""
    id: UUID
    interviewee_name: Optional[str] = None
    interviewee_email: Optional[str] = None
    phase: str
    current_topic_index: int = 0
    total_topics: int = 0
    overall_confidence: float = 0.0
    summary: Optional[str] = None
    created_at: datetime
    completed_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class InterviewerSessionListResponse(BaseModel):
    """Response for listing sessions under an interviewer."""
    sessions: List[InterviewerSessionSummary]
    total_count: int


class SessionDetailResponse(BaseModel):
    """Full session detail with transcript entries."""
    id: UUID
    interviewer_id: Optional[UUID] = None
    interviewee_name: Optional[str] = None
    interviewee_email: Optional[str] = None
    phase: str
    current_topic_index: int = 0
    total_topics: int = 0
    field_confidence: Dict[str, float] = Field(default_factory=dict)
    summary: Optional[str] = None
    entries: List[InterviewEntryResponse] = Field(default_factory=list)
    created_at: datetime
    completed_at: Optional[datetime] = None


# ========================================
# PUBLIC INTERVIEW SCHEMAS
# ========================================

class TopicSummary(BaseModel):
    """Lightweight topic info exposed to public clients."""
    index: int
    id: str
    name: str


class PublicInterviewerInfoResponse(BaseModel):
    """Safe public info about an interviewer (no internal IDs)."""
    name: Optional[str] = None
    description: Optional[str] = None
    logo_url: Optional[str] = Field(None, alias="logoUrl", description="Organization logo URL")
    total_topics: int = 0
    topics: List[TopicSummary] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True)


class PublicStartInterviewRequest(BaseModel):
    """Request to start a public interview session."""
    interviewee_name: Optional[str] = Field(None, description="Optional name")
    interviewee_email: Optional[str] = Field(None, description="Optional email")
    mode: Literal["default", "open_questions"] = Field(
        default="default",
        description="Whether to start the normal training flow or a focused open-question follow-up",
    )


class PublicStartInterviewResponse(BaseModel):
    """Response for starting a public interview."""
    session_id: Optional[UUID] = None
    first_question: Optional[str] = None
    suggested_answers: List[str] = Field(default_factory=list)
    suggestion_selection_type: str = "single"
    total_topics: int = 0
    current_topic_index: int = 0
    topics: List[TopicSummary] = Field(default_factory=list)
    topic_confidence: Dict[str, float] = Field(default_factory=dict)
    sidebar_knowledge: Optional["SidebarKnowledge"] = None
    no_open_questions: bool = False
    message: Optional[str] = None


class PublicNavigateTopicRequest(BaseModel):
    """Request to navigate to a specific topic."""
    topic_index: int = Field(..., ge=0, description="0-based topic index to jump to")


class PublicNavigateTopicResponse(BaseModel):
    """Response after navigating to a topic."""
    session_id: UUID
    question: str
    suggested_answers: List[str] = Field(default_factory=list)
    suggestion_selection_type: str = "single"
    current_topic_index: int
    total_topics: int
    topic_name: str


class PublicCompleteInterviewResponse(BaseModel):
    """Response for completing a public interview."""
    session_id: UUID
    summary: str
    overall_confidence: float = 0.0


class PublicInterviewSummaryResponse(BaseModel):
    """Response for getting interview summary."""
    session_id: UUID
    summary: Optional[str] = None
    is_complete: bool = False


class PublicStartOrResumeRequest(BaseModel):
    """Request to start or resume an interview by email."""
    email: str = Field(..., min_length=1, description="Interviewee email address")
    name: Optional[str] = Field(None, description="Optional interviewee name")
    mode: Literal["default", "open_questions"] = Field(
        default="default",
        description="Whether to resume the normal training flow or start a focused open-question follow-up",
    )


class PublicStartOrResumeResponse(BaseModel):
    """Response for starting or resuming an interview."""
    session_id: Optional[UUID] = None
    is_resumed: bool = False
    current_topic_index: int = 0
    total_topics: int = 0
    topics: List[TopicSummary] = Field(default_factory=list)
    topic_confidence: Dict[str, float] = Field(default_factory=dict)
    entries: List[InterviewEntryResponse] = Field(default_factory=list)
    first_question: Optional[str] = None
    suggested_answers: List[str] = Field(default_factory=list)
    suggestion_selection_type: str = "single"
    is_reviewing: bool = False
    review_summaries: Optional[List["TopicReviewSummary"]] = None
    sidebar_knowledge: Optional["SidebarKnowledge"] = None
    no_open_questions: bool = False
    message: Optional[str] = None


# ========================================
# REVIEW & VERIFY SCHEMAS
# ========================================

class TopicReviewSummary(BaseModel):
    """Per-topic narrative summary for the review step."""
    topic_id: str
    topic_name: str
    summary: str
    edited_summary: Optional[str] = None
    confirmed: bool = False
    confidence_level: float = 0.0
    generated_at: Optional[str] = None  # ISO timestamp for staleness detection


class PublicGenerateReviewResponse(BaseModel):
    """Response for generating review summaries."""
    session_id: UUID
    topic_summaries: List[TopicReviewSummary]
    overall_confidence: float
    topic_confidence: Dict[str, float]


class PublicUpdateReviewRequest(BaseModel):
    """Request to update a topic's summary during review."""
    topic_id: str = Field(..., description="ID of the topic to update")
    edited_summary: str = Field(..., min_length=1, max_length=5000, description="User's corrected summary")


class PublicUpdateReviewResponse(BaseModel):
    """Response after updating a review topic."""
    session_id: UUID
    topic_id: str
    topic_confidence: Dict[str, float]


class PublicConfirmReviewResponse(BaseModel):
    """Response for confirming review and completing interview."""
    session_id: UUID
    summary: str
    overall_confidence: float


# ========================================
# KNOWLEDGE SIDEBAR SCHEMAS
# ========================================

class CompanySummary(BaseModel):
    """High-level company info for the sidebar header."""
    name: Optional[str] = None
    one_liner: Optional[str] = None
    category: Optional[str] = None


class KnowledgeInsight(BaseModel):
    """A single extracted insight from a user entry."""
    field: str
    value: Any
    source_entry_id: Optional[str] = None


class TopicKnowledge(BaseModel):
    """Knowledge items for a single interview topic."""
    topic_name: str = ""
    synthesis_sections: Dict[str, Any] = Field(default_factory=dict)
    live_insights: List[KnowledgeInsight] = Field(default_factory=list)


class SidebarKnowledge(BaseModel):
    """Full sidebar knowledge payload returned with start/resume responses."""
    company_summary: CompanySummary = Field(default_factory=CompanySummary)
    topics: Dict[str, TopicKnowledge] = Field(default_factory=dict)


class KnowledgeDelta(BaseModel):
    """Incremental knowledge update from a single user response (sent via SSE)."""
    topic_id: str
    new_insights: List[KnowledgeInsight] = Field(default_factory=list)
    updated_fields: List[str] = Field(default_factory=list)


class SaveCorrectionRequest(BaseModel):
    """Request to save an inline correction to sidebar knowledge."""
    field_path: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="Dot-path into synthesis section, e.g. 'company_profile.name'",
    )
    corrected_value: Any = Field(..., description="The corrected value")


class SaveCorrectionResponse(BaseModel):
    """Response after saving a correction."""
    session_id: UUID
    corrections: Dict[str, Any] = Field(default_factory=dict)


# ========================================
# ONBOARDING STATUS (SIDEBAR CHECKLIST)
# ========================================

class OnboardingStatusResponse(BaseModel):
    """Aggregated onboarding completion state for an organization.

    Drives the sidebar getting-started checklist. Each field is a boolean
    existence check against the relevant data source.
    """
    knowledge_assets_uploaded: bool
    demo_studio_recorded: bool
    interview_completed: bool
    simulations_run: bool
    agent_conversation_run: bool
    total_completed: int
    total_steps: int = 5
    all_complete: bool

