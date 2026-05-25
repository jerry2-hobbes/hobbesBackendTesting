"""
Dashboard API endpoints for FastAPI.
Provides aggregated metrics for the dashboard including session counts, qualification rates, and time series data.
"""

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Query, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select, func, and_, case, extract

from db.postgres.postgres_session import get_postgres_session
from db.models.session_recording import SessionRecording
from db.models.session_sales_summary import SessionSalesSummary
from db.models.session_diagnostics import SessionDiagnostics
from db.repositories.organization_repository import OrganizationRepository
from common.uuid_utils import UUIDUtils
from auth.dependencies import get_current_user, ensure_user_org_access
from auth.schemas import UserResponse


# Create router
router = APIRouter(prefix="/api/dashboard", tags=["Dashboard"])


# Response Models
class TimeSeriesDataPoint(BaseModel):
    """Single data point in a time series."""
    date: str
    value: float


class DashboardTimeSeries(BaseModel):
    """Time series data for dashboard sparklines."""
    totalSessions: List[TimeSeriesDataPoint] = []
    qualificationRate: List[TimeSeriesDataPoint] = []
    avgDuration: List[TimeSeriesDataPoint] = []
    highIntentLeads: List[TimeSeriesDataPoint] = []


class SourceCount(BaseModel):
    """Traffic source with count."""
    source: str
    count: int


class DashboardMetricsResponse(BaseModel):
    """Response model for dashboard metrics."""
    totalDemos: int = 0
    qualificationRate: float = 0.0
    qualifiedCount: int = 0
    unqualifiedCount: int = 0
    avgSessionLengthSeconds: float = 0.0
    highIntentLeads: int = 0
    bookedCount: int = 0
    activeCount: int = 0
    inactiveCount: int = 0
    mobileCount: int = 0
    desktopCount: int = 0
    topSources: List[SourceCount] = []
    timeSeries: DashboardTimeSeries = Field(default_factory=DashboardTimeSeries)
    totalDemosChange: Optional[float] = None
    qualificationRateChange: Optional[float] = None
    avgSessionLengthChange: Optional[float] = None
    highIntentLeadsChange: Optional[float] = None


# Helpers

def _pct_change(current: float, previous: float) -> Optional[float]:
    """Calculate percentage change. Returns 100.0 for 0→N growth, None for 0→0."""
    if previous == 0:
        return 100.0 if current > 0 else None
    return round(((current - previous) / previous) * 100, 1)


async def _query_aggregate_metrics(session, org_id: str, start_date: datetime, end_date: datetime):
    """Run the aggregate metrics query for a given date range."""
    metrics_stmt = select(
        func.count(SessionSalesSummary.session_recording_id).label('total_demos'),
        func.count(case((SessionSalesSummary.qualification_status == 'qualified', 1))).label('qualified_count'),
        func.count(case((SessionSalesSummary.qualification_status == 'unqualified', 1))).label('unqualified_count'),
        func.count(case((SessionSalesSummary.booked_status == 'booked', 1))).label('booked_count'),
        func.count(case((SessionSalesSummary.buying_intent == 'high', 1))).label('high_intent_count'),
        func.count(case((SessionSalesSummary.session_status == 'active', 1))).label('active_count'),
        func.count(case((SessionSalesSummary.session_status == 'inactive', 1))).label('inactive_count'),
        func.count(case((SessionDiagnostics.device == 'mobile', 1))).label('mobile_count'),
        func.count(case((SessionDiagnostics.device == 'desktop', 1))).label('desktop_count'),
        func.avg(
            extract('epoch', SessionRecording.end_time) - extract('epoch', SessionRecording.start_time)
        ).label('avg_duration_seconds')
    ).select_from(
        SessionSalesSummary.__table__.join(
            SessionRecording.__table__,
            SessionSalesSummary.session_recording_id == SessionRecording.id
        ).outerjoin(
            SessionDiagnostics.__table__,
            SessionDiagnostics.session_recording_id == SessionRecording.id
        )
    ).where(
        and_(
            SessionSalesSummary.organization_id == org_id,
            SessionRecording.start_time >= start_date,
            SessionRecording.start_time < end_date,
        )
    )
    result = await session.execute(metrics_stmt)
    return result.one()


