"""
Documentation Page model for PostgreSQL database.
"""

from sqlalchemy import Column, Text, DateTime, ForeignKey, Integer
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class DocumentationPage(Base):
    """Documentation page with full content from Exa."""

    __tablename__ = "documentation_pages"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    documentation_source_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organization_documentation_sources.id", ondelete="CASCADE"),
        nullable=False
    )

    url = Column(Text, nullable=False)
    path = Column(Text, nullable=False)

    title = Column(Text, nullable=False)
    description = Column(Text, nullable=True)
    category = Column(Text, nullable=True)

    content = Column(Text, nullable=True)

    word_count = Column(Integer, nullable=True)

    last_crawled_at = Column(DateTime(timezone=True), nullable=True)
    crawl_checksum = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    documentation_source = relationship("OrganizationDocumentationSource", back_populates="pages")

    def __repr__(self):
        return f"<DocumentationPage(id={self.id}, title='{self.title}', path='{self.path}')>"
