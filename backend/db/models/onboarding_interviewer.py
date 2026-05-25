"""
Onboarding Interviewer model for PostgreSQL database.

Represents the org's primary training workspace and its public interview link.
Multiple interview sessions can be created from a single interviewer link.
"""

from sqlalchemy import Column, Boolean, Text, DateTime, ForeignKey, ARRAY, Integer
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class OnboardingInterviewer(Base):
    """Shareable interview link entity created by admins."""

    __tablename__ = "onboarding_interviewers"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Foreign keys
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False
    )
    created_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True
    )

    # Shareable token used in public URL: /interview/{token}
    token = Column(Text, nullable=False, unique=True, index=True)

    # Input URLs
    website_url = Column(Text, nullable=True)
    knowledge_base_url = Column(Text, nullable=True)

    # Processing state
    processing_status = Column(
        Text,
        default='pending'
    )  # pending | processing | completed | failed
    processing_error = Column(Text, nullable=True)

    # Processed content
    extracted_content = Column(JSONB, nullable=True)  # combined extraction from URLs
    facets = Column(JSONB, nullable=True)  # structured business facets
    synthesis = Column(JSONB, nullable=True)  # cross-document synthesized understanding

    # Content Library video selection + aggregation
    selected_video_ids = Column(JSONB, default=list)  # List of Content Library video UUIDs
    video_overview = Column(JSONB, nullable=True)  # Aggregated video segment overview

    # Org-level knowledge asset references
    knowledge_asset_ids = Column(ARRAY(UUID(as_uuid=True)), default=list)

    # Config generation tracking
    config_generation_status = Column(Text, nullable=True)  # NULL|generating|completed|failed
    prompt_status = Column(Text, nullable=True)  # NULL|stale|regenerating|up_to_date
    last_prompt_profile_version = Column(Integer, nullable=True)
    prompt_impact_summary = Column(JSONB, nullable=True)

    # Generated interview rubric (shared across all sessions from this link)
    interview_rubric = Column(JSONB, nullable=True)

    # Display metadata
    name = Column(Text, nullable=True)  # auto-derived from website content
    description = Column(Text, nullable=True)

    # Status
    is_primary = Column(Boolean, default=False, nullable=False)
    is_active = Column(Boolean, default=True)

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    # Relationships
    organization = relationship("Organization", backref="onboarding_interviewers")
    created_by = relationship("User")
    sessions = relationship(
        "OnboardingInterviewerSession",
        back_populates="interviewer",
        cascade="all, delete-orphan"
    )
    ingestion_batches = relationship(
        "OnboardingInterviewerIngestionBatch",
        back_populates="interviewer",
        cascade="all, delete-orphan",
    )
    knowledge_profile = relationship(
        "OnboardingInterviewerKnowledgeProfile",
        back_populates="interviewer",
        cascade="all, delete-orphan",
        uselist=False,
    )

    def __repr__(self):
        return f"<OnboardingInterviewer(id={self.id}, token='{self.token}', name='{self.name}')>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "created_by_user_id": str(self.created_by_user_id) if self.created_by_user_id else None,
            "token": self.token,
            "website_url": self.website_url,
            "knowledge_base_url": self.knowledge_base_url,
            "processing_status": self.processing_status,
            "processing_error": self.processing_error,
            "extracted_content": self.extracted_content,
            "facets": self.facets,
            "synthesis": self.synthesis,
            "interview_rubric": self.interview_rubric,
            "name": self.name,
            "description": self.description,
            "is_primary": self.is_primary,
            "is_active": self.is_active,
            "selected_video_ids": self.selected_video_ids or [],
            "video_overview": self.video_overview,
            "knowledge_asset_ids": [str(aid) for aid in (self.knowledge_asset_ids or [])],
            "config_generation_status": self.config_generation_status,
            "prompt_status": self.prompt_status,
            "last_prompt_profile_version": self.last_prompt_profile_version,
            "prompt_impact_summary": self.prompt_impact_summary,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
