"""
People API endpoints for FastAPI.
Provides endpoints for person-level analytics: list, metrics, detail, qualification updates, and CSV export.
"""

import csv
import io
import logging
from datetime import datetime
from typing import Any, AsyncGenerator, Dict, Optional

from fastapi import APIRouter, HTTPException, Path, Query, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy import select, func, and_

from db.postgres.postgres_session import get_postgres_session
from db.repositories.people_profile_repository import PeopleProfileRepository
from db.repositories.organization_repository import OrganizationRepository
from db.models.session_recording import SessionRecording
from db.models.session_sales_summary import SessionSalesSummary
from db.models.session_diagnostics import SessionDiagnostics
from common.uuid_utils import UUIDUtils
from auth.dependencies import get_current_user, ensure_user_org_access
from auth.schemas import UserResponse
from people.schemas import (
    PeopleMetricsResponse,
    PersonSummary,
    PeopleListResponse,
    PersonSessionSummary,
    PersonDetailResponse,
    UpdatePersonQualificationRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/people", tags=["People"])


# ─── Helpers ──────────────────────────────────────────────────────────────────

async def _resolve_org(session, organization_id: str, current_user: UserResponse):
    """Resolve org by UUID or legacy ID and verify access."""
    org_repo = OrganizationRepository(session)
    if UUIDUtils.is_valid_uuid(organization_id):
        organization = await org_repo.get_by_id(organization_id)
    else:
        organization = await org_repo.get_by_legacy_firestore_id(organization_id)

    if not organization:
        raise HTTPException(status_code=404, detail=f"Organization not found: {organization_id}")

    org_id = str(organization.id)
    ensure_user_org_access(current_user, org_id)
    return org_id


def _format_duration(seconds: Optional[int]) -> str:
    """Format seconds into a readable duration string."""
    if not seconds or seconds <= 0:
        return "0m"
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    if hours > 0:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


async def _stream_people_csv_rows(
    org_id: str,
    filters: Dict[str, Any],
    page_size: int = 1000,
) -> AsyncGenerator[str, None]:
    """Stream CSV rows in pages to avoid loading large exports into memory."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Email", "Total Sessions", "Last Seen", "Time Spent", "Source", "Location", "Qualification", "Intent"])
    yield output.getvalue()
    output.seek(0)
    output.truncate(0)

    async with get_postgres_session() as session:
        people_repo = PeopleProfileRepository(session)
        offset = 0

        while True:
            people = await people_repo.get_people_list(
                org_id,
                filters=filters,
                limit=page_size,
                offset=offset,
            )
            if not people:
                break

            for p in people:
                qual = p.updated_qualification_status or p.qualification_status or ""
                writer.writerow([
                    p.email,
                    p.total_sessions,
                    p.last_seen_at.isoformat() if p.last_seen_at else "",
                    _format_duration(p.total_time_spent_seconds),
                    p.last_source or "",
                    p.last_location or "",
                    qual,
                    p.buying_intent or "",
                ])

            yield output.getvalue()
            output.seek(0)
            output.truncate(0)

            offset += len(people)
            if len(people) < page_size:
                break


# ─── Endpoints ────────────────────────────────────────────────────────────────

@router.get("/organizations/{organization_id}/metrics", response_model=PeopleMetricsResponse)
async def get_people_metrics(
    organization_id: str = Path(..., description="Organization ID"),
    date_from: Optional[datetime] = Query(None, description="Filter by last_seen_at from date"),
    date_to: Optional[datetime] = Query(None, description="Filter by last_seen_at to date"),
    current_user: UserResponse = Depends(get_current_user),
):
    """Get aggregate metrics for the People section."""
    try:
        async with get_postgres_session() as session:
            org_id = await _resolve_org(session, organization_id, current_user)
            people_repo = PeopleProfileRepository(session)
            metrics = await people_repo.get_metrics(org_id, date_from=date_from, date_to=date_to)
            return PeopleMetricsResponse(**metrics)
    except HTTPException:
        raise
    except Exception:
        logger.error("Error getting people metrics for org %s", organization_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/organizations/{organization_id}/list", response_model=PeopleListResponse)
async def get_people_list(
    organization_id: str = Path(..., description="Organization ID"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    search: Optional[str] = Query(None, description="Search by email (partial match)"),
    buying_intent: Optional[str] = Query(None, description="Filter by buying intent (comma-sep)"),
    qualification_status: Optional[str] = Query(None, description="Filter by qualification (comma-sep)"),
    source: Optional[str] = Query(None, description="Filter by source (partial match)"),
    date_from: Optional[datetime] = Query(None, description="Filter by last_seen_at from"),
    date_to: Optional[datetime] = Query(None, description="Filter by last_seen_at to"),
    current_user: UserResponse = Depends(get_current_user),
):
    """Get paginated list of people for an organization."""
    try:
        async with get_postgres_session() as session:
            org_id = await _resolve_org(session, organization_id, current_user)
            people_repo = PeopleProfileRepository(session)

            filters = {}
            if search:
                filters["search"] = search
            if buying_intent:
                filters["buying_intent"] = buying_intent
            if qualification_status:
                filters["qualification_status"] = qualification_status
            if source:
                filters["source"] = source
            if date_from:
                filters["date_from"] = date_from
            if date_to:
                filters["date_to"] = date_to

            people = await people_repo.get_people_list(org_id, filters=filters, limit=limit, offset=offset)
            total = await people_repo.get_people_count(org_id, filters=filters)

            return PeopleListResponse(
                people=[PersonSummary(**p.to_dict()) for p in people],
                total=total,
                limit=limit,
                offset=offset,
            )
    except HTTPException:
        raise
    except Exception:
        logger.error("Error getting people list for org %s", organization_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/organizations/{organization_id}/person", response_model=PersonDetailResponse)
async def get_person_detail(
    organization_id: str = Path(..., description="Organization ID"),
    email: str = Query(..., description="Person email"),
    current_user: UserResponse = Depends(get_current_user),
):
    """Get person detail with all their sessions."""
    try:
        async with get_postgres_session() as session:
            org_id = await _resolve_org(session, organization_id, current_user)
            people_repo = PeopleProfileRepository(session)

            normalized_email = email.strip().lower()
            profile = await people_repo.get_by_org_and_email(org_id, normalized_email)
            if not profile:
                raise HTTPException(status_code=404, detail=f"Person not found: {email}")

            # Get all sessions for this person
            query = (
                select(SessionRecording, SessionSalesSummary, SessionDiagnostics)
                .outerjoin(
                    SessionSalesSummary,
                    SessionRecording.id == SessionSalesSummary.session_recording_id,
                )
                .outerjoin(
                    SessionDiagnostics,
                    SessionRecording.id == SessionDiagnostics.session_recording_id,
                )
                .where(
                    and_(
                        SessionRecording.organization_id == org_id,
                        func.lower(func.trim(SessionRecording.email)) == normalized_email,
                    )
                )
                .order_by(SessionRecording.start_time.desc().nullslast())
            )

            result = await session.execute(query)
            rows = result.all()

            sessions_list = []
            for recording, summary, diagnostics in rows:
                duration = None
                if recording.start_time and recording.end_time:
                    duration = int((recording.end_time - recording.start_time).total_seconds())
                elif recording.audio_duration_seconds:
                    duration = recording.audio_duration_seconds

                location_parts = []
                if diagnostics:
                    if diagnostics.geo_city:
                        location_parts.append(diagnostics.geo_city)
                    if diagnostics.geo_country:
                        location_parts.append(diagnostics.geo_country)

                sessions_list.append(PersonSessionSummary(
                    id=str(recording.id),
                    started_at=recording.start_time.isoformat() if recording.start_time else (
                        recording.created_at.isoformat() if recording.created_at else None
                    ),
                    duration_seconds=duration,
                    qualification_status=summary.qualification_status if summary else None,
                    updated_qualification_status=summary.updated_qualification_status if summary else None,
                    buying_intent=summary.buying_intent if summary else None,
                    summary_plaintext=summary.summary_plaintext if summary else None,
                    next_steps=summary.next_steps if summary else None,
                    sentiment=summary.sentiment if summary else None,
                    engagement_level=summary.engagement_level if summary else None,
                    source=diagnostics.utm_source if diagnostics else None,
                    location=", ".join(location_parts) if location_parts else None,
                    device=diagnostics.device if diagnostics else None,
                    audio_recording_url=recording.audio_recording_url,
                ))

            return PersonDetailResponse(
                person=PersonSummary(**profile.to_dict()),
                sessions=sessions_list,
            )

    except HTTPException:
        raise
    except Exception:
        logger.error("Error getting person detail for %s in org %s", email, organization_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.patch("/organizations/{organization_id}/person/qualification")
async def update_person_qualification(
    payload: UpdatePersonQualificationRequest,
    organization_id: str = Path(..., description="Organization ID"),
    current_user: UserResponse = Depends(get_current_user),
):
    """Update qualification status for a person (manual override)."""
    try:
        normalized = (payload.qualification_status or "").strip().lower()
        allowed = {"qualified", "unqualified", "unknown"}
        if normalized not in allowed:
            raise HTTPException(status_code=400, detail="Invalid qualification status value")

        async with get_postgres_session() as session:
            org_id = await _resolve_org(session, organization_id, current_user)
            people_repo = PeopleProfileRepository(session)

            updated = await people_repo.update_qualification(org_id, payload.email, normalized)
            if not updated:
                raise HTTPException(status_code=404, detail=f"Person not found: {payload.email}")

            return PersonSummary(**updated.to_dict())

    except HTTPException:
        raise
    except Exception:
        logger.error("Error updating qualification for person in org %s", organization_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/organizations/{organization_id}/export-csv")
async def export_people_csv(
    organization_id: str = Path(..., description="Organization ID"),
    search: Optional[str] = Query(None),
    buying_intent: Optional[str] = Query(None),
    qualification_status: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    date_from: Optional[datetime] = Query(None),
    date_to: Optional[datetime] = Query(None),
    current_user: UserResponse = Depends(get_current_user),
):
    """Export people list as CSV."""
    try:
        async with get_postgres_session() as session:
            org_id = await _resolve_org(session, organization_id, current_user)

        filters = {}
        if search:
            filters["search"] = search
        if buying_intent:
            filters["buying_intent"] = buying_intent
        if qualification_status:
            filters["qualification_status"] = qualification_status
        if source:
            filters["source"] = source
        if date_from:
            filters["date_from"] = date_from
        if date_to:
            filters["date_to"] = date_to

        return StreamingResponse(
            _stream_people_csv_rows(org_id, filters=filters),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=people_export.csv"},
        )

    except HTTPException:
        raise
    except Exception:
        logger.error("Error exporting people CSV for org %s", organization_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error")
