"""
Custom domain model for organization-level demo hostnames.
"""

from sqlalchemy import Column, DateTime, ForeignKey, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .base import Base


class CustomDomain(Base):
    """Customer-owned hostname mapped to an organization demo."""

    __tablename__ = "custom_domains"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    domain = Column(Text, nullable=False, unique=True)
    cloudflare_hostname_id = Column(Text, nullable=True, unique=True)
    status = Column(Text, nullable=False, server_default="pending")
    cloudflare_status = Column(Text, nullable=True)
    failure_reason = Column(Text, nullable=True)
    last_checked_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    organization = relationship("Organization", back_populates="custom_domain")

    def to_dict(self) -> dict:
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "domain": self.domain,
            "cloudflare_hostname_id": self.cloudflare_hostname_id,
            "status": self.status,
            "cloudflare_status": self.cloudflare_status,
            "failure_reason": self.failure_reason,
            "last_checked_at": self.last_checked_at.isoformat() if self.last_checked_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
