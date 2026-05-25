"""
Session Transcript Entry model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, Boolean, Integer, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base

class SessionTranscriptEntry(Base):
    """Session Transcript Entry entity model."""
    
    __tablename__ = "session_transcript_entries"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # Schema fields exactly as defined
    session_recording_id = Column(UUID(as_uuid=True), ForeignKey("session_recordings.id", ondelete="CASCADE"), nullable=False)
    speaker = Column(Text, nullable=False)  # user, copilot, system
    text = Column(Text, nullable=False)
    timestamp = Column(DateTime(timezone=True), nullable=False)
    has_snapshot = Column(Boolean, default=False)
    sequence_number = Column(Integer, nullable=False)
    
    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # Relationships
    session_recording = relationship("SessionRecording", back_populates="transcript_entries")
    
    def __repr__(self):
        return f"<SessionTranscriptEntry(id={self.id}, speaker='{self.speaker}', sequence={self.sequence_number})>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "session_recording_id": str(self.session_recording_id) if self.session_recording_id else None,
            "speaker": self.speaker,
            "text": self.text,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "has_snapshot": self.has_snapshot,
            "sequence_number": self.sequence_number,
            "created_at": self.created_at.isoformat() if self.created_at else None
        }
