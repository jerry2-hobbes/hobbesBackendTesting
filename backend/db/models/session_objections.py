"""
Session Objections model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, Boolean, Integer, ForeignKey, DateTime
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class SessionObjections(Base):
    """Objections/concerns raised in a session."""

    __tablename__ = "session_objections"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Foreign keys
    session_recording_id = Column(
        UUID(as_uuid=True),
        ForeignKey("session_recordings.id", ondelete="CASCADE"),
        nullable=False
    )

    # Objection data
    objection_type = Column(String(50))  # price | features | competition | timing | integration | trust
    description = Column(Text, nullable=False)
    severity = Column(String(20))  # blocker | concern | question
    handled = Column(Boolean, default=False)
    resolution_notes = Column(Text)

    timestamp_offset_s = Column(Integer)  # Seconds from session start

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    session_recording = relationship("SessionRecording", back_populates="objections")

    def __repr__(self):
        return f"<SessionObjections(id={self.id}, type='{self.objection_type}')>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "session_recording_id": str(self.session_recording_id) if self.session_recording_id else None,
            "objection_type": self.objection_type,
            "description": self.description,
            "severity": self.severity,
            "handled": self.handled,
            "resolution_notes": self.resolution_notes,
            "timestamp_offset_s": self.timestamp_offset_s,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
