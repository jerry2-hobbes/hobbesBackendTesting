"""
Session Insights model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, Boolean, Integer, DateTime, ForeignKey, JSON
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base

class SessionInsights(Base):
    """Session Insights entity model."""

    __tablename__ = "session_insights"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Schema fields exactly as defined
    session_recording_id = Column(UUID(as_uuid=True), ForeignKey("session_recordings.id", ondelete="CASCADE"), nullable=False)
    churn_risk = Column(Text, nullable=True)  # Low, Medium, High
    conversation_title = Column(Text, nullable=True)
    core_objective = Column(Text, nullable=True)
    effort_score = Column(Integer, nullable=True)  # 1-5
    escalation_recommended = Column(Boolean, default=False)
    feature_request = Column(Text, nullable=True)
    key_frustration = Column(Text, nullable=True)
    resolution_status = Column(Text, nullable=True)  # Resolved, Unresolved, Escalated
    sentiment_label = Column(Text, nullable=True)  # Positive, Neutral, Negative, Mixed
    sentiment_summary = Column(Text, nullable=True)

    # DOM Recording Analysis Fields
    objective = Column(Text, nullable=True)  # What user was trying to accomplish
    objective_confidence = Column(String(20), nullable=True)  # high/medium/low
    outcome = Column(String(50), nullable=True)  # Successful/Failed/Abandoned/Unknown
    outcome_confidence = Column(String(20), nullable=True)  # high/medium/low
    outcome_evidence = Column(JSON, nullable=True)  # List of evidence
    friction_items = Column(JSON, nullable=True)  # List of friction items
    key_moments = Column(JSON, nullable=True)  # List of key moments
    user_behavior_insights = Column(Text, nullable=True)  # Overall behavioral assessment
    story_markdown = Column(Text, nullable=True)  # Narrative in markdown
    story_plaintext = Column(Text, nullable=True)  # Narrative in plaintext
    metrics = Column(JSON, nullable=True)  # Session metrics (clicks, pages, etc.)
    token_usage = Column(JSON, nullable=True)  # AI token usage stats
    analysis_timestamp = Column(DateTime(timezone=True), nullable=True)  # When analysis completed

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # Relationships
    session_recording = relationship("SessionRecording", back_populates="insights")
    
    def __repr__(self):
        return f"<SessionInsights(id={self.id}, churn_risk='{self.churn_risk}')>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "session_recording_id": str(self.session_recording_id) if self.session_recording_id else None,
            "churn_risk": self.churn_risk,
            "conversation_title": self.conversation_title,
            "core_objective": self.core_objective,
            "effort_score": self.effort_score,
            "escalation_recommended": self.escalation_recommended,
            "feature_request": self.feature_request,
            "key_frustration": self.key_frustration,
            "resolution_status": self.resolution_status,
            "sentiment_label": self.sentiment_label,
            "sentiment_summary": self.sentiment_summary,
            # DOM Recording Analysis Fields
            "objective": self.objective,
            "objective_confidence": self.objective_confidence,
            "outcome": self.outcome,
            "outcome_confidence": self.outcome_confidence,
            "outcome_evidence": self.outcome_evidence,
            "friction_items": self.friction_items,
            "key_moments": self.key_moments,
            "user_behavior_insights": self.user_behavior_insights,
            "story_markdown": self.story_markdown,
            "story_plaintext": self.story_plaintext,
            "metrics": self.metrics,
            "token_usage": self.token_usage,
            "analysis_timestamp": self.analysis_timestamp.isoformat() if self.analysis_timestamp else None,
            "created_at": self.created_at.isoformat() if self.created_at else None
        }
