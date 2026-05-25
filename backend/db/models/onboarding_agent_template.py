"""
Onboarding Agent Template model for PostgreSQL database.
"""

from sqlalchemy import Column, Text, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class OnboardingAgentTemplate(Base):
    """Generated agent configuration template from onboarding interview."""

    __tablename__ = "onboarding_agent_templates"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Foreign keys
    onboarding_session_id = Column(
        UUID(as_uuid=True),
        ForeignKey("onboarding_interviewer_sessions.id", ondelete="CASCADE"),
        nullable=False,
        unique=True  # One template per session
    )

    # Basic info
    name = Column(Text, nullable=False)
    description = Column(Text, nullable=True)

    # Agent personality
    tone = Column(Text, default='professional')
    response_style = Column(Text, default='detailed')
    language = Column(Text, default='en')
    custom_instructions = Column(Text, nullable=True)

    # White-label identity fields
    agent_name = Column(Text, nullable=True)
    company_name = Column(Text, nullable=True)
    contact_email = Column(Text, nullable=True)
    recap_email = Column(Text, nullable=True)
    calendar_link = Column(Text, nullable=True)

    # Entry modal customization
    entry_modal_logo_url = Column(Text, nullable=True)
    header_logo_url = Column(Text, nullable=True)
    entry_modal_title = Column(Text, nullable=True)
    entry_modal_description = Column(Text, nullable=True)
    entry_modal_button_text = Column(Text, nullable=True)
    lead_capture_name = Column(Text, nullable=False, default='hidden', server_default='hidden')
    lead_capture_email = Column(Text, nullable=False, default='required', server_default='required')
    lead_capture_phone = Column(Text, nullable=False, default='hidden', server_default='hidden')
    lead_capture_business = Column(Text, nullable=False, default='hidden', server_default='hidden')
    background_screenshot_url = Column(Text, nullable=True)
    launcher_icon_bg_color = Column(Text, nullable=True)

    # ========================================
    # ONBOARDING-SPECIFIC FIELDS
    # ========================================

    # Confidence tracking
    field_confidence = Column(JSONB, nullable=True)  # confidence per field (0.0 - 1.0)

    # Status workflow
    status = Column(Text, default='draft')  # draft | ready_for_review | approved | applied

    applied_at = Column(DateTime(timezone=True), nullable=True)

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    # Relationships
    session = relationship(
        "OnboardingInterviewerSession",
        back_populates="template",
        foreign_keys=[onboarding_session_id]
    )
    def __repr__(self):
        return f"<OnboardingAgentTemplate(id={self.id}, name='{self.name}', status='{self.status}')>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "onboarding_session_id": str(self.onboarding_session_id) if self.onboarding_session_id else None,
            # Basic info
            "name": self.name,
            "description": self.description,
            # Agent personality
            "tone": self.tone,
            "response_style": self.response_style,
            "language": self.language,
            "custom_instructions": self.custom_instructions,
            # White-label identity
            "agent_name": self.agent_name,
            "company_name": self.company_name,
            "contact_email": self.contact_email,
            "recap_email": self.recap_email,
            "calendar_link": self.calendar_link,
            # Entry modal
            "entry_modal_logo_url": self.entry_modal_logo_url,
            "header_logo_url": self.header_logo_url,
            "entry_modal_title": self.entry_modal_title,
            "entry_modal_description": self.entry_modal_description,
            "entry_modal_button_text": self.entry_modal_button_text,
            "lead_capture_name": self.lead_capture_name,
            "lead_capture_email": self.lead_capture_email,
            "lead_capture_phone": self.lead_capture_phone,
            "lead_capture_business": self.lead_capture_business,
            "background_screenshot_url": self.background_screenshot_url,
            "launcher_icon_bg_color": self.launcher_icon_bg_color,
            # Onboarding-specific
            "field_confidence": self.field_confidence,
            "status": self.status,
            "applied_at": self.applied_at.isoformat() if self.applied_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
