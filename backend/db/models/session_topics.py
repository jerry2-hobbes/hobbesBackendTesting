"""
Session Topics model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Integer, ForeignKey, DateTime
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class SessionTopics(Base):
    """Topics discussed in a session."""

    __tablename__ = "session_topics"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Foreign keys
    session_recording_id = Column(
        UUID(as_uuid=True),
        ForeignKey("session_recordings.id", ondelete="CASCADE"),
        nullable=False
    )

    # Topic data
    topic = Column(String(200), nullable=False)  # "Email Marketing" | "CRM" | "Reporting Dashboard"
    interest_level = Column(String(20))  # high | medium | low
    time_discussed_s = Column(Integer)  # How long discussed
    outcome = Column(String(50))  # needs_shown | shown | resolved | blocker

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    session_recording = relationship("SessionRecording", back_populates="topics")

    def __repr__(self):
        return f"<SessionTopics(id={self.id}, topic='{self.topic}')>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "session_recording_id": str(self.session_recording_id) if self.session_recording_id else None,
            "topic": self.topic,
            "interest_level": self.interest_level,
            "time_discussed_s": self.time_discussed_s,
            "outcome": self.outcome,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
