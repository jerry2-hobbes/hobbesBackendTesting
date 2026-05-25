"""
Repository for managed demo recording events.
"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .base_repository import BaseRepository
from ..models.demo_recording_event import DemoRecordingEvent


class DemoRecordingEventRepository(BaseRepository[DemoRecordingEvent]):
    """Repository for demo recording event persistence."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, DemoRecordingEvent)

    async def list_for_session(
        self,
        demo_recording_session_id: str | UUID,
    ) -> list[DemoRecordingEvent]:
        result = await self.session.execute(
            select(DemoRecordingEvent)
            .where(DemoRecordingEvent.demo_recording_session_id == demo_recording_session_id)
            .order_by(DemoRecordingEvent.sequence.asc())
        )
        return list(result.scalars().all())

    async def create_events_bulk(
        self,
        demo_recording_session_id: str | UUID,
        events: Sequence[dict[str, Any]],
    ) -> list[DemoRecordingEvent]:
        if not events:
            return []

        result = await self.session.execute(
            select(
                func.coalesce(func.max(DemoRecordingEvent.sequence), 0)
            ).where(DemoRecordingEvent.demo_recording_session_id == demo_recording_session_id)
        )
        next_sequence = int(result.scalar() or 0) + 1

        db_events: list[DemoRecordingEvent] = []
        for index, event in enumerate(events):
            db_event = DemoRecordingEvent(
                demo_recording_session_id=demo_recording_session_id,
                sequence=next_sequence + index,
                event_type=str(event.get("event_type") or "").strip(),
                relative_ms=int(event.get("ms_since_start") or event.get("relative_ms") or 0),
                page_url=event.get("page_url"),
                event_data=event.get("event_data") or {},
            )
            self.session.add(db_event)
            db_events.append(db_event)

        await self.session.commit()
        for event in db_events:
            await self.session.refresh(event)
        return db_events
