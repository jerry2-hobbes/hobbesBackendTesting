"""
Canonical interviewer knowledge profile model.

This stores the resolved interviewer knowledge that downstream consumers should
read instead of inferring from the latest interview session alone.
"""

from sqlalchemy import Column, Text, DateTime, Integer, ForeignKey
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .base import Base


class OnboardingInterviewerKnowledgeProfile(Base):
    """Canonical, cross-session knowledge state for an interviewer."""

    __tablename__ = "onboarding_interviewer_knowledge_profiles"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    interviewer_id = Column(
        UUID(as_uuid=True),
        ForeignKey("onboarding_interviewers.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )

    version = Column(Integer, nullable=False, default=1)
    knowledge_profile = Column(JSONB, nullable=False, default=dict)
    confidence_by_area = Column(JSONB, nullable=False, default=dict)
    open_questions = Column(JSONB, nullable=False, default=list)
    source_map = Column(JSONB, nullable=False, default=dict)

    last_ingestion_batch_id = Column(
        UUID(as_uuid=True),
        ForeignKey("onboarding_interviewer_ingestion_batches.id", ondelete="SET NULL"),
        nullable=True,
    )
    last_merged_session_id = Column(
        UUID(as_uuid=True),
        ForeignKey("onboarding_interviewer_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    interviewer = relationship(
        "OnboardingInterviewer",
        back_populates="knowledge_profile",
        foreign_keys=[interviewer_id],
    )
    organization = relationship("Organization", back_populates="interviewer_knowledge_profiles")
    last_ingestion_batch = relationship(
        "OnboardingInterviewerIngestionBatch",
        back_populates="knowledge_profile",
        foreign_keys=[last_ingestion_batch_id],
    )
    last_merged_session = relationship(
        "OnboardingInterviewerSession",
        foreign_keys=[last_merged_session_id],
    )

    def __repr__(self) -> str:
        return (
            f"<OnboardingInterviewerKnowledgeProfile(id={self.id}, interviewer_id={self.interviewer_id}, "
            f"version={self.version})>"
        )
