"""
Sales agent prompt configuration model.
"""

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .base import Base


PROMPT_CONFIG_DEFAULTS = {
    "tone": "professional",
    "response_style": "detailed",
    "language": "en",
    "conversation_control_mode": "balanced",
    "use_active_deck": True,
    "use_all_videos": True,
    "use_documentation": False,
    "auto_suggestions_enabled": True,
}

PROMPT_CONFIG_FIELD_NAMES = (
    # Personality & behaviour
    "tone",
    "response_style",
    "language",
    "conversation_control_mode",
    "custom_instructions",
    # Media & tool toggles
    "use_active_deck",
    "use_all_videos",
    "use_documentation",
    "documentation_instructions",
    "suggestion_instructions",
    "auto_suggestions_enabled",
    # Identity
    "agent_name",
    "company_name",
    "contact_email",
    "calendar_link",
    # Structured business research
    "pricing_summary",
    "pricing_disclosure_status",
    "competitor_positioning",
    "icp_criteria",
    "features",
    "use_cases",
    "partners",
    "clients",
    "privacy_compliance",
    # Block-based prompt content
    "company_prompt_body",
    "tools_policy_prompt",
    "prompt_block_migration_metadata",
)


class SalesAgentPromptConfig(Base):
    """Prompt-bearing configuration stored separately from the core sales agent row."""

    __tablename__ = "sales_agent_prompt_configs"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    sales_agent_id = Column(
        UUID(as_uuid=True),
        ForeignKey("sales_agents.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )

    tone = Column(Text, nullable=False, default="professional", server_default="professional")
    response_style = Column(Text, nullable=False, default="detailed", server_default="detailed")
    language = Column(Text, nullable=False, default="en", server_default="en")
    conversation_control_mode = Column(Text, nullable=False, default="balanced", server_default="balanced")
    custom_instructions = Column(Text, nullable=True)

    use_active_deck = Column(Boolean, nullable=False, default=True, server_default="true")
    use_all_videos = Column(Boolean, nullable=False, default=True, server_default="true")
    use_documentation = Column(Boolean, nullable=False, default=False, server_default="false")
    documentation_instructions = Column(Text, nullable=True)
    suggestion_instructions = Column(Text, nullable=True)
    auto_suggestions_enabled = Column(Boolean, nullable=False, default=True, server_default="true")

    agent_name = Column(Text, nullable=True)
    company_name = Column(Text, nullable=True)
    contact_email = Column(Text, nullable=True)
    calendar_link = Column(Text, nullable=True)

    pricing_summary = Column(Text, nullable=True)
    pricing_disclosure_status = Column(Text, nullable=True)
    competitor_positioning = Column(Text, nullable=True)
    icp_criteria = Column(Text, nullable=True)
    features = Column(Text, nullable=True)
    use_cases = Column(Text, nullable=True)
    partners = Column(Text, nullable=True)
    clients = Column(Text, nullable=True)
    privacy_compliance = Column(Text, nullable=True)
    company_prompt_body = Column(Text, nullable=True)
    tools_policy_prompt = Column(Text, nullable=True)
    prompt_block_migration_metadata = Column(JSONB, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    sales_agent = relationship("SalesAgent", back_populates="prompt_config")

    def to_dict(self) -> dict:
        return {
            field: getattr(self, field)
            for field in PROMPT_CONFIG_FIELD_NAMES
        }
