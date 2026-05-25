"""
Session Diagnostics model for PostgreSQL database.
"""

from sqlalchemy import Column, Text, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from .base import Base


class SessionDiagnostics(Base):
    """Session diagnostics and tracking metadata."""

    __tablename__ = "session_diagnostics"

    session_recording_id = Column(
        UUID(as_uuid=True),
        ForeignKey("session_recordings.id", ondelete="CASCADE"),
        primary_key=True,
        nullable=False,
    )
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )

    # Tracking fields
    utm_source = Column(Text, nullable=True)
    utm_medium = Column(Text, nullable=True)
    utm_campaign = Column(Text, nullable=True)
    utm_term = Column(Text, nullable=True)
    utm_content = Column(Text, nullable=True)
    gclid = Column(Text, nullable=True)
    fbclid = Column(Text, nullable=True)
    msclkid = Column(Text, nullable=True)
    ttclid = Column(Text, nullable=True)
    referrer_url = Column(Text, nullable=True)
    landing_page_url = Column(Text, nullable=True)
    device = Column(Text, nullable=True)
    browser = Column(Text, nullable=True)
    os = Column(Text, nullable=True)
    user_agent = Column(Text, nullable=True)
    geo_country = Column(Text, nullable=True)
    geo_region = Column(Text, nullable=True)
    geo_city = Column(Text, nullable=True)

    # Relationships
    session_recording = relationship("SessionRecording", back_populates="diagnostics")

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "session_recording_id": str(self.session_recording_id) if self.session_recording_id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "utm_source": self.utm_source,
            "utm_medium": self.utm_medium,
            "utm_campaign": self.utm_campaign,
            "utm_term": self.utm_term,
            "utm_content": self.utm_content,
            "gclid": self.gclid,
            "fbclid": self.fbclid,
            "msclkid": self.msclkid,
            "ttclid": self.ttclid,
            "referrer_url": self.referrer_url,
            "landing_page_url": self.landing_page_url,
            "device": self.device,
            "browser": self.browser,
            "os": self.os,
            "user_agent": self.user_agent,
            "geo_country": self.geo_country,
            "geo_region": self.geo_region,
            "geo_city": self.geo_city,
        }