# Endpoints

@router.get("/organizations/{organization_id}/metrics", response_model=DashboardMetricsResponse)
async def get_dashboard_metrics(
    organization_id: str = Path(..., description="Organization ID (UUID or legacy Firestore ID)"),
    days: int = Query(30, description="Number of days to include in time series data"),
    current_user: UserResponse = Depends(get_current_user),
):
    """
    Get aggregated dashboard metrics for an organization.

    Returns qualification counts, session status, device and source breakdowns, and time series data.
    """
    try:
        async with get_postgres_session() as session:
            # Resolve organization
            org_repo = OrganizationRepository(session)

            if UUIDUtils.is_valid_uuid(organization_id):
                organization = await org_repo.get_by_id(organization_id)
            else:
                organization = await org_repo.get_by_legacy_firestore_id(organization_id)

            if not organization:
                raise HTTPException(status_code=404, detail=f"Organization not found: {organization_id}")

            org_id = str(organization.id)
            ensure_user_org_access(current_user, org_id)

            # Date boundaries for the current period
            end_date = datetime.utcnow()
            start_date = end_date - timedelta(days=days)

            # Previous period of equal length
            prev_end = start_date
            prev_start = prev_end - timedelta(days=days)

            # Query aggregated metrics joining sales_summary, recordings, and diagnostics
            current_row = await _query_aggregate_metrics(session, org_id, start_date, end_date)
            prev_row = await _query_aggregate_metrics(session, org_id, prev_start, prev_end)

            total_demos = current_row.total_demos or 0
            qualified_count = current_row.qualified_count or 0
            unqualified_count = current_row.unqualified_count or 0
            booked_count = current_row.booked_count or 0
            high_intent_count = current_row.high_intent_count or 0
            active_count = current_row.active_count or 0
            inactive_count = current_row.inactive_count or 0
            mobile_count = current_row.mobile_count or 0
            desktop_count = current_row.desktop_count or 0
            avg_duration_seconds = float(current_row.avg_duration_seconds or 0)

            # Qualification rate: qualified + booked / total
            qualification_rate = 0.0
            if total_demos > 0:
                qualification_rate = ((qualified_count + booked_count) / total_demos) * 100

            # Previous period qualification rate
            prev_total = prev_row.total_demos or 0
            prev_qualified = prev_row.qualified_count or 0
            prev_booked = prev_row.booked_count or 0
            prev_qual_rate = 0.0
            if prev_total > 0:
                prev_qual_rate = ((prev_qualified + prev_booked) / prev_total) * 100

            prev_high_intent = prev_row.high_intent_count or 0
            prev_avg_duration = float(prev_row.avg_duration_seconds or 0)

            # Top traffic sources (scoped to current period)
            source_stmt = select(
                func.coalesce(SessionDiagnostics.utm_source, 'direct').label('source'),
                func.count().label('count')
            ).select_from(
                SessionSalesSummary.__table__.join(
                    SessionRecording.__table__,
                    SessionSalesSummary.session_recording_id == SessionRecording.id
                ).outerjoin(
                    SessionDiagnostics.__table__,
                    SessionDiagnostics.session_recording_id == SessionRecording.id
                )
            ).where(
                and_(
                    SessionSalesSummary.organization_id == org_id,
                    SessionRecording.start_time >= start_date,
                    SessionRecording.start_time < end_date,
                )
            ).group_by('source').order_by(func.count().desc()).limit(5)

            source_result = await session.execute(source_stmt)
            top_sources = [
                SourceCount(source=row.source, count=row.count)
                for row in source_result.all()
            ]

            # Get time series data for sparklines
            time_series = await _get_time_series_data(session, org_id, days)

            return DashboardMetricsResponse(
                totalDemos=total_demos,
                qualificationRate=round(qualification_rate, 1),
                qualifiedCount=qualified_count,
                unqualifiedCount=unqualified_count,
                avgSessionLengthSeconds=round(avg_duration_seconds, 0),
                highIntentLeads=high_intent_count,
                bookedCount=booked_count,
                activeCount=active_count,
                inactiveCount=inactive_count,
                mobileCount=mobile_count,
                desktopCount=desktop_count,
                topSources=top_sources,
                timeSeries=time_series,
                totalDemosChange=_pct_change(total_demos, prev_total),
                qualificationRateChange=_pct_change(qualification_rate, prev_qual_rate),
                avgSessionLengthChange=_pct_change(avg_duration_seconds, prev_avg_duration),
                highIntentLeadsChange=_pct_change(high_intent_count, prev_high_intent),
            )

    except HTTPException:
        raise
    except Exception as e:
        print(f"Error getting dashboard metrics for organization {organization_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


async def _get_time_series_data(session, org_id: str, days: int) -> DashboardTimeSeries:
    """
    Get time series data for dashboard sparklines.

    Aggregates daily data for the specified number of days.
    """
    try:
        # Calculate date range
        end_date = datetime.utcnow()
        start_date = end_date - timedelta(days=days)

        # Query daily aggregates
        daily_stmt = select(
            func.date(SessionRecording.start_time).label('session_date'),
            func.count(SessionSalesSummary.session_recording_id).label('total'),
            func.count(case((
                (SessionSalesSummary.qualification_status == 'qualified') | (SessionSalesSummary.booked_status == 'booked'), 1
            ))).label('qualified'),
            func.count(case((SessionSalesSummary.buying_intent == 'high', 1))).label('high_intent'),
            func.avg(
                extract('epoch', SessionRecording.end_time) - extract('epoch', SessionRecording.start_time)
            ).label('avg_duration')
        ).select_from(
            SessionSalesSummary.__table__.join(
                SessionRecording.__table__,
                SessionSalesSummary.session_recording_id == SessionRecording.id
            )
        ).where(
            and_(
                SessionSalesSummary.organization_id == org_id,
                SessionRecording.start_time >= start_date,
                SessionRecording.start_time < end_date
            )
        ).group_by(
            func.date(SessionRecording.start_time)
        ).order_by(
            func.date(SessionRecording.start_time)
        )

        result = await session.execute(daily_stmt)
        rows = result.all()

        # Build time series
        total_sessions = []
        qualification_rate = []
        avg_duration = []
        high_intent_leads = []

        for row in rows:
            if not row.session_date:
                continue
            date_str = row.session_date.isoformat()

            total_sessions.append(TimeSeriesDataPoint(
                date=date_str,
                value=float(row.total or 0)
            ))

            # Calculate daily qualification rate
            daily_rate = 0.0
            if row.total and row.total > 0:
                daily_rate = (float(row.qualified or 0) / float(row.total)) * 100
            qualification_rate.append(TimeSeriesDataPoint(
                date=date_str,
                value=round(daily_rate, 1)
            ))

            avg_duration.append(TimeSeriesDataPoint(
                date=date_str,
                value=round(float(row.avg_duration or 0), 0)
            ))

            high_intent_leads.append(TimeSeriesDataPoint(
                date=date_str,
                value=float(row.high_intent or 0)
            ))

        return DashboardTimeSeries(
            totalSessions=total_sessions,
            qualificationRate=qualification_rate,
            avgDuration=avg_duration,
            highIntentLeads=high_intent_leads
        )

    except Exception as e:
        print(f"Error getting time series data: {e}")
        # Return empty time series on error
        return DashboardTimeSeries()
