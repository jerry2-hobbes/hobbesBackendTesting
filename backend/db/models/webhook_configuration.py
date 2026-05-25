"""
Webhook configuration model for storing per-organization webhook endpoints and filters.
"""

from sqlalchemy import Column, String, Text, Boolean, ForeignKey, DateTime
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from datetime import datetime, timezone
import uuid

from .base import Base


class WebhookConfiguration(Base):
    """
    Stores webhook endpoint configurations per organization.

    Each organization can have multiple webhook configurations,
    each with its own URL, signing secret, and notification filters.
    """
    __tablename__ = "webhook_configurations"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )

    name = Column(Text, nullable=True)  # e.g. "CRM Sync", "Zapier Lead Alert"
    url = Column(Text, nullable=False)  # Webhook endpoint URL
    secret = Column(Text, nullable=True)  # HMAC-SHA256 signing secret
    enabled = Column(Boolean, default=True, nullable=False)

    # Notification filters (OR logic — fires if ANY enabled filter matches)
    notify_on_active_session = Column(Boolean, default=True, nullable=False)
    notify_on_booked = Column(Boolean, default=True, nullable=False)
    notify_on_qualified = Column(Boolean, default=True, nullable=False)

    # Timestamps
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    # Relationships
    organization = relationship("Organization")

    def to_dict(self) -> dict:
        """Convert to dictionary for API responses (excludes secret)."""
        return {
            "id": str(self.id),
            "organization_id": str(self.organization_id),
            "name": self.name,
            "url": self.url,
            "enabled": self.enabled,
            "notify_on_active_session": self.notify_on_active_session,
            "notify_on_booked": self.notify_on_booked,
            "notify_on_qualified": self.notify_on_qualified,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    def __repr__(self) -> str:
        return f"<WebhookConfiguration org={self.organization_id} name={self.name} url={self.url}>"
