"""
Company Key Feature model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, Integer, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base

class CompanyKeyFeature(Base):
    """Company Key Feature entity model."""
    
    __tablename__ = "company_key_features"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # Schema fields exactly as defined
    company_profile_id = Column(UUID(as_uuid=True), ForeignKey("company_profiles.id"), nullable=False)
    feature_text = Column(Text, nullable=False)
    display_order = Column(Integer, nullable=False)
    
    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # Relationships
    company_profile = relationship("CompanyProfile", back_populates="key_features")
    
    def __repr__(self):
        return f"<CompanyKeyFeature(id={self.id}, feature_text='{self.feature_text[:50]}...')>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "company_profile_id": str(self.company_profile_id) if self.company_profile_id else None,
            "feature_text": self.feature_text,
            "display_order": self.display_order,
            "created_at": self.created_at.isoformat() if self.created_at else None
        }
