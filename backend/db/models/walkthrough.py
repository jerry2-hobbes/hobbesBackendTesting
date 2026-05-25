"""
Walkthrough model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, ForeignKey, DateTime
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base

class Walkthrough(Base):
    """Walkthrough entity model."""
    
    __tablename__ = "walkthroughs"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # Schema fields exactly as defined
    legacy_firestore_id = Column(String, nullable=False, unique=True)
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True)
    created_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    title = Column(String(500), nullable=False)
    description = Column(Text, nullable=True)
    context = Column(Text, nullable=True)  # Large text field containing extracted content
    file_name = Column(String, nullable=True)
    video_url = Column(String(1000), nullable=True)
    video_storage_path = Column(String, nullable=True)
    status = Column(String(50), default="pending", nullable=True)  # pending, processing, completed, failed
    
    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    
    # Relationships
    organization = relationship("Organization", back_populates="walkthroughs")
    created_by_user = relationship("User", back_populates="created_walkthroughs")

    def __repr__(self):
        return f"<Walkthrough(id={self.id}, title='{self.title}', status='{self.status}')>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "legacy_firestore_id": self.legacy_firestore_id,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "created_by_user_id": str(self.created_by_user_id) if self.created_by_user_id else None,
            "title": self.title,
            "description": self.description,
            "context": self.context,
            "file_name": self.file_name,
            "video_url": self.video_url,
            "video_storage_path": self.video_storage_path,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None
        }
