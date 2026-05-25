"""
People Profile model for PostgreSQL database.
"""

from sqlalchemy import Column, Integer, Text, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
from .base import Base


class PeopleProfile(Base):
    """Person-level aggregated data for the People section."""

    __tablename__ = "people_profiles"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False
    )
    email = Column(Text, nullable=False)
    name = Column(Text, nullable=True)
    phone = Column(Text, nullable=True)
    business = Column(Text, nullable=True)

    # Aggregated metrics
    total_sessions = Column(Integer, nullable=False, default=0)
    last_seen_at = Column(DateTime(timezone=True), nullable=True)
    first_seen_at = Column(DateTime(timezone=True), nullable=True)
    total_time_spent_seconds = Column(Integer, default=0)

    # Attribution
    first_source = Column(Text, nullable=True)
    last_source = Column(Text, nullable=True)
    last_location = Column(Text, nullable=True)

    # Person-level status
    qualification_status = Column(Text, nullable=True)
    updated_qualification_status = Column(Text, nullable=True)
    buying_intent = Column(Text, nullable=True)

    # Accounts feature: registrable domain (tldextract). NULL for free
    # providers (gmail/outlook/etc.) — those people don't roll up to any
    # account. Populated by application code on upsert_after_session.
    account_domain = Column(Text, nullable=True)

    # Accounts feature: per-person rolling LLM summary, regenerated after
    # every new session.
    summary_markdown = Column(Text, nullable=True)

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    def __repr__(self):
        return f"<PeopleProfile(id={self.id}, email='{self.email}', org={self.organization_id})>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "email": self.email,
            "name": self.name,
            "phone": self.phone,
            "business": self.business,
            "total_sessions": self.total_sessions,
            "last_seen_at": self.last_seen_at.isoformat() if self.last_seen_at else None,
            "first_seen_at": self.first_seen_at.isoformat() if self.first_seen_at else None,
            "total_time_spent_seconds": self.total_time_spent_seconds,
            "first_source": self.first_source,
            "last_source": self.last_source,
            "last_location": self.last_location,
            "qualification_status": self.qualification_status,
            "updated_qualification_status": self.updated_qualification_status,
            "buying_intent": self.buying_intent,
            "account_domain": self.account_domain,
            "summary_markdown": self.summary_markdown,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
