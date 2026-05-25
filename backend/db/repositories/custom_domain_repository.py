"""
Repository for custom-domain persistence and lookups.
"""

from typing import Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from db.models.custom_domain import CustomDomain
from db.repositories.base_repository import BaseRepository


class CustomDomainRepository(BaseRepository[CustomDomain]):
    """Repository for organization-level custom domains."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, CustomDomain)

    async def get_by_organization_id(self, organization_id: UUID | str) -> Optional[CustomDomain]:
        stmt = (
            select(CustomDomain)
            .where(CustomDomain.organization_id == organization_id)
            .options(joinedload(CustomDomain.organization))
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_domain(self, domain: str) -> Optional[CustomDomain]:
        stmt = (
            select(CustomDomain)
            .where(CustomDomain.domain == domain)
            .options(joinedload(CustomDomain.organization))
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_custom_domain(
        self,
        organization_id: UUID,
        domain: str,
        cloudflare_hostname_id: Optional[str],
        status: str,
        cloudflare_status: Optional[str],
        failure_reason: Optional[str],
        last_checked_at,
    ) -> CustomDomain:
        custom_domain = CustomDomain(
            organization_id=organization_id,
            domain=domain,
            cloudflare_hostname_id=cloudflare_hostname_id,
            status=status,
            cloudflare_status=cloudflare_status,
            failure_reason=failure_reason,
            last_checked_at=last_checked_at,
        )
        self.session.add(custom_domain)
        await self.session.flush()
        await self.session.refresh(custom_domain)
        return custom_domain

    async def delete_by_organization_id(self, organization_id: UUID | str) -> bool:
        custom_domain = await self.get_by_organization_id(organization_id)
        if not custom_domain:
            return False

        await self.session.delete(custom_domain)
        await self.session.flush()
        return True
