"""
Session service that provides session-related operations.
"""

import asyncio
from typing import Dict, Any, Optional
from .database_service import database_service
from .models import SessionRecording

class SessionService:
    """Service for session operations."""
    
    @staticmethod
    async def update_session_transcript(session_id: str, transcript_data: Dict[str, Any]) -> bool:
        """Update session transcript."""
        try:
            from .postgres.postgres_session import get_postgres_session
            from .repositories.session_recording_repository import SessionRecordingRepository
            
            async with get_postgres_session() as session:
                repo = SessionRecordingRepository(session)
                
                # Check if session exists
                existing_session = await repo.get_by_session_id(session_id)
                if existing_session:
                    # Update existing session
                    await repo.update(existing_session.id, {
                        "recording_data": transcript_data,
                        "updated_at": asyncio.get_event_loop().time()
                    })
                else:
                    # Create new session
                    session_data = SessionRecording(
                        session_id=session_id,
                        recording_data=transcript_data
                    )
                    await repo.create(session_data)
                
                return True
                
        except Exception as e:
            await database_service.log_processing_error(
                "SessionTranscriptUpdateError",
                f"Failed to update session transcript: {str(e)}",
                context={"session_id": session_id}
            )
            return False
    
    @staticmethod
    async def update_session_token_usage(session_id: str, token_usage: Dict[str, Any]) -> bool:
        """Update session token usage."""
        try:
            from .postgres.postgres_session import get_postgres_session
            from .repositories.session_recording_repository import SessionRecordingRepository
            
            async with get_postgres_session() as session:
                repo = SessionRecordingRepository(session)
                
                # Check if session exists
                existing_session = await repo.get_by_session_id(session_id)
                if existing_session:
                    # Update existing session with token usage
                    current_data = existing_session.recording_data or {}
                    current_data["token_usage"] = token_usage
                    
                    await repo.update(existing_session.id, {
                        "recording_data": current_data,
                        "updated_at": asyncio.get_event_loop().time()
                    })
                
                return True
                
        except Exception as e:
            await database_service.log_processing_error(
                "SessionTokenUsageUpdateError",
                f"Failed to update session token usage: {str(e)}",
                context={"session_id": session_id}
            )
            return False
    
    @staticmethod
    async def create_firestore_doc(collection_name: str, data: Dict[str, Any], doc_id: str = None) -> Optional[str]:
        """Create a document in the specified collection."""
        try:
            # Map collection names to models
            collection_model_map = {
                "walkthroughs": "Walkthrough",
                "session_recordings": "SessionRecording",
                "organizations": "Organization",
                "agents": "Agent",
                "versions": "Version",
                "userKnowledgeSources": "UserKnowledgeSource",
                "pages": "Page",
                "processing_errors": "ProcessingError"
            }
            
            model_name = collection_model_map.get(collection_name)
            if not model_name:
                # Fallback to generic document creation
                return await database_service.database.create_document(collection_name, data, doc_id)
            
            # Create using appropriate model
            from .postgres.postgres_session import get_postgres_session
            async with get_postgres_session() as session:
                if model_name == "Walkthrough":
                    from .repositories.walkthrough_repository import WalkthroughRepository
                    repo = WalkthroughRepository(session)
                    from ..models.walkthrough import Walkthrough
                    model_instance = Walkthrough(**data)
                elif model_name == "SessionRecording":
                    from .repositories.session_recording_repository import SessionRecordingRepository
                    repo = SessionRecordingRepository(session)
                    from ..models.session_recording import SessionRecording
                    model_instance = SessionRecording(**data)
                else:
                    # For other models, use generic approach
                    return await database_service.database.create_document(collection_name, data, doc_id)
                
                result = await repo.create(model_instance)
                return result.id
                
        except Exception as e:
            await database_service.log_processing_error(
                "DocumentCreationError",
                f"Failed to create document in {collection_name}: {str(e)}",
                context={"collection": collection_name, "data": data}
            )
            return None
    
    @staticmethod
    async def mark_session_complete_and_analyze(session_id: str, analysis_data: Dict[str, Any]) -> bool:
        """Mark session as complete and store analysis data."""
        try:
            from .postgres.postgres_session import get_postgres_session
            from .repositories.session_recording_repository import SessionRecordingRepository
            
            async with get_postgres_session() as session:
                repo = SessionRecordingRepository(session)
                
                # Check if session exists
                existing_session = await repo.get_by_session_id(session_id)
                if existing_session:
                    # Update existing session with completion data
                    current_data = existing_session.recording_data or {}
                    current_data["analysis"] = analysis_data
                    current_data["completed"] = True
                    current_data["completed_at"] = asyncio.get_event_loop().time()
                    
                    await repo.update(existing_session.id, {
                        "recording_data": current_data,
                        "updated_at": asyncio.get_event_loop().time()
                    })
                
                return True
                
        except Exception as e:
            await database_service.log_processing_error(
                "SessionCompletionError",
                f"Failed to mark session complete: {str(e)}",
                context={"session_id": session_id}
            )
            return False

# Global instance
session_service = SessionService() 