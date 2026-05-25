"""
DocumentationPage repository with page-specific operations.
"""

from datetime import datetime, timezone
from typing import List, Optional, Dict, Any
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete, and_, func, or_
from sqlalchemy.orm import selectinload
from .base_repository import BaseRepository
from ..models.documentation_page import DocumentationPage


class DocumentationPageRepository(BaseRepository[DocumentationPage]):
    """Repository for DocumentationPage operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, DocumentationPage)

    async def get_by_source_id(
        self,
        source_id: UUID,
        category: Optional[str] = None
    ) -> List[DocumentationPage]:
        """Get all pages for a documentation source, optionally filtered by category."""
        query = select(DocumentationPage).where(
            DocumentationPage.documentation_source_id == source_id
        )

        if category:
            query = query.where(DocumentationPage.category == category)

        query = query.order_by(DocumentationPage.category, DocumentationPage.title)

        result = await self.session.execute(query)
        return result.scalars().all()

    async def get_by_organization_id(self, organization_id: UUID) -> List[DocumentationPage]:
        """Get all documentation pages for an organization (across all sources)."""
        from ..models.organization_documentation_source import OrganizationDocumentationSource

        result = await self.session.execute(
            select(DocumentationPage)
            .join(OrganizationDocumentationSource)
            .where(OrganizationDocumentationSource.organization_id == organization_id)
            .where(OrganizationDocumentationSource.is_active == True)
            .order_by(DocumentationPage.category, DocumentationPage.title)
        )
        return result.scalars().all()

    async def find_by_path(
        self,
        organization_id: UUID,
        path: str
    ) -> Optional[DocumentationPage]:
        """Find a documentation page by path for an organization."""
        from ..models.organization_documentation_source import OrganizationDocumentationSource

        result = await self.session.execute(
            select(DocumentationPage)
            .join(OrganizationDocumentationSource)
            .where(
                and_(
                    OrganizationDocumentationSource.organization_id == organization_id,
                    OrganizationDocumentationSource.is_active == True,
                    DocumentationPage.path == path
                )
            )
        )
        return result.scalar_one_or_none()

    async def find_by_source_and_path(
        self,
        source_id: UUID,
        path: str
    ) -> Optional[DocumentationPage]:
        """Find a page by source and path."""
        result = await self.session.execute(
            select(DocumentationPage).where(
                and_(
                    DocumentationPage.documentation_source_id == source_id,
                    DocumentationPage.path == path
                )
            )
        )
        return result.scalar_one_or_none()

    async def upsert_page(
        self,
        documentation_source_id: UUID,
        path: str,
        title: str,
        url: str,
        content: Optional[str] = None,
        checksum: Optional[str] = None,
        **kwargs
    ) -> DocumentationPage:
        """
        Create or update a documentation page.
        If page exists (by source + path), update it. Otherwise create new.
        """
        existing_page = await self.find_by_source_and_path(documentation_source_id, path)

        page_data = {
            "title": title,
            "url": url,
            "content": content,
            "last_crawled_at": datetime.now(timezone.utc),
            "crawl_checksum": checksum,
            "updated_at": datetime.now(timezone.utc),
            **kwargs
        }

        if existing_page:
            # Update existing page
            for key, value in page_data.items():
                setattr(existing_page, key, value)

            await self.session.commit()
            await self.session.refresh(existing_page)
            return existing_page
        else:
            # Create new page
            new_page = DocumentationPage(
                documentation_source_id=documentation_source_id,
                path=path,
                **page_data
            )

            self.session.add(new_page)
            await self.session.commit()
            await self.session.refresh(new_page)
            return new_page

    async def full_text_search(
        self,
        organization_id: UUID,
        query: str,
        limit: int = 10
    ) -> List[DocumentationPage]:
        """
        Full-text search across documentation content for an organization.
        Uses PostgreSQL's to_tsvector for search.
        """
        from ..models.organization_documentation_source import OrganizationDocumentationSource

        result = await self.session.execute(
            select(DocumentationPage)
            .join(OrganizationDocumentationSource)
            .where(
                and_(
                    OrganizationDocumentationSource.organization_id == organization_id,
                    OrganizationDocumentationSource.is_active == True,
                    func.to_tsvector('english', DocumentationPage.content)
                        .op('@@')(func.plainto_tsquery('english', query))
                )
            )
            .limit(limit)
        )
        return result.scalars().all()

    async def delete_by_source_id(self, source_id: UUID) -> int:
        """Delete all pages for a documentation source. Returns count deleted."""
        result = await self.session.execute(
            delete(DocumentationPage).where(
                DocumentationPage.documentation_source_id == source_id
            )
        )
        await self.session.commit()
        return result.rowcount

    async def delete_missing_paths_for_source(
        self,
        source_id: UUID,
        discovered_paths: List[str],
    ) -> int:
        """Delete pages for a source that are no longer present in the latest discovery set."""
        if not discovered_paths:
            return 0

        stmt = delete(DocumentationPage).where(
            DocumentationPage.documentation_source_id == source_id,
        )
        stmt = stmt.where(~DocumentationPage.path.in_(discovered_paths))

        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount or 0

    async def get_page_count_by_source(self, source_id: UUID) -> int:
        """Get total number of pages for a documentation source."""
        result = await self.session.execute(
            select(func.count()).select_from(DocumentationPage).where(
                DocumentationPage.documentation_source_id == source_id
            )
        )
        return result.scalar()
