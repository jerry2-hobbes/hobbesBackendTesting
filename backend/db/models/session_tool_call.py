"""
Session Tool Call model for PostgreSQL database.
"""

from sqlalchemy import Column, Text, Integer, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class SessionToolCall(Base):
    """Session Tool Call entity model."""

    __tablename__ = "session_tool_calls"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Foreign key (nullable — recording may not exist yet early in a call)
    session_recording_id = Column(UUID(as_uuid=True), ForeignKey("session_recordings.id", ondelete="CASCADE"), nullable=True)

    # Phone call UUID (always available)
    call_id = Column(UUID(as_uuid=True), nullable=False)

    tool_name = Column(Text, nullable=False)
    status = Column(Text, nullable=False)  # "success" or "error"
    error_code = Column(Text, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    inputs_json = Column(JSONB, nullable=True)
    outputs_json = Column(JSONB, nullable=True)
    metadata_json = Column(JSONB, nullable=True)
    sequence = Column(Integer, nullable=False, default=0)

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Relationships
    session_recording = relationship("SessionRecording", back_populates="tool_calls")

    def __repr__(self):
        return f"<SessionToolCall(id={self.id}, tool_name='{self.tool_name}', status='{self.status}')>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "session_recording_id": str(self.session_recording_id) if self.session_recording_id else None,
            "call_id": str(self.call_id) if self.call_id else None,
            "tool_name": self.tool_name,
            "status": self.status,
            "error_code": self.error_code,
            "duration_ms": self.duration_ms,
            "inputs_json": self.inputs_json,
            "outputs_json": self.outputs_json,
            "metadata_json": self.metadata_json,
            "sequence": self.sequence,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
