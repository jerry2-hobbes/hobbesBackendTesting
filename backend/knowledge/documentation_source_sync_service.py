"""
Shared orchestration for documentation source crawls and knowledge-asset snapshots.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Iterable, Optional
from uuid import UUID

from common.error_utils import describe_exception
from db.postgres.postgres_session import get_postgres_session
from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository
from db.repositories.organization_documentation_source_repository import (
    OrganizationDocumentationSourceRepository,
)
from knowledge.documentation_training_snapshot_service import (
    CrawlSnapshotStats,
    DocumentationTrainingSnapshotService,
)
from voice_pipeline.services.documentation.crawler_service import get_documentation_crawler_service

logger = logging.getLogger(__name__)

PROMPT_SYNC_TIMEOUT_SECONDS = 15.0
PROMPT_SYNC_RETRY_TIMEOUT_SECONDS = 30.0


async def crawl_and_sync_documentation_source(
    documentation_source_id: UUID,
    *,
    force_full_recrawl: bool = False,
    target_asset_ids: Optional[Iterable[UUID]] = None,
):
    """
    Crawl a documentation source, rebuild linked training snapshots, and sync prompt state.

    Only targeted assets or assets already in `processing` have their processing
    status/error mutated during this run. All linked assets receive fresh summary,
    extracted_content, and facets on successful snapshot generation.
    """
    target_asset_id_set = {UUID(str(asset_id)) for asset_id in (target_asset_ids or [])}

    try:
        crawler = get_documentation_crawler_service()
        result = await crawler.crawl_documentation_source(
            documentation_source_id,
            force_full_recrawl=force_full_recrawl,
        )

        async with get_postgres_session() as db:
            repo = KnowledgeAssetRepository(db)
            linked_assets = await repo.get_by_documentation_source_id(documentation_source_id)
            mutable_asset_ids = {
                asset.id
                for asset in linked_assets
                if asset.processing_status == "processing" or asset.id in target_asset_id_set
            }

            if result.success:
                snapshot_service = DocumentationTrainingSnapshotService(db)
                await snapshot_service.build_training_snapshot_from_documentation_source(
                    documentation_source_id,
                    crawl_stats=CrawlSnapshotStats(
                        total_pages_discovered=result.total_pages_discovered,
                        total_pages_succeeded=result.total_pages,
                        total_pages_failed=result.pages_failed,
                    ),
                )
                for asset in linked_assets:
                    if asset.id not in mutable_asset_ids:
                        continue
                    await repo.update_asset(
                        asset.id,
                        processing_status="completed",
                        processed_at=datetime.now(timezone.utc),
                        processing_error=result.error_message if result.pages_failed else None,
                    )
            else:
                for asset in linked_assets:
                    if asset.id not in mutable_asset_ids:
                        continue
                    await repo.update_asset(
                        asset.id,
                        processing_status="failed",
                        processing_error=result.error_message,
                    )
            await db.commit()

        if result.success:
            org_id = await enable_documentation_for_source(documentation_source_id)
            if org_id:
                await sync_org_prompt_snapshot(org_id)

        return result

    except Exception as exc:
        logger.error(
            "Documentation source orchestration failed for source %s: %s",
            documentation_source_id,
            exc,
            exc_info=True,
        )
        try:
            async with get_postgres_session() as db:
                repo = KnowledgeAssetRepository(db)
                linked_assets = await repo.get_by_documentation_source_id(documentation_source_id)
                mutable_asset_ids = {
                    asset.id
                    for asset in linked_assets
                    if asset.processing_status == "processing" or asset.id in target_asset_id_set
                }
                for asset in linked_assets:
                    if asset.id not in mutable_asset_ids:
                        continue
                    await repo.update_asset(
                        asset.id,
                        processing_status="failed",
                        processing_error=str(exc),
                    )
                await db.commit()
        except Exception:
            logger.error("Failed to update linked documentation assets after orchestration error", exc_info=True)
        raise


async def enable_documentation_for_source(source_id: UUID) -> Optional[UUID]:
    """Enable `use_documentation` on the sales agent after a successful crawl."""
    try:
        async with get_postgres_session() as db:
            source_repo = OrganizationDocumentationSourceRepository(db)
            source = await source_repo.get_by_id(source_id)

            if not source:
                logger.warning("Documentation source %s not found for auto-enable", source_id)
                return None

            from db.repositories.sales_agent_repository import SalesAgentRepository

            sales_agent_repo = SalesAgentRepository(db)
            agent = await sales_agent_repo.get_by_organization_id(source.organization_id)
            if agent and not agent.use_documentation:
                await sales_agent_repo.update_agent(agent.id, use_documentation=True)
                await db.commit()
                logger.info("Auto-enabled documentation for org %s", source.organization_id)
            elif agent:
                logger.info("Documentation already enabled for org %s", source.organization_id)
            else:
                logger.warning("No sales agent found for org %s", source.organization_id)
            return source.organization_id
    except Exception as exc:
        logger.error("Failed to auto-enable documentation: %s", exc, exc_info=True)
        return None


async def sync_org_prompt_snapshot(organization_id: UUID) -> None:
    """Best-effort refresh of the org-specific Langfuse prompt snapshot."""
    try:
        from voice_pipeline.services.sales_agent_service import sync_sales_agent_prompt_snapshot_for_org_id

        synced = await asyncio.wait_for(
            sync_sales_agent_prompt_snapshot_for_org_id(
                organization_id,
                runtime_sections_only=True,
            ),
            timeout=PROMPT_SYNC_TIMEOUT_SECONDS,
        )
        if not synced:
            logger.warning("Org prompt snapshot sync returned false for org %s", organization_id)
            return
    except asyncio.TimeoutError:
        logger.warning(
            "Org prompt snapshot sync timed out for org %s after %.1fs; retrying once",
            organization_id,
            PROMPT_SYNC_TIMEOUT_SECONDS,
        )
        try:
            from voice_pipeline.services.sales_agent_service import sync_sales_agent_prompt_snapshot_for_org_id

            synced = await asyncio.wait_for(
                sync_sales_agent_prompt_snapshot_for_org_id(
                    organization_id,
                    runtime_sections_only=True,
                ),
                timeout=PROMPT_SYNC_RETRY_TIMEOUT_SECONDS,
            )
            if not synced:
                logger.warning("Org prompt snapshot retry returned false for org %s", organization_id)
        except Exception as retry_error:
            logger.warning(
                "Org prompt snapshot retry failed for org %s: %s",
                organization_id,
                describe_exception(retry_error),
                exc_info=True,
            )
    except Exception as exc:
        logger.warning(
            "Failed to refresh org prompt snapshot for org %s: %s",
            organization_id,
            describe_exception(exc),
            exc_info=True,
        )
