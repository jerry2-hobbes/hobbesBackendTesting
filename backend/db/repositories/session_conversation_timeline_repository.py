"""
SessionConversationTimeline repository for timeline operations.
"""

from typing import Optional, Dict, Any, List
from sqlalchemy import select
from .base_repository import BaseRepository
from ..models.session_conversation_timeline import SessionConversationTimeline

class SessionConversationTimelineRepository(BaseRepository[SessionConversationTimeline]):
    """Repository for SessionConversationTimeline operations."""

    def __init__(self, session):
        super().__init__(session, SessionConversationTimeline)

    async def get_by_session_id(self, session_id: str) -> List[SessionConversationTimeline]:
        """
        Get all timeline events for a session, ordered by sequence.

        Args:
            session_id: Session recording UUID

        Returns:
            List of SessionConversationTimeline records ordered by sequence_order
        """
        try:
            result = await self.session.execute(
                select(SessionConversationTimeline)
                .where(SessionConversationTimeline.session_recording_id == session_id)
                .order_by(SessionConversationTimeline.sequence_order)
            )
            return result.scalars().all()
        except Exception as e:
            print(f"Error in get_by_session_id: {e}")
            raise

    async def create_timeline_event(self, session_id: str, event_data: Dict[str, Any]) -> SessionConversationTimeline:
        """
        Create a new timeline event for a session.

        Args:
            session_id: Session recording UUID
            event_data: Dictionary containing event data:
                - sequence_order: Order of the event in timeline
                - milestone_type: introduction | discovery | demo | objection | pricing | close
                - description: Description of what happened
                - timestamp_offset_s: Seconds from session start
                - features_mentioned: Array of features discussed

        Returns:
            SessionConversationTimeline: The created timeline event
        """
        try:
            event = SessionConversationTimeline(
                session_recording_id=session_id,
                sequence_order=event_data.get('sequence_order'),
                milestone_type=event_data.get('milestone_type'),
                description=event_data.get('description'),
                timestamp_offset_s=event_data.get('timestamp_offset_s'),
                features_mentioned=event_data.get('features_mentioned', [])
            )

            created_event = await self.create(event)
            return created_event

        except Exception as e:
            print(f"Error in create_timeline_event: {e}")
            raise

    async def create_multiple_events(self, session_id: str, events_data: List[Dict[str, Any]]) -> List[SessionConversationTimeline]:
        """
        Create multiple timeline events for a session.

        Args:
            session_id: Session recording UUID
            events_data: List of event dictionaries

        Returns:
            List of created SessionConversationTimeline records
        """
        try:
            created_events = []
            for event_data in events_data:
                event = await self.create_timeline_event(session_id, event_data)
                created_events.append(event)

            return created_events

        except Exception as e:
            print(f"Error in create_multiple_events: {e}")
            raise

    async def delete_by_session_id(self, session_id: str) -> int:
        """
        Delete all timeline events for a session.

        Args:
            session_id: Session recording UUID

        Returns:
            Number of events deleted
        """
        try:
            events = await self.get_by_session_id(session_id)

            for event in events:
                await self.session.delete(event)

            await self.session.commit()
            return len(events)

        except Exception as e:
            await self.session.rollback()
            print(f"Error in delete_by_session_id: {e}")
            raise

    async def get_by_milestone_type(self, session_id: str, milestone_type: str) -> List[SessionConversationTimeline]:
        """
        Get timeline events of a specific type for a session.

        Args:
            session_id: Session recording UUID
            milestone_type: Type of milestone to filter by

        Returns:
            List of SessionConversationTimeline records
        """
        try:
            result = await self.session.execute(
                select(SessionConversationTimeline)
                .where(
                    SessionConversationTimeline.session_recording_id == session_id,
                    SessionConversationTimeline.milestone_type == milestone_type
                )
                .order_by(SessionConversationTimeline.sequence_order)
            )
            return result.scalars().all()
        except Exception as e:
            print(f"Error in get_by_milestone_type: {e}")
            raise
