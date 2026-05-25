"""
Onboarding interviewer ingestion batch model.

Represents a single asset-ingestion event for an interviewer. A batch groups
the assets uploaded together and tracks the synthesized draft produced before
the follow-up interview.
"""

from sqlalchemy import Column, Text, DateTime, Integer, ForeignKey, ARRAY
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .base import Base


class OnboardingInterviewerIngestionBatch(Base):
    """A grouped document-ingestion event for an interviewer."""

    __tablename__ = "onboarding_interviewer_ingestion_batches"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    interviewer_id = Column(
        UUID(as_uuid=True),
        ForeignKey("onboarding_interviewers.id", ondelete="CASCADE"),
        nullable=False,
    )
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    created_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    trigger_type = Column(Text, nullable=False, default="upload")
    status = Column(Text, nullable=False, default="pending")
    knowledge_asset_ids = Column(ARRAY(UUID(as_uuid=True)), default=list)
    base_profile_version = Column(Integer, nullable=False, default=0)
    merged_profile_version = Column(Integer, nullable=True)

    draft_synthesis = Column(JSONB, nullable=True)
    draft_open_questions = Column(JSONB, nullable=True)
    draft_conflicts = Column(JSONB, nullable=True)
    canonical_diff = Column(JSONB, nullable=True)
    prompt_impact = Column(JSONB, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    interviewer = relationship("OnboardingInterviewer", back_populates="ingestion_batches")
    organization = relationship("Organization", back_populates="interviewer_ingestion_batches")
    created_by = relationship("User")
    sessions = relationship("OnboardingInterviewerSession", back_populates="ingestion_batch")
    knowledge_profile = relationship(
        "OnboardingInterviewerKnowledgeProfile",
        back_populates="last_ingestion_batch",
        uselist=False,
        foreign_keys="OnboardingInterviewerKnowledgeProfile.last_ingestion_batch_id",
    )

    def __repr__(self) -> str:
        return (
            f"<OnboardingInterviewerIngestionBatch(id={self.id}, interviewer_id={self.interviewer_id}, "
            f"status='{self.status}')>"
        )
