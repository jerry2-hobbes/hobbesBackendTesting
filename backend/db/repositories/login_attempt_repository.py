"""
Repository for login attempt and account lockout operations.
"""

from typing import Optional, List, Dict, Any
from datetime import datetime, timedelta, timezone
from uuid import UUID
from sqlalchemy import select, update, delete, and_, text, func
from sqlalchemy.ext.asyncio import AsyncSession
from ..models.login_attempt import LoginAttempt, AccountLockout
from .base_repository import BaseRepository


class LoginAttemptRepository(BaseRepository[LoginAttempt]):
    """Repository for login attempt operations."""
    
    def __init__(self, session: AsyncSession):
        super().__init__(session, LoginAttempt)
    
    async def record_attempt(self, email: str, user_id: Optional[UUID], success: bool, ip_address: Optional[str] = None, user_agent: Optional[str] = None, failure_reason: Optional[str] = None) -> LoginAttempt:
        """Record a login attempt."""
        attempt_data = {
            "email": email.lower(),
            "user_id": user_id,
            "success": success,
            "ip_address": ip_address,
            "user_agent": user_agent,
            "failure_reason": failure_reason
        }
        return await self.create(attempt_data)
    
    async def get_recent_failed_attempts(self, email: str, minutes: int = 60) -> List[LoginAttempt]:
        """Get recent failed attempts for an email within the specified time window."""
        cutoff_time = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        stmt = select(LoginAttempt).where(
            and_(
                LoginAttempt.email == email.lower(),
                LoginAttempt.success == False,
                LoginAttempt.attempted_at >= cutoff_time
            )
        ).order_by(LoginAttempt.attempted_at.desc())
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
    
    async def count_failed_attempts(self, email: str, minutes: int = 60) -> int:
        """Count failed attempts for an email within the specified time window."""
        cutoff_time = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        stmt = select(func.count(LoginAttempt.id)).where(
            and_(
                LoginAttempt.email == email.lower(),
                LoginAttempt.success == False,
                LoginAttempt.attempted_at >= cutoff_time
            )
        )
        result = await self.session.execute(stmt)
        return result.scalar() or 0
    
    async def get_attempts_for_user(self, user_id: UUID, limit: int = 50) -> List[LoginAttempt]:
        """Get login attempts for a user."""
        stmt = select(LoginAttempt).where(
            LoginAttempt.user_id == user_id
        ).order_by(LoginAttempt.attempted_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
    
    async def cleanup_old_attempts(self, days_old: int = 90) -> int:
        """Clean up old login attempts."""
        cutoff_date = datetime.now(timezone.utc) - timedelta(days=days_old)
        stmt = delete(LoginAttempt).where(
            LoginAttempt.attempted_at < cutoff_date
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount


class AccountLockoutRepository(BaseRepository[AccountLockout]):
    """Repository for account lockout operations."""
    
    def __init__(self, session: AsyncSession):
        super().__init__(session, AccountLockout)
    
    async def create_lockout(self, user_id: UUID, failed_attempt_count: int, lockout_duration_hours: int, ip_address: Optional[str] = None) -> AccountLockout:
        """Create a new account lockout."""
        locked_until = datetime.now(timezone.utc) + timedelta(hours=lockout_duration_hours)
        lockout_data = {
            "user_id": user_id,
            "failed_attempt_count": failed_attempt_count,
            "lockout_reason": "too_many_failed_attempts",
            "ip_address": ip_address,
            "is_active": True,
            "locked_until": locked_until
        }
        return await self.create(lockout_data)
    
    async def get_active_lockout(self, user_id: UUID) -> Optional[AccountLockout]:
        """Get active lockout for a user."""
        stmt = select(AccountLockout).where(
            and_(
                AccountLockout.user_id == user_id,
                AccountLockout.is_active == True,
                AccountLockout.locked_until > datetime.now(timezone.utc)
            )
        ).order_by(AccountLockout.locked_at.desc())
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
    
    async def is_account_locked(self, user_id: UUID) -> bool:
        """Check if an account is currently locked."""
        lockout = await self.get_active_lockout(user_id)
        return lockout is not None
    
    async def unlock_account(self, user_id: UUID) -> bool:
        """Manually unlock an account (admin action)."""
        stmt = update(AccountLockout).where(
            and_(
                AccountLockout.user_id == user_id,
                AccountLockout.is_active == True
            )
        ).values(
            is_active=False,
            unlocked_at=datetime.now(timezone.utc)
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount > 0
    
    async def cleanup_expired_lockouts(self) -> int:
        """Clean up expired lockouts."""
        stmt = update(AccountLockout).where(
            and_(
                AccountLockout.locked_until < datetime.now(timezone.utc),
                AccountLockout.is_active == True
            )
        ).values(
            is_active=False,
            unlocked_at=datetime.now(timezone.utc)
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount
    
    async def cleanup_expired_lockouts_for_user(self, user_id: UUID) -> int:
        """Clean up expired lockouts for a specific user."""
        stmt = update(AccountLockout).where(
            and_(
                AccountLockout.user_id == user_id,
                AccountLockout.locked_until < datetime.now(timezone.utc),
                AccountLockout.is_active == True
            )
        ).values(
            is_active=False,
            unlocked_at=datetime.now(timezone.utc)
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount
    
    async def get_lockout_history(self, user_id: UUID, limit: int = 10) -> List[AccountLockout]:
        """Get lockout history for a user."""
        stmt = select(AccountLockout).where(
            AccountLockout.user_id == user_id
        ).order_by(AccountLockout.locked_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
    
    async def delete_old_lockouts(self, days_old: int = 180) -> int:
        """Delete old lockout records."""
        cutoff_date = datetime.now(timezone.utc) - timedelta(days=days_old)
        stmt = delete(AccountLockout).where(
            AccountLockout.locked_at < cutoff_date
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount