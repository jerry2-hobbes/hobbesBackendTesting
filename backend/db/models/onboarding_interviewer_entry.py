"""
Onboarding Interviewer Entry model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, DateTime, Integer, ForeignKey
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class OnboardingInterviewerEntry(Base):
    """Interview conversation history for onboarding sessions."""

    __tablename__ = "onboarding_interviewer_entries"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Foreign keys
    session_id = Column(
        UUID(as_uuid=True),
        ForeignKey("onboarding_interviewer_sessions.id", ondelete="CASCADE"),
        nullable=False
    )

    # Message content
    speaker = Column(Text, nullable=False)  # interviewer | user
    content = Column(Text, nullable=False)

    # Topic tracking
    topic_id = Column(Text, nullable=True)  # which topic this belongs to
    question_type = Column(Text, nullable=True)  # initial | follow_up | clarification | transition

    # Suggested answer chips (for interviewer questions)
    suggested_answers = Column(JSONB, nullable=True)  # ["Answer 1", "Answer 2", ...]
    suggestion_selection_type = Column(Text, nullable=True)  # "single" | "multi"

    # Analysis
    extracted_insights = Column(JSONB, nullable=True)  # key information extracted
    confidence_updates = Column(JSONB, nullable=True)  # which fields got confidence boosts

    # Ordering
    sequence_number = Column(Integer, nullable=False)

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    session = relationship(
        "OnboardingInterviewerSession",
        back_populates="entries"
    )

    def __repr__(self):
        return f"<OnboardingInterviewerEntry(id={self.id}, speaker='{self.speaker}', seq={self.sequence_number})>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "session_id": str(self.session_id) if self.session_id else None,
            "speaker": self.speaker,
            "content": self.content,
            "topic_id": self.topic_id,
            "question_type": self.question_type,
            "suggested_answers": self.suggested_answers,
            "suggestion_selection_type": self.suggestion_selection_type,
            "extracted_insights": self.extracted_insights,
            "confidence_updates": self.confidence_updates,
            "sequence_number": self.sequence_number,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
