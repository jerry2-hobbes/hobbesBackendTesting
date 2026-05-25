"""
Organization Documentation Source model for PostgreSQL database.
"""

from sqlalchemy import Column, Text, DateTime, ForeignKey, Boolean, Integer
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class OrganizationDocumentationSource(Base):
    """Documentation source for organizations."""

    __tablename__ = "organization_documentation_sources"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False
    )

    base_url = Column(Text, nullable=False)
    source_name = Column(Text, nullable=False)

    last_crawled_at = Column(DateTime(timezone=True), nullable=True)
    crawl_status = Column(Text, nullable=False, default="pending")
    total_pages_crawled = Column(Integer, default=0)
    crawl_error_message = Column(Text, nullable=True)

    is_active = Column(Boolean, default=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    organization = relationship("Organization", back_populates="documentation_sources")
    pages = relationship(
        "DocumentationPage",
        back_populates="documentation_source",
        cascade="all, delete-orphan"
    )

    def __repr__(self):
        return f"<OrganizationDocumentationSource(id={self.id}, source_name='{self.source_name}')>"
