"""
Repository for managing context packs.
"""

from typing import Optional, List
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.context_pack import ContextPack


class ContextPackRepository:
    """Repository for context pack CRUD operations."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_by_id(self, pack_id: UUID) -> Optional[ContextPack]:
        stmt = select(ContextPack).where(ContextPack.id == pack_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_id_and_org(
        self, pack_id: UUID, organization_id: UUID
    ) -> Optional[ContextPack]:
        stmt = select(ContextPack).where(
            ContextPack.id == pack_id,
            ContextPack.organization_id == organization_id,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_by_organization(
        self, organization_id: UUID
    ) -> List[ContextPack]:
        stmt = (
            select(ContextPack)
            .where(ContextPack.organization_id == organization_id)
            .order_by(ContextPack.created_at.desc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def create(self, pack: ContextPack) -> ContextPack:
        self.session.add(pack)
        await self.session.flush()
        await self.session.refresh(pack)
        return pack

    async def delete(self, pack: ContextPack) -> None:
        await self.session.delete(pack)
        await self.session.flush()
