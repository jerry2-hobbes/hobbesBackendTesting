"""
Organization Scraping Metadata model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, Integer, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base

class OrganizationScrapingMetadata(Base):
    """Organization Scraping Metadata entity model."""
    
    __tablename__ = "organization_scraping_metadata"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # Schema fields exactly as defined
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    scraped_at = Column(DateTime(timezone=True), nullable=True)
    total_pages_scraped = Column(Integer, nullable=True)
    
    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # Relationships
    organization = relationship("Organization", back_populates="scraping_metadata")
    scraped_urls = relationship("OrganizationScrapedUrl", back_populates="scraping_metadata")
    
    def __repr__(self):
        return f"<OrganizationScrapingMetadata(id={self.id}, organization_id={self.organization_id})>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "scraped_at": self.scraped_at.isoformat() if self.scraped_at else None,
            "total_pages_scraped": self.total_pages_scraped,
            "created_at": self.created_at.isoformat() if self.created_at else None
        }
