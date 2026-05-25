"""
Sales Agent model for PostgreSQL database.
"""

from typing import Any

from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Boolean
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base
from .sales_agent_prompt_config import (
    PROMPT_CONFIG_DEFAULTS,
    PROMPT_CONFIG_FIELD_NAMES,
    SalesAgentPromptConfig,
)


class SalesAgent(Base):
    """Sales agent configuration entity model."""

    __tablename__ = "sales_agents"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Foreign keys
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        unique=True  # One agent per organization
    )
    created_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True
    )

    # Basic info
    name = Column(Text, nullable=False)
    description = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True)
    recap_email = Column(Text, nullable=True)  # Email address for sending session recaps (if None, recap emails disabled)

    # Entry modal customization
    entry_modal_logo_url = Column(Text, nullable=True)  # URL to wordmark overlaid on the entry modal cover image
    header_logo_url = Column(Text, nullable=True)  # URL to light wordmark shown in the launcher header (top-left); falls back to entry_modal_logo_url when NULL
    entry_modal_title = Column(Text, nullable=True)  # e.g., "Experience Acme Corp"
    entry_modal_description = Column(Text, nullable=True)  # e.g., "Discover how our AI can help"
    entry_modal_button_text = Column(Text, nullable=True)  # e.g., "Start Your Demo"
    lead_capture_name = Column(Text, nullable=False, default="hidden", server_default="hidden")
    lead_capture_email = Column(Text, nullable=False, default="required", server_default="required")
    lead_capture_phone = Column(Text, nullable=False, default="hidden", server_default="hidden")
    lead_capture_business = Column(Text, nullable=False, default="hidden", server_default="hidden")
    background_screenshot_url = Column(Text, nullable=True)  # URL to background screenshot in Supabase storage

    # Sticky trigger customization
    sticky_trigger_icon_url = Column(Text, nullable=True)  # Favicon-sized square icon for trigger pill
    sticky_trigger_text = Column(Text, nullable=True)  # CTA text, defaults to "Start Demo"
    sticky_trigger_bg_color = Column(Text, nullable=True)  # Background color hex, defaults to #FFFFFF
    sticky_trigger_text_color = Column(Text, nullable=True)  # Text color hex, defaults to #111827
    sticky_trigger_font_family = Column(Text, nullable=True)  # Google Font family name for trigger pill text
    sticky_trigger_placement = Column(Text, nullable=True)  # Widget placement (top-left/top-center/top-right/bottom-left/bottom-center/bottom-right); widget defaults to bottom-center
    sticky_trigger_thumbnail_url = Column(Text, nullable=True)  # 16:9 thumbnail URL shown when the trigger pill is hovered
    launcher_icon_bg_color = Column(Text, nullable=True)  # CSS color for the small circle behind the launcher icon; NULL falls back to widget default

    # Analytics and tracking configuration
    browser_analytics_enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    standalone_container_type = Column(Text, nullable=False, default="none", server_default="none")
    standalone_container_id = Column(Text, nullable=True)

    # Demo experience configuration
    demo_slug = Column(Text, nullable=True, unique=True)  # Public demo URL slug
    staging_slug = Column(Text, nullable=True, unique=True)  # Staging preview URL slug
    phone_transport = Column(Text, nullable=False, default="websocket", server_default="websocket")  # Voice transport used by public widget sessions
    voice_settings = Column(JSONB, nullable=True)  # Per-agent Cartesia voice configuration
    terminology_bank = Column(JSONB, nullable=True)  # Region-keyed terminology for localization

    # Config generation tracking (merged from config_generation_jobs table)
    generation_status = Column(String(20), nullable=True)  # pending, generating, applying, completed, failed
    generation_started_at = Column(DateTime(timezone=True), nullable=True)
    generation_completed_at = Column(DateTime(timezone=True), nullable=True)
    generation_error_message = Column(Text, nullable=True)
    generation_input_url = Column(Text, nullable=True)  # Company website URL used for generation
    generation_token_usage = Column(JSONB, nullable=True)  # Token usage metadata from Gemini

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    # Relationships
    organization = relationship("Organization", back_populates="sales_agent")
    created_by = relationship("User")
    prompt_config = relationship(
        "SalesAgentPromptConfig",
        back_populates="sales_agent",
        uselist=False,
        cascade="all, delete-orphan",
        single_parent=True,
    )

    def __repr__(self):
        return f"<SalesAgent(id={self.id}, org={self.organization_id}, name='{self.name}', active={self.is_active})>"

    def _get_prompt_config_value(self, field_name: str) -> Any:
        config = self.prompt_config
        if config is not None:
            value = getattr(config, field_name)
            if value is not None:
                return value
        return PROMPT_CONFIG_DEFAULTS.get(field_name)

    def _set_prompt_config_value(self, field_name: str, value: Any) -> None:
        config = self.prompt_config
        if config is None:
            config = SalesAgentPromptConfig()
            self.prompt_config = config
        setattr(config, field_name, value)

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        data = {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "created_by_user_id": str(self.created_by_user_id) if self.created_by_user_id else None,
            "name": self.name,
            "description": self.description,
            "is_active": self.is_active,
            "recap_email": self.recap_email,
            # Entry modal customization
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
            # Sticky trigger customization
            "sticky_trigger_icon_url": self.sticky_trigger_icon_url,
            "sticky_trigger_text": self.sticky_trigger_text,
            "sticky_trigger_bg_color": self.sticky_trigger_bg_color,
            "sticky_trigger_text_color": self.sticky_trigger_text_color,
            "sticky_trigger_font_family": self.sticky_trigger_font_family,
            "sticky_trigger_placement": self.sticky_trigger_placement,
            "sticky_trigger_thumbnail_url": self.sticky_trigger_thumbnail_url,
            "launcher_icon_bg_color": self.launcher_icon_bg_color,
            "browser_analytics_enabled": self.browser_analytics_enabled,
            "standalone_container_type": self.standalone_container_type,
            "standalone_container_id": self.standalone_container_id,
            "demo_slug": self.demo_slug,
            "staging_slug": self.staging_slug,
            "phone_transport": self.phone_transport,
            "voice_settings": self.voice_settings,
            "terminology_bank": self.terminology_bank,
            # Config generation tracking
            "generation_status": self.generation_status,
            "generation_started_at": self.generation_started_at.isoformat() if self.generation_started_at else None,
            "generation_completed_at": self.generation_completed_at.isoformat() if self.generation_completed_at else None,
            "generation_error_message": self.generation_error_message,
            "generation_input_url": self.generation_input_url,
            "generation_token_usage": self.generation_token_usage,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
        for field_name in PROMPT_CONFIG_FIELD_NAMES:
            data[field_name] = getattr(self, field_name)
        return data


def _build_prompt_config_proxy(field_name: str) -> property:
    def _getter(self: SalesAgent) -> Any:
        return self._get_prompt_config_value(field_name)

    def _setter(self: SalesAgent, value: Any) -> None:
        self._set_prompt_config_value(field_name, value)

    return property(_getter, _setter)


for _prompt_field_name in PROMPT_CONFIG_FIELD_NAMES:
    setattr(SalesAgent, _prompt_field_name, _build_prompt_config_proxy(_prompt_field_name))
