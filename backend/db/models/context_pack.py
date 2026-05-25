"""
Context pack model for pre-configured demo link personalization.
"""

from sqlalchemy import Column, Text, DateTime, ForeignKey, Boolean
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .base import Base


class ContextPack(Base):
    """A named bundle of context and pre-filled user info for personalized demo links."""

    __tablename__ = "context_packs"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )

    name = Column(Text, nullable=False)
    context_text = Column(Text, nullable=True)
    prefill_name = Column(Text, nullable=True)
    prefill_email = Column(Text, nullable=True)
    prefill_phone = Column(Text, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True, server_default="true")

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    organization = relationship("Organization")

    def __repr__(self) -> str:
        return f"<ContextPack(id={self.id}, org={self.organization_id}, name='{self.name}')>"
