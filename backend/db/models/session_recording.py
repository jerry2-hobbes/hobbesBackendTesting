"""
Session Recording model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, Boolean, Integer, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base

class SessionRecording(Base):
    """Session Recording entity model."""
    
    __tablename__ = "session_recordings"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Schema fields exactly as defined
    legacy_firestore_id = Column(Text, nullable=True)
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    created_by_user_id = Column(Text, nullable=True)
    display_id = Column(Text, nullable=True)
    name = Column(Text, nullable=True)
    email = Column(Text, nullable=True)
    phone = Column(Text, nullable=True)
    business = Column(Text, nullable=True)
    session_type = Column(Text, nullable=True)
    status = Column(Text, nullable=True)  # active, completed, error
    analysis_status = Column(Text, nullable=True)  # pending, processing, completed, failed
    analysis_timestamp = Column(DateTime(timezone=True), nullable=True)
    start_time = Column(DateTime(timezone=True), nullable=True)
    end_time = Column(DateTime(timezone=True), nullable=True)
    watched = Column(Boolean, default=False)
    send_recap_email = Column(Boolean, default=False)  # User opt-in for recap email
    recap_email_content = Column(Text, nullable=True)  # Actual email content sent to user
    langfuse_trace_id = Column(Text, nullable=True)  # Linked Langfuse trace ID
    source_environment = Column(Text, nullable=False, default="production", server_default="production")  # production | staging

    # Audio recording fields
    audio_recording_url = Column(Text, nullable=True)  # Supabase Storage URL
    audio_duration_seconds = Column(Integer, nullable=True)  # Total call duration

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # Relationships
    organization = relationship("Organization", back_populates="session_recordings")
    transcript_entries = relationship("SessionTranscriptEntry", back_populates="session_recording")
    insights = relationship("SessionInsights", back_populates="session_recording", uselist=False)
    token_usage = relationship("SessionTokenUsage", back_populates="session_recording", uselist=False)

    # Sales analytics relationships
    sales_summary = relationship("SessionSalesSummary", back_populates="session_recording", uselist=False)
    conversation_timeline = relationship("SessionConversationTimeline", back_populates="session_recording")
    topics = relationship("SessionTopics", back_populates="session_recording")
    objections = relationship("SessionObjections", back_populates="session_recording")
    diagnostics = relationship("SessionDiagnostics", back_populates="session_recording", uselist=False)
    tool_calls = relationship("SessionToolCall", back_populates="session_recording")
    widget_events = relationship("SessionWidgetEvent", back_populates="session_recording")
    
    def __repr__(self):
        return f"<SessionRecording(id={self.id}, display_id='{self.display_id}', status='{self.status}')>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        diagnostics = self.__dict__.get("diagnostics")
        source = diagnostics if diagnostics is not None else self
        return {
            "id": str(self.id) if self.id else None,
            "legacy_firestore_id": self.legacy_firestore_id,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "created_by_user_id": str(self.created_by_user_id) if self.created_by_user_id else None,
            "display_id": self.display_id,
            "name": self.name,
            "email": self.email,
            "phone": self.phone,
            "business": self.business,
            "session_type": self.session_type,
            "status": self.status,
            "analysis_status": self.analysis_status,
            "analysis_timestamp": self.analysis_timestamp.isoformat() if self.analysis_timestamp else None,
            "start_time": self.start_time.isoformat() if self.start_time else None,
            "end_time": self.end_time.isoformat() if self.end_time else None,
            "watched": self.watched,
            "send_recap_email": self.send_recap_email,
            "recap_email_content": self.recap_email_content,
            "langfuse_trace_id": self.langfuse_trace_id,
            "source_environment": self.source_environment or "production",
            "audio_recording_url": self.audio_recording_url,
            "audio_duration_seconds": self.audio_duration_seconds,
            "utm_source": getattr(source, "utm_source", None),
            "utm_medium": getattr(source, "utm_medium", None),
            "utm_campaign": getattr(source, "utm_campaign", None),
            "utm_term": getattr(source, "utm_term", None),
            "utm_content": getattr(source, "utm_content", None),
            "gclid": getattr(source, "gclid", None),
            "fbclid": getattr(source, "fbclid", None),
            "msclkid": getattr(source, "msclkid", None),
            "ttclid": getattr(source, "ttclid", None),
            "referrer_url": getattr(source, "referrer_url", None),
            "landing_page_url": getattr(source, "landing_page_url", None),
            "device": getattr(source, "device", None),
            "browser": getattr(source, "browser", None),
            "os": getattr(source, "os", None),
            "user_agent": getattr(source, "user_agent", None),
            "geo_country": getattr(source, "geo_country", None),
            "geo_region": getattr(source, "geo_region", None),
            "geo_city": getattr(source, "geo_city", None),
            "created_at": self.created_at.isoformat() if self.created_at else None
        }
