"""
Repository for managed demo recording sessions.
"""

from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .base_repository import BaseRepository
from ..models.demo_recording_session import DemoRecordingSession


class DemoRecordingSessionRepository(BaseRepository[DemoRecordingSession]):
    """Repository for demo recording session persistence."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, DemoRecordingSession)

    async def list_for_organization(
        self,
        organization_id: UUID,
        *,
        limit: int,
        offset: int,
    ) -> list[DemoRecordingSession]:
        result = await self.session.execute(
            select(DemoRecordingSession)
            .where(DemoRecordingSession.organization_id == organization_id)
            .order_by(DemoRecordingSession.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all())

    async def count_for_organization(self, organization_id: UUID) -> int:
        result = await self.session.execute(
            select(func.count(DemoRecordingSession.id)).where(
                DemoRecordingSession.organization_id == organization_id
            )
        )
        return int(result.scalar() or 0)

    async def list_for_organization_video(
        self,
        organization_video_id: UUID,
    ) -> list[DemoRecordingSession]:
        result = await self.session.execute(
            select(DemoRecordingSession)
            .where(DemoRecordingSession.organization_video_id == organization_video_id)
            .order_by(DemoRecordingSession.created_at.desc())
        )
        return list(result.scalars().all())

    async def delete_for_organization_video(self, organization_video_id: UUID) -> int:
        sessions = await self.list_for_organization_video(organization_video_id)
        for session in sessions:
            await self.session.delete(session)
        await self.session.flush()
        return len(sessions)

    async def create_session(
        self,
        *,
        organization_id: UUID,
        created_by_user_id: UUID,
        title: Optional[str],
        browserbase_session_id: str,
        browserbase_region: str,
        live_view_url: str,
        cdp_url: Optional[str] = None,
        linked_knowledge_gap_summary_id: Optional[UUID] = None,
    ) -> DemoRecordingSession:
        session = DemoRecordingSession(
            organization_id=organization_id,
            created_by_user_id=created_by_user_id,
            title=title,
            status="launching",
            browserbase_session_id=browserbase_session_id,
            browserbase_region=browserbase_region,
            live_view_url=live_view_url,
            cdp_url=cdp_url,
            linked_knowledge_gap_summary_id=linked_knowledge_gap_summary_id,
        )
        self.session.add(session)
        await self.session.commit()
        await self.session.refresh(session)
        return session

    async def list_stale_active_sessions(
        self,
        cutoff: datetime,
    ) -> list[DemoRecordingSession]:
        """Return sessions that are still 'active' or 'launching' but were created before *cutoff*."""
        result = await self.session.execute(
            select(DemoRecordingSession)
            .where(
                DemoRecordingSession.status.in_(["active", "launching"]),
                DemoRecordingSession.created_at < cutoff,
            )
        )
        return list(result.scalars().all())

    async def list_stale_processing_sessions(
        self,
        cutoff: datetime,
    ) -> list[DemoRecordingSession]:
        """Return sessions stuck in 'processing' whose last update was before *cutoff*."""
        result = await self.session.execute(
            select(DemoRecordingSession)
            .where(
                DemoRecordingSession.status == "processing",
                DemoRecordingSession.updated_at < cutoff,
            )
        )
        return list(result.scalars().all())

    async def list_abandoned_without_video(
        self,
        *,
        max_age_hours: int = 24,
        limit: int = 20,
    ) -> list[DemoRecordingSession]:
        """Return abandoned sessions that have an Anchor session but no organization video yet.

        Only considers sessions whose *completed_at* (the timestamp set when
        the session transitions to ``abandoned``) falls within the last
        *max_age_hours*.  Using ``completed_at`` instead of ``created_at``
        ensures long-lived sessions are still eligible for recovery even if
        they were created more than *max_age_hours* ago.
        Results are capped at *limit* to prevent unbounded background work."""
        from datetime import datetime, timezone, timedelta

        cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
        result = await self.session.execute(
            select(DemoRecordingSession)
            .where(
                DemoRecordingSession.status == "abandoned",
                DemoRecordingSession.browserbase_session_id.isnot(None),
                DemoRecordingSession.organization_video_id.is_(None),
                DemoRecordingSession.completed_at >= cutoff,
            )
            .order_by(DemoRecordingSession.completed_at.desc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def fail_session_if_still_processing(
        self,
        session_id: str | UUID,
        error_message: str,
    ) -> bool:
        """Atomically set status='failed' only if the session is still 'processing'.

        Returns ``True`` if the row was updated, ``False`` if it was not (e.g.
        because another process already transitioned the status).  This avoids
        the TOCTOU race of a separate read-then-write across ECS instances."""
        stmt = (
            update(DemoRecordingSession)
            .where(
                DemoRecordingSession.id == session_id,
                DemoRecordingSession.status == "processing",
            )
            .values(status="failed", error_message=error_message)
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return (result.rowcount or 0) > 0

    async def get_by_id_for_update(
        self, session_id: str | UUID,
    ) -> Optional[DemoRecordingSession]:
        # Lock is held until the next commit on this AsyncSession —
        # which happens inside update_session().
        result = await self.session.execute(
            select(DemoRecordingSession)
            .where(DemoRecordingSession.id == session_id)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def update_session(
        self,
        session_id: str | UUID,
        **updates: Any,
    ) -> Optional[DemoRecordingSession]:
        session = await self.get_by_id(session_id)
        if not session:
            return None

        for key, value in updates.items():
            setattr(session, key, value)

        await self.session.commit()
        await self.session.refresh(session)
        return session
