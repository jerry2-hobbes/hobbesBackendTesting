"""
SessionObjections repository for objections tracking operations.
"""

from typing import Optional, Dict, Any, List
from sqlalchemy import select
from .base_repository import BaseRepository
from ..models.session_objections import SessionObjections

class SessionObjectionsRepository(BaseRepository[SessionObjections]):
    """Repository for SessionObjections operations."""

    def __init__(self, session):
        super().__init__(session, SessionObjections)

    async def get_by_session_id(self, session_id: str) -> List[SessionObjections]:
        """
        Get all objections for a session.

        Args:
            session_id: Session recording UUID

        Returns:
            List of SessionObjections records
        """
        try:
            return await self.find_many({"session_recording_id": session_id})
        except Exception as e:
            print(f"Error in get_by_session_id: {e}")
            raise

    async def create_objection(self, session_id: str, objection_data: Dict[str, Any]) -> SessionObjections:
        """
        Create a new objection for a session.

        Args:
            session_id: Session recording UUID
            objection_data: Dictionary containing objection data:
                - objection_type: price | features | competition | timing | integration | trust
                - description: Description of the objection
                - severity: blocker | concern | question
                - handled: Boolean if objection was addressed
                - resolution_notes: Notes on how it was resolved
                - timestamp_offset_s: Seconds from session start

        Returns:
            SessionObjections: The created objection record
        """
        try:
            objection = SessionObjections(
                session_recording_id=session_id,
                objection_type=objection_data.get('objection_type'),
                description=objection_data.get('description'),
                severity=objection_data.get('severity'),
                handled=objection_data.get('handled', False),
                resolution_notes=objection_data.get('resolution_notes'),
                timestamp_offset_s=objection_data.get('timestamp_offset_s')
            )

            created_objection = await self.create(objection)
            return created_objection

        except Exception as e:
            print(f"Error in create_objection: {e}")
            raise

    async def create_multiple_objections(self, session_id: str, objections_data: List[Dict[str, Any]]) -> List[SessionObjections]:
        """
        Create multiple objections for a session.

        Args:
            session_id: Session recording UUID
            objections_data: List of objection dictionaries

        Returns:
            List of created SessionObjections records
        """
        try:
            created_objections = []
            for objection_data in objections_data:
                objection = await self.create_objection(session_id, objection_data)
                created_objections.append(objection)

            return created_objections

        except Exception as e:
            print(f"Error in create_multiple_objections: {e}")
            raise

    async def get_unhandled_objections(self, session_id: str) -> List[SessionObjections]:
        """
        Get all unhandled objections for a session.

        Args:
            session_id: Session recording UUID

        Returns:
            List of unhandled SessionObjections records
        """
        try:
            return await self.find_many({
                "session_recording_id": session_id,
                "handled": False
            })
        except Exception as e:
            print(f"Error in get_unhandled_objections: {e}")
            raise

    async def get_blockers(self, session_id: str) -> List[SessionObjections]:
        """
        Get all blocker-level objections for a session.

        Args:
            session_id: Session recording UUID

        Returns:
            List of blocker SessionObjections records
        """
        try:
            return await self.find_many({
                "session_recording_id": session_id,
                "severity": "blocker"
            })
        except Exception as e:
            print(f"Error in get_blockers: {e}")
            raise

    async def get_by_objection_type(self, session_id: str, objection_type: str) -> List[SessionObjections]:
        """
        Get objections of a specific type for a session.

        Args:
            session_id: Session recording UUID
            objection_type: Type of objection to filter by

        Returns:
            List of SessionObjections records
        """
        try:
            return await self.find_many({
                "session_recording_id": session_id,
                "objection_type": objection_type
            })
        except Exception as e:
            print(f"Error in get_by_objection_type: {e}")
            raise

    async def mark_as_handled(self, objection_id: str, resolution_notes: Optional[str] = None) -> Optional[SessionObjections]:
        """
        Mark an objection as handled.

        Args:
            objection_id: Objection UUID
            resolution_notes: Optional notes on how it was resolved

        Returns:
            Updated SessionObjections record or None if not found
        """
        try:
            update_data = {"handled": True}
            if resolution_notes:
                update_data["resolution_notes"] = resolution_notes

            return await self.update(objection_id, update_data)

        except Exception as e:
            print(f"Error in mark_as_handled: {e}")
            raise

    async def delete_by_session_id(self, session_id: str) -> int:
        """
        Delete all objections for a session.

        Args:
            session_id: Session recording UUID

        Returns:
            Number of objections deleted
        """
        try:
            objections = await self.get_by_session_id(session_id)

            for objection in objections:
                await self.session.delete(objection)

            await self.session.commit()
            return len(objections)

        except Exception as e:
            await self.session.rollback()
            print(f"Error in delete_by_session_id: {e}")
            raise
