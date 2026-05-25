"""
OrganizationDocumentationSource repository with documentation source-specific operations.
"""

from datetime import datetime, timezone
from typing import List, Optional
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete, and_
from .base_repository import BaseRepository
from ..models.organization_documentation_source import OrganizationDocumentationSource


class OrganizationDocumentationSourceRepository(BaseRepository[OrganizationDocumentationSource]):
    """Repository for OrganizationDocumentationSource operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, OrganizationDocumentationSource)

    async def get_by_organization_id(
        self,
        organization_id: UUID,
        active_only: bool = True
    ) -> List[OrganizationDocumentationSource]:
        """Get all documentation sources for an organization."""
        query = select(OrganizationDocumentationSource).where(
            OrganizationDocumentationSource.organization_id == organization_id
        )

        if active_only:
            query = query.where(OrganizationDocumentationSource.is_active == True)

        result = await self.session.execute(query)
        return result.scalars().all()

    async def get_by_base_url(
        self,
        organization_id: UUID,
        base_url: str
    ) -> Optional[OrganizationDocumentationSource]:
        """Get documentation source by base URL for an organization."""
        result = await self.session.execute(
            select(OrganizationDocumentationSource).where(
                and_(
                    OrganizationDocumentationSource.organization_id == organization_id,
                    OrganizationDocumentationSource.base_url == base_url
                )
            )
        )
        return result.scalar_one_or_none()

    async def update_crawl_status(
        self,
        source_id: UUID,
        status: str,
        total_pages: Optional[int] = None,
        error_message: Optional[str] = None
    ) -> OrganizationDocumentationSource:
        """Update crawl status for a documentation source."""
        update_data = {
            "crawl_status": status,
            "updated_at": datetime.now(timezone.utc)
        }

        if status in {"completed", "completed_with_errors"}:
            update_data["last_crawled_at"] = datetime.now(timezone.utc)

        if total_pages is not None:
            update_data["total_pages_crawled"] = total_pages

        if error_message is not None:
            update_data["crawl_error_message"] = error_message
        else:
            update_data["crawl_error_message"] = None  # Clear error on success

        await self.session.execute(
            update(OrganizationDocumentationSource)
            .where(OrganizationDocumentationSource.id == source_id)
            .values(**update_data)
        )
        await self.session.commit()

        # Fetch and return updated source
        return await self.get_by_id(source_id)

    async def get_by_status(self, status: str) -> List[OrganizationDocumentationSource]:
        """Get all documentation sources with a specific status."""
        result = await self.session.execute(
            select(OrganizationDocumentationSource).where(
                OrganizationDocumentationSource.crawl_status == status
            )
        )
        return result.scalars().all()

    async def create_source(
        self,
        organization_id: UUID,
        base_url: str,
        source_name: str,
    ) -> OrganizationDocumentationSource:
        """Create a new documentation source."""
        source = OrganizationDocumentationSource(
            organization_id=organization_id,
            base_url=base_url,
            source_name=source_name,
            crawl_status="pending"
        )

        self.session.add(source)
        await self.session.commit()
        await self.session.refresh(source)

        return source

    async def deactivate_source(self, source_id: UUID) -> OrganizationDocumentationSource:
        """Deactivate a documentation source (soft delete)."""
        await self.session.execute(
            update(OrganizationDocumentationSource)
            .where(OrganizationDocumentationSource.id == source_id)
            .values(is_active=False, updated_at=datetime.now(timezone.utc))
        )
        await self.session.commit()

        return await self.get_by_id(source_id)
