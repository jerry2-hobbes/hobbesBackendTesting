"""
Sales Analytics API endpoints for FastAPI.
Provides endpoints for sales-focused session analytics including summaries, timelines, topics, and objections.
"""

from datetime import datetime
import logging
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Query, Depends
from pydantic import BaseModel, Field

from db.postgres.postgres_session import get_postgres_session
from db.repositories.session_sales_summary_repository import SessionSalesSummaryRepository
from db.repositories.session_conversation_timeline_repository import SessionConversationTimelineRepository
from db.repositories.session_topics_repository import SessionTopicsRepository
from db.repositories.session_objections_repository import SessionObjectionsRepository
from db.repositories.session_transcript_repository import SessionTranscriptRepository
from db.repositories.session_recording_repository import SessionRecordingRepository
from db.repositories.organization_repository import OrganizationRepository
from db.repositories.session_tool_call_repository import SessionToolCallRepository

logger = logging.getLogger(__name__)
from common.uuid_utils import UUIDUtils
from db.models.session_sales_summary import SessionSalesSummary
from db.models.session_recording import SessionRecording
from sqlalchemy import select, func, and_
from sqlalchemy.orm import joinedload
from auth.dependencies import get_current_user, ensure_user_org_access
from auth.schemas import UserResponse


# Create router
router = APIRouter(prefix="/api/sales-analytics", tags=["Sales Analytics"])


def _apply_tracking_fields(target: Dict[str, Any], recording: SessionRecording) -> None:
    diagnostics = recording.__dict__.get("diagnostics")
    source = diagnostics if diagnostics is not None else recording
    target.update({
        "source_environment": recording.source_environment or "production",
        "utm_source": getattr(source, "utm_source", None),
        "utm_medium": getattr(source, "utm_medium", None),
        "utm_campaign": getattr(source, "utm_campaign", None),
        "utm_term": getattr(source, "utm_term", None),
        "utm_content": getattr(source, "utm_content", None),
        "gclid": getattr(source, "gclid", None),
        "fbclid": getattr(source, "fbclid", None),
        "msclkid": getattr(source, "msclkid", None),
        "ttclid": getattr(source, "ttclid", None),
        "referrer_url": getattr(source, "referrer_url", None),
        "landing_page_url": getattr(source, "landing_page_url", None),
        "device": getattr(source, "device", None),
        "browser": getattr(source, "browser", None),
        "os": getattr(source, "os", None),
        "user_agent": getattr(source, "user_agent", None),
        "geo_country": getattr(source, "geo_country", None),
        "geo_region": getattr(source, "geo_region", None),
        "geo_city": getattr(source, "geo_city", None),
    })


async def _ensure_access_for_session_id(
    session_id: str,
    current_user: UserResponse,
    recording_repo: SessionRecordingRepository,
) -> None:
    recording = await recording_repo.get_by_session_id(session_id)
    if recording and recording.organization_id:
        ensure_user_org_access(current_user, str(recording.organization_id))


# Response Models
class SalesSummaryResponse(BaseModel):
    """Response model for sales summary."""
    session_recording_id: str
    organization_id: str
    email: Optional[str] = None
    primary_intent: Optional[str] = None
    summary_markdown: Optional[str] = None
    summary_plaintext: Optional[str] = None
    recap_email_content: Optional[str] = Field(None, description="The actual email summary that was sent to the user (or None if not sent)")
    qualification_status: Optional[str] = None
    updated_qualification_status: Optional[str] = None
    qualification_reason: Optional[str] = None
    booked_status: Optional[str] = None
    session_status: Optional[str] = None
    qualification_stage: Optional[str] = None
    budget_range: Optional[str] = None
    timeline: Optional[str] = None
    decision_maker_role: Optional[str] = None
    is_decision_maker: Optional[bool] = None
    buying_intent: Optional[str] = None
    engagement_level: Optional[str] = None
    sentiment: Optional[str] = None
    confidence_score: Optional[float] = None
    next_steps: Optional[List[str]] = None
    created_at: Optional[str] = None
    started_at: Optional[str] = None
    duration_seconds: Optional[int] = Field(None, description="Session duration in seconds calculated from start_time and end_time")
    audio_recording_url: Optional[str] = Field(None, description="URL to the audio recording of the session")
    source_environment: str = "production"
    utm_source: Optional[str] = None
    utm_medium: Optional[str] = None
    utm_campaign: Optional[str] = None
    utm_term: Optional[str] = None
    utm_content: Optional[str] = None
    gclid: Optional[str] = None
    fbclid: Optional[str] = None
    msclkid: Optional[str] = None
    ttclid: Optional[str] = None
    referrer_url: Optional[str] = None
    landing_page_url: Optional[str] = None
    device: Optional[str] = None
    browser: Optional[str] = None
    os: Optional[str] = None
    user_agent: Optional[str] = None
    geo_country: Optional[str] = None
    geo_region: Optional[str] = None
    geo_city: Optional[str] = None


