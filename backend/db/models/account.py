"""
Account model for PostgreSQL database.

Org-scoped account-level aggregation of People grouped by registrable email
domain. See migration `20260430000000_create_accounts.sql`.
"""

from sqlalchemy import BigInteger, Column, Integer, Text, DateTime, ForeignKey, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
from .base import Base


class Account(Base):
    """One row per (organization_id, account_domain)."""

    __tablename__ = "accounts"
    __table_args__ = (UniqueConstraint("organization_id", "account_domain", name="accounts_org_domain_unique"),)

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )

    # Domain identity
    account_domain = Column(Text, nullable=False)
    company_name = Column(Text, nullable=True)

    # Enrichment lifecycle
    enrichment_status = Column(Text, nullable=False, default="pending")

    # Denormalized aggregates (recomputed on upsert_after_session)
    total_users = Column(Integer, nullable=False, default=0)
    total_sessions = Column(Integer, nullable=False, default=0)
    booked_sessions = Column(Integer, nullable=False, default=0)
    total_time_spent_seconds = Column(BigInteger, nullable=False, default=0)
    high_intent_users = Column(Integer, nullable=False, default=0)
    qualified_users = Column(Integer, nullable=False, default=0)
    last_seen_at = Column(DateTime(timezone=True), nullable=True)

    # LLM rolling summary
    summary_markdown = Column(Text, nullable=True)

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    def __repr__(self) -> str:
        return (
            f"<Account(id={self.id}, org={self.organization_id}, "
            f"domain={self.account_domain!r}, users={self.total_users})>"
        )

    def to_dict(self) -> dict:
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "account_domain": self.account_domain,
            "company_name": self.company_name,
            "enrichment_status": self.enrichment_status,
            "total_users": self.total_users or 0,
            "total_sessions": self.total_sessions or 0,
            "booked_sessions": self.booked_sessions or 0,
            "total_time_spent_seconds": int(self.total_time_spent_seconds or 0),
            "high_intent_users": self.high_intent_users or 0,
            "qualified_users": self.qualified_users or 0,
            "last_seen_at": self.last_seen_at.isoformat() if self.last_seen_at else None,
            "summary_markdown": self.summary_markdown,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
