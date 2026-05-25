"""
Onboarding Interviewer Session model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, DateTime, Integer, ForeignKey
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class OnboardingInterviewerSession(Base):
    """Main session tracking for onboarding interviewer agent."""

    __tablename__ = "onboarding_interviewer_sessions"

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
    interviewer_id = Column(
        UUID(as_uuid=True),
        ForeignKey("onboarding_interviewers.id", ondelete="CASCADE"),
        nullable=True  # nullable for backward compat with old sessions
    )
    ingestion_batch_id = Column(
        UUID(as_uuid=True),
        ForeignKey("onboarding_interviewer_ingestion_batches.id", ondelete="SET NULL"),
        nullable=True,
    )

    # Interviewee identification (for public interview sessions)
    interviewee_name = Column(Text, nullable=True)
    interviewee_email = Column(Text, nullable=True)

    # Summary shown to interviewee after completion
    summary = Column(Text, nullable=True)

    # Session phase tracking
    phase = Column(
        Text,
        nullable=False,
        default='asset_upload'
    )  # asset_upload | processing | planning | interviewing | reviewing | generating | completed | failed

    # Asset processing progress
    assets_processed_count = Column(Integer, default=0)
    assets_total_count = Column(Integer, default=0)

    # Interview planning
    interview_rubric = Column(JSONB, nullable=True)  # structured interview plan
    current_topic_index = Column(Integer, default=0)
    total_topics = Column(Integer, default=0)
    field_confidence = Column(JSONB, default=dict)  # {"product_description": 0.85, ...}

    # Review & verify step
    review_summaries = Column(JSONB, nullable=True)  # per-topic summaries for user review
    proposed_profile_patch = Column(JSONB, nullable=True)
    merge_status = Column(Text, nullable=True)  # NULL|pending|merged|failed

    # Knowledge sidebar corrections (session-scoped, does NOT modify interviewer.synthesis)
    corrections = Column(JSONB, default=dict)  # {"company_profile.name": "Corrected Name", ...}

    # Knowledge gap summaries this focused session is resolving. Populated by
    # GapTrainingService when the session is created from the Knowledge Gaps
    # page. Read by ReviewService.confirm_review and the legacy /complete
    # handler to mark linked gaps resolved on session completion. Empty / NULL
    # for normal training sessions.
    resolving_gap_summary_ids = Column(JSONB, nullable=True)  # list[str] of KG summary UUIDs

    # Generation output
    generated_config = Column(JSONB, nullable=True)  # final template output
    applied_to_template_id = Column(
        UUID(as_uuid=True),
        ForeignKey("onboarding_agent_templates.id", ondelete="SET NULL"),
        nullable=True
    )

    # Error handling
    error_message = Column(Text, nullable=True)

    # Timestamps
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    # Relationships
    organization = relationship("Organization", backref="onboarding_sessions")
    created_by = relationship("User")
    interviewer = relationship(
        "OnboardingInterviewer",
        back_populates="sessions"
    )
    ingestion_batch = relationship(
        "OnboardingInterviewerIngestionBatch",
        back_populates="sessions",
    )
    entries = relationship(
        "OnboardingInterviewerEntry",
        back_populates="session",
        cascade="all, delete-orphan"
    )
    template = relationship(
        "OnboardingAgentTemplate",
        back_populates="session",
        uselist=False,
        foreign_keys="OnboardingAgentTemplate.onboarding_session_id"
    )

    def __repr__(self):
        return f"<OnboardingInterviewerSession(id={self.id}, org={self.organization_id}, phase='{self.phase}')>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "created_by_user_id": str(self.created_by_user_id) if self.created_by_user_id else None,
            "interviewer_id": str(self.interviewer_id) if self.interviewer_id else None,
            "ingestion_batch_id": str(self.ingestion_batch_id) if self.ingestion_batch_id else None,
            "interviewee_name": self.interviewee_name,
            "interviewee_email": self.interviewee_email,
            "summary": self.summary,
            "phase": self.phase,
            "assets_processed_count": self.assets_processed_count,
            "assets_total_count": self.assets_total_count,
            "interview_rubric": self.interview_rubric,
            "current_topic_index": self.current_topic_index,
            "total_topics": self.total_topics,
            "field_confidence": self.field_confidence,
            "review_summaries": self.review_summaries,
            "proposed_profile_patch": self.proposed_profile_patch,
            "merge_status": self.merge_status,
            "corrections": self.corrections,
            "resolving_gap_summary_ids": self.resolving_gap_summary_ids,
            "generated_config": self.generated_config,
            "applied_to_template_id": str(self.applied_to_template_id) if self.applied_to_template_id else None,
            "error_message": self.error_message,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