class UpdateQualificationStatusRequest(BaseModel):
    """Request model for updating qualification status."""
    qualification_status: str = Field(..., description="Qualification status (qualified, unqualified, unknown)")


class ConversationTimelineEventResponse(BaseModel):
    """Response model for conversation timeline event."""
    id: str
    session_recording_id: str
    sequence_order: int
    milestone_type: Optional[str] = None
    description: str
    timestamp_offset_s: Optional[int] = None
    features_mentioned: Optional[List[str]] = None
    created_at: Optional[str] = None


class TopicResponse(BaseModel):
    """Response model for topic."""
    id: str
    session_recording_id: str
    topic: str
    interest_level: Optional[str] = None
    time_discussed_s: Optional[int] = None
    outcome: Optional[str] = None
    created_at: Optional[str] = None


class ObjectionResponse(BaseModel):
    """Response model for objection."""
    id: str
    session_recording_id: str
    objection_type: Optional[str] = None
    description: str
    severity: Optional[str] = None
    handled: Optional[bool] = None
    resolution_notes: Optional[str] = None
    timestamp_offset_s: Optional[int] = None
    created_at: Optional[str] = None


class TranscriptEntryResponse(BaseModel):
    """Response model for transcript entry."""
    id: str
    speaker: str
    text: str
    timestamp: Optional[str] = None
    has_snapshot: Optional[bool] = None
    sequence_number: int


class ToolCallResponse(BaseModel):
    """Response model for a tool call."""
    id: str
    tool_name: str
    status: str
    outputs_json: Optional[Dict[str, Any]] = None
    sequence: int
    created_at: Optional[str] = None


class SessionSalesAnalyticsResponse(BaseModel):
    """Complete sales analytics for a session."""
    sales_summary: Optional[SalesSummaryResponse] = None
    conversation_timeline: List[ConversationTimelineEventResponse] = []
    topics: List[TopicResponse] = []
    objections: List[ObjectionResponse] = []
    transcripts: List[TranscriptEntryResponse] = []
    tool_calls: List[ToolCallResponse] = []


class SessionsListResponse(BaseModel):
    """Response for sessions list."""
    sessions: List[SalesSummaryResponse]
    total: int
    limit: int
    offset: int


# Endpoints

