"""
Repository for canonical interviewer knowledge profiles.
"""

from typing import Optional, Dict, Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.onboarding_interviewer_knowledge_profile import (
    OnboardingInterviewerKnowledgeProfile,
)


class InterviewerKnowledgeProfileRepository:
    """CRUD helpers for interviewer knowledge profiles."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_by_interviewer_id(
        self,
        interviewer_id: UUID,
        *,
        for_update: bool = False,
    ) -> Optional[OnboardingInterviewerKnowledgeProfile]:
        stmt = select(OnboardingInterviewerKnowledgeProfile).where(
            OnboardingInterviewerKnowledgeProfile.interviewer_id == interviewer_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_profile(
        self,
        interviewer_id: UUID,
        organization_id: UUID,
        *,
        knowledge_profile: Optional[Dict[str, Any]] = None,
        confidence_by_area: Optional[Dict[str, float]] = None,
        open_questions: Optional[list] = None,
        source_map: Optional[Dict[str, Any]] = None,
        version: int = 1,
        last_ingestion_batch_id: Optional[UUID] = None,
        last_merged_session_id: Optional[UUID] = None,
    ) -> OnboardingInterviewerKnowledgeProfile:
        profile = OnboardingInterviewerKnowledgeProfile(
            interviewer_id=interviewer_id,
            organization_id=organization_id,
            knowledge_profile=knowledge_profile or {},
            confidence_by_area=confidence_by_area or {},
            open_questions=open_questions or [],
            source_map=source_map or {},
            version=version,
            last_ingestion_batch_id=last_ingestion_batch_id,
            last_merged_session_id=last_merged_session_id,
        )
        self.session.add(profile)
        await self.session.flush()
        await self.session.refresh(profile)
        return profile

    async def update_profile(
        self,
        profile_id: UUID,
        *,
        expected_version: Optional[int] = None,
        **kwargs,
    ) -> Optional[OnboardingInterviewerKnowledgeProfile]:
        result = await self.session.execute(
            select(OnboardingInterviewerKnowledgeProfile).where(
                OnboardingInterviewerKnowledgeProfile.id == profile_id
            )
        )
        profile = result.scalar_one_or_none()
        if not profile:
            return None
        if expected_version is not None and int(profile.version or 0) != int(expected_version):
            return None

        for key, value in kwargs.items():
            if hasattr(profile, key):
                setattr(profile, key, value)

        await self.session.flush()
        await self.session.refresh(profile)
        return profile
