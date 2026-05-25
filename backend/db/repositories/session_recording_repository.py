"""
SessionRecording repository with session recording-specific operations.
"""

from typing import List, Optional, Dict, Any
from datetime import datetime, timedelta
from sqlalchemy import select, and_, func, case, or_
from sqlalchemy.orm import joinedload
from .base_repository import BaseRepository
from ..models.session_recording import SessionRecording
from ..models.session_insights import SessionInsights

class SessionRecordingRepository(BaseRepository[SessionRecording]):
    """Repository for SessionRecording operations."""
    
    def __init__(self, session):
        super().__init__(session, SessionRecording)
    
    async def get_by_session_id(self, session_id: str) -> Optional[SessionRecording]:
        """Get session recording by session ID."""
        try:
            stmt = select(SessionRecording).options(
                joinedload(SessionRecording.diagnostics)
            ).where(
                SessionRecording.id == session_id
            )
            result = await self.session.execute(stmt)
            return result.scalar_one_or_none()
        except Exception as e:
            print(f"Error in get_by_session_id: {e}")
            raise
    
    async def get_by_legacy_firestore_id(self, legacy_firestore_id: str) -> Optional[SessionRecording]:
        """Get session recording by legacy Firestore ID."""
        return await self.find_one({"legacy_firestore_id": legacy_firestore_id})
    
    async def get_by_user_id(self, user_id: str) -> List[SessionRecording]:
        """Get all session recordings for a user."""
        # Note: This might need to be updated based on actual user_id field mapping
        return await self.find_many({"display_id": user_id})
    
    async def get_by_organization_id(self, organization_id: str) -> List[SessionRecording]:
        """Get all session recordings for an organization."""
        return await self.find_many({"organization_id": organization_id})
    
    async def get_by_organization_and_filters(
        self,
        organization_id: str,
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
    ) -> List[SessionRecording]:
        """
        Get session recordings by organization with multiple filter options.
        
        Args:
            organization_id: Organization UUID
            user_id: Optional user ID filter
            email: Optional email filter
            display_id: Optional display ID filter
            resolution_status: Optional resolution status filter
            sentiment: Optional sentiment label filter
            churn_risk: Optional churn risk filter
            effort_score: Optional effort score filter
            date_from: Optional start time from filter
            date_to: Optional start time to filter
            watched: Optional watched status filter
            resolution_status_filter: Whether to filter by resolution status (Resolved/Unresolved)
            
        Returns:
            List of SessionRecording objects with insights loaded
        """
        try:
            # Build the base query with eager loading of insights, transcript entries, and session_row
            stmt = select(SessionRecording).options(
                joinedload(SessionRecording.insights),
                joinedload(SessionRecording.transcript_entries),
                joinedload(SessionRecording.diagnostics),
                joinedload(SessionRecording.session_row)  # Load session_row for DOM analytics
            ).where(
                SessionRecording.organization_id == organization_id
            )
            
            # Build filter conditions
            conditions = []
            
            # Basic filters on SessionRecording fields
            if user_id:
                conditions.append(SessionRecording.display_id == user_id)
            if email:
                conditions.append(SessionRecording.email == email)
            if display_id:
                conditions.append(SessionRecording.display_id == display_id)
            if watched is not None:
                if watched is False:
                    # When filtering for unwatched sessions, include NULL values too
                    conditions.append(or_(
                        SessionRecording.watched == False,
                        SessionRecording.watched.is_(None)
                    ))
                else:
                    conditions.append(SessionRecording.watched == watched)
                
            # Date range filters
            if date_from:
                conditions.append(SessionRecording.start_time >= date_from)
            if date_to:
                conditions.append(SessionRecording.start_time <= date_to)
            
            # Apply conditions to the query
            if conditions:
                stmt = stmt.where(and_(*conditions))
            
            # Order by start_time descending
            stmt = stmt.order_by(SessionRecording.start_time.desc())
            
            # Execute the query
            result = await self.session.execute(stmt)
            recordings = result.unique().scalars().all()
            
            # Post-query filtering for insight-based filters
            filtered_recordings = []
            for recording in recordings:
                should_include = True
                
                # Check if we have insights for insight-based filters
                has_insights = (
                    hasattr(recording, 'insights') and 
                    recording.insights is not None
                )
                
                # Apply insight-based filters
                if resolution_status and has_insights:
                    if recording.insights.resolution_status != resolution_status:
                        should_include = False
                        
                if sentiment and has_insights:
                    if recording.insights.sentiment_label != sentiment:
                        should_include = False
                        
                if churn_risk and has_insights:
                    if recording.insights.churn_risk != churn_risk:
                        should_include = False
                        
                if effort_score is not None and has_insights:
                    if recording.insights.effort_score != effort_score:
                        should_include = False
                
                # Apply legacy resolution status filter
                if resolution_status_filter:
                    if not has_insights or recording.insights.resolution_status not in ['Resolved', 'Unresolved']:
                        should_include = False
                
                if should_include:
                    filtered_recordings.append(recording)
            
            return filtered_recordings
            
        except Exception as e:
            print(f"Error in get_by_organization_and_filters: {e}")
            raise

    # User Analytics Repository Methods

    async def get_user_sessions_summary(
        self, 
        organization_id: str, 
        search_term: str
    ) -> List[Dict[str, Any]]:
        """
        Get user sessions summary for search functionality.
        Returns users with session counts filtered by search term.
        """
        try:
            # Build query to get user email, session count, and last seen date
            # Only include sessions with Resolved or Unresolved status (filter out "No Engagement")
            stmt = select(
                SessionRecording.email,
                func.count(SessionRecording.id).label('session_count'),
                func.max(SessionRecording.start_time).label('last_seen')
            ).select_from(
                SessionRecording.__table__.join(
                    SessionInsights.__table__, 
                    SessionRecording.id == SessionInsights.session_recording_id,
                    isouter=False  # Inner join to only get records with insights
                )
            ).where(
                and_(
                    SessionRecording.organization_id == organization_id,
                    SessionRecording.email.isnot(None),
                    SessionRecording.email != '',
                    or_(
                        SessionInsights.resolution_status == 'Resolved',
                        SessionInsights.resolution_status == 'Unresolved'
                    )
                )
            ).group_by(SessionRecording.email)

            # Apply search filter
            search_lower = search_term.lower()
            stmt = stmt.having(
                func.lower(SessionRecording.email).like(f'%{search_lower}%')
            )

            # Order by relevance (exact match first, then by session count)
            stmt = stmt.order_by(
                case(
                    (func.lower(SessionRecording.email).like(f'{search_lower}%'), 0),
                    else_=1
                ),
                func.count(SessionRecording.id).desc()
            ).limit(10)

            result = await self.session.execute(stmt)
            rows = result.all()

            return [
                {
                    "email": row.email,
                    "session_count": row.session_count,
                    "last_seen": row.last_seen
                }
                for row in rows
            ]

        except Exception as e:
            print(f"Error in get_user_sessions_summary: {e}")
            raise

    async def get_user_metrics(
        self, 
        organization_id: str, 
        email: str, 
        filters: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """
        Get detailed metrics for a specific user including sentiment analysis,
        resolution status, effort scores, and recent sessions.
        """
        try:
            # Base query for user sessions with insights
            stmt = select(SessionRecording, SessionInsights).select_from(
                SessionRecording.__table__.join(
                    SessionInsights.__table__, 
                    SessionRecording.id == SessionInsights.session_recording_id,
                    isouter=False
                )
            ).where(
                and_(
                    SessionRecording.organization_id == organization_id,
                    SessionRecording.email == email,
                    or_(
                        SessionInsights.resolution_status == 'Resolved',
                        SessionInsights.resolution_status == 'Unresolved'
                    )
                )
            ).order_by(SessionRecording.start_time.desc())

            # Apply date range filter if provided
            if filters.get("dateRange"):
                date_range = filters["dateRange"]
                if date_range.get("from"):
                    stmt = stmt.where(SessionRecording.start_time >= date_range["from"])
                if date_range.get("to"):
                    # Add one day to include the entire "to" date
                    to_date = date_range["to"] + timedelta(days=1)
                    stmt = stmt.where(SessionRecording.start_time < to_date)

            # Apply sentiment filter if provided
            if filters.get("sentiment") and filters["sentiment"] != "all":
                stmt = stmt.where(
                    func.lower(SessionInsights.sentiment_label) == filters["sentiment"].lower()
                )

            # Apply resolution filter if provided
            if filters.get("resolution") and filters["resolution"] != "all":
                if filters["resolution"] == "resolved":
                    stmt = stmt.where(SessionInsights.resolution_status == 'Resolved')
                elif filters["resolution"] == "unresolved":
                    stmt = stmt.where(SessionInsights.resolution_status == 'Unresolved')

            result = await self.session.execute(stmt)
            rows = result.all()

            if not rows:
                return None

            # Calculate metrics
            total_sessions = len(rows)
            effort_scores = []
            sentiment_counts = {"positive": 0, "negative": 0, "neutral": 0}
            resolution_counts = {"resolved": 0, "unresolved": 0}
            last_session_date = None
            last_session_outcome = None
            latest_churn_risk = None
            recent_sessions = []

            for i, (session, insights) in enumerate(rows):
                # Track effort scores
                if insights.effort_score:
                    effort_scores.append(insights.effort_score)

                # Count sentiment
                if insights.sentiment_label:
                    sentiment_key = insights.sentiment_label.lower()
                    if sentiment_key in sentiment_counts:
                        sentiment_counts[sentiment_key] += 1

                # Count resolution status
                if insights.resolution_status == 'Resolved':
                    resolution_counts["resolved"] += 1
                elif insights.resolution_status == 'Unresolved':
                    resolution_counts["unresolved"] += 1

                # Track latest session info
                if i == 0:  # First row is most recent due to ordering
                    last_session_date = session.start_time
                    last_session_outcome = insights.resolution_status
                    latest_churn_risk = insights.churn_risk

                # Collect recent sessions (first 5)
                if i < 5:
                    session_dict = session.to_dict()
                    session_dict["insights"] = {
                        "churn_risk": insights.churn_risk,
                        "conversation_title": insights.conversation_title,
                        "core_objective": insights.core_objective,
                        "effort_score": insights.effort_score,
                        "escalation_recommended": insights.escalation_recommended,
                        "feature_request": insights.feature_request,
                        "key_frustration": insights.key_frustration,
                        "resolution_status": insights.resolution_status,
                        "sentiment_label": insights.sentiment_label,
                        "sentiment_summary": insights.sentiment_summary
                    }
                    recent_sessions.append(session_dict)

            # Calculate average effort score
            average_effort_score = sum(effort_scores) / len(effort_scores) if effort_scores else None

            return {
                "email": email,
                "total_sessions": total_sessions,
                "last_session_date": last_session_date,
                "last_session_outcome": last_session_outcome,
                "average_effort_score": average_effort_score,
                "churn_risk_score": latest_churn_risk,
                "sentiment": sentiment_counts,
                "unresolved": resolution_counts["unresolved"],
                "resolved": resolution_counts["resolved"],
                "recent_sessions": recent_sessions
            }

        except Exception as e:
            print(f"Error in get_user_metrics: {e}")
            raise

    async def get_user_trend_data(
        self,
        organization_id: str,
        email: str,
        date_from: datetime,
        date_to: datetime,
        view_mode: str = "daily",
        filters: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """
        Get trend data for a user over time periods (daily/weekly/monthly).
        """
        try:
            import calendar

            # Generate date intervals based on view mode
            intervals = []
            current_date = date_from.date()
            end_date = date_to.date()

            if view_mode == "weekly":
                # Start from beginning of week
                while current_date <= end_date:
                    # Find start of week (Monday)
                    start_of_week = current_date - timedelta(days=current_date.weekday())
                    if start_of_week not in [interval["start_date"] for interval in intervals]:
                        intervals.append({
                            "start_date": start_of_week,
                            "end_date": start_of_week + timedelta(days=6),
                            "label": f"{start_of_week.year}-W{start_of_week.isocalendar()[1]:02d}"
                        })
                    current_date += timedelta(days=7)
            elif view_mode == "monthly":
                # Group by month
                while current_date <= end_date:
                    start_of_month = current_date.replace(day=1)
                    if start_of_month not in [interval["start_date"] for interval in intervals]:
                        # Get last day of month
                        last_day = calendar.monthrange(start_of_month.year, start_of_month.month)[1]
                        end_of_month = start_of_month.replace(day=last_day)
                        intervals.append({
                            "start_date": start_of_month,
                            "end_date": end_of_month,
                            "label": f"{start_of_month.year}-{start_of_month.month:02d}"
                        })
                    # Move to next month
                    if current_date.month == 12:
                        current_date = current_date.replace(year=current_date.year + 1, month=1)
                    else:
                        current_date = current_date.replace(month=current_date.month + 1)
            else:  # daily
                while current_date <= end_date:
                    intervals.append({
                        "start_date": current_date,
                        "end_date": current_date,
                        "label": current_date.strftime("%Y-%m-%d")
                    })
                    current_date += timedelta(days=1)

            # Build base query
            stmt = select(
                SessionRecording.start_time,
                SessionInsights.effort_score,
                SessionInsights.sentiment_label,
                SessionInsights.resolution_status
            ).select_from(
                SessionRecording.__table__.join(
                    SessionInsights.__table__, 
                    SessionRecording.id == SessionInsights.session_recording_id
                )
            ).where(
                and_(
                    SessionRecording.organization_id == organization_id,
                    SessionRecording.email == email,
                    SessionRecording.start_time >= datetime.combine(date_from.date(), datetime.min.time()),
                    SessionRecording.start_time < datetime.combine(date_to.date() + timedelta(days=1), datetime.min.time()),
                    or_(
                        SessionInsights.resolution_status == 'Resolved',
                        SessionInsights.resolution_status == 'Unresolved'
                    )
                )
            )

            # Apply filters
            if filters:
                if filters.get("sentiment") and filters["sentiment"] != "all":
                    stmt = stmt.where(
                        func.lower(SessionInsights.sentiment_label) == filters["sentiment"].lower()
                    )
                if filters.get("resolution") and filters["resolution"] != "all":
                    if filters["resolution"] == "resolved":
                        stmt = stmt.where(SessionInsights.resolution_status == 'Resolved')
                    elif filters["resolution"] == "unresolved":
                        stmt = stmt.where(SessionInsights.resolution_status == 'Unresolved')

            result = await self.session.execute(stmt)
            sessions_data = result.all()

            # Process data into intervals
            trend_data = []
            for interval in intervals:
                interval_data = {
                    "date": datetime.combine(interval["start_date"], datetime.min.time()).isoformat(),
                    "sessions": 0,
                    "avg_effort_score": 0,
                    "effort_score_total": 0,
                    "effort_score_count": 0,
                    "positive": 0,
                    "negative": 0,
                    "neutral": 0,
                    "resolved": 0,
                    "unresolved": 0
                }

                # Count sessions in this interval
                for session_row in sessions_data:
                    session_date = session_row.start_time.date()
                    
                    # Check if session falls within this interval
                    if interval["start_date"] <= session_date <= interval["end_date"]:
                        interval_data["sessions"] += 1
                        
                        # Track effort score
                        if session_row.effort_score:
                            interval_data["effort_score_total"] += session_row.effort_score
                            interval_data["effort_score_count"] += 1
                        
                        # Track sentiment
                        if session_row.sentiment_label:
                            sentiment = session_row.sentiment_label.lower()
                            if sentiment in ["positive", "negative", "neutral"]:
                                interval_data[sentiment] += 1
                        
                        # Track resolution
                        if session_row.resolution_status == 'Resolved':
                            interval_data["resolved"] += 1
                        elif session_row.resolution_status == 'Unresolved':
                            interval_data["unresolved"] += 1

                # Calculate average effort score
                if interval_data["effort_score_count"] > 0:
                    interval_data["avg_effort_score"] = round(
                        interval_data["effort_score_total"] / interval_data["effort_score_count"], 1
                    )

                # Remove helper fields and add to results
                del interval_data["effort_score_total"]
                del interval_data["effort_score_count"]
                trend_data.append(interval_data)

            return trend_data

        except Exception as e:
            print(f"Error in get_user_trend_data: {e}")
            raise

    async def get_unique_display_ids(self, organization_id: str) -> List[str]:
        """
        Get unique display IDs for an organization.
        
        Args:
            organization_id: Organization UUID
            
        Returns:
            List of unique display IDs sorted alphabetically
        """
        try:
            stmt = select(SessionRecording.display_id).where(
                and_(
                    SessionRecording.organization_id == organization_id,
                    SessionRecording.display_id.isnot(None),
                    SessionRecording.display_id != ''
                )
            ).distinct().order_by(SessionRecording.display_id)

            result = await self.session.execute(stmt)
            display_ids = [row[0] for row in result.all()]
            
            return display_ids
            
        except Exception as e:
            print(f"Error in get_unique_display_ids: {e}")
            raise

    async def update_by_legacy_firestore_id(self, legacy_firestore_id: str, update_data: Dict[str, Any]) -> bool:
        """
        Update a session recording by legacy Firestore ID.
        
        Args:
            legacy_firestore_id: Legacy Firestore ID
            update_data: Dictionary of fields to update
            
        Returns:
            True if update was successful, False if session not found
        """
        try:
            # Get the session first
            stmt = select(SessionRecording).where(
                SessionRecording.legacy_firestore_id == legacy_firestore_id
            )
            
            result = await self.session.execute(stmt)
            session_recording = result.scalar_one_or_none()
            
            if not session_recording:
                return False
            
            # Update fields
            for field, value in update_data.items():
                if hasattr(session_recording, field):
                    setattr(session_recording, field, value)
            
            # Commit changes
            await self.session.commit()
            return True
            
        except Exception as e:
            await self.session.rollback()
            print(f"Error in update_by_legacy_firestore_id: {e}")
            raise
    
    async def update_by_id(self, session_id: str, update_data: Dict[str, Any]) -> bool:
        """
        Update a session recording by its ID.
        
        Args:
            session_id: Session recording ID
            update_data: Dictionary of fields to update
            
        Returns:
            True if update was successful, False if session not found
        """
        try:
            # Get the session first
            stmt = select(SessionRecording).where(
                SessionRecording.id == session_id
            )
            
            result = await self.session.execute(stmt)
            session_recording = result.scalar_one_or_none()
            
            if not session_recording:
                return False
            
            # Update fields
            for field, value in update_data.items():
                if hasattr(session_recording, field):
                    setattr(session_recording, field, value)
            
            # Commit changes
            await self.session.commit()
            return True
            
        except Exception as e:
            await self.session.rollback()
            print(f"Error in update_by_id: {e}")
            raise

    async def delete_by_legacy_firestore_id(self, legacy_firestore_id: str) -> bool:
        """
        Delete a session recording and related data by legacy Firestore ID.
        
        Args:
            legacy_firestore_id: Legacy Firestore ID
            
        Returns:
            True if deletion was successful, False if session not found
        """
        try:
            # Get the session first to check if it exists
            stmt = select(SessionRecording).where(
                SessionRecording.legacy_firestore_id == legacy_firestore_id
            )
            
            result = await self.session.execute(stmt)
            session_recording = result.scalar_one_or_none()
            
            if not session_recording:
                return False
            
            # Delete the session (cascade should handle related data)
            await self.session.delete(session_recording)
            await self.session.commit()
            
            return True
            
        except Exception as e:
            await self.session.rollback()
            print(f"Error in delete_by_legacy_firestore_id: {e}")
            raise
    
    async def create_session_recording(self, session_data: Dict[str, Any]) -> SessionRecording:
        """
        Create a new session recording.
        
        Args:
            session_data: Dictionary containing session recording data
            
        Returns:
            SessionRecording: The created session recording
        """
        try:
            # Create SessionRecording instance
            session_recording = SessionRecording(**session_data)
            
            # Use base repository create method
            created_session = await self.create(session_recording)
            
            return created_session
            
        except Exception as e:
            print(f"Error in create_session_recording: {e}")
            raise 
