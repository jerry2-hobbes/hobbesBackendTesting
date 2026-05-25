"""
Organization Knowledge Asset model for PostgreSQL database.

Represents org-level knowledge assets (PDFs, markdown/text files, videos, URLs) managed on the
Background page and selectable when creating training sessions.
"""

from sqlalchemy import Column, Text, DateTime, Integer, ForeignKey
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class OrganizationKnowledgeAsset(Base):
    """Org-level knowledge assets (PDFs, markdown/text files, videos, URLs)."""

    __tablename__ = "organization_knowledge_assets"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Foreign keys
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False
    )
    documentation_source_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organization_documentation_sources.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True
    )

    # Asset type and source
    asset_type = Column(Text, nullable=False)  # 'pdf' | 'markdown' | 'text' | 'video' | 'url'
    title = Column(Text, nullable=True)
    filename = Column(Text, nullable=True)
    storage_path = Column(Text, nullable=True)
    url = Column(Text, nullable=True)
    url_type = Column(Text, nullable=True)  # 'landing_page' | 'documentation' (only for url assets)

    # File metadata
    file_size_bytes = Column(Integer, nullable=True)

    # Summary (auto-generated, then user-editable)
    summary = Column(Text, nullable=True)

    # Processing status
    processing_status = Column(Text, default='pending')  # pending | processing | completed | failed
    processing_error = Column(Text, nullable=True)

    # Extracted data
    extracted_content = Column(JSONB, nullable=True)
    facets = Column(JSONB, nullable=True)

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    processed_at = Column(DateTime(timezone=True), nullable=True)

    # Relationships
    organization = relationship("Organization", back_populates="knowledge_assets")
    documentation_source = relationship("OrganizationDocumentationSource")
    created_by = relationship("User")

    def __repr__(self):
        return f"<OrganizationKnowledgeAsset(id={self.id}, type='{self.asset_type}', status='{self.processing_status}')>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "documentation_source_id": str(self.documentation_source_id) if self.documentation_source_id else None,
            "created_by_user_id": str(self.created_by_user_id) if self.created_by_user_id else None,
            "asset_type": self.asset_type,
            "title": self.title,
            "filename": self.filename,
            "storage_path": self.storage_path,
            "url": self.url,
            "url_type": self.url_type,
            "file_size_bytes": self.file_size_bytes,
            "summary": self.summary,
            "processing_status": self.processing_status,
            "processing_error": self.processing_error,
            "extracted_content": self.extracted_content,
            "facets": self.facets,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "processed_at": self.processed_at.isoformat() if self.processed_at else None,
        }
