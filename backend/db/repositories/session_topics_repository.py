"""
SessionTopics repository for topics tracking operations.
"""

from typing import Optional, Dict, Any, List
from sqlalchemy import select
from .base_repository import BaseRepository
from ..models.session_topics import SessionTopics

class SessionTopicsRepository(BaseRepository[SessionTopics]):
    """Repository for SessionTopics operations."""

    def __init__(self, session):
        super().__init__(session, SessionTopics)

    async def get_by_session_id(self, session_id: str) -> List[SessionTopics]:
        """
        Get all topics for a session.

        Args:
            session_id: Session recording UUID

        Returns:
            List of SessionTopics records
        """
        try:
            return await self.find_many({"session_recording_id": session_id})
        except Exception as e:
            print(f"Error in get_by_session_id: {e}")
            raise

    async def create_topic(self, session_id: str, topic_data: Dict[str, Any]) -> SessionTopics:
        """
        Create a new topic for a session.

        Args:
            session_id: Session recording UUID
            topic_data: Dictionary containing topic data:
                - topic: Name of the topic
                - interest_level: high | medium | low
                - time_discussed_s: Seconds spent discussing
                - outcome: needs_shown | shown | resolved | blocker

        Returns:
            SessionTopics: The created topic record
        """
        try:
            topic = SessionTopics(
                session_recording_id=session_id,
                topic=topic_data.get('topic'),
                interest_level=topic_data.get('interest_level'),
                time_discussed_s=topic_data.get('time_discussed_s'),
                outcome=topic_data.get('outcome')
            )

            created_topic = await self.create(topic)
            return created_topic

        except Exception as e:
            print(f"Error in create_topic: {e}")
            raise

    async def create_multiple_topics(self, session_id: str, topics_data: List[Dict[str, Any]]) -> List[SessionTopics]:
        """
        Create multiple topics for a session.

        Args:
            session_id: Session recording UUID
            topics_data: List of topic dictionaries

        Returns:
            List of created SessionTopics records
        """
        try:
            created_topics = []
            for topic_data in topics_data:
                topic = await self.create_topic(session_id, topic_data)
                created_topics.append(topic)

            return created_topics

        except Exception as e:
            print(f"Error in create_multiple_topics: {e}")
            raise

    async def get_high_interest_topics(self, session_id: str) -> List[SessionTopics]:
        """
        Get all high interest topics for a session.

        Args:
            session_id: Session recording UUID

        Returns:
            List of SessionTopics records with high interest
        """
        try:
            return await self.find_many({
                "session_recording_id": session_id,
                "interest_level": "high"
            })
        except Exception as e:
            print(f"Error in get_high_interest_topics: {e}")
            raise

    async def get_by_outcome(self, session_id: str, outcome: str) -> List[SessionTopics]:
        """
        Get topics with a specific outcome for a session.

        Args:
            session_id: Session recording UUID
            outcome: Outcome to filter by

        Returns:
            List of SessionTopics records
        """
        try:
            return await self.find_many({
                "session_recording_id": session_id,
                "outcome": outcome
            })
        except Exception as e:
            print(f"Error in get_by_outcome: {e}")
            raise

    async def delete_by_session_id(self, session_id: str) -> int:
        """
        Delete all topics for a session.

        Args:
            session_id: Session recording UUID

        Returns:
            Number of topics deleted
        """
        try:
            topics = await self.get_by_session_id(session_id)

            for topic in topics:
                await self.session.delete(topic)

            await self.session.commit()
            return len(topics)

        except Exception as e:
            await self.session.rollback()
            print(f"Error in delete_by_session_id: {e}")
            raise
