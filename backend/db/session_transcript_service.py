"""
Session Transcript Service - Database operations for session transcripts and related data.
"""

import logging
from typing import Optional, Dict, Any, List
from datetime import datetime, timezone
from sqlalchemy.ext.asyncio import AsyncSession
from .repositories.session_recording_repository import SessionRecordingRepository
from .repositories.session_transcript_repository import SessionTranscriptRepository
from .repositories.session_token_usage_repository import SessionTokenUsageRepository
from .repositories.session_insights_repository import SessionInsightsRepository
from .postgres.postgres_session import get_postgres_session

logger = logging.getLogger(__name__)

class SessionTranscriptService:
    """Service for managing session transcripts and related data."""
    
    def __init__(self, session: Optional[AsyncSession] = None):
        self.session = session
        self._session_recording_repo = None
        self._transcript_repo = None
        self._token_usage_repo = None
        self._insights_repo = None
    
    async def _get_repositories(self, session: AsyncSession):
        """Initialize repositories with provided database session."""
        if not self._session_recording_repo or self._session_recording_repo.session != session:
            self._session_recording_repo = SessionRecordingRepository(session)
            self._transcript_repo = SessionTranscriptRepository(session)
            self._token_usage_repo = SessionTokenUsageRepository(session)
            self._insights_repo = SessionInsightsRepository(session)
    
    async def update_session_transcript(self, session_id: str, transcript_data: Dict[str, Any]) -> bool:
        """
        Update session transcript with new entry.
        
        Args:
            session_id: Session recording UUID
            transcript_data: Dictionary containing:
                - speaker: 'user' | 'copilot' | 'system'
                - text: transcript text
                - timestamp: datetime or ISO string
                - source: optional source (voice, text, etc.)
                - provider: optional provider (openai_realtime, etc.)
        
        Returns:
            True if successful, False otherwise
        """
        try:
            async with get_postgres_session() as session:
                await self._get_repositories(session)
                
                # Check if session exists, create if not
                session_recording = await self._session_recording_repo.get_by_id(session_id)
                
                if not session_recording:
                    # Create new session recording
                    session_data = {
                        'id': session_id,
                        'organization_id': transcript_data.get('organization_id'),  # Will need to be passed
                        'session_type': 'voice',
                        'status': 'active',
                        'start_time': datetime.now(timezone.utc),
                        'created_at': datetime.now(timezone.utc)
                    }
                    
                    # Remove organization_id from transcript_data if it was added
                    transcript_data.pop('organization_id', None)
                    
                    session_recording = await self._session_recording_repo.create_session_recording(session_data)
                    logger.info(f"Created new session recording with ID: {session_id}")
                
                # Add transcript entry
                await self._transcript_repo.add_transcript_entry(session_id, transcript_data)
                
                logger.info(f"Successfully added transcript entry to session {session_id}: {transcript_data.get('text', '')[:50]}...")
                return True
                
        except Exception as e:
            logger.error(f"Error updating transcript for session {session_id}: {e}")
            return False
    
    async def update_session_token_usage(self, session_id: str, usage_metadata: Dict[str, Any]) -> bool:
        """
        Update token usage for a session.
        
        Args:
            session_id: Session recording UUID
            usage_metadata: Dictionary containing token usage data from API
        
        Returns:
            True if successful, False otherwise
        """
        try:
            async with get_postgres_session() as session:
                await self._get_repositories(session)
                
                # Ensure session exists
                session_recording = await self._session_recording_repo.get_by_id(session_id)
                if not session_recording:
                    logger.error(f"Session {session_id} not found for token usage update")
                    return False
                
                # Update or create token usage
                await self._token_usage_repo.update_token_usage(session_id, usage_metadata)
                
                # Extract total tokens for logging
                total_tokens = usage_metadata.get("totalTokenCount", 0) or 0
                logger.info(f"Updated token usage for session {session_id}: +{total_tokens} tokens")
                
                return True
                
        except Exception as e:
            logger.error(f"Error updating token usage for session {session_id}: {e}")
            return False
    
    async def create_session_document(self, session_id: str, session_data: Dict[str, Any]) -> bool:
        """
        Create a new session document.
        
        Args:
            session_id: Session recording UUID
            session_data: Dictionary containing session data
        
        Returns:
            True if successful, False otherwise
        """
        try:
            async with get_postgres_session() as session:
                await self._get_repositories(session)
                
                # Check if session already exists
                existing_session = await self._session_recording_repo.get_by_id(session_id)
                if existing_session:
                    logger.info(f"Session {session_id} already exists")
                    return True
                
                # Set the ID in the session data
                session_data['id'] = session_id
                
                # Create session recording
                await self._session_recording_repo.create_session_recording(session_data)
                
                logger.info(f"Created session document with ID: {session_id}")
                return True
                
        except Exception as e:
            logger.error(f"Error creating session document {session_id}: {e}")
            return False
    
    async def mark_session_complete_and_analyze(self, session_id: str) -> Dict[str, Any]:
        """
        Mark a session as complete and trigger analysis.
        
        Args:
            session_id: Session recording UUID
        
        Returns:
            Dictionary containing analysis results or error information
        """
        try:
            async with get_postgres_session() as session:
                await self._get_repositories(session)
                
                # First, mark session as complete
                session_recording = await self._session_recording_repo.get_by_id(session_id)
                if not session_recording:
                    logger.error(f"Session {session_id} not found")
                    return {"status": "error", "message": "Session not found"}
                
                # Update session status
                update_data = {
                    'status': 'completed',
                    'end_time': datetime.now(timezone.utc)
                }
                
                await self._session_recording_repo.update(session_id, update_data)
                logger.info(f"Session {session_id} marked as complete")
                
                # Get transcript for analysis
                transcript_text = await self._transcript_repo.get_session_transcript_text(session_id)
                turn_count = await self._transcript_repo.get_turn_count(session_id)
                
                if not transcript_text:
                    logger.info(f"No transcript entries found for session {session_id}")
                    return {"status": "success", "message": "Session completed but no transcript to analyze"}
                
                # Analyze transcript using GeminiService
                logger.info(f"Analyzing transcript for session {session_id}...")
                
                # Import here to avoid circular imports
                from services.gemini_service import GeminiService
                gemini_service = GeminiService()
                
                insights = gemini_service.analyze_transcript(transcript_text, turn_count)
                
                # Update session with analysis status
                await self._session_recording_repo.update(session_id, {
                    'analysis_status': 'completed',
                    'analysis_timestamp': datetime.now(timezone.utc),
                    'watched': False
                })
                
                # Create session insights record
                await self._insights_repo.create_or_update_insights(session_id, insights)
                
                logger.info(f"Transcript analysis completed for session {session_id}")
                
                return {
                    "status": "success",
                    "message": "Session completed and analyzed",
                    "insights": insights
                }
                
        except Exception as e:
            logger.error(f"Error in mark_session_complete_and_analyze for {session_id}: {e}")
            
            # Update session with failure status - use a separate session for this
            try:
                async with get_postgres_session() as error_session:
                    await self._get_repositories(error_session)
                    await self._session_recording_repo.update(session_id, {
                        'analysis_status': 'failed',
                        'analysis_timestamp': datetime.now(timezone.utc)
                    })
            except Exception as update_e:
                logger.error(f"Error updating analysis failure status: {update_e}")
            
            return {"status": "error", "message": str(e)}
    
    async def get_session_transcript(self, session_id: str) -> Optional[List[Dict[str, Any]]]:
        """
        Get session transcript entries.
        
        Args:
            session_id: Session recording UUID
        
        Returns:
            List of transcript entries or None if session not found
        """
        try:
            async with get_postgres_session() as session:
                await self._get_repositories(session)
                
                entries = await self._transcript_repo.get_by_session_id_ordered(session_id)
                
                return [
                    {
                        "speaker": entry.speaker,
                        "text": entry.text,
                        "timestamp": entry.timestamp.isoformat() if entry.timestamp else None,
                        "sequence_number": entry.sequence_number
                    }
                    for entry in entries
                ]
                
        except Exception as e:
            logger.error(f"Error getting session transcript for {session_id}: {e}")
            return None
    
    async def cleanup_session_data(self, session_id: str) -> bool:
        """
        Clean up all session-related data.
        
        Args:
            session_id: Session recording UUID
        
        Returns:
            True if successful, False otherwise
        """
        try:
            async with get_postgres_session() as session:
                await self._get_repositories(session)
                
                # Delete transcript entries (cascade should handle this, but being explicit)
                await self._transcript_repo.delete_by_session_id(session_id)
                
                # Delete token usage
                await self._token_usage_repo.delete_by_session_id(session_id)
                
                # Delete insights
                await self._insights_repo.delete_by_session_id(session_id)
                
                # Delete session recording (this should cascade to other related data)
                success = await self._session_recording_repo.delete(session_id)
                
                if success:
                    logger.info(f"Successfully cleaned up session data for {session_id}")
                
                return success
                
        except Exception as e:
            logger.error(f"Error cleaning up session data for {session_id}: {e}")
            return False
    
    async def close(self):
        """Close database session if managed by this service."""
        # Sessions are now managed by context managers, nothing to close
        pass

# Create a global instance - no longer holds persistent sessions
session_transcript_service = SessionTranscriptService()