@router.get("/sessions/{session_id}", response_model=SessionSalesAnalyticsResponse)
async def get_session_sales_analytics(
    session_id: str = Path(..., description="Session recording ID"),
    current_user: UserResponse = Depends(get_current_user),
):
    """
    Get complete sales analytics for a session.

    Returns sales summary, conversation timeline, topics discussed, and objections raised.

    Args:
        session_id: Session recording UUID

    Returns:
        Complete sales analytics data

    Raises:
        HTTPException: 404 if session not found, 500 for server errors
    """
    try:
        async with get_postgres_session() as session:
            # Initialize repositories
            sales_summary_repo = SessionSalesSummaryRepository(session)
            timeline_repo = SessionConversationTimelineRepository(session)
            topics_repo = SessionTopicsRepository(session)
            objections_repo = SessionObjectionsRepository(session)
            transcript_repo = SessionTranscriptRepository(session)
            recording_repo = SessionRecordingRepository(session)
            tool_call_repo = SessionToolCallRepository(session)

            await _ensure_access_for_session_id(session_id, current_user, recording_repo)

            # Get sales summary
            sales_summary = await sales_summary_repo.get_by_session_id(session_id)

            if not sales_summary:
                return SessionSalesAnalyticsResponse(
                    sales_summary=None,
                    conversation_timeline=[],
                    topics=[],
                    objections=[],
                    transcripts=[]
                )

            # Get session recording for recap_email_content
            session_recording = await recording_repo.get_by_session_id(session_id)

            # Get related analytics
            timeline_events = await timeline_repo.get_by_session_id(session_id)
            topics = await topics_repo.get_by_session_id(session_id)
            objections = await objections_repo.get_by_session_id(session_id)
            transcript_entries = await transcript_repo.get_by_session_id_ordered(session_id)
            tool_calls = await tool_call_repo.get_by_session_id_ordered(session_id, status="success")

            # Build sales summary response with recap_email_content and audio_recording_url from session_recording
            sales_summary_dict = sales_summary.to_dict()
            if session_recording:
                sales_summary_dict["recap_email_content"] = session_recording.recap_email_content
                sales_summary_dict["audio_recording_url"] = session_recording.audio_recording_url
                sales_summary_dict["started_at"] = (
                    session_recording.start_time.isoformat() if session_recording.start_time else (
                        session_recording.created_at.isoformat() if session_recording.created_at else None
                    )
                )
                if session_recording.start_time and session_recording.end_time:
                    sales_summary_dict["duration_seconds"] = int(
                        (session_recording.end_time - session_recording.start_time).total_seconds()
                    )
                else:
                    sales_summary_dict["duration_seconds"] = session_recording.audio_duration_seconds
                _apply_tracking_fields(sales_summary_dict, session_recording)

            # Build response
            return SessionSalesAnalyticsResponse(
                sales_summary=SalesSummaryResponse(**sales_summary_dict),
                conversation_timeline=[
                    ConversationTimelineEventResponse(**event.to_dict())
                    for event in timeline_events
                ],
                topics=[
                    TopicResponse(**topic.to_dict())
                    for topic in topics
                ],
                objections=[
                    ObjectionResponse(**objection.to_dict())
                    for objection in objections
                ],
                transcripts=[
                    TranscriptEntryResponse(
                        id=str(entry.id),
                        speaker=entry.speaker,
                        text=entry.text,
                        timestamp=entry.timestamp.isoformat() if entry.timestamp else None,
                        has_snapshot=entry.has_snapshot,
                        sequence_number=entry.sequence_number
                    )
                    for entry in transcript_entries
                ],
                tool_calls=[
                    ToolCallResponse(
                        id=str(tc.id),
                        tool_name=tc.tool_name,
                        status=tc.status,
                        outputs_json=tc.outputs_json,
                        sequence=tc.sequence,
                        created_at=tc.created_at.isoformat() if tc.created_at else None,
                    )
                    for tc in tool_calls
                ],
            )

    except Exception as e:
        logger.error("Error getting sales analytics for session %s", session_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/sessions/{session_id}/summary", response_model=SalesSummaryResponse)
async def get_session_sales_summary(
    session_id: str = Path(..., description="Session recording ID"),
    current_user: UserResponse = Depends(get_current_user),
):
    """
    Get sales summary for a session.

    Returns core sales data including outcome, qualification, and BANT/MEDDIC metrics.

    Args:
        session_id: Session recording UUID

    Returns:
        Sales summary data

    Raises:
        HTTPException: 404 if session not found, 500 for server errors
    """
    try:
        async with get_postgres_session() as session:
            sales_summary_repo = SessionSalesSummaryRepository(session)
            recording_repo = SessionRecordingRepository(session)

            sales_summary = await sales_summary_repo.get_by_session_id(session_id)

            if not sales_summary:
                raise HTTPException(status_code=404, detail=f"Sales summary not found for session {session_id}")

            ensure_user_org_access(current_user, str(sales_summary.organization_id))

            # Get audio_recording_url from session_recording
            sales_summary_dict = sales_summary.to_dict()
            session_recording = await recording_repo.get_by_session_id(session_id)
            if session_recording:
                sales_summary_dict["audio_recording_url"] = session_recording.audio_recording_url
                sales_summary_dict["started_at"] = (
                    session_recording.start_time.isoformat() if session_recording.start_time else (
                        session_recording.created_at.isoformat() if session_recording.created_at else None
                    )
                )
                if session_recording.start_time and session_recording.end_time:
                    sales_summary_dict["duration_seconds"] = int(
                        (session_recording.end_time - session_recording.start_time).total_seconds()
                    )
                else:
                    sales_summary_dict["duration_seconds"] = session_recording.audio_duration_seconds
                _apply_tracking_fields(sales_summary_dict, session_recording)

            return SalesSummaryResponse(**sales_summary_dict)

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error getting sales summary for session %s", session_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.patch("/sessions/{session_id}/qualification-status", response_model=SalesSummaryResponse)
async def update_session_qualification_status(
    payload: UpdateQualificationStatusRequest,
    session_id: str = Path(..., description="Session recording ID"),
    current_user: UserResponse = Depends(get_current_user),
):
    """
    Update the qualification status for a session sales summary.
    """
    try:
        normalized = (payload.qualification_status or "").strip().lower()
        allowed = {"qualified", "unqualified", "unknown"}
        if normalized not in allowed:
            raise HTTPException(status_code=400, detail="Invalid qualification status value")

        async with get_postgres_session() as session:
            sales_summary_repo = SessionSalesSummaryRepository(session)
            recording_repo = SessionRecordingRepository(session)

            sales_summary = await sales_summary_repo.get_by_session_id(session_id)
            if not sales_summary:
                raise HTTPException(status_code=404, detail=f"Sales summary not found for session {session_id}")

            ensure_user_org_access(current_user, str(sales_summary.organization_id))

            updated_summary = await sales_summary_repo.update_sales_summary(
                session_id,
                {"updated_qualification_status": normalized}
            )

            if not updated_summary:
                raise HTTPException(status_code=404, detail=f"Sales summary not found for session {session_id}")

            sales_summary_dict = updated_summary.to_dict()
            session_recording = await recording_repo.get_by_session_id(session_id)
            if session_recording:
                sales_summary_dict["audio_recording_url"] = session_recording.audio_recording_url
                sales_summary_dict["started_at"] = (
                    session_recording.start_time.isoformat() if session_recording.start_time else (
                        session_recording.created_at.isoformat() if session_recording.created_at else None
                    )
                )
                if session_recording.start_time and session_recording.end_time:
                    sales_summary_dict["duration_seconds"] = int(
                        (session_recording.end_time - session_recording.start_time).total_seconds()
                    )
                else:
                    sales_summary_dict["duration_seconds"] = session_recording.audio_duration_seconds
                _apply_tracking_fields(sales_summary_dict, session_recording)

            return SalesSummaryResponse(**sales_summary_dict)

    except HTTPException:
        raise
    except Exception:
        logger.error("Error updating qualification status for session %s", session_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/sessions/{session_id}/timeline", response_model=List[ConversationTimelineEventResponse])
async def get_session_timeline(
    session_id: str = Path(..., description="Session recording ID"),
    current_user: UserResponse = Depends(get_current_user),
):
    """
    Get conversation timeline for a session.

    Returns key moments in the conversation ordered by sequence.

    Args:
        session_id: Session recording UUID

    Returns:
        List of timeline events

    Raises:
        HTTPException: 500 for server errors
    """
    try:
        async with get_postgres_session() as session:
            timeline_repo = SessionConversationTimelineRepository(session)
            recording_repo = SessionRecordingRepository(session)

            await _ensure_access_for_session_id(session_id, current_user, recording_repo)
            timeline_events = await timeline_repo.get_by_session_id(session_id)

            return [
                ConversationTimelineEventResponse(**event.to_dict())
                for event in timeline_events
            ]

    except Exception as e:
        print(f"Error getting timeline for session {session_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/sessions/{session_id}/topics", response_model=List[TopicResponse])
async def get_session_topics(
    session_id: str = Path(..., description="Session recording ID"),
    interest_level: Optional[str] = Query(None, description="Filter by interest level (high, medium, low)"),
    current_user: UserResponse = Depends(get_current_user),
):
    """
    Get topics discussed in a session.

    Optionally filter by interest level.

    Args:
        session_id: Session recording UUID
        interest_level: Optional filter by interest level

    Returns:
        List of topics

    Raises:
        HTTPException: 500 for server errors
    """
    try:
        async with get_postgres_session() as session:
            topics_repo = SessionTopicsRepository(session)
            recording_repo = SessionRecordingRepository(session)

            await _ensure_access_for_session_id(session_id, current_user, recording_repo)

            if interest_level:
                topics = await topics_repo.find_many({
                    "session_recording_id": session_id,
                    "interest_level": interest_level
                })
            else:
                topics = await topics_repo.get_by_session_id(session_id)

            return [
                TopicResponse(**topic.to_dict())
                for topic in topics
            ]

    except Exception as e:
        print(f"Error getting topics for session {session_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/sessions/{session_id}/objections", response_model=List[ObjectionResponse])
async def get_session_objections(
    session_id: str = Path(..., description="Session recording ID"),
    unhandled_only: bool = Query(False, description="Show only unhandled objections"),
    current_user: UserResponse = Depends(get_current_user),
):
    """
    Get objections raised in a session.

    Optionally filter to show only unhandled objections.

    Args:
        session_id: Session recording UUID
        unhandled_only: If true, only return unhandled objections

    Returns:
        List of objections

    Raises:
        HTTPException: 500 for server errors
    """
    try:
        async with get_postgres_session() as session:
            objections_repo = SessionObjectionsRepository(session)
            recording_repo = SessionRecordingRepository(session)

            await _ensure_access_for_session_id(session_id, current_user, recording_repo)

            if unhandled_only:
                objections = await objections_repo.get_unhandled_objections(session_id)
            else:
                objections = await objections_repo.get_by_session_id(session_id)

            return [
                ObjectionResponse(**objection.to_dict())
                for objection in objections
            ]

    except Exception as e:
        print(f"Error getting objections for session {session_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/organizations/{organization_id}/sessions", response_model=SessionsListResponse)
async def get_sessions(
    organization_id: str = Path(..., description="Organization ID (UUID or legacy Firestore ID)"),
    search: Optional[str] = Query(None, description="Search by email (partial match, case-insensitive)"),
    buying_intent: Optional[str] = Query(None, description="Filter by buying intent (low, medium, high). Comma-separated allowed."),
    qualification_status: Optional[str] = Query(None, description="Filter by qualification status (qualified, unqualified, unknown). Comma-separated allowed."),
    booked_status: Optional[str] = Query(None, description="Filter by booked status (booked, not_booked). Comma-separated allowed."),
    session_status: Optional[str] = Query(None, description="Filter by session status (active, inactive). Comma-separated allowed."),
    source_environment: Optional[str] = Query("production", description="Filter by source environment (production, staging). Comma-separated allowed. Defaults to production."),
    date_from: Optional[datetime] = Query(None, description="Filter by start time from date"),
    date_to: Optional[datetime] = Query(None, description="Filter by start time to date"),
    target_session_id: Optional[str] = Query(None, description="Session recording ID to navigate to. Overrides offset to the page containing this session."),
    limit: int = Query(50, description="Maximum number of sessions to return"),
    offset: int = Query(0, description="Number of sessions to skip"),
    current_user: UserResponse = Depends(get_current_user),
):
    """
    Get sales sessions for an organization with optional filters and pagination.
    """
    try:
        async with get_postgres_session() as session:
            org_repo = OrganizationRepository(session)

            if UUIDUtils.is_valid_uuid(organization_id):
                organization = await org_repo.get_by_id(organization_id)
            else:
                organization = await org_repo.get_by_legacy_firestore_id(organization_id)

            if not organization:
                raise HTTPException(status_code=404, detail=f"Organization not found: {organization_id}")

            org_id = str(organization.id)
            ensure_user_org_access(current_user, org_id)

            filters = [SessionSalesSummary.organization_id == org_id]
            if buying_intent:
                intent_values = [v.strip() for v in buying_intent.split(",") if v.strip()]
                if intent_values:
                    filters.append(SessionSalesSummary.buying_intent.in_(intent_values))
            if qualification_status:
                status_values = [v.strip() for v in qualification_status.split(",") if v.strip()]
                if status_values:
                    filters.append(
                        func.coalesce(
                            SessionSalesSummary.updated_qualification_status,
                            SessionSalesSummary.qualification_status
                        ).in_(status_values)
                    )
            if booked_status:
                booked_values = [v.strip() for v in booked_status.split(",") if v.strip()]
                if booked_values:
                    filters.append(SessionSalesSummary.booked_status.in_(booked_values))
            if session_status:
                session_values = [v.strip() for v in session_status.split(",") if v.strip()]
                if session_values:
                    filters.append(SessionSalesSummary.session_status.in_(session_values))
            environment_values = [
                v.strip().lower()
                for v in (source_environment or "production").split(",")
                if v.strip()
            ] or ["production"]
            invalid_values = [v for v in environment_values if v not in {"production", "staging"}]
            if invalid_values:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid source_environment value(s): {', '.join(invalid_values)}",
                )
            filters.append(SessionRecording.source_environment.in_(environment_values))
            if date_from:
                filters.append(SessionRecording.start_time >= date_from)
            if date_to:
                filters.append(SessionRecording.start_time <= date_to)
            if search:
                search_term = f"%{search.strip()}%"
                filters.append(SessionSalesSummary.email.ilike(search_term))

            base_query = (
                select(SessionSalesSummary, SessionRecording)
                .join(
                    SessionRecording,
                    SessionSalesSummary.session_recording_id == SessionRecording.id,
                )
                .options(joinedload(SessionRecording.diagnostics))
                .where(and_(*filters))
                .order_by(SessionRecording.start_time.desc())
            )

            count_query = (
                select(func.count())
                .select_from(
                    SessionSalesSummary.__table__.join(
                        SessionRecording.__table__,
                        SessionSalesSummary.session_recording_id == SessionRecording.id,
                    )
                )
                .where(and_(*filters))
            )

            total_result = await session.execute(count_query)
            total = total_result.scalar_one()

            # Override offset to the page containing the target session
            if target_session_id:
                target_time_result = await session.execute(
                    select(SessionRecording.start_time).where(
                        SessionRecording.id == target_session_id
                    )
                )
                target_time = target_time_result.scalar_one_or_none()
                if target_time is not None:
                    # Count sessions that appear before the target (sort is start_time desc)
                    before_count_query = (
                        select(func.count())
                        .select_from(
                            SessionSalesSummary.__table__.join(
                                SessionRecording.__table__,
                                SessionSalesSummary.session_recording_id == SessionRecording.id,
                            )
                        )
                        .where(and_(*filters, SessionRecording.start_time > target_time))
                    )
                    before_result = await session.execute(before_count_query)
                    before_count = before_result.scalar_one()
                    offset = (before_count // limit) * limit

            result = await session.execute(base_query.limit(limit).offset(offset))
            rows = result.all()

            response_sessions = []
            for summary, recording in rows:
                session_dict = summary.to_dict()
                if recording:
                    if recording.start_time and recording.end_time:
                        session_dict["duration_seconds"] = int(
                            (recording.end_time - recording.start_time).total_seconds()
                        )
                    else:
                        session_dict["duration_seconds"] = None
                    session_dict["audio_recording_url"] = recording.audio_recording_url
                    session_dict["started_at"] = (
                        recording.start_time.isoformat() if recording.start_time else (
                            recording.created_at.isoformat() if recording.created_at else None
                        )
                    )
                    _apply_tracking_fields(session_dict, recording)
                else:
                    session_dict["duration_seconds"] = None
                    session_dict["audio_recording_url"] = None
                    session_dict["started_at"] = None
                    session_dict["source_environment"] = "production"
                response_sessions.append(SalesSummaryResponse(**session_dict))

            return SessionsListResponse(
                sessions=response_sessions,
                total=total,
                limit=limit,
                offset=offset,
            )

    except HTTPException:
        raise
    except Exception as e:
        print(f"Error getting sessions for organization {organization_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")
