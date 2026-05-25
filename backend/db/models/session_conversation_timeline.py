"""
Session Conversation Timeline model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, Integer, ForeignKey, ARRAY, DateTime
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class SessionConversationTimeline(Base):
    """Key moments in a conversation timeline."""

    __tablename__ = "session_conversation_timeline"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Foreign keys
    session_recording_id = Column(
        UUID(as_uuid=True),
        ForeignKey("session_recordings.id", ondelete="CASCADE"),
        nullable=False
    )

    # Timeline data
    sequence_order = Column(Integer, nullable=False)
    milestone_type = Column(String(50))  # introduction | discovery | demo | objection | pricing | close | video_shown | slide_shown | calendar_opened | booking_completed
    description = Column(Text, nullable=False)
    timestamp_offset_s = Column(Integer)  # Seconds from session start
    features_mentioned = Column(ARRAY(Text))  # Array of features discussed

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    session_recording = relationship("SessionRecording", back_populates="conversation_timeline")

    def __repr__(self):
        return f"<SessionConversationTimeline(id={self.id}, milestone_type='{self.milestone_type}')>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "session_recording_id": str(self.session_recording_id) if self.session_recording_id else None,
            "sequence_order": self.sequence_order,
            "milestone_type": self.milestone_type,
            "description": self.description,
            "timestamp_offset_s": self.timestamp_offset_s,
            "features_mentioned": self.features_mentioned,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
