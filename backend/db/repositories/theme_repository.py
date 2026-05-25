"""
Theme repository with theme-specific operations.
"""

import logging
from typing import List, Optional, Dict, Any
from sqlalchemy import select, and_, desc
from sqlalchemy.orm import selectinload
from .base_repository import BaseRepository
from ..models.theme import Theme

logger = logging.getLogger(__name__)


class ThemeRepository(BaseRepository[Theme]):
    """Repository for Theme operations."""

    def __init__(self, session):
        super().__init__(session, Theme)

    async def get_by_id(self, theme_id: str) -> Optional[Theme]:
        """Get theme by ID."""
        try:
            result = await super().get_by_id(theme_id)
            return result
        except Exception as e:
            logger.error("Error in get_by_id: %s", e)
            raise

    async def get_by_organization_id(
        self, organization_id: str, limit: int = 50, offset: int = 0
    ) -> List[Theme]:
        """Get themes by organization ID with pagination."""
        try:
            stmt = (
                select(self.model_class)
                .where(self.model_class.organization_id == organization_id)
                .order_by(desc(self.model_class.updated_at))
                .limit(limit)
                .offset(offset)
                .options(selectinload(self.model_class.organization))
            )

            result = await self.session.execute(stmt)
            return result.scalars().all()

        except Exception as e:
            logger.error("Error in get_by_organization_id: %s", e)
            raise

    async def create_theme(self, theme_data: Dict[str, Any]) -> Theme:
        """Create a new theme."""
        try:
            theme = Theme(**theme_data)
            self.session.add(theme)
            await self.session.commit()
            await self.session.refresh(theme)
            return theme

        except Exception as e:
            logger.error("Error in create_theme: %s", e)
            await self.session.rollback()
            raise

    async def update_theme(
        self, theme_id: str, organization_id: str, update_data: Dict[str, Any]
    ) -> Optional[Theme]:
        """Update theme by ID, verifying organization ownership."""
        try:
            stmt = select(self.model_class).where(
                and_(
                    self.model_class.id == theme_id,
                    self.model_class.organization_id == organization_id,
                )
            )
            result = await self.session.execute(stmt)
            theme = result.scalar_one_or_none()

            if not theme:
                return None

            for key, value in update_data.items():
                if hasattr(theme, key):
                    setattr(theme, key, value)

            await self.session.commit()
            await self.session.refresh(theme)
            return theme

        except Exception as e:
            logger.error("Error in update_theme: %s", e)
            await self.session.rollback()
            raise

    async def delete_theme(self, theme_id: str, organization_id: str) -> bool:
        """Delete theme by ID, verifying organization ownership."""
        try:
            stmt = select(self.model_class).where(
                and_(
                    self.model_class.id == theme_id,
                    self.model_class.organization_id == organization_id,
                )
            )
            result = await self.session.execute(stmt)
            theme = result.scalar_one_or_none()

            if not theme:
                return False

            await self.session.delete(theme)
            await self.session.commit()
            return True

        except Exception as e:
            logger.error("Error in delete_theme: %s", e)
            await self.session.rollback()
            raise
