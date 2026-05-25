"""
Organization Scraped URL model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, Integer, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base

class OrganizationScrapedUrl(Base):
    """Organization Scraped URL entity model."""
    
    __tablename__ = "organization_scraped_urls"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # Schema fields exactly as defined
    scraping_metadata_id = Column(UUID(as_uuid=True), ForeignKey("organization_scraping_metadata.id", ondelete="CASCADE"), nullable=False)
    url = Column(Text, nullable=False)
    display_order = Column(Integer, nullable=True)
    
    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # Relationships
    scraping_metadata = relationship("OrganizationScrapingMetadata", back_populates="scraped_urls")
    
    def __repr__(self):
        return f"<OrganizationScrapedUrl(id={self.id}, url='{self.url[:50]}...')>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "scraping_metadata_id": str(self.scraping_metadata_id) if self.scraping_metadata_id else None,
            "url": self.url,
            "display_order": self.display_order,
            "created_at": self.created_at.isoformat() if self.created_at else None
        }
