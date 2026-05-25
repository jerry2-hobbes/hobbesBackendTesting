"""
Organization Invitation model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base

class OrganizationInvitation(Base):
    """Organization Invitation entity model."""
    
    __tablename__ = "organization_invitations"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # Schema fields exactly as defined
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    email = Column(Text, nullable=False)
    role = Column(Text, nullable=False)  # admin, member, viewer
    status = Column(Text, default="pending")  # pending, accepted, rejected, expired
    token = Column(Text, nullable=True)  # invitation token for email links
    invited_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    invited_at = Column(DateTime(timezone=True), server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=True)
    accepted_at = Column(DateTime(timezone=True), nullable=True)
    
    # Relationships
    organization = relationship("Organization", back_populates="invitations")
    invited_by_user = relationship("User", back_populates="sent_invitations")
    
    def __repr__(self):
        return f"<OrganizationInvitation(id={self.id}, email='{self.email}', status='{self.status}')>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "email": self.email,
            "role": self.role,
            "status": self.status,
            "token": self.token,
            "invited_by": str(self.invited_by) if self.invited_by else None,
            "invited_at": self.invited_at.isoformat() if self.invited_at else None,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "accepted_at": self.accepted_at.isoformat() if self.accepted_at else None,
        }
