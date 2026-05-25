"""
Step: validate_knowledge_assets

Validates that the specified knowledge assets exist and are in 'processing'
status, then builds the per-file extraction items list that the Map state
will iterate over.

This is a simpler variant of step_validate_assets that does NOT require an
interviewer_id — it works directly with org-level knowledge asset records.

Input step_data keys:
    - knowledge_asset_ids: list of asset UUID strings to process

Output step_data keys:
    - extraction_items: list of dicts, each describing one file to extract
      (includes asset_id so the update step can map results back)
"""

import logging
from typing import Any, Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from onboarding.extraction_workflow.base import ExtractionStepResult

logger = logging.getLogger(__name__)


async def execute(
    *,
    session: AsyncSession,
    organization_id: str,
    interviewer_id: Optional[str],
    user_id: Optional[str],
    step_data: dict[str, Any],
) -> ExtractionStepResult:
    """Validate knowledge assets and build the extraction items list."""

    knowledge_asset_ids = step_data.get("knowledge_asset_ids") or []

    if not knowledge_asset_ids:
        return ExtractionStepResult(
            status="failed",
            error="No knowledge_asset_ids provided",
        )

    from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository

    repo = KnowledgeAssetRepository(session)

    # Load all assets scoped to the organization
    asset_uuids = [UUID(str(aid)) for aid in knowledge_asset_ids]
    assets = await repo.get_by_ids(asset_uuids, UUID(organization_id))

    if not assets:
        return ExtractionStepResult(
            status="failed",
            error=f"No knowledge assets found for IDs: {knowledge_asset_ids}",
        )

    # Build extraction items — one per asset file
    extraction_items: list[dict[str, Any]] = []

    for i, asset in enumerate(assets):
        if asset.processing_status != "processing":
            logger.warning(
                "Knowledge asset %s has status '%s', expected 'processing' — skipping",
                asset.id, asset.processing_status,
            )
            continue

        item: dict[str, Any] = {
            "asset_id": str(asset.id),
            "index": i,
            "label": f"{asset.asset_type}: {asset.title or asset.filename or str(asset.id)}",
        }

        if asset.asset_type == "url":
            item["item_type"] = "url"
            item["url"] = asset.url or ""
        elif asset.asset_type == "video":
            item["item_type"] = "video"
            item["storage_path"] = asset.storage_path or ""
            item["filename"] = asset.filename or f"video_{i}"
        elif asset.asset_type == "pdf":
            item["item_type"] = "pdf"
            item["storage_path"] = asset.storage_path or ""
            item["filename"] = asset.filename or f"file_{i}.pdf"
        elif asset.asset_type in {"markdown", "text"}:
            item["item_type"] = asset.asset_type
            item["storage_path"] = asset.storage_path or ""
            item["filename"] = asset.filename or f"file_{i}"
        else:
            logger.warning(
                "Unknown asset type '%s' for asset %s — skipping",
                asset.asset_type, asset.id,
            )
            continue

        extraction_items.append(item)

    if not extraction_items:
        return ExtractionStepResult(
            status="failed",
            error="No valid knowledge assets to extract (all skipped or wrong status)",
        )

    logger.info(
        "Validated knowledge assets for org %s: %d extraction items from %d requested",
        organization_id,
        len(extraction_items),
        len(knowledge_asset_ids),
    )

    return ExtractionStepResult(
        status="continue",
        interviewer_id=interviewer_id,
        step_data={
            "extraction_items": extraction_items,
            "knowledge_asset_ids": knowledge_asset_ids,
        },
    )
