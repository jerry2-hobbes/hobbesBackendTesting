"""
Step: mark_extraction_failed

Error handler step — marks the interviewer as failed in the database.
Called when any upstream step fails or the workflow catches an error.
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
    """Mark the interviewer extraction as failed."""
    error_info = step_data.get("error_info", {})
    error_message = error_info.get("Cause") or error_info.get("Error") or "Unknown error"

    logger.error(
        "Marking extraction failed for interviewer %s: %s",
        interviewer_id, error_message,
    )

    if not interviewer_id:
        # Knowledge-asset-only workflow — no interviewer record to update.
        # Mark any assets still stuck in "processing" as failed so they
        # don't stay in a perpetual processing state.
        logger.warning(
            "No interviewer_id — knowledge-asset-only workflow; "
            "marking remaining processing assets as failed. Original error: %s",
            error_message,
        )
        try:
            from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository

            repo = KnowledgeAssetRepository(session)
            knowledge_asset_ids = (step_data.get("knowledge_asset_ids") or [])
            for aid_str in knowledge_asset_ids:
                try:
                    aid = UUID(aid_str)
                    asset = await repo.get_by_id(aid)
                    if asset and asset.processing_status == "processing":
                        await repo.update_asset(
                            aid,
                            processing_status="failed",
                            processing_error=f"Workflow failed: {str(error_message)[:500]}",
                        )
                except Exception as asset_err:
                    logger.error("Failed to mark asset %s as failed: %s", aid_str, asset_err)
                    await session.rollback()
            await session.commit()
        except Exception as e:
            logger.error("Failed to mark processing assets as failed: %s", e)

        return ExtractionStepResult(
            status="failed",
            error=error_message,
            step_data=step_data,
        )

    try:
        from db.repositories.onboarding_repository import OnboardingRepository

        repo = OnboardingRepository(session)

        # Verify the interviewer belongs to the expected organization before
        # writing, preventing accidental cross-tenant updates.
        interviewer = await repo.get_interviewer_by_id(UUID(interviewer_id))
        if not interviewer:
            logger.error("Interviewer %s not found — cannot mark as failed", interviewer_id)
            return ExtractionStepResult(
                status="failed",
                interviewer_id=interviewer_id,
                error=f"Interviewer not found. Original error: {error_message}",
            )
        if str(interviewer.organization_id) != organization_id:
            logger.error(
                "Org mismatch: interviewer %s belongs to %s, expected %s",
                interviewer_id, interviewer.organization_id, organization_id,
            )
            return ExtractionStepResult(
                status="failed",
                interviewer_id=interviewer_id,
                error=f"Organization mismatch. Original error: {error_message}",
            )

        await repo.update_interviewer(
            UUID(interviewer_id),
            processing_status="failed",
            processing_error=str(error_message)[:2000],
        )
        await session.commit()

        logger.info("Marked interviewer %s as failed", interviewer_id)

    except Exception as e:
        logger.error(
            "Failed to mark interviewer %s as failed: %s", interviewer_id, e,
        )

    return ExtractionStepResult(
        status="failed",
        interviewer_id=interviewer_id,
        error=error_message,
        step_data=step_data,
    )
