"""
Demo recording session model for managed recording sessions.
"""

from sqlalchemy import Column, DateTime, ForeignKey, Integer, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .base import Base


class DemoRecordingSession(Base):
    """Managed cloud-browser recording session."""

    __tablename__ = "demo_recording_sessions"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    created_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )

    title = Column(Text, nullable=True)
    status = Column(Text, nullable=False, default="launching")
    browserbase_session_id = Column(Text, nullable=True)
    browserbase_region = Column(Text, nullable=True)
    live_view_url = Column(Text, nullable=True)
    cdp_url = Column(Text, nullable=True)

    planned_walkthrough_json = Column(JSONB, nullable=True)

    raw_recording_path = Column(Text, nullable=True)
    raw_audio_path = Column(Text, nullable=True)
    raw_dom_recording_path = Column(Text, nullable=True)
    visible_start_ms = Column(Integer, nullable=True)
    narration_start_ms = Column(Integer, nullable=True)

    completed_at = Column(DateTime(timezone=True), nullable=True)
    error_message = Column(Text, nullable=True)
    organization_video_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organization_videos.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Knowledge-gap lineage. Set when this session was launched from a
    # knowledge gap's "Capture demo" action; the gap polls for state via this
    # FK. ON DELETE SET NULL so deleting a gap leaves the session (and any
    # resulting OrganizationVideo) intact for the content library.
    linked_knowledge_gap_summary_id = Column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_gap_summaries.id", ondelete="SET NULL"),
        nullable=True,
    )

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    organization = relationship("Organization", back_populates="demo_recording_sessions")
    created_by_user = relationship("User", back_populates="demo_recording_sessions")
    organization_video = relationship("OrganizationVideo", back_populates="demo_recording_sessions")
    events = relationship(
        "DemoRecordingEvent",
        back_populates="demo_recording_session",
        cascade="all, delete-orphan",
        order_by="DemoRecordingEvent.sequence",
    )

    def __repr__(self):
        return f"<DemoRecordingSession(id={self.id}, status='{self.status}')>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "created_by_user_id": str(self.created_by_user_id) if self.created_by_user_id else None,
            "title": self.title,
            "status": self.status,
            "browserbase_session_id": self.browserbase_session_id,
            "browserbase_region": self.browserbase_region,
            "live_view_url": self.live_view_url,
            "planned_walkthrough_json": self.planned_walkthrough_json,
            "raw_recording_path": self.raw_recording_path,
            "raw_audio_path": self.raw_audio_path,
            "raw_dom_recording_path": self.raw_dom_recording_path,
            "visible_start_ms": self.visible_start_ms,
            "narration_start_ms": self.narration_start_ms,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "error_message": self.error_message,
            "organization_video_id": str(self.organization_video_id) if self.organization_video_id else None,
            "linked_knowledge_gap_summary_id": (
                str(self.linked_knowledge_gap_summary_id)
                if self.linked_knowledge_gap_summary_id
                else None
            ),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
