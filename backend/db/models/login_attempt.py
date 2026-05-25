"""
Login attempt model for tracking failed login attempts and account lockouts.
"""

from sqlalchemy import Column, Text, DateTime, Boolean, Integer
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from sqlalchemy import ForeignKey
from .base import Base

class LoginAttempt(Base):
    """Login attempt entity model for tracking authentication attempts."""
    
    __tablename__ = "login_attempts"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # Email and user tracking (email is required, user_id is optional for non-existent users)
    email = Column(Text, nullable=False)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    
    # Attempt details
    ip_address = Column(Text, nullable=True)
    user_agent = Column(Text, nullable=True)
    success = Column(Boolean, nullable=False)
    failure_reason = Column(Text, nullable=True)  # e.g., "invalid_password", "account_locked", "invalid_email"
    
    # Timestamps
    attempted_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # Relationships
    user = relationship("User", back_populates="login_attempts")
    
    def __repr__(self):
        return f"<LoginAttempt(id={self.id}, email={self.email}, success={self.success})>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "email": self.email,
            "user_id": str(self.user_id) if self.user_id else None,
            "ip_address": self.ip_address,
            "user_agent": self.user_agent,
            "success": self.success,
            "failure_reason": self.failure_reason,
            "attempted_at": self.attempted_at.isoformat() if self.attempted_at else None
        }


class AccountLockout(Base):
    """Account lockout entity model for tracking locked accounts."""
    
    __tablename__ = "account_lockouts"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # User reference
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    
    # Lockout details
    failed_attempt_count = Column(Integer, nullable=False)
    lockout_reason = Column(Text, default="too_many_failed_attempts")
    ip_address = Column(Text, nullable=True)  # IP that triggered the lockout
    
    # Lockout state
    is_active = Column(Boolean, default=True, nullable=False)
    
    # Timestamps
    locked_at = Column(DateTime(timezone=True), server_default=func.now())
    locked_until = Column(DateTime(timezone=True), nullable=False)
    unlocked_at = Column(DateTime(timezone=True), nullable=True)
    
    # Relationships
    user = relationship("User", back_populates="account_lockouts")
    
    def __repr__(self):
        return f"<AccountLockout(id={self.id}, user_id={self.user_id}, active={self.is_active})>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "user_id": str(self.user_id) if self.user_id else None,
            "failed_attempt_count": self.failed_attempt_count,
            "lockout_reason": self.lockout_reason,
            "ip_address": self.ip_address,
            "is_active": self.is_active,
            "locked_at": self.locked_at.isoformat() if self.locked_at else None,
            "locked_until": self.locked_until.isoformat() if self.locked_until else None,
            "unlocked_at": self.unlocked_at.isoformat() if self.unlocked_at else None
        }