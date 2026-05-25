"""
Session Sales Summary model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, Boolean, Float, ForeignKey, ARRAY, DateTime, Integer
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class SessionSalesSummary(Base):
    """Sales summary for a session (phone or browser)."""

    __tablename__ = "session_sales_summary"

    # Primary key - one summary per session_recording
    session_recording_id = Column(
        UUID(as_uuid=True),
        ForeignKey("session_recordings.id", ondelete="CASCADE"),
        primary_key=True,
        nullable=False
    )
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False
    )

    # Contact info
    email = Column(Text)  # Customer/prospect email for sales follow-up

    # Core fields
    primary_intent = Column(Text)
    summary_markdown = Column(Text)
    summary_plaintext = Column(Text)
    summary_bullets = Column(ARRAY(Text))  # 3 concise bullet points for Slack/notifications

    qualification_reason = Column(Text)

    # New statuses (derived or written by analytics)
    qualification_status = Column(String(50))  # qualified | unqualified | unknown
    updated_qualification_status = Column(String(50))  # user-updated qualified | unqualified | unknown
    booked_status = Column(String(50))  # booked | not_booked
    session_status = Column(String(50))  # active | inactive
    classification_source = Column(Text)  # session_summary_v1, ...
    classification_version = Column(Integer, default=1)  # version of classification logic
    classified_at = Column(DateTime(timezone=True))
    langfuse_synced_at = Column(DateTime(timezone=True))
    langfuse_sync_error = Column(Text)

    # Qualification (BANT/MEDDIC)
    qualification_stage = Column(String(50))  # lead | mql | sql | opportunity | customer
    budget_range = Column(String(200))
    timeline = Column(String(200))
    decision_maker_role = Column(String(200))
    is_decision_maker = Column(Boolean)

    # Additional context
    buying_intent = Column(String(20))  # high | medium | low | none
    engagement_level = Column(String(30))  # very_engaged | engaged | passive | disengaged
    sentiment = Column(String(20))  # positive | neutral | negative | mixed

    # AI confidence & next steps
    confidence_score = Column(Float)  # 0.0-1.0
    next_steps = Column(ARRAY(Text))  # Array of recommended actions

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    # Relationships
    session_recording = relationship("SessionRecording", back_populates="sales_summary")

    def __repr__(self):
        return f"<SessionSalesSummary(session_recording_id={self.session_recording_id}, qualification_status='{self.qualification_status}')>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "session_recording_id": str(self.session_recording_id) if self.session_recording_id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "email": self.email,
            "primary_intent": self.primary_intent,
            "summary_markdown": self.summary_markdown,
            "summary_plaintext": self.summary_plaintext,
            "summary_bullets": self.summary_bullets,
            "qualification_reason": self.qualification_reason,
            "qualification_status": self.qualification_status,
            "updated_qualification_status": self.updated_qualification_status,
            "booked_status": self.booked_status,
            "session_status": self.session_status,
            "classification_source": self.classification_source,
            "classification_version": self.classification_version,
            "classified_at": self.classified_at.isoformat() if self.classified_at else None,
            "langfuse_synced_at": self.langfuse_synced_at.isoformat() if self.langfuse_synced_at else None,
            "langfuse_sync_error": self.langfuse_sync_error,
            "qualification_stage": self.qualification_stage,
            "budget_range": self.budget_range,
            "timeline": self.timeline,
            "decision_maker_role": self.decision_maker_role,
            "is_decision_maker": self.is_decision_maker,
            "buying_intent": self.buying_intent,
            "engagement_level": self.engagement_level,
            "sentiment": self.sentiment,
            "confidence_score": self.confidence_score,
            "next_steps": self.next_steps,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
