"""
Step: update_knowledge_assets

Persists extraction results back to the organization_knowledge_assets table.

For each extraction result from the Map output, maps it back to the
corresponding knowledge asset ID (via asset_info.asset_id) and updates
the record with extracted content, facets, summary, and status.

This is a simpler variant of step_update_interviewer that works directly
with knowledge asset records instead of interviewer records.

Input step_data keys:
    - map_output.extraction_results: list of per-file extraction results
    - knowledge_asset_ids: original list of asset IDs

Output step_data keys:
    - (unchanged — pass-through for mark_completed)
"""

import logging
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from onboarding.extraction_workflow.base import ExtractionStepResult

logger = logging.getLogger(__name__)


def _derive_summary(extracted_content: dict, asset_type: str) -> Optional[str]:
    """Extract a human-readable summary from processed content.

    Mirrors KnowledgeAssetService._derive_summary() logic so the Lambda
    step does not need to import the full service module.
    """
    if not extracted_content:
        return None

    summary = extracted_content.get("summary")
    if summary:
        return str(summary)[:2000]

    if asset_type == "url":
        title = extracted_content.get("title", "")
        desc = extracted_content.get("description", "")
        if title or desc:
            parts = [p for p in [title, desc] if p]
            return ". ".join(parts)[:2000]

    if asset_type in {"markdown", "text"}:
        text = extracted_content.get("text", "")
        if text:
            return str(text)[:2000]

    return None


async def execute(
    *,
    session: AsyncSession,
    organization_id: str,
    interviewer_id: Optional[str],
    user_id: Optional[str],
    step_data: dict[str, Any],
) -> ExtractionStepResult:
    """Persist extraction results to knowledge asset records."""

    map_output = step_data.get("map_output", {})
    extraction_results = map_output.get("extraction_results", [])

    if not extraction_results:
        logger.warning("No extraction results to process in update_knowledge_assets")
        return ExtractionStepResult(
            status="continue",
            interviewer_id=interviewer_id,
            step_data=step_data,
        )

    try:
        from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository

        repo = KnowledgeAssetRepository(session)

        succeeded = 0
        failed = 0

        for result in extraction_results:
            asset_info = result.get("asset_info") or {}
            asset_id_str = asset_info.get("asset_id")

            if not asset_id_str:
                logger.warning("Extraction result missing asset_id in asset_info — skipping")
                failed += 1
                continue

            try:
                asset_id = UUID(asset_id_str)
            except (ValueError, AttributeError) as e:
                logger.warning("Invalid asset_id %r in extraction result — skipping: %s", asset_id_str, e)
                failed += 1
                continue

            result_status = result.get("status", "failed")
            extracted_content = result.get("extracted_content") or {}
            facets = result.get("facets") or {}

            # Use a savepoint per asset so a DB-level error on one asset
            # doesn't abort the outer transaction and break all subsequent
            # iterations.
            try:
                async with session.begin_nested():
                    if result_status == "failed":
                        error_msg = result.get("error", "Extraction failed")
                        await repo.update_asset(
                            asset_id,
                            processing_status="failed",
                            processing_error=str(error_msg)[:2000],
                        )
                        failed += 1
                        logger.info("Marked knowledge asset %s as failed: %s", asset_id, error_msg)
                    else:
                        # Determine asset type from asset_info for summary derivation
                        item_type = asset_info.get("item_type", "unknown")
                        summary = _derive_summary(extracted_content, item_type)

                        await repo.update_asset(
                            asset_id,
                            processing_status="completed",
                            extracted_content=extracted_content,
                            facets=facets,
                            summary=summary,
                            processed_at=datetime.now(timezone.utc),
                            processing_error=None,
                        )
                        succeeded += 1
                        logger.info("Updated knowledge asset %s with extraction results", asset_id)

            except Exception as e:
                logger.error("Failed to update knowledge asset %s: %s", asset_id, e, exc_info=True)
                try:
                    async with session.begin_nested():
                        await repo.update_asset(
                            asset_id,
                            processing_status="failed",
                            processing_error=f"Update failed: {e}",
                        )
                except Exception:
                    logger.error("Failed to mark asset %s as failed after update error", asset_id)
                failed += 1

        await session.commit()

        logger.info(
            "Updated knowledge assets for org %s: %d succeeded, %d failed",
            organization_id, succeeded, failed,
        )

        # If every single extraction failed, surface the failure so the
        # Step Function execution correctly shows as failed rather than
        # silently succeeding.
        if succeeded == 0 and failed > 0:
            return ExtractionStepResult(
                status="failed",
                interviewer_id=interviewer_id,
                error=f"All {failed} knowledge asset extraction(s) failed",
                step_data=step_data,
            )

        return ExtractionStepResult(
            status="continue",
            interviewer_id=interviewer_id,
            step_data=step_data,
        )

    except Exception as e:
        logger.error(
            "Failed to update knowledge assets for org %s: %s",
            organization_id, e, exc_info=True,
        )
        await session.rollback()
        return ExtractionStepResult(
            status="failed",
            interviewer_id=interviewer_id,
            error=f"Failed to update knowledge assets: {e}",
            step_data=step_data,
        )
