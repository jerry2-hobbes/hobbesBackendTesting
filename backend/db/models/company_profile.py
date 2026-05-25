"""
Company Profile model for PostgreSQL database.
"""

from sqlalchemy import Column, Text, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base

class CompanyProfile(Base):
    """Company Profile entity model."""
    
    __tablename__ = "company_profiles"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # Schema fields exactly as defined
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    company_name = Column(Text, nullable=False)
    product = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    tone_guide = Column(Text, nullable=True)
    help_center_url = Column(Text, nullable=True)
    
    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # Relationships
    organization = relationship("Organization", back_populates="company_profile")
    key_features = relationship("CompanyKeyFeature", back_populates="company_profile")
    
    def __repr__(self):
        return f"<CompanyProfile(id={self.id}, company_name='{self.company_name}')>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "company_name": self.company_name,
            "product": self.product,
            "summary": self.summary,
            "tone_guide": self.tone_guide,
            "help_center_url": self.help_center_url,
            "created_at": self.created_at.isoformat() if self.created_at else None
        }
