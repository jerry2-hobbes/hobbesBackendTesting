"""
Repository for managing onboarding interviewer sessions, entries, and interviewers.
"""

from typing import Optional, List, Dict, Any
from uuid import UUID
from datetime import datetime, timezone
from sqlalchemy import select, func
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.onboarding_interviewer import OnboardingInterviewer
from db.models.onboarding_interviewer_session import OnboardingInterviewerSession
from db.models.onboarding_interviewer_entry import OnboardingInterviewerEntry


class OnboardingRepository:
    """Repository for onboarding interviewer operations."""

    def __init__(self, session: AsyncSession):
        # Validate that we received a database session, not a model object
        if not isinstance(session, AsyncSession):
            raise TypeError(
                f"OnboardingRepository requires an AsyncSession, got {type(session).__name__}. "
                "This usually means a database session was confused with a model object."
            )
        self._db_session = session

    @property
    def session(self) -> AsyncSession:
        """Get the database session (renamed internally to avoid confusion with model relationships)."""
        return self._db_session

    # ========================================
    # SESSION OPERATIONS
    # ========================================

    async def create_session(
        self,
        organization_id: UUID,
        created_by_user_id: Optional[UUID] = None
    ) -> OnboardingInterviewerSession:
        """Create a new onboarding session."""
        session = OnboardingInterviewerSession(
            organization_id=organization_id,
            created_by_user_id=created_by_user_id,
            phase='asset_upload',
            assets_processed_count=0,
            assets_total_count=0,
            current_topic_index=0,
            total_topics=0,
            field_confidence={}
        )
        self.session.add(session)
        await self.session.flush()
        await self.session.refresh(session)
        return session

    async def get_session_by_id(
        self,
        session_id: UUID,
        include_entries: bool = False,
        include_template: bool = False,
        include_interviewer: bool = False,
        for_update: bool = False,
    ) -> Optional[OnboardingInterviewerSession]:
        """Get session by ID with optional eager loading."""
        stmt = select(OnboardingInterviewerSession).where(
            OnboardingInterviewerSession.id == session_id
        )

        if include_entries:
            stmt = stmt.options(selectinload(OnboardingInterviewerSession.entries))
        if include_template:
            stmt = stmt.options(joinedload(OnboardingInterviewerSession.template))
        if include_interviewer:
            stmt = stmt.options(
                joinedload(OnboardingInterviewerSession.interviewer)
                .joinedload(OnboardingInterviewer.knowledge_profile)
            )
            stmt = stmt.options(joinedload(OnboardingInterviewerSession.ingestion_batch))
        if for_update:
            stmt = stmt.with_for_update()

        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def update_session_phase(
        self,
        session_id: UUID,
        phase: str,
        error_message: Optional[str] = None
    ) -> Optional[OnboardingInterviewerSession]:
        """Update session phase."""
        session = await self.get_session_by_id(session_id)
        if not session:
            return None

        session.phase = phase
        if error_message:
            session.error_message = error_message

        # Update timestamps based on phase
        if phase == 'processing' and not session.started_at:
            session.started_at = datetime.now(timezone.utc)
        elif phase in ('completed', 'failed'):
            session.completed_at = datetime.now(timezone.utc)

        await self.session.flush()
        await self.session.refresh(session)
        return session

    async def update_session(
        self,
        session_id: UUID,
        **kwargs
    ) -> Optional[OnboardingInterviewerSession]:
        """Update session fields."""
        session = await self.get_session_by_id(session_id)
        if not session:
            return None

        for key, value in kwargs.items():
            if hasattr(session, key):
                setattr(session, key, value)

        await self.session.flush()
        await self.session.refresh(session)
        return session

    async def delete_session(self, session_id: UUID) -> bool:
        """Delete a session and all related data (cascade)."""
        session = await self.get_session_by_id(session_id)
        if not session:
            return False

        await self.session.delete(session)
        await self.session.flush()
        return True

    # ========================================
    # ENTRY OPERATIONS
    # ========================================

    async def create_entry(
        self,
        session_id: UUID,
        speaker: str,
        content: str,
        topic_id: Optional[str] = None,
        question_type: Optional[str] = None,
        extracted_insights: Optional[Dict[str, Any]] = None,
        confidence_updates: Optional[Dict[str, Any]] = None
    ) -> OnboardingInterviewerEntry:
        """Create a new interview entry."""
        # Lock the session row to serialize concurrent entry creation
        await self.session.execute(
            select(OnboardingInterviewerSession.id).where(
                OnboardingInterviewerSession.id == session_id
            ).with_for_update()
        )

        # Now safely compute next sequence number
        stmt = select(func.max(OnboardingInterviewerEntry.sequence_number)).where(
            OnboardingInterviewerEntry.session_id == session_id
        )
        result = await self.session.execute(stmt)
        max_seq = result.scalar_one_or_none() or 0

        entry = OnboardingInterviewerEntry(
            session_id=session_id,
            speaker=speaker,
            content=content,
            topic_id=topic_id,
            question_type=question_type,
            extracted_insights=extracted_insights,
            confidence_updates=confidence_updates,
            sequence_number=max_seq + 1
        )
        self.session.add(entry)
        await self.session.flush()
        await self.session.refresh(entry)
        return entry

    async def get_entries_by_session(
        self,
        session_id: UUID,
        topic_id: Optional[str] = None
    ) -> List[OnboardingInterviewerEntry]:
        """Get all entries for a session, optionally filtered by topic."""
        stmt = select(OnboardingInterviewerEntry).where(
            OnboardingInterviewerEntry.session_id == session_id
        )

        if topic_id:
            stmt = stmt.where(OnboardingInterviewerEntry.topic_id == topic_id)

        stmt = stmt.order_by(OnboardingInterviewerEntry.sequence_number)

        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_latest_entry(
        self,
        session_id: UUID
    ) -> Optional[OnboardingInterviewerEntry]:
        """Get the most recent entry for a session."""
        stmt = select(OnboardingInterviewerEntry).where(
            OnboardingInterviewerEntry.session_id == session_id
        ).order_by(
            OnboardingInterviewerEntry.sequence_number.desc()
        ).limit(1)

        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    # ========================================
    # INTERVIEWER OPERATIONS
    # ========================================

    async def create_interviewer(
        self,
        organization_id: UUID,
        created_by_user_id: UUID,
        token: str,
        website_url: Optional[str] = None,
        knowledge_base_url: Optional[str] = None,
        name: Optional[str] = None,
        selected_video_ids: Optional[List] = None,
        is_primary: bool = False,
    ) -> OnboardingInterviewer:
        """Create a new interviewer (link entity)."""
        interviewer = OnboardingInterviewer(
            organization_id=organization_id,
            created_by_user_id=created_by_user_id,
            token=token,
            website_url=website_url,
            knowledge_base_url=knowledge_base_url,
            name=name,
            selected_video_ids=selected_video_ids or [],
            is_primary=is_primary,
            processing_status='pending'
        )
        self.session.add(interviewer)
        await self.session.flush()
        await self.session.refresh(interviewer)
        return interviewer

    async def get_primary_interviewer_by_organization(
        self,
        organization_id: UUID,
    ) -> Optional[OnboardingInterviewer]:
        """Get the organization's active primary interviewer, with a safe fallback for legacy data."""
        primary_stmt = (
            select(OnboardingInterviewer)
            .where(
                OnboardingInterviewer.organization_id == organization_id,
                OnboardingInterviewer.is_active == True,
                OnboardingInterviewer.is_primary == True,
            )
            .options(joinedload(OnboardingInterviewer.knowledge_profile))
            .order_by(OnboardingInterviewer.updated_at.desc(), OnboardingInterviewer.created_at.desc())
            .limit(1)
        )
        primary_result = await self.session.execute(primary_stmt)
        primary = primary_result.scalar_one_or_none()
        if primary:
            return primary

        fallback_stmt = (
            select(OnboardingInterviewer)
            .where(
                OnboardingInterviewer.organization_id == organization_id,
                OnboardingInterviewer.is_active == True,
            )
            .options(joinedload(OnboardingInterviewer.knowledge_profile))
            .order_by(OnboardingInterviewer.updated_at.desc(), OnboardingInterviewer.created_at.desc())
            .limit(1)
        )
        fallback_result = await self.session.execute(fallback_stmt)
        return fallback_result.scalar_one_or_none()

    async def get_interviewer_by_id(
        self,
        interviewer_id: UUID,
        include_sessions: bool = False
    ) -> Optional[OnboardingInterviewer]:
        """Get interviewer by ID with optional eager loading."""
        stmt = select(OnboardingInterviewer).where(
            OnboardingInterviewer.id == interviewer_id
        )
        stmt = stmt.options(joinedload(OnboardingInterviewer.knowledge_profile))
        if include_sessions:
            stmt = stmt.options(selectinload(OnboardingInterviewer.sessions))
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_interviewer_by_token(
        self,
        token: str
    ) -> Optional[OnboardingInterviewer]:
        """Get interviewer by token (any status, for uniqueness checks)."""
        stmt = select(OnboardingInterviewer).where(
            OnboardingInterviewer.token == token
        )
        stmt = stmt.options(joinedload(OnboardingInterviewer.knowledge_profile))
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_active_interviewer_by_token(
        self,
        token: str
    ) -> Optional[OnboardingInterviewer]:
        """Get active interviewer by public token (for public API)."""
        stmt = select(OnboardingInterviewer).where(
            OnboardingInterviewer.token == token,
            OnboardingInterviewer.is_active == True
        )
        stmt = stmt.options(joinedload(OnboardingInterviewer.knowledge_profile))
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_interviewers_by_organization(
        self,
        organization_id: UUID,
        limit: int = 50,
        active_only: bool = True,
    ) -> List[OnboardingInterviewer]:
        """Get all interviewers for an organization."""
        stmt = select(OnboardingInterviewer).where(
            OnboardingInterviewer.organization_id == organization_id
        )
        if active_only:
            stmt = stmt.where(OnboardingInterviewer.is_active == True)
        stmt = stmt.order_by(
            OnboardingInterviewer.is_primary.desc(),
            OnboardingInterviewer.updated_at.desc(),
            OnboardingInterviewer.created_at.desc(),
        ).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_active_interviewers_using_knowledge_asset(
        self,
        organization_id: UUID,
        asset_id: UUID,
        limit: int = 200,
    ) -> List[OnboardingInterviewer]:
        """Return active interviewers that currently reference a knowledge asset."""
        asset_id_str = str(asset_id)
        interviewers = await self.get_interviewers_by_organization(
            organization_id=organization_id,
            limit=limit,
            active_only=True,
        )
        return [
            interviewer
            for interviewer in interviewers
            if asset_id_str in {str(value) for value in (interviewer.knowledge_asset_ids or [])}
        ]

    async def get_active_interviewers_using_content_video(
        self,
        organization_id: UUID,
        video_id: UUID,
        limit: int = 200,
    ) -> List[OnboardingInterviewer]:
        """Return active interviewers that currently reference a content-library video."""
        video_id_str = str(video_id)
        interviewers = await self.get_interviewers_by_organization(
            organization_id=organization_id,
            limit=limit,
            active_only=True,
        )
        return [
            interviewer
            for interviewer in interviewers
            if video_id_str in {str(value) for value in (interviewer.selected_video_ids or [])}
        ]

    async def update_interviewer(
        self,
        interviewer_id: UUID,
        **kwargs
    ) -> Optional[OnboardingInterviewer]:
        """Update interviewer fields."""
        interviewer = await self.get_interviewer_by_id(interviewer_id)
        if not interviewer:
            return None

        for key, value in kwargs.items():
            if hasattr(interviewer, key):
                setattr(interviewer, key, value)

        await self.session.flush()
        await self.session.refresh(interviewer)
        return interviewer

    async def delete_interviewer(self, interviewer_id: UUID) -> bool:
        """Delete an interviewer and all related sessions (cascade)."""
        interviewer = await self.get_interviewer_by_id(interviewer_id)
        if not interviewer:
            return False

        await self.session.delete(interviewer)
        await self.session.flush()
        return True

    # ========================================
    # INTERVIEWER SESSION OPERATIONS
    # ========================================

    async def create_session_for_interviewer(
        self,
        interviewer_id: UUID,
        organization_id: UUID,
        interview_rubric: Optional[Dict[str, Any]] = None,
        total_topics: int = 0,
        interviewee_name: Optional[str] = None,
        interviewee_email: Optional[str] = None,
        ingestion_batch_id: Optional[UUID] = None,
    ) -> OnboardingInterviewerSession:
        """Create a new session linked to an interviewer (for public interview flow)."""
        initial_confidence = {}
        if isinstance(interview_rubric, dict):
            initial_confidence = dict(interview_rubric.get("initial_confidence") or {})
        session_obj = OnboardingInterviewerSession(
            organization_id=organization_id,
            interviewer_id=interviewer_id,
            ingestion_batch_id=ingestion_batch_id,
            interviewee_name=interviewee_name,
            interviewee_email=interviewee_email,
            phase='interviewing',
            interview_rubric=interview_rubric,
            current_topic_index=0,
            total_topics=total_topics,
            field_confidence=initial_confidence,
            started_at=datetime.now(timezone.utc)
        )
        self.session.add(session_obj)
        await self.session.flush()
        await self.session.refresh(session_obj)
        return session_obj

    async def get_sessions_by_interviewer(
        self,
        interviewer_id: UUID,
        limit: Optional[int] = 50
    ) -> List[OnboardingInterviewerSession]:
        """Get all sessions for an interviewer link."""
        stmt = select(OnboardingInterviewerSession).where(
            OnboardingInterviewerSession.interviewer_id == interviewer_id
        ).order_by(
            OnboardingInterviewerSession.created_at.desc()
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_resumable_session_by_email(
        self,
        interviewer_id: UUID,
        email: str
    ) -> Optional[OnboardingInterviewerSession]:
        """Find the most recent in-progress session for an interviewer + email."""
        stmt = (
            select(OnboardingInterviewerSession)
            .where(
                OnboardingInterviewerSession.interviewer_id == interviewer_id,
                func.lower(OnboardingInterviewerSession.interviewee_email) == email.lower(),
                OnboardingInterviewerSession.phase.in_(["interviewing", "reviewing"]),
            )
            .order_by(OnboardingInterviewerSession.created_at.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_session_count_by_interviewer(
        self,
        interviewer_id: UUID
    ) -> int:
        """Get the number of sessions for an interviewer."""
        stmt = select(func.count()).where(
            OnboardingInterviewerSession.interviewer_id == interviewer_id
        )
        result = await self.session.execute(stmt)
        return result.scalar_one()

    async def create_entry_with_suggestions(
        self,
        session_id: UUID,
        speaker: str,
        content: str,
        topic_id: Optional[str] = None,
        question_type: Optional[str] = None,
        suggested_answers: Optional[List[str]] = None,
        suggestion_selection_type: Optional[str] = None,
        extracted_insights: Optional[Dict[str, Any]] = None,
        confidence_updates: Optional[Dict[str, Any]] = None
    ) -> OnboardingInterviewerEntry:
        """Create a new interview entry with optional suggested answers."""
        # Lock the session row to serialize concurrent entry creation
        await self.session.execute(
            select(OnboardingInterviewerSession.id).where(
                OnboardingInterviewerSession.id == session_id
            ).with_for_update()
        )

        # Now safely compute next sequence number
        stmt = select(func.max(OnboardingInterviewerEntry.sequence_number)).where(
            OnboardingInterviewerEntry.session_id == session_id
        )
        result = await self.session.execute(stmt)
        max_seq = result.scalar_one_or_none() or 0

        entry = OnboardingInterviewerEntry(
            session_id=session_id,
            speaker=speaker,
            content=content,
            topic_id=topic_id,
            question_type=question_type,
            suggested_answers=suggested_answers,
            suggestion_selection_type=suggestion_selection_type,
            extracted_insights=extracted_insights,
            confidence_updates=confidence_updates,
            sequence_number=max_seq + 1
        )
        self.session.add(entry)
        await self.session.flush()
        await self.session.refresh(entry)
        return entry
