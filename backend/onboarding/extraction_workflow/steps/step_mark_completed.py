"""
Step: mark_completed

Final step — ensures the interviewer status is 'completed'.
This is a lightweight confirmation step.

When running in the knowledge-asset-only extraction workflow,
``interviewer_id`` is ``None``.  In that case we skip the
interviewer DB update and return success immediately — the
knowledge asset records were already persisted by the preceding
``update_knowledge_assets`` step.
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
    """Mark the interviewer extraction as completed.

    If ``interviewer_id`` is ``None`` (knowledge-asset-only workflow),
    the step succeeds without a DB update because there is no
    interviewer record to finalise.
    """
    if not interviewer_id:
        logger.info(
            "No interviewer_id provided — knowledge-asset-only workflow; "
            "skipping interviewer update and marking complete for org %s",
            organization_id,
        )
        return ExtractionStepResult(
            status="complete",
            step_data=step_data,
        )

    try:
        from db.repositories.onboarding_repository import OnboardingRepository

        repo = OnboardingRepository(session)
        await repo.update_interviewer(
            UUID(interviewer_id),
            processing_status="completed",
            processing_error=None,
        )
        await session.commit()

        logger.info("Marked interviewer %s extraction as completed", interviewer_id)

        return ExtractionStepResult(
            status="complete",
            interviewer_id=interviewer_id,
            step_data=step_data,
        )

    except Exception as e:
        logger.error("Failed to mark completed for %s: %s", interviewer_id, e)
        return ExtractionStepResult(
            status="failed",
            interviewer_id=interviewer_id,
            error=f"Failed to mark completed: {e}",
            step_data=step_data,
        )
