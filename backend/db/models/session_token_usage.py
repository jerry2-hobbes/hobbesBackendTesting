"""
Session Token Usage model for PostgreSQL database.
"""

from sqlalchemy import Column, Integer, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base

class SessionTokenUsage(Base):
    """Session Token Usage entity model."""
    
    __tablename__ = "session_token_usage"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # Schema fields exactly as defined
    session_recording_id = Column(UUID(as_uuid=True), ForeignKey("session_recordings.id", ondelete="CASCADE"), nullable=False)
    prompt_tokens = Column(Integer, default=0)
    response_tokens = Column(Integer, default=0)
    cached_content_tokens = Column(Integer, default=0)
    thoughts_tokens = Column(Integer, default=0)
    tool_use_prompt_tokens = Column(Integer, default=0)
    total_tokens = Column(Integer, default=0)
    session_duration_s = Column(Integer, nullable=True)  # Session duration in seconds
    last_updated = Column(DateTime(timezone=True), nullable=True)

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # Relationships
    session_recording = relationship("SessionRecording", back_populates="token_usage")
    
    def __repr__(self):
        return f"<SessionTokenUsage(id={self.id}, total_tokens={self.total_tokens})>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "session_recording_id": str(self.session_recording_id) if self.session_recording_id else None,
            "prompt_tokens": self.prompt_tokens,
            "response_tokens": self.response_tokens,
            "cached_content_tokens": self.cached_content_tokens,
            "thoughts_tokens": self.thoughts_tokens,
            "tool_use_prompt_tokens": self.tool_use_prompt_tokens,
            "total_tokens": self.total_tokens,
            "session_duration_s": self.session_duration_s,
            "last_updated": self.last_updated.isoformat() if self.last_updated else None,
            "created_at": self.created_at.isoformat() if self.created_at else None
        }
