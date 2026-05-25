"""
Repository for webhook configuration database operations.
"""

import logging
from typing import Optional, List
from uuid import UUID
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.webhook_configuration import WebhookConfiguration

logger = logging.getLogger(__name__)


class WebhookConfigurationRepository:
    """Repository for webhook configuration CRUD operations."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_by_id(self, webhook_id: str) -> Optional[WebhookConfiguration]:
        """Get a webhook configuration by ID."""
        result = await self.session.execute(
            select(WebhookConfiguration).where(WebhookConfiguration.id == webhook_id)
        )
        return result.scalar_one_or_none()

    async def get_by_organization_id(self, organization_id: UUID) -> List[WebhookConfiguration]:
        """Get all webhook configurations for an organization."""
        result = await self.session.execute(
            select(WebhookConfiguration)
            .where(WebhookConfiguration.organization_id == organization_id)
            .order_by(WebhookConfiguration.created_at.desc())
        )
        return list(result.scalars().all())

    async def get_enabled_by_organization_id(self, organization_id: UUID) -> List[WebhookConfiguration]:
        """Get all enabled webhook configurations for an organization."""
        result = await self.session.execute(
            select(WebhookConfiguration)
            .where(
                WebhookConfiguration.organization_id == organization_id,
                WebhookConfiguration.enabled == True,
            )
        )
        return list(result.scalars().all())

    async def create(self, data: dict) -> WebhookConfiguration:
        """Create a new webhook configuration."""
        webhook = WebhookConfiguration(**data)
        self.session.add(webhook)
        await self.session.commit()
        await self.session.refresh(webhook)
        logger.info(f"Created webhook configuration '{webhook.name}' for org {webhook.organization_id}")
        return webhook

    async def update(self, webhook_id: str, data: dict) -> Optional[WebhookConfiguration]:
        """Update a webhook configuration."""
        webhook = await self.get_by_id(webhook_id)
        if not webhook:
            return None

        for key, value in data.items():
            if value is not None and hasattr(webhook, key):
                setattr(webhook, key, value)

        webhook.updated_at = datetime.now(timezone.utc)
        await self.session.commit()
        await self.session.refresh(webhook)
        logger.info(f"Updated webhook configuration {webhook_id}")
        return webhook

    async def delete(self, webhook_id: str) -> bool:
        """Delete a webhook configuration."""
        webhook = await self.get_by_id(webhook_id)
        if not webhook:
            return False

        await self.session.delete(webhook)
        await self.session.commit()
        logger.info(f"Deleted webhook configuration {webhook_id}")
        return True
