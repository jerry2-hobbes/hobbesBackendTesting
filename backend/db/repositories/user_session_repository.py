"""
Repository for user session operations.
"""

from typing import Optional, List, Dict, Any
from datetime import datetime, timedelta, timezone
from uuid import UUID
from sqlalchemy import select, update, delete, and_, text
from sqlalchemy.ext.asyncio import AsyncSession
from ..models.user_session import UserSession
from .base_repository import BaseRepository


class UserSessionRepository(BaseRepository[UserSession]):
    """Repository for user session operations."""
    
    def __init__(self, session: AsyncSession):
        super().__init__(session, UserSession)
    
    async def create_session(self, user_id: UUID, session_token: str, expires_at: datetime, ip_address: Optional[str] = None, user_agent: Optional[str] = None) -> UserSession:
        """Create a new user session."""
        session_data = {
            "user_id": user_id,
            "session_token": session_token,
            "expires_at": expires_at,
            "ip_address": ip_address,
            "user_agent": user_agent,
            "is_active": True
        }
        return await self.create(session_data)
    
    async def get_session_by_token(self, session_token: str) -> Optional[UserSession]:
        """Get session by token."""
        stmt = select(UserSession).where(
            and_(
                UserSession.session_token == session_token,
                UserSession.is_active == True
            )
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
    
    async def get_active_sessions_for_user(self, user_id: UUID) -> List[UserSession]:
        """Get all active sessions for a user."""
        stmt = select(UserSession).where(
            and_(
                UserSession.user_id == user_id,
                UserSession.is_active == True,
                UserSession.expires_at > datetime.now(timezone.utc)
            )
        ).order_by(UserSession.last_activity.desc())
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
    
    async def update_last_activity(self, session_token: str) -> bool:
        """Update last activity timestamp for a session."""
        stmt = update(UserSession).where(
            UserSession.session_token == session_token
        ).values(
            last_activity=datetime.now(timezone.utc)
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount > 0
    
    async def revoke_session(self, session_token: str) -> bool:
        """Revoke a session."""
        stmt = update(UserSession).where(
            UserSession.session_token == session_token
        ).values(
            is_active=False,
            revoked_at=datetime.now(timezone.utc)
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount > 0
    
    async def revoke_all_user_sessions(self, user_id: UUID) -> int:
        """Revoke all sessions for a user."""
        stmt = update(UserSession).where(
            and_(
                UserSession.user_id == user_id,
                UserSession.is_active == True
            )
        ).values(
            is_active=False,
            revoked_at=datetime.now(timezone.utc)
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount
    
    async def cleanup_expired_sessions(self) -> int:
        """Clean up expired sessions."""
        stmt = update(UserSession).where(
            and_(
                UserSession.expires_at < datetime.now(timezone.utc),
                UserSession.is_active == True
            )
        ).values(
            is_active=False,
            revoked_at=datetime.now(timezone.utc)
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount
    
    async def delete_old_sessions(self, days_old: int = 90) -> int:
        """Delete sessions older than specified days."""
        cutoff_date = datetime.now(timezone.utc) - timedelta(days=days_old)
        stmt = delete(UserSession).where(
            UserSession.created_at < cutoff_date
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount
    
    async def get_session_count_for_user(self, user_id: UUID) -> int:
        """Get total active session count for a user."""
        stmt = select(text("COUNT(*)")).select_from(UserSession).where(
            and_(
                UserSession.user_id == user_id,
                UserSession.is_active == True,
                UserSession.expires_at > datetime.now(timezone.utc)
            )
        )
        result = await self.session.execute(stmt)
        return result.scalar() or 0
    
    async def revoke_user_sessions_by_ip(self, user_id: UUID, ip_address: Optional[str]) -> int:
        """Revoke all active sessions for a user from a specific IP address."""
        if not ip_address:
            return 0
        
        stmt = update(UserSession).where(
            and_(
                UserSession.user_id == user_id,
                UserSession.ip_address == ip_address,
                UserSession.is_active == True
            )
        ).values(
            is_active=False,
            revoked_at=datetime.now(timezone.utc)
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount