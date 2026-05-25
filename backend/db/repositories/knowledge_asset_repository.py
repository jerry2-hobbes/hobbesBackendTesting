"""
Repository for managing organization-level knowledge assets.
"""

from typing import Optional, List
from uuid import UUID
from datetime import datetime, timezone

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from db.models.organization_knowledge_asset import OrganizationKnowledgeAsset


class KnowledgeAssetRepository:
    """Repository for organization knowledge asset operations."""

    def __init__(self, session: AsyncSession):
        if not isinstance(session, AsyncSession):
            raise TypeError(
                f"KnowledgeAssetRepository requires an AsyncSession, got {type(session).__name__}."
            )
        self._session = session

    @property
    def session(self) -> AsyncSession:
        return self._session

    async def create_asset(
        self,
        organization_id: UUID,
        asset_type: str,
        created_by_user_id: Optional[UUID] = None,
        documentation_source_id: Optional[UUID] = None,
        title: Optional[str] = None,
        filename: Optional[str] = None,
        storage_path: Optional[str] = None,
        url: Optional[str] = None,
        url_type: Optional[str] = None,
        file_size_bytes: Optional[int] = None,
    ) -> OrganizationKnowledgeAsset:
        """Create a new knowledge asset record."""
        asset = OrganizationKnowledgeAsset(
            organization_id=organization_id,
            created_by_user_id=created_by_user_id,
            documentation_source_id=documentation_source_id,
            asset_type=asset_type,
            title=title,
            filename=filename,
            storage_path=storage_path,
            url=url,
            url_type=url_type,
            file_size_bytes=file_size_bytes,
            processing_status='pending',
        )
        self.session.add(asset)
        await self.session.flush()
        await self.session.refresh(asset)
        return asset

    async def get_by_id(self, asset_id: UUID) -> Optional[OrganizationKnowledgeAsset]:
        """Get asset by ID."""
        stmt = select(OrganizationKnowledgeAsset).where(
            OrganizationKnowledgeAsset.id == asset_id
        ).options(selectinload(OrganizationKnowledgeAsset.documentation_source))
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_documentation_source_id(
        self, documentation_source_id: UUID
    ) -> List[OrganizationKnowledgeAsset]:
        """List all assets linked to a documentation source."""
        stmt = select(OrganizationKnowledgeAsset).where(
            OrganizationKnowledgeAsset.documentation_source_id == documentation_source_id,
        ).options(selectinload(OrganizationKnowledgeAsset.documentation_source))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_by_ids(
        self, asset_ids: List[UUID], organization_id: UUID
    ) -> List[OrganizationKnowledgeAsset]:
        """Get multiple assets by their IDs, scoped to an organization."""
        if not asset_ids:
            return []
        stmt = select(OrganizationKnowledgeAsset).where(
            OrganizationKnowledgeAsset.id.in_(asset_ids),
            OrganizationKnowledgeAsset.organization_id == organization_id,
        ).options(selectinload(OrganizationKnowledgeAsset.documentation_source))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_by_url(
        self, organization_id: UUID, url: str
    ) -> Optional[OrganizationKnowledgeAsset]:
        """Find an existing completed asset by URL within an organization."""
        stmt = select(OrganizationKnowledgeAsset).where(
            OrganizationKnowledgeAsset.organization_id == organization_id,
            OrganizationKnowledgeAsset.url == url,
            OrganizationKnowledgeAsset.processing_status == 'completed',
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_filename(
        self, organization_id: UUID, filename: str
    ) -> Optional[OrganizationKnowledgeAsset]:
        """Find an existing completed asset by filename within an organization."""
        stmt = select(OrganizationKnowledgeAsset).where(
            OrganizationKnowledgeAsset.organization_id == organization_id,
            OrganizationKnowledgeAsset.filename == filename,
            OrganizationKnowledgeAsset.processing_status == 'completed',
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_storage_path(
        self, organization_id: UUID, storage_path: str
    ) -> Optional[OrganizationKnowledgeAsset]:
        """Find an existing completed asset by exact storage path within an organization."""
        stmt = select(OrganizationKnowledgeAsset).where(
            OrganizationKnowledgeAsset.organization_id == organization_id,
            OrganizationKnowledgeAsset.storage_path == storage_path,
            OrganizationKnowledgeAsset.processing_status == 'completed',
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_by_organization(
        self,
        organization_id: UUID,
        limit: int = 100,
        offset: int = 0,
    ) -> List[OrganizationKnowledgeAsset]:
        """List knowledge assets for an organization with pagination."""
        stmt = (
            select(OrganizationKnowledgeAsset)
            .options(selectinload(OrganizationKnowledgeAsset.documentation_source))
            .where(OrganizationKnowledgeAsset.organization_id == organization_id)
            .order_by(OrganizationKnowledgeAsset.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def count_by_organization(self, organization_id: UUID) -> int:
        """Count assets for an organization."""
        stmt = select(func.count()).where(
            OrganizationKnowledgeAsset.organization_id == organization_id
        )
        result = await self.session.execute(stmt)
        return result.scalar_one()

    async def update_asset(
        self,
        asset_id: UUID,
        **kwargs,
    ) -> Optional[OrganizationKnowledgeAsset]:
        """Update asset fields."""
        asset = await self.get_by_id(asset_id)
        if not asset:
            return None

        for key, value in kwargs.items():
            if hasattr(asset, key):
                setattr(asset, key, value)

        await self.session.flush()
        await self.session.refresh(asset)
        return asset

    async def delete_asset(self, asset_id: UUID) -> bool:
        """Delete an asset record."""
        asset = await self.get_by_id(asset_id)
        if not asset:
            return False

        await self.session.delete(asset)
        await self.session.flush()
        return True
