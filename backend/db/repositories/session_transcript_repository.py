"""
SessionTranscriptEntry repository with transcript-specific operations.
"""

from typing import List, Optional, Dict, Any
from datetime import datetime, timezone
from sqlalchemy import select, func, and_
from sqlalchemy.orm import joinedload
from .base_repository import BaseRepository
from ..models.session_transcript_entry import SessionTranscriptEntry

class SessionTranscriptRepository(BaseRepository[SessionTranscriptEntry]):
    """Repository for SessionTranscriptEntry operations."""
    
    def __init__(self, session):
        super().__init__(session, SessionTranscriptEntry)
    
    async def get_by_session_id(self, session_id: str) -> List[SessionTranscriptEntry]:
        """Get all transcript entries for a session."""
        return await self.find_many(
            {"session_recording_id": session_id}
        )
    
    async def get_by_session_id_ordered(self, session_id: str) -> List[SessionTranscriptEntry]:
        """Get all transcript entries for a session ordered by sequence number."""
        try:
            stmt = select(SessionTranscriptEntry).where(
                SessionTranscriptEntry.session_recording_id == session_id
            ).order_by(SessionTranscriptEntry.sequence_number.asc())
            
            result = await self.session.execute(stmt)
            return result.scalars().all()
            
        except Exception as e:
            print(f"Error in get_by_session_id_ordered: {e}")
            raise
    
    async def add_transcript_entry(self, session_id: str, transcript_data: Dict[str, Any]) -> SessionTranscriptEntry:
        """
        Add a new transcript entry to a session.
        
        Args:
            session_id: Session recording UUID
            transcript_data: Dictionary containing transcript data:
                - speaker: 'user' | 'copilot' | 'system'
                - text: transcript text
                - timestamp: datetime or ISO string
                - has_snapshot: optional boolean
                
        Returns:
            SessionTranscriptEntry: The created transcript entry
        """
        try:
            # Get the next sequence number for this session
            stmt = select(func.coalesce(func.max(SessionTranscriptEntry.sequence_number), 0) + 1).where(
                SessionTranscriptEntry.session_recording_id == session_id
            )
            result = await self.session.execute(stmt)
            next_sequence = result.scalar()
            
            # Parse timestamp if it's a string
            timestamp = transcript_data.get('timestamp')
            if isinstance(timestamp, str):
                try:
                    timestamp = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
                except ValueError:
                    timestamp = datetime.now(timezone.utc)
            elif not isinstance(timestamp, datetime):
                timestamp = datetime.now(timezone.utc)
            
            # Create transcript entry
            transcript_entry = SessionTranscriptEntry(
                session_recording_id=session_id,
                speaker=transcript_data.get('speaker', 'unknown'),
                text=transcript_data.get('text', ''),
                timestamp=timestamp,
                has_snapshot=transcript_data.get('has_snapshot', False),
                sequence_number=next_sequence
            )
            
            # Use base repository create method
            created_entry = await self.create(transcript_entry)
            return created_entry
            
        except Exception as e:
            print(f"Error in add_transcript_entry: {e}")
            raise
    
    async def get_latest_entry(self, session_id: str) -> Optional[SessionTranscriptEntry]:
        """Get the latest transcript entry for a session."""
        try:
            stmt = select(SessionTranscriptEntry).where(
                SessionTranscriptEntry.session_recording_id == session_id
            ).order_by(SessionTranscriptEntry.sequence_number.desc()).limit(1)
            
            result = await self.session.execute(stmt)
            return result.scalar_one_or_none()
            
        except Exception as e:
            print(f"Error in get_latest_entry: {e}")
            raise
    
    async def get_session_transcript_text(self, session_id: str) -> str:
        """Get the complete transcript text for a session."""
        try:
            entries = await self.get_by_session_id_ordered(session_id)
            
            full_transcript = ""
            for entry in entries:
                if entry.text.strip():
                    full_transcript += f"{entry.speaker}: {entry.text}\n\n"
            
            return full_transcript.strip()
            
        except Exception as e:
            print(f"Error in get_session_transcript_text: {e}")
            raise
    
    async def get_turn_count(self, session_id: str) -> int:
        """Get the number of transcript entries for a session."""
        try:
            stmt = select(func.count(SessionTranscriptEntry.id)).where(
                SessionTranscriptEntry.session_recording_id == session_id
            )
            
            result = await self.session.execute(stmt)
            return result.scalar() or 0
            
        except Exception as e:
            print(f"Error in get_turn_count: {e}")
            raise

    async def get_user_message_count(self, session_id: str) -> int:
        """Get the number of user transcript entries for a session."""
        try:
            stmt = select(func.count(SessionTranscriptEntry.id)).where(
                SessionTranscriptEntry.session_recording_id == session_id,
                SessionTranscriptEntry.speaker == "user",
            )
            result = await self.session.execute(stmt)
            return result.scalar() or 0
        except Exception as e:
            print(f"Error in get_user_message_count: {e}")
            raise

    async def has_booking_marker(self, session_id: str) -> bool:
        """Check if session contains an explicit booking confirmation marker."""
        try:
            stmt = select(func.count(SessionTranscriptEntry.id)).where(
                SessionTranscriptEntry.session_recording_id == session_id,
                SessionTranscriptEntry.speaker == "user",
                SessionTranscriptEntry.text.ilike("%User booked meeting:%"),
            )
            result = await self.session.execute(stmt)
            return (result.scalar() or 0) > 0
        except Exception as e:
            print(f"Error in has_booking_marker: {e}")
            raise
    
    async def delete_by_session_id(self, session_id: str) -> int:
        """
        Delete all transcript entries for a session.
        
        Args:
            session_id: Session recording UUID
            
        Returns:
            Number of deleted entries
        """
        try:
            stmt = select(SessionTranscriptEntry).where(
                SessionTranscriptEntry.session_recording_id == session_id
            )
            
            result = await self.session.execute(stmt)
            entries = result.scalars().all()
            
            for entry in entries:
                await self.session.delete(entry)
            
            await self.session.commit()
            return len(entries)
            
        except Exception as e:
            await self.session.rollback()
            print(f"Error in delete_by_session_id: {e}")
            raise
