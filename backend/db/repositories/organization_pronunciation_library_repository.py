"""
Repository for organization pronunciation libraries.
"""

from __future__ import annotations

from typing import Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.organization_pronunciation_library import OrganizationPronunciationLibrary


class OrganizationPronunciationLibraryRepository:
    """Read/write helpers for organization pronunciation dictionaries."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_by_organization_id(self, organization_id: UUID) -> Optional[OrganizationPronunciationLibrary]:
        stmt = select(OrganizationPronunciationLibrary).where(
            OrganizationPronunciationLibrary.organization_id == organization_id
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def upsert_for_organization(
        self,
        *,
        organization_id: UUID,
        entries: list[dict[str, str]],
        cartesia_dict_id: Optional[str],
        updated_by_user_id: Optional[UUID],
    ) -> OrganizationPronunciationLibrary:
        record = await self.get_by_organization_id(organization_id)
        if record is None:
            record = OrganizationPronunciationLibrary(
                organization_id=organization_id,
                entries=entries,
                cartesia_dict_id=cartesia_dict_id,
                updated_by_user_id=updated_by_user_id,
            )
            self.session.add(record)
        else:
            record.entries = entries
            record.cartesia_dict_id = cartesia_dict_id
            record.updated_by_user_id = updated_by_user_id

        await self.session.flush()
        await self.session.refresh(record)
        return record
