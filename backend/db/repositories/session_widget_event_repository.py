"""
SessionWidgetEvent repository with widget-event-specific operations.
"""

from typing import Optional, Dict, Any
from sqlalchemy import select, func, update

from .base_repository import BaseRepository
from ..models.session_widget_event import SessionWidgetEvent


VALID_WIDGET_EVENT_TYPES = frozenset({
    "mic_muted",
    "mic_unmuted",
    "speaker_muted",
    "speaker_unmuted",
    "message_sent_chat",
    "message_sent_voice",
    "message_sent_suggestion",
    "chat_opened",
    "chat_closed",
    "content_video_received",
    "content_playlist_received",
    "content_video_mount",
    "content_video_loadstart",
    "content_video_loadeddata",
    "content_video_canplay",
    "content_video_first_frame",
    "content_video_error",
    "hobbes_cta_clicked",
    "hobbes_lead_submitted",
    "hobbes_session_started",
    "hobbes_session_engaged",
    "hobbes_meeting_clicked",
    "hobbes_meeting_confirmed",
})


class SessionWidgetEventRepository(BaseRepository[SessionWidgetEvent]):
    """Repository for SessionWidgetEvent operations."""

    _LOCK_KEY_PREFIX = "session_widget_events"

    def __init__(self, session):
        super().__init__(session, SessionWidgetEvent)

    async def add_event(
        self, session_id: Optional[str], call_id: str, event_data: Dict[str, Any]
    ) -> SessionWidgetEvent:
        """Add a new widget event record.

        Auto-assigns the next sequence number scoped to the call_id.

        Args:
            session_id: Session recording UUID (may be None).
            call_id: Phone call UUID (always available).
            event_data: Dict with keys:
                - event_type: Type of widget event (required).
                - metadata_json: Optional JSONB metadata.

        Returns:
            The created SessionWidgetEvent.
        """
        event_type = (event_data.get("event_type") or "").strip()
        if not event_type:
            raise ValueError("event_type cannot be empty")
        if event_type not in VALID_WIDGET_EVENT_TYPES:
            raise ValueError(f"Unknown event_type: {event_type}")

        # Serialize all sequence/backfill operations for this call_id.
        await self._acquire_call_lock(call_id)

        # If we now have a session_recording_id, attach any early events
        # created with only call_id so they appear in session-scoped reads.
        if session_id:
            await self.attach_session_to_call_records(session_id=session_id, call_id=call_id)

        # Determine next sequence number for this call.
        stmt = select(
            func.coalesce(func.max(SessionWidgetEvent.sequence), 0) + 1
        ).where(SessionWidgetEvent.call_id == call_id)

        result = await self.session.execute(stmt)
        next_sequence = result.scalar()

        widget_event = SessionWidgetEvent(
            session_recording_id=session_id,
            call_id=call_id,
            event_type=event_type,
            metadata_json=event_data.get("metadata_json"),
            sequence=next_sequence,
        )

        created = await self.create(widget_event)
        return created

    async def attach_session_to_call_records(self, session_id: str, call_id: str) -> None:
        """Backfill session_recording_id onto early widget events for the same call_id."""
        await self._acquire_call_lock(call_id)
        await self.session.execute(
            update(SessionWidgetEvent)
            .where(
                SessionWidgetEvent.call_id == call_id,
                SessionWidgetEvent.session_recording_id.is_(None),
            )
            .values(session_recording_id=session_id)
        )

    async def _acquire_call_lock(self, call_id: str) -> None:
        """Acquire a transaction-scoped advisory lock for a call_id."""
        await self.session.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtext(f"{self._LOCK_KEY_PREFIX}:{call_id}")
                )
            )
        )
