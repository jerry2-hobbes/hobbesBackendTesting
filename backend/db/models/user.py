"""
User model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, DateTime
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base

class User(Base):
    """User entity model."""
    
    __tablename__ = "users"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # Schema fields exactly as defined
    firebase_uid = Column(Text, nullable=False, unique=True)
    email = Column(Text, nullable=False, unique=True)
    display_name = Column(Text, nullable=True)
    photo_url = Column(Text, nullable=True)
    timezone = Column(Text, default="America/New_York")
    
    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    
    # Relationships
    organization_memberships = relationship("OrganizationMember", back_populates="user")
    created_organizations = relationship("Organization", back_populates="created_by_user")
    created_walkthroughs = relationship("Walkthrough", back_populates="created_by_user")
    created_knowledge_sources = relationship("KnowledgeSource", back_populates="user")
    sent_invitations = relationship("OrganizationInvitation", back_populates="invited_by_user")
    demo_recording_sessions = relationship("DemoRecordingSession", back_populates="created_by_user")
    sessions = relationship("UserSession", back_populates="user", cascade="all, delete-orphan")
    login_attempts = relationship("LoginAttempt", back_populates="user", cascade="all, delete-orphan")
    account_lockouts = relationship("AccountLockout", back_populates="user", cascade="all, delete-orphan")
    
    def __repr__(self):
        return f"<User(id={self.id}, email='{self.email}')>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "firebase_uid": self.firebase_uid,
            "email": self.email,
            "display_name": self.display_name,
            "photo_url": self.photo_url,
            "timezone": self.timezone,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None
        }
