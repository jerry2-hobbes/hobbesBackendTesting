"""
Security service for session management and account lockout functionality.
"""

import os
import hashlib
from typing import Optional, Dict, Any, List
from datetime import datetime, timedelta, timezone
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession
from db.repositories.user_session_repository import UserSessionRepository
from db.repositories.login_attempt_repository import LoginAttemptRepository, AccountLockoutRepository
from .repositories import UserRepository


def _get_int_env(name: str, default: int) -> int:
    """Return an int env var value with a safe default fallback."""
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return default


class SecurityService:
    """Service for security-related operations."""
    
    def __init__(self, session: AsyncSession):
        self.session = session
        self.user_repo = UserRepository(session)
        self.session_repo = UserSessionRepository(session)
        self.login_attempt_repo = LoginAttemptRepository(session)
        self.lockout_repo = AccountLockoutRepository(session)
        
        # Security configuration from environment variables
        self.session_expiry_hours = _get_int_env("SESSION_EXPIRY_HOURS", 24)
        self.max_failed_attempts = _get_int_env("MAX_FAILED_ATTEMPTS", 5)
        self.lockout_duration_hours = _get_int_env("LOCKOUT_DURATION_HOURS", 1)
        self.failed_attempt_window_minutes = _get_int_env("FAILED_ATTEMPT_WINDOW_MINUTES", 60)
    
    def _hash_token(self, token: str) -> str:
        """Hash a token for secure storage."""
        return hashlib.sha256(token.encode()).hexdigest()
    
    async def create_session(self, user_id: UUID, token: str, ip_address: Optional[str] = None, user_agent: Optional[str] = None) -> Dict[str, Any]:
        """Create a new user session."""
        # Clean up existing sessions from the same IP for this user
        # if ip_address:
        #    revoked_count = await self.revoke_user_sessions_by_ip(user_id, ip_address)
        
        hashed_token = self._hash_token(token)
        expires_at = datetime.now(timezone.utc) + timedelta(hours=self.session_expiry_hours)
        
        session = await self.session_repo.create_session(
            user_id=user_id,
            session_token=hashed_token,
            expires_at=expires_at,
            ip_address=ip_address,
            user_agent=user_agent
        )
        
        return {
            "session_id": str(session.id),
            "expires_at": expires_at,
            "created_at": session.created_at
        }
    
    async def validate_session(self, token: str) -> Optional[Dict[str, Any]]:
        """Validate a session token and return session info."""
        hashed_token = self._hash_token(token)
        session = await self.session_repo.get_session_by_token(hashed_token)
        
        if not session:
            return None
        
        # Check if session is expired
        if session.expires_at <= datetime.now(timezone.utc):
            await self.session_repo.revoke_session(hashed_token)
            return None
        
        # Update last activity
        await self.session_repo.update_last_activity(hashed_token)
        
        return {
            "session_id": str(session.id),
            "user_id": str(session.user_id),
            "created_at": session.created_at,
            "last_activity": session.last_activity,
            "expires_at": session.expires_at
        }
    
    async def revoke_session(self, token: str) -> bool:
        """Revoke a specific session."""
        hashed_token = self._hash_token(token)
        return await self.session_repo.revoke_session(hashed_token)
    
    async def revoke_all_user_sessions(self, user_id: UUID) -> int:
        """Revoke all sessions for a user."""
        return await self.session_repo.revoke_all_user_sessions(user_id)
    
    async def revoke_user_sessions_by_ip(self, user_id: UUID, ip_address: Optional[str]) -> int:
        """Revoke all sessions for a user from a specific IP address."""
        return await self.session_repo.revoke_user_sessions_by_ip(user_id, ip_address)
    
    async def get_user_sessions(self, user_id: UUID) -> List[Dict[str, Any]]:
        """Get active sessions for a user."""
        sessions = await self.session_repo.get_active_sessions_for_user(user_id)
        return [
            {
                "session_id": str(session.id),
                "ip_address": session.ip_address,
                "user_agent": session.user_agent,
                "created_at": session.created_at,
                "last_activity": session.last_activity,
                "expires_at": session.expires_at
            }
            for session in sessions
        ]
    
    async def record_login_attempt(self, email: str, success: bool, ip_address: Optional[str] = None, user_agent: Optional[str] = None, failure_reason: Optional[str] = None) -> Dict[str, Any]:
        """Record a login attempt and check for account lockout."""
        # Get user if exists
        user = await self.user_repo.get_by_email(email)
        user_id = user.id if user else None
        
        # Record the attempt
        attempt = await self.login_attempt_repo.record_attempt(
            email=email,
            user_id=user_id,
            success=success,
            ip_address=ip_address,
            user_agent=user_agent,
            failure_reason=failure_reason
        )
        
        result = {
            "attempt_id": str(attempt.id),
            "success": success,
            "account_locked": False,
            "lockout_until": None
        }
        
        # If login failed and user exists, check for lockout
        if not success and user_id:
            failed_count = await self.login_attempt_repo.count_failed_attempts(
                email, 
                self.failed_attempt_window_minutes
            )
            
            if failed_count >= self.max_failed_attempts:
                # Clean up any expired lockouts for this user first
                await self.cleanup_expired_lockouts_for_user(user_id)
                
                # Check if already locked (after cleanup)
                existing_lockout = await self.lockout_repo.get_active_lockout(user_id)
                if not existing_lockout:
                    # Create new lockout
                    lockout = await self.lockout_repo.create_lockout(
                        user_id=user_id,
                        failed_attempt_count=failed_count,
                        lockout_duration_hours=self.lockout_duration_hours,
                        ip_address=ip_address
                    )
                    
                    # Revoke all user sessions
                    await self.revoke_all_user_sessions(user_id)
                    
                    result["account_locked"] = True
                    result["lockout_until"] = lockout.locked_until
        
        return result
    
    async def check_account_lockout(self, user_id: UUID) -> Optional[Dict[str, Any]]:
        """Check if an account is locked."""
        lockout = await self.lockout_repo.get_active_lockout(user_id)
        if not lockout:
            return None
        
        return {
            "locked": True,
            "locked_at": lockout.locked_at,
            "locked_until": lockout.locked_until,
            "failed_attempt_count": lockout.failed_attempt_count,
            "lockout_reason": lockout.lockout_reason
        }
    
    async def unlock_account(self, user_id: UUID) -> bool:
        """Manually unlock an account (admin action)."""
        return await self.lockout_repo.unlock_account(user_id)
    
    async def get_login_attempts(self, user_id: UUID, limit: int = 50) -> List[Dict[str, Any]]:
        """Get login attempts for a user."""
        attempts = await self.login_attempt_repo.get_attempts_for_user(user_id, limit)
        return [
            {
                "attempt_id": str(attempt.id),
                "email": attempt.email,
                "success": attempt.success,
                "ip_address": attempt.ip_address,
                "user_agent": attempt.user_agent,
                "failure_reason": attempt.failure_reason,
                "attempted_at": attempt.attempted_at
            }
            for attempt in attempts
        ]
    
    async def get_lockout_history(self, user_id: UUID, limit: int = 10) -> List[Dict[str, Any]]:
        """Get lockout history for a user."""
        lockouts = await self.lockout_repo.get_lockout_history(user_id, limit)
        return [
            {
                "lockout_id": str(lockout.id),
                "failed_attempt_count": lockout.failed_attempt_count,
                "lockout_reason": lockout.lockout_reason,
                "ip_address": lockout.ip_address,
                "is_active": lockout.is_active,
                "locked_at": lockout.locked_at,
                "locked_until": lockout.locked_until,
                "unlocked_at": lockout.unlocked_at
            }
            for lockout in lockouts
        ]
    
    async def cleanup_expired_sessions(self) -> int:
        """Clean up expired sessions."""
        return await self.session_repo.cleanup_expired_sessions()
    
    async def cleanup_expired_lockouts(self) -> int:
        """Clean up expired lockouts."""
        return await self.lockout_repo.cleanup_expired_lockouts()
    
    async def cleanup_expired_lockouts_for_user(self, user_id: UUID) -> int:
        """Clean up expired lockouts for a specific user."""
        return await self.lockout_repo.cleanup_expired_lockouts_for_user(user_id)
    
    async def cleanup_old_data(self, days_old: int = 90) -> Dict[str, int]:
        """Clean up old security data."""
        sessions_deleted = await self.session_repo.delete_old_sessions(days_old)
        attempts_deleted = await self.login_attempt_repo.cleanup_old_attempts(days_old)
        lockouts_deleted = await self.lockout_repo.delete_old_lockouts(days_old * 2)  # Keep lockouts longer
        
        return {
            "sessions_deleted": sessions_deleted,
            "attempts_deleted": attempts_deleted,
            "lockouts_deleted": lockouts_deleted
        }
    
    async def extend_session(self, token: str, additional_hours: int = None) -> bool:
        """Extend a session's expiry time."""
        if additional_hours is None:
            additional_hours = self.session_expiry_hours
        
        hashed_token = self._hash_token(token)
        session = await self.session_repo.get_session_by_token(hashed_token)
        
        if not session:
            return False
        
        new_expiry = datetime.now(timezone.utc) + timedelta(hours=additional_hours)
        return await self.session_repo.update(str(session.id), {"expires_at": new_expiry})
    
    async def get_security_stats(self, user_id: Optional[UUID] = None) -> Dict[str, Any]:
        """Get security statistics."""
        if user_id:
            active_sessions = len(await self.session_repo.get_active_sessions_for_user(user_id))
            session_count = await self.session_repo.get_session_count_for_user(user_id)
            is_locked = await self.lockout_repo.is_account_locked(user_id)
            
            return {
                "user_id": str(user_id),
                "active_sessions": active_sessions,
                "total_sessions": session_count,
                "account_locked": is_locked
            }
        else:
            # Global stats would require additional queries
            return {
                "message": "Global security stats not implemented yet"
            }
