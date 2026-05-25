"""
Captured interaction event for a managed demo recording session.
"""

from sqlalchemy import Column, DateTime, ForeignKey, Integer, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .base import Base


class DemoRecordingEvent(Base):
    """Normalized interaction event captured during a demo recording session."""

    __tablename__ = "demo_recording_events"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    demo_recording_session_id = Column(
        UUID(as_uuid=True),
        ForeignKey("demo_recording_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    sequence = Column(Integer, nullable=False)
    event_type = Column(Text, nullable=False)
    relative_ms = Column(Integer, nullable=False, default=0)
    page_url = Column(Text, nullable=True)
    event_data = Column(JSONB, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    demo_recording_session = relationship("DemoRecordingSession", back_populates="events")

    def __repr__(self):
        return (
            f"<DemoRecordingEvent(session_id={self.demo_recording_session_id}, "
            f"sequence={self.sequence}, event_type='{self.event_type}')>"
        )

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "demo_recording_session_id": (
                str(self.demo_recording_session_id)
                if self.demo_recording_session_id
                else None
            ),
            "sequence": self.sequence,
            "event_type": self.event_type,
            "relative_ms": self.relative_ms,
            "page_url": self.page_url,
            "event_data": self.event_data or {},
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
