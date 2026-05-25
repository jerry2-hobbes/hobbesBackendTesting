"""
Slack integration model for storing workspace OAuth tokens and notification configuration.
"""

from sqlalchemy import Column, String, Text, Boolean, ForeignKey, DateTime
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from datetime import datetime, timezone
import uuid

from .base import Base


class SlackIntegration(Base):
    """
    Stores Slack workspace integration settings per organization.

    Each organization can have one Slack workspace integration.
    Stores OAuth tokens and notification preferences.
    """
    __tablename__ = "slack_integrations"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True
    )

    # Slack workspace info
    slack_team_id = Column(String(50), nullable=False, index=True)  # T01234567
    slack_team_name = Column(Text, nullable=True)  # "Acme Corp"

    # OAuth tokens (bot token for API calls)
    bot_token = Column(Text, nullable=False)  # xoxb-... (encrypted at rest by DB)
    bot_user_id = Column(String(50), nullable=True)  # U01234567 (bot's user ID)

    # Channel for @mention queries (which channel triggers org-specific queries)
    mention_channel_id = Column(String(50), nullable=True, index=True)  # C01234567
    mention_channel_name = Column(Text, nullable=True)  # #acme-support

    # Channel for notifications
    notification_channel_id = Column(String(50), nullable=True)  # C01234567
    notification_channel_name = Column(Text, nullable=True)  # #sales-alerts

    # Notification triggers (configurable per org)
    notify_on_qualified = Column(Boolean, default=True, nullable=False)
    notify_on_booked = Column(Boolean, default=True, nullable=False)
    notify_on_high_intent = Column(Boolean, default=False, nullable=False)
    notify_on_all_calls = Column(Boolean, default=False, nullable=False)
    notify_on_active_session = Column(Boolean, default=False, nullable=False)

    # Digest configuration
    digest_enabled = Column(Boolean, default=False, nullable=False)
    digest_frequency = Column(String(20), default="daily", nullable=False)  # 'daily' | 'weekly'
    digest_channel_id = Column(String(50), nullable=True)
    digest_channel_name = Column(Text, nullable=True)
    digest_time_utc = Column(String(5), default="09:00", nullable=False)  # HH:MM in UTC
    digest_day_of_week = Column(String(10), nullable=True)  # 'monday' for weekly digests

    # Metadata
    installed_by_user_id = Column(UUID(as_uuid=True), nullable=True)  # Who installed the app
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    # Relationships
    organization = relationship("Organization", back_populates="slack_integration")

    def to_dict(self) -> dict:
        """Convert to dictionary for API responses (excludes sensitive tokens)."""
        return {
            "id": str(self.id),
            "organization_id": str(self.organization_id),
            "slack_team_id": self.slack_team_id,
            "slack_team_name": self.slack_team_name,
            "bot_user_id": self.bot_user_id,
            "mention_channel_id": self.mention_channel_id,
            "mention_channel_name": self.mention_channel_name,
            "notification_channel_id": self.notification_channel_id,
            "notification_channel_name": self.notification_channel_name,
            "notify_on_qualified": self.notify_on_qualified,
            "notify_on_booked": self.notify_on_booked,
            "notify_on_high_intent": self.notify_on_high_intent,
            "notify_on_all_calls": self.notify_on_all_calls,
            "notify_on_active_session": self.notify_on_active_session,
            "digest_enabled": self.digest_enabled,
            "digest_frequency": self.digest_frequency,
            "digest_channel_id": self.digest_channel_id,
            "digest_channel_name": self.digest_channel_name,
            "digest_time_utc": self.digest_time_utc,
            "digest_day_of_week": self.digest_day_of_week,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    def __repr__(self) -> str:
        return f"<SlackIntegration org={self.organization_id} team={self.slack_team_name}>"
