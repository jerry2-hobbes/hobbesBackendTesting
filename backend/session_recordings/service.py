"""
Session Recordings service that provides session recording operations.
"""

from typing import Dict, Any, List, Optional
from datetime import datetime, timezone
from common.uuid_utils import UUIDUtils
from db.postgres.postgres_session import get_postgres_session
from db.repositories.session_recording_repository import SessionRecordingRepository
from db.repositories.organization_repository import OrganizationRepository
from db.repositories.session_sales_summary_repository import SessionSalesSummaryRepository
from db.repositories.session_conversation_timeline_repository import SessionConversationTimelineRepository
from db.repositories.session_topics_repository import SessionTopicsRepository
from db.repositories.session_objections_repository import SessionObjectionsRepository

class SessionRecordingsService:
    """Service for session recordings operations."""
    
    async def get_session_recordings(
        self, 
        client_key: str,
        user_id: Optional[str] = None,
        email: Optional[str] = None,
        display_id: Optional[str] = None,
        resolution_status: Optional[str] = None,
        sentiment: Optional[str] = None,
        churn_risk: Optional[str] = None,
        effort_score: Optional[int] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        watched: Optional[bool] = None,
        resolution_status_filter: bool = True
    ) -> Dict[str, Any]:
        """
        Get session recordings for an organization with multiple filter options.
        
        Args:
            client_key: Organization identifier (legacy Firestore ID)
            user_id: Optional filter by user ID  
            email: Optional filter by email
            display_id: Optional filter by display ID
            resolution_status: Optional filter by resolution status
            sentiment: Optional filter by sentiment label
            churn_risk: Optional filter by churn risk
            effort_score: Optional filter by effort score
            date_from: Optional filter by start time from date
            date_to: Optional filter by start time to date
            watched: Optional filter by watched status
            resolution_status_filter: Whether to filter by resolution status
            
        Returns:
            Dict containing sessions list and total count
            
        Raises:
            ValueError: If required fields are missing or organization not found
            Exception: For database errors
        """
        try:
            # Validate inputs
            if not client_key:
                raise ValueError("client_key is required")
            
            async with get_postgres_session() as session:
                org_repo = OrganizationRepository(session)
                session_repo = SessionRecordingRepository(session)
                sales_summary_repo = SessionSalesSummaryRepository(session)
                timeline_repo = SessionConversationTimelineRepository(session)
                topics_repo = SessionTopicsRepository(session)
                objections_repo = SessionObjectionsRepository(session)
                isUUID = UUIDUtils.is_valid_uuid(client_key)
                
                # Find organization by client_key (legacy_firestore_id)
                organization = await org_repo.get_by_id(client_key) if isUUID else None
                if not organization:
                    organization = await org_repo.get_by_legacy_firestore_id(client_key)
                    if not organization:
                        raise ValueError(f"Organization not found for clientKey: {client_key}")
                
                # Get session recordings with filters
                session_recordings = await session_repo.get_by_organization_and_filters(
                    organization_id=str(organization.id),
                    user_id=user_id,
                    email=email,
                    display_id=display_id,
                    resolution_status=resolution_status,
                    sentiment=sentiment,
                    churn_risk=churn_risk,
                    effort_score=effort_score,
                    date_from=date_from,
                    date_to=date_to,
                    watched=watched,
                    resolution_status_filter=resolution_status_filter
                )
                
                # Convert to response format
                sessions = []
                for recording in session_recordings:
                    session_data = {
                        "id": str(recording.id),
                        "legacy_firestore_id": recording.legacy_firestore_id,
                        "organization_id": str(recording.organization_id),
                        "display_id": recording.display_id,
                        "name": recording.name,
                        "email": recording.email,
                        "phone": recording.phone,
                        "business": recording.business,
                        "session_type": recording.session_type,
                        "status": recording.status,
                        "analysis_status": recording.analysis_status,
                        "analysis_timestamp": recording.analysis_timestamp.isoformat() if recording.analysis_timestamp else None,
                        "start_time": recording.start_time.isoformat() if recording.start_time else None,
                        "end_time": recording.end_time.isoformat() if recording.end_time else None,
                        "watched": recording.watched,
                        "created_at": recording.created_at.isoformat() if recording.created_at else None
                    }

                    # Add insights if available
                    if hasattr(recording, 'insights') and recording.insights:
                        session_data["insights"] = {
                            "churn_risk": recording.insights.churn_risk,
                            "conversation_title": recording.insights.conversation_title,
                            "core_objective": recording.insights.core_objective,
                            "effort_score": recording.insights.effort_score,
                            "escalation_recommended": recording.insights.escalation_recommended,
                            "feature_request": recording.insights.feature_request,
                            "key_frustration": recording.insights.key_frustration,
                            "resolution_status": recording.insights.resolution_status,
                            "sentiment_label": recording.insights.sentiment_label,
                            "sentiment_summary": recording.insights.sentiment_summary
                        }
                        
                    # Load transcripts if available
                    if hasattr(recording, 'transcript_entries') and recording.transcript_entries:
                        session_data["transcripts"] = [
                            {
                                "id": str(entry.id),
                                "speaker": entry.speaker,
                                "text": entry.text,
                                "timestamp": entry.timestamp.isoformat() if entry.timestamp else None,
                                "has_snapshot": entry.has_snapshot,
                                "sequence_number": entry.sequence_number
                            }
                            for entry in sorted(recording.transcript_entries, key=lambda x: x.sequence_number)
                        ]
                    else:
                        session_data["transcripts"] = []

                    # Load sales analytics data
                    sales_summary = await sales_summary_repo.get_by_session_id(str(recording.id))
                    if sales_summary:
                        session_data["sales_summary"] = sales_summary.to_dict()

                        # Load related sales analytics
                        timeline_events = await timeline_repo.get_by_session_id(str(recording.id))
                        session_data["conversation_timeline"] = [event.to_dict() for event in timeline_events]

                        topics = await topics_repo.get_by_session_id(str(recording.id))
                        session_data["topics"] = [topic.to_dict() for topic in topics]

                        objections = await objections_repo.get_by_session_id(str(recording.id))
                        session_data["objections"] = [objection.to_dict() for objection in objections]
                    else:
                        session_data["sales_summary"] = None
                        session_data["conversation_timeline"] = []
                        session_data["topics"] = []
                        session_data["objections"] = []

                    sessions.append(session_data)
                
                return {
                    "sessions": sessions,
                    "total": len(sessions)
                }
                
        except ValueError:
            raise
        except Exception as e:
            print(f"Error in session recordings service: {e}")
            raise Exception(f"Failed to fetch session recordings: {str(e)}")
    
    async def get_unique_display_ids(self, client_key: str) -> List[str]:
        """
        Get unique display IDs for an organization.
        
        Args:
            client_key: Organization identifier (legacy Firestore ID)
            
        Returns:
            List of unique display IDs sorted alphabetically
            
        Raises:
            ValueError: If client_key is missing or organization not found
            Exception: For database errors
        """
        try:
            if not client_key:
                raise ValueError("client_key is required")
            
            async with get_postgres_session() as session:
                org_repo = OrganizationRepository(session)
                session_repo = SessionRecordingRepository(session)
                
                # Find organization by client_key (legacy_firestore_id)
                organization = await org_repo.get_by_id(client_key)
                if not organization:
                    organization = await org_repo.get_by_legacy_firestore_id(client_key)
                    if not organization:
                        raise ValueError(f"Organization not found for clientKey: {client_key}")
                
                # Get unique display IDs
                display_ids = await session_repo.get_unique_display_ids(str(organization.id))
                
                return display_ids
                
        except ValueError:
            raise
        except Exception as e:
            print(f"Error in get unique display IDs service: {e}")
            raise Exception(f"Failed to fetch unique display IDs: {str(e)}")
    
    async def update_session(self, session_id: str, update_data: Dict[str, Any]) -> None:
        """
        Update a session recording.
        
        Args:
            session_id: Session ID (legacy Firestore ID)
            update_data: Dictionary of fields to update
            
        Raises:
            ValueError: If session_id is missing or session not found
            Exception: For database errors
        """
        try:
            if not session_id:
                raise ValueError("session_id is required")
            
            async with get_postgres_session() as session:
                session_repo = SessionRecordingRepository(session)
                
                # Update the session
                if UUIDUtils.is_valid_uuid(session_id):
                    success = await session_repo.update_by_id(session_id, update_data)
                else:
                    success = await session_repo.update_by_legacy_firestore_id(session_id, update_data)
                
                if not success:
                    raise ValueError(f"Session not found for session_id: {session_id}")
                
        except ValueError:
            raise
        except Exception as e:
            print(f"Error in update session service: {e}")
            raise Exception(f"Failed to update session: {str(e)}")
    
    async def delete_session(self, session_id: str) -> None:
        """
        Delete a session recording.
        
        Args:
            session_id: Session ID (legacy Firestore ID)
            
        Raises:
            ValueError: If session_id is missing or session not found
            Exception: For database errors
        """
        try:
            if not session_id:
                raise ValueError("session_id is required")
            
            async with get_postgres_session() as session:
                session_repo = SessionRecordingRepository(session)
                
                # Delete the session and related data
                success = await session_repo.delete_by_legacy_firestore_id(session_id)
                if not success:
                    raise ValueError(f"Session not found for session_id: {session_id}")
                
        except ValueError:
            raise
        except Exception as e:
            print(f"Error in delete session service: {e}")
            raise Exception(f"Failed to delete session: {str(e)}")
    
    async def create_session_recording(self, session_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a new session recording.
        
        Args:
            session_data: Dictionary containing session recording data
            
        Returns:
            Dict containing creation result with session data
            
        Raises:
            ValueError: If required fields are missing or organization not found
            Exception: For database errors
        """
        try:
            # Validate required fields
            if not session_data.get("legacy_firestore_id") or not session_data.get("organization_id"):
                raise ValueError("legacy_firestore_id and organization_id are required")
            
            async with get_postgres_session() as session:
                # Verify organization exists
                org_repo = OrganizationRepository(session)
                organization = await org_repo.find_one({"legacy_firestore_id": session_data["organization_id"]})
                
                if not organization:
                    raise ValueError(f"Organization not found: {session_data['organization_id']}")
                
                # Create session recording using repository
                session_repo = SessionRecordingRepository(session)
                
                # Prepare session data for creation
                # If end_user_id contains @, store it as email
                end_user_id = session_data.get("end_user_id")
                email = session_data.get("email")

                if end_user_id and "@" in end_user_id:
                    email = end_user_id
                    end_user_id = None

                create_data = {
                    "legacy_firestore_id": session_data["legacy_firestore_id"],
                    "organization_id": str(organization.id),
                    "display_id": session_data.get("display_id"),
                    "email": email,
                    "end_user_id": end_user_id,
                    "session_type": session_data.get("session_type"),
                    "status": session_data.get("status", "active"),
                    "start_time": session_data.get("start_time", datetime.now(timezone.utc)),
                    "end_time": session_data.get("end_time"),
                }
                
                created_session = await session_repo.create_session_recording(create_data)
                
                # Convert to response format
                session_response = {
                    "id": str(created_session.id),
                    "legacy_firestore_id": created_session.legacy_firestore_id,
                    "organization_id": str(created_session.organization_id),
                    "display_id": created_session.display_id,
                    "email": created_session.email,
                    "session_type": created_session.session_type,
                    "status": created_session.status,
                    "analysis_status": created_session.analysis_status,
                    "analysis_timestamp": created_session.analysis_timestamp.isoformat() if created_session.analysis_timestamp else None,
                    "start_time": created_session.start_time.isoformat() if created_session.start_time else None,
                    "end_time": created_session.end_time.isoformat() if created_session.end_time else None,
                    "watched": created_session.watched,
                    "created_at": created_session.created_at.isoformat() if created_session.created_at else None,
                    "insights": None  # No insights initially
                }
                
                return {
                    "message": "Session recording created successfully",
                    "session_id": created_session.legacy_firestore_id,
                    "session": session_response
                }
                
        except ValueError:
            raise
        except Exception as e:
            print(f"Error creating session recording: {e}")
            raise Exception(f"Failed to create session: {str(e)}")
    
    async def update_session_public(
        self, 
        session_id: str, 
        client_key: str, 
        update_data: Dict[str, Any]
    ) -> None:
        """
        Update a session recording with client key validation (for public/widget use).
        
        Args:
            session_id: Session ID (legacy Firestore ID)
            client_key: Organization identifier for validation
            update_data: Dictionary of fields to update
            
        Raises:
            ValueError: If session not found or client key mismatch
            Exception: For database errors
        """
        try:
            async with get_postgres_session() as session:
                session_repo = SessionRecordingRepository(session)
                org_repo = OrganizationRepository(session)
                
                # Get the session recording
                session_recording = await session_repo.find_one({"legacy_firestore_id": session_id})
                if not session_recording:
                    raise ValueError(f"Session not found: {session_id}")
                
                # Verify organization matches client_key
                organization = await org_repo.get_by_id(str(session_recording.organization_id))
                if not organization or organization.legacy_firestore_id != client_key:
                    raise ValueError(f"Invalid client key for session: {session_id}")
                
                # Update the session
                success = await session_repo.update_by_legacy_firestore_id(session_id, update_data)
                if not success:
                    raise ValueError(f"Failed to update session: {session_id}")
                
        except ValueError:
            raise
        except Exception as e:
            print(f"Error in public update session service: {e}")
            raise Exception(f"Failed to update session: {str(e)}")

# Create a singleton instance
session_recordings_service = SessionRecordingsService()
