"""
Repository for interviewer ingestion batches.
"""

from typing import Optional, List
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.onboarding_interviewer_ingestion_batch import OnboardingInterviewerIngestionBatch


class InterviewerIngestionBatchRepository:
    """CRUD helpers for interviewer ingestion batches."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_batch(
        self,
        interviewer_id: UUID,
        organization_id: UUID,
        *,
        created_by_user_id: Optional[UUID] = None,
        trigger_type: str = "upload",
        status: str = "pending",
        knowledge_asset_ids: Optional[List[UUID]] = None,
        base_profile_version: int = 0,
        draft_synthesis: Optional[dict] = None,
        draft_open_questions: Optional[list] = None,
        draft_conflicts: Optional[list] = None,
    ) -> OnboardingInterviewerIngestionBatch:
        batch = OnboardingInterviewerIngestionBatch(
            interviewer_id=interviewer_id,
            organization_id=organization_id,
            created_by_user_id=created_by_user_id,
            trigger_type=trigger_type,
            status=status,
            knowledge_asset_ids=knowledge_asset_ids or [],
            base_profile_version=base_profile_version,
            draft_synthesis=draft_synthesis,
            draft_open_questions=draft_open_questions or [],
            draft_conflicts=draft_conflicts or [],
        )
        self.session.add(batch)
        await self.session.flush()
        await self.session.refresh(batch)
        return batch

    async def get_by_id(self, batch_id: UUID) -> Optional[OnboardingInterviewerIngestionBatch]:
        result = await self.session.execute(
            select(OnboardingInterviewerIngestionBatch).where(
                OnboardingInterviewerIngestionBatch.id == batch_id
            )
        )
        return result.scalar_one_or_none()

    async def list_by_interviewer(
        self,
        interviewer_id: UUID,
        *,
        limit: int = 20,
    ) -> List[OnboardingInterviewerIngestionBatch]:
        result = await self.session.execute(
            select(OnboardingInterviewerIngestionBatch)
            .where(OnboardingInterviewerIngestionBatch.interviewer_id == interviewer_id)
            .order_by(OnboardingInterviewerIngestionBatch.created_at.desc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def update_batch(
        self,
        batch_id: UUID,
        **kwargs,
    ) -> Optional[OnboardingInterviewerIngestionBatch]:
        batch = await self.get_by_id(batch_id)
        if not batch:
            return None

        for key, value in kwargs.items():
            if hasattr(batch, key):
                setattr(batch, key, value)

        await self.session.flush()
        await self.session.refresh(batch)
        return batch
