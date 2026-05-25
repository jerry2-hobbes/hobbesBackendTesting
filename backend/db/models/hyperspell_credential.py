"""
Hyperspell Credential model for PostgreSQL database.
"""

from sqlalchemy import Column, Text, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID, JSON
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class HyperspellCredential(Base):
    """Hyperspell Credential entity model."""
    
    __tablename__ = "hyperspell_credentials"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # Foreign key to organization
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, unique=True)
    
    # Hyperspell credentials
    user_token = Column(Text, nullable=False)
    token_expires_at = Column(DateTime(timezone=True), nullable=True)
    weights = Column(JSON, nullable=True)  # JSON object storing knowledge source weights
    
    # Metadata
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    
    # Relationships
    organization = relationship("Organization", back_populates="hyperspell_credential")
    
    def __repr__(self):
        return f"<HyperspellCredential(id={self.id}, organization_id='{self.organization_id}')>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "user_token": self.user_token,
            "token_expires_at": self.token_expires_at.isoformat() if self.token_expires_at else None,
            "weights": self.weights,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
