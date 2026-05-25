"""
Sales agent voice revision audit model.
"""

from sqlalchemy import Column, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .base import Base


class SalesAgentVoiceRevision(Base):
    """Immutable audit snapshot of a sales agent's voice settings."""

    __tablename__ = "sales_agent_voice_revisions"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    sales_agent_id = Column(UUID(as_uuid=True), ForeignKey("sales_agents.id", ondelete="CASCADE"), nullable=False)
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    changed_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    voice_settings = Column(JSONB, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    sales_agent = relationship("SalesAgent")
    organization = relationship("Organization")
    changed_by = relationship("User")